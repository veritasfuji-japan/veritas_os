#!/usr/bin/env bash
# No registry publication, host ports, real credentials or live model traffic.
set -euo pipefail
image="${1:?runtime image required}"
test_image="${2:?test image required}"
reports="${3:?report directory required}"
source_sha="${GITHUB_SHA:?source identity required}"
test "$(git rev-parse HEAD)" = "$source_sha"
mkdir -p "$reports"
suffix="${GITHUB_RUN_ID:-local}-${GITHUB_RUN_ATTEMPT:-1}-$$"
network="cpu-proof-$suffix"
api="cpu-api-$suffix"
pg="cpu-pg-$suffix"
redis="cpu-redis-$suffix"
tests="cpu-tests-$suffix"
ml_refusal="cpu-ml-refusal-$suffix"
key_refusal="cpu-key-refusal-$suffix"
bind_refusal="cpu-bind-refusal-$suffix"
loopback_api="cpu-loopback-$suffix"
capture_without="cpu-capture-without-$suffix"
capture_with="cpu-capture-with-$suffix"
scratch="$(mktemp -d)"
cleanup() {
  docker rm -f "$api" "$pg" "$redis" "$tests" "$ml_refusal" "$key_refusal" "$bind_refusal" "$loopback_api" "$capture_without" "$capture_with" >/dev/null 2>&1 || true
  docker network rm "$network" >/dev/null 2>&1 || true
  rm -rf "$scratch"
}
trap cleanup EXIT
export VERITAS_API_KEY="$(python -c 'import secrets; print(secrets.token_hex(32))')"
export VERITAS_ENCRYPTION_KEY="$(python -c 'import base64,secrets; print(base64.b64encode(secrets.token_bytes(32)).decode())')"
export POSTGRES_PASSWORD="$(python -c 'import secrets; print(secrets.token_hex(24))')"
export VERITAS_DATABASE_URL="postgresql://veritas:$POSTGRES_PASSWORD@postgres:5432/veritas"
if test -n "${GITHUB_ACTIONS:-}"; then
  for value in "$VERITAS_API_KEY" "$VERITAS_ENCRYPTION_KEY" "$POSTGRES_PASSWORD" "$VERITAS_DATABASE_URL"; do
    printf '::add-mask::%s\n' "$value"
  done
fi
common=(-e VERITAS_ENV=local -e VERITAS_POSTURE=dev -e VERITAS_API_KEY
        -e VERITAS_ENCRYPTION_KEY_PROVIDER=env -e OPENAI_API_KEY=CPU_CI_SYNTHETIC
        -e VERITAS_WEB_SEARCH_ENABLED=0)
# Verify the effective Compose configuration without recording its secrets.
export VERITAS_DB_PASSWORD="$POSTGRES_PASSWORD"
export VERITAS_BFF_SESSION_TOKEN=cpu-ci-synthetic-session
export VERITAS_BFF_AUTH_TOKENS_JSON='{"cpu-ci-synthetic-session":{"role":"admin"}}'
export VERITAS_CAP_MEMORY_SENTENCE_TRANSFORMERS=0
docker compose --env-file /dev/null --project-name cpu-image-contract -f docker-compose.yml config --format json > "$scratch/full-compose.json"
docker compose --env-file /dev/null --project-name cpu-image-contract -f docker-compose.yml -f docker-compose.cpu.yml config --format json > "$scratch/cpu-compose.json"
python - "$scratch" <<'PY'
import json, sys
from pathlib import Path
root = Path(sys.argv[1])
full = json.loads((root / "full-compose.json").read_text())
cpu = json.loads((root / "cpu-compose.json").read_text())
backend = cpu["services"]["backend"]
assert backend.pop("image") == "veritas-os:cpu-local"
assert backend["build"].pop("target") == "runtime"
assert backend["build"]["dockerfile"] == "Dockerfile.cpu"
backend["build"]["dockerfile"] = "Dockerfile"
assert backend["environment"].pop("VERITAS_CAP_MEMORY_SENTENCE_TRANSFORMERS") == "0"
assert backend["environment"].pop("VERITAS_CPU_BIND_HOST") == "0.0.0.0"
assert full == cpu, "CPU override changes an unrelated Compose boundary"
PY
printf '%s\n' '{"only_image_build_target_ml_flag_and_bind_host_changed":true,"result":"PASS"}' > "$reports/compose-contract.json"
# Record only non-secret image identity fields.
docker image inspect --format '{"id":{{json .Id}},"size_bytes":{{.Size}},"architecture":{{json .Architecture}},"os":{{json .Os}},"user":{{json .Config.User}},"revision":{{json (index .Config.Labels "org.opencontainers.image.revision")}},"layers":{{json .RootFS.Layers}}}' "$image" > "$reports/runtime-image.json"
docker image inspect --format '{"id":{{json .Id}},"revision":{{json (index .Config.Labels "org.opencontainers.image.revision")}},"layers":{{json .RootFS.Layers}}}' "$test_image" > "$reports/test-image.json"
python - "$reports" "$source_sha" <<'PY'
import json, sys
from pathlib import Path
root = Path(sys.argv[1])
runtime = json.loads((root / "runtime-image.json").read_text())
test = json.loads((root / "test-image.json").read_text())
assert runtime["revision"] == test["revision"] == sys.argv[2]
assert runtime["os"] == "linux" and runtime["architecture"] == "amd64"
assert runtime["user"] == "appuser"
assert 0 < runtime["size_bytes"] <= 3 * 1024**3, "CPU image exceeds 3 GiB budget"
assert runtime["id"] != test["id"]
assert test["layers"][:len(runtime["layers"])] == runtime["layers"]
assert len(test["layers"]) > len(runtime["layers"])
PY
docker run --rm --network none --entrypoint python "$image" -m pip check > "$reports/pip-check.txt"
docker run --rm -i --network none --entrypoint python "$image" - < scripts/ci/inspect_cpu_runtime.py > "$reports/package-inventory.json"
# Bind fixture must be the exact tracked source; it must not inflate the runtime.
vector="docs/en/architecture/test-vectors/decision-to-bind-handoff-v1/vector-01.json"
vector_hash="$(sha256sum "$vector" | cut -d' ' -f1)"
test "$(docker run --rm --network none --entrypoint python "$test_image" -c 'import hashlib,sys; from pathlib import Path; print(hashlib.sha256(Path(sys.argv[1]).read_bytes()).hexdigest())' "$vector")" = "$vector_hash"
docker run --rm --network none --entrypoint python "$image" -c 'from pathlib import Path; assert not Path("/app/docs").exists(); assert not Path("/app/examples").exists()'
# Verify both files of the imported synthetic fixture against the exact checkout.
for fixture in examples/external_bind_poc/__init__.py examples/external_bind_poc/poc.py; do
  expected="$(sha256sum "$fixture" | cut -d' ' -f1)"
  actual="$(docker run --rm --network none --entrypoint python "$test_image" -c 'import hashlib,sys; from pathlib import Path; print(hashlib.sha256(Path(sys.argv[1]).read_bytes()).hexdigest())' "$fixture")"
  test "$expected" = "$actual"
done
python - "$vector_hash" > "$reports/test-fixture-contract.json" <<'PY'
from hashlib import sha256
import json, sys
from pathlib import Path
paths = ("examples/external_bind_poc/__init__.py", "examples/external_bind_poc/poc.py")
print(json.dumps({"vector_sha256": sys.argv[1], "fixture_sha256": {path: sha256(Path(path).read_bytes()).hexdigest() for path in paths}, "runtime_docs_absent": True, "runtime_examples_absent": True, "result": "PASS"}))
PY
# Real process exits, not mocked startup checks. A timeout is not a refusal.
rc=0
timeout 60 docker run --rm --name "$ml_refusal" --network none "${common[@]}" -e VERITAS_ENCRYPTION_KEY \
  -e VERITAS_CAP_MEMORY_SENTENCE_TRANSFORMERS=1 "$image" > "$scratch/ml.log" 2>&1 || rc=$?
test "$rc" -eq 78
grep -q 'CPU_IMAGE_CAPABILITY_REFUSED' "$scratch/ml.log"
rc=0
timeout 60 docker run --rm --name "$key_refusal" --network none "${common[@]}" -e VERITAS_ENCRYPTION_KEY= \
  -e VERITAS_MEMORY_BACKEND=json -e VERITAS_TRUSTLOG_BACKEND=jsonl \
  "$image" > "$scratch/encryption.log" 2>&1 || rc=$?
test "$rc" -eq 3
grep -q 'TrustLog encryption key required for API startup' "$scratch/encryption.log"
rc=0
timeout 60 docker run --rm --name "$bind_refusal" --network none "${common[@]}" -e VERITAS_ENCRYPTION_KEY \
  -e VERITAS_CPU_BIND_HOST=:: "$image" > "$scratch/bind.log" 2>&1 || rc=$?
test "$rc" -eq 78
grep -q 'CPU_IMAGE_BIND_HOST_REFUSED' "$scratch/bind.log"
printf '%s\n' '{"ml_requested_exit":78,"missing_encryption_key_exit":3,"invalid_bind_host_exit":78,"result":"PASS"}' > "$reports/startup-refusals.json"

# Diagnose both live decision capture variants separately. Do not replace or
# bypass the original 40 Bind tests even if these preflights fail.
capture_rc=0
timeout 200 docker run --rm --name "$capture_without" --network none --entrypoint python \
  -e VERITAS_ENV=test -e VERITAS_POSTURE=dev -e OPENAI_API_KEY=CPU_CI_SYNTHETIC \
  "$test_image" -m scripts.ci.verify_cpu_bind_capture without-human > "$reports/capture-without-human.json" || capture_rc=1
timeout 200 docker run --rm --name "$capture_with" --network none --entrypoint python \
  -e VERITAS_ENV=test -e VERITAS_POSTURE=dev -e OPENAI_API_KEY=CPU_CI_SYNTHETIC \
  "$test_image" -m scripts.ci.verify_cpu_bind_capture with-human > "$reports/capture-with-human.json" || capture_rc=1

# Run existing regression suites against the test layer derived from the CPU
# runtime. No provider or external network. Test tools are not in runtime.
rc=0
docker run --name "$tests" --network none --entrypoint python \
  -e VERITAS_ENV=test -e VERITAS_POSTURE=dev -e OPENAI_API_KEY=CPU_CI_SYNTHETIC \
  "$test_image" -m pytest -q --tb=short --junitxml=/tmp/cpu-tests.xml \
  veritas_os/tests/test_cpu_image_profile.py \
  veritas_os/tests/test_api_lifespan.py \
  veritas_os/tests/test_decide_pipeline_poc.py \
  veritas_os/tests/test_native_bind_authorization_consumption.py \
  veritas_os/tests/test_health_disclosure_boundary.py \
  veritas_os/tests/test_rate_limit_partition_boundary.py \
  veritas_os/tests/test_replay_http_nonce_window.py || rc=$?
docker cp "$tests:/tmp/cpu-tests.xml" "$reports/cpu-tests.xml"
test "$rc" -eq 0
test "$capture_rc" -eq 0
python - "$reports/cpu-tests.xml" <<'PY'
from collections import Counter
from xml.etree import ElementTree
import sys
cases = list(ElementTree.parse(sys.argv[1]).iter("testcase"))
assert cases and all(case.find(tag) is None for case in cases for tag in ("failure", "error", "skipped"))
counts = Counter(case.get("name") for case in cases)
required = {
    "test_cpu_profile_retains_all_non_ml_runtime_pins",
    "test_cpu_image_does_not_replace_default_full_image",
    "test_cpu_compose_override_changes_only_image_selection_and_capability",
    "test_cpu_entrypoint_refuses_custom_command_before_launch",
    "test_cpu_entrypoint_preserves_default_lifespan_launch",
    "test_cpu_bind_host_default_and_explicit_network",
    "test_cpu_entrypoint_explicit_network_preserves_lifespan",
    "test_real_decide_route_generates_strict_evidence",
    "test_proof_fails_without_encryption_material",
    "test_http_read_exhaustion_does_not_consume_governance",
    "test_partition_store_outage_fails_closed_for_both_classes",
    "test_readiness_keeps_postgresql_failure_and_recovery_contract",
}
assert all(counts[name] == 1 for name in required), "missing or duplicate required proof"
# The Bind module is parametrized with human approval required / not required.
# Require every concrete case exactly once (not an unparameterized name).
single = (
    "test_consume_once_preserves_signed_proofs_and_rechecks_current_governance",
    "test_four_parallel_consumers_have_one_winner",
    "test_memory_store_is_not_production_default",
    "test_lost_store_acknowledgement_never_releases_consumption",
    "test_human_signature_trust_is_rechecked_at_consumption",
    "test_store_cannot_self_assert_production_safety",
    "test_valid_new_gate_cannot_replace_authorized_context",
)
parameterized = {
    "test_changed_revocation_rejects_before_store": ("revoked", "stale", "unavailable"),
    "test_current_risk_is_independent_and_fresh": ("negative", "missing", "drift", "issuance_review"),
    "test_invalid_clock_or_context_never_consumes": ("backdated", "naive", "expired", "contract", "endpoint", "tampered"),
}
expected = {
    f"{name}[{human}]" for human in ("False", "True") for name in single
} | {
    f"{name}[{human}-{mode}]" for human in ("False", "True")
    for name, modes in parameterized.items() for mode in modes
}
actual = Counter(case.get("name") for case in cases if
                 case.get("classname") == "veritas_os.tests.test_native_bind_authorization_consumption")
assert len(expected) == 40 and actual == Counter(expected), "Bind case inventory mismatch"
assert sum(name.startswith("test_cpu_image_refuses_enabled_or_invalid_capability[") for name in counts) == 6
assert sum(name.startswith("test_cpu_entrypoint_refuses_invalid_bind_host[") for name in counts) == 8
assert sum(name.startswith("test_encryption_key_failure_aborts_api_startup_before_resources[") for name in counts) == 10
PY
# Pull before network isolation; no host ports and no external traffic.
docker pull postgres:16-bookworm
docker pull redis:7.4
docker network create --internal "$network" >/dev/null
test "$(docker network inspect --format '{{.Internal}}' "$network")" = true
# Default runtime listener is usable from inside its own namespace but not a peer.
docker run -d --name "$loopback_api" --network "$network" --network-alias cpu-loopback "${common[@]}" \
  -e VERITAS_ENCRYPTION_KEY -e VERITAS_MEMORY_BACKEND=json -e VERITAS_TRUSTLOG_BACKEND=jsonl "$image" >/dev/null
live=0
for _ in $(seq 1 30); do
  if timeout 8 docker exec "$loopback_api" python -c 'from urllib.request import urlopen; assert urlopen("http://127.0.0.1:8000/livez",timeout=5).status == 200' >/dev/null 2>&1; then
    live=1
    break
  fi
  test "$(docker inspect --format '{{.State.Running}}' "$loopback_api")" = true
  sleep 2
done
test "$live" -eq 1
bindings="$(docker inspect --format '{{json .HostConfig.PortBindings}}' "$loopback_api")"
test "$bindings" = "{}" || test "$bindings" = "null"
docker run --rm -i --network "$network" --entrypoint python "$image" - <<'PY'
import socket
# Resolve first: DNS failure/timeout is not proof of loopback-only listening.
address = socket.gethostbyname("cpu-loopback")
try:
    with socket.create_connection((address, 8000), timeout=5):
        raise AssertionError("default loopback listener was reachable by peer")
except ConnectionRefusedError:
    pass
PY
docker rm -f "$loopback_api" >/dev/null
docker run -d --name "$pg" --network "$network" --network-alias postgres \
  -e POSTGRES_USER=veritas -e POSTGRES_DB=veritas -e POSTGRES_PASSWORD postgres:16-bookworm >/dev/null
docker run -d --name "$redis" --network "$network" --network-alias redis redis:7.4 >/dev/null
wait_pg() {
  for _ in $(seq 1 30); do
    if docker exec "$pg" pg_isready -U veritas -d veritas >/dev/null 2>&1; then return 0; fi
    sleep 2
  done
  return 1
}
wait_redis() {
  for _ in $(seq 1 30); do
    if test "$(docker exec "$redis" redis-cli ping 2>/dev/null)" = PONG; then return 0; fi
    sleep 2
  done
  return 1
}
wait_pg
wait_redis
# Initialize the fresh synthetic database using the actual runtime image.
docker run --rm --network "$network" -e VERITAS_DATABASE_URL --entrypoint python "$image" \
  -c 'from veritas_os.storage.migrations import main; main()'
docker run -d --name "$api" --network "$network" --network-alias cpu-api "${common[@]}" \
  -e VERITAS_CPU_BIND_HOST=0.0.0.0 \
  -e VERITAS_ENCRYPTION_KEY -e VERITAS_DATABASE_URL \
  -e VERITAS_MEMORY_BACKEND=postgresql -e VERITAS_TRUSTLOG_BACKEND=postgresql \
  -e VERITAS_DB_AUTO_MIGRATE=true -e VERITAS_HALT_BACKEND=memory \
  -e VERITAS_AUTH_SECURITY_STORE=redis -e VERITAS_AUTH_REDIS_URL=redis://redis:6379/0 \
  -e VERITAS_AUTH_STORE_FAILURE_MODE=closed "$image" >/dev/null
test "$(docker inspect --format '{{.Image}}' "$api")" = "$(docker image inspect --format '{{.Id}}' "$image")"
bindings="$(docker inspect --format '{{json .HostConfig.PortBindings}}' "$api")"
test "$bindings" = "{}" || test "$bindings" = "null"
wait_ready() {
  for _ in $(seq 1 30); do
    if timeout 8 docker exec "$api" python -c 'from urllib.request import urlopen; assert urlopen("http://127.0.0.1:8000/readyz",timeout=5).status == 200' >/dev/null 2>&1; then return 0; fi
    test "$(docker inspect --format '{{.State.Running}}' "$api")" = true || return 1
    sleep 2
  done
  return 1
}
probe() {
  timeout 60 docker exec -i "$api" python - "$1" < scripts/ci/probe_cpu_runtime.py
}
wait_ready
# Explicit container-network binding must support peer/BFF-style HTTP access.
# No host port is published; the internal network was checked above.
docker run --rm --network "$network" --entrypoint python "$image" -c 'from urllib.request import urlopen; assert urlopen("http://cpu-api:8000/livez",timeout=5).status == 200'
printf '%s\n' '{"default_loopback_live":true,"default_peer_refused":true,"explicit_network_peer_live":true,"host_ports_published":false,"internal_network":true,"result":"PASS"}' > "$reports/network-contract.json"
probe healthy > "$reports/http-healthy.json"
docker stop --time 5 "$pg" >/dev/null
probe postgres-down > "$reports/http-postgres-down.json"
docker start "$pg" >/dev/null
wait_pg
wait_ready
probe healthy > "$reports/http-postgres-restored.json"
docker stop --time 5 "$redis" >/dev/null
probe redis-down > "$reports/http-redis-down.json"
docker start "$redis" >/dev/null
wait_redis
wait_ready
probe healthy > "$reports/http-redis-restored.json"
printf '%s\n' "$source_sha" > "$reports/source.commit"
