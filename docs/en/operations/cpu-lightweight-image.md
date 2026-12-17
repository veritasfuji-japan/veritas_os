# CPU-only lightweight backend image (opt-in)

The original `Dockerfile`, `docker-compose.yml`, full requirements, and
full GHCR publication pipeline remain unchanged. This is a separate
CPU runtime profile, not a claim that the full ML feature set works without
the ML packages.

## Build and launch

```sh
docker build --target runtime -f Dockerfile.cpu -t veritas-os:cpu-local .
docker compose -f docker-compose.yml -f docker-compose.cpu.yml up --build
```

Configure the existing Compose secrets, PostgreSQL URL and API key before
launch. The CPU override changes only the backend image selection, build
target, disabled model-backed embedding flag, and the explicit container-network
listener. It does not change published
ports, healthchecks, volumes, service dependencies, or the existing
authentication, encryption, storage and execution authority configuration.

## Dependencies and feature boundary

`veritas_os/requirements-cpu.txt` preserves the exact pins of the full
manifest except scikit-learn, sentence-transformers, transformers, and the
four development packages (pytest, pytest-asyncio, pytest-cov, mypy).
It adds the Redis client pin used by the existing real Redis CI tests and
applies the CPU-only security overrides below (the full manifest remains
unchanged).
PyTorch and CUDA distributions are not deliberately installed; the
actual installed dependency closure is inspected to reject unexpected
ML/GPU packages. NumPy, report tooling, LLM clients, signing/encryption,
PostgreSQL, Redis, and observability dependencies remain present.

### CPU-specific dependency security pins

The CPU audit at run 49978377541 (artifact 17083100322, SHA-256
7682850aa187db0d13368ebfbfdab77361662585db92f1dc6a1918710927d01d)
reported PYSEC-2026-3849, PYSEC-2026-3848, PYSEC-2026-3846 in httpx2
2.3.0 and PYSEC-2026-3844 in httpcore2 2.3.0. The actual image inventory
contained those versions. The Anthropic SDK pulls them through tokenizers
and huggingface-hub. The resolver had backtracked to old releases.

The CPU profile now pins httpx2 and httpcore2 to 2.12.0 and idna to 3.22.
The upstream v2.12.0 manifest requires matching httpcore2 and idna>=3.18;
httpcore2 requires h11>=0.16 (the existing pin satisfies that). See
https://github.com/pydantic/httpx2/tree/v2.12.0/src for the release
manifests. No existing LLM client or core runtime dependency is removed.
These are proposed compatible pins until the actual build, pip check,
imports, regressions and audits pass. This change does not remediate or
make claims about the separately maintained full image.

Model-backed sentence embeddings are unavailable. The CPU image requires
`VERITAS_CAP_MEMORY_SENTENCE_TRANSFORMERS=0` (or another explicit recognized
false value); an enabled or invalid flag exits before Uvicorn starts.
The entrypoint runs the unchanged application lifespan with a fixed
Uvicorn command and rejects custom CMD arguments. Standalone startup defaults
to IPv4 loopback (127.0.0.1). The opt-in Compose override explicitly sets
VERITAS_CPU_BIND_HOST=0.0.0.0 for service-to-service communication while
retaining the base Compose loopback-only host port. Only these two IPv4
addresses are accepted; invalid, IPv6 and other addresses are refused.
A standalone container bound only to its loopback cannot be reached through
Docker port publication. For a local host-facing standalone deployment,
explicitly choose the container-network listener and publish only
127.0.0.1:8000:8000; do not publish on all host interfaces. The listener
setting does not itself enforce host firewall or Docker network membership. Container administrators
can explicitly replace an entrypoint; this is not a sandbox against them.
The existing default non-model memory path is used, not a new embedding
implementation. Switching a persisted vector index between embedding
implementations is not validated; do not reuse model-backed vector data
as if the embeddings were equivalent. Use the full image when that feature
is required.

## Evidence gate

`CPU Lightweight Image Evidence` builds the linux/amd64 runtime and a
separate test-only descendant. It checks exact checkout and image identities,
runtime size (provisional maximum 3 GiB, Docker local image size), non-root
execution, root-owned non-writable dependency directory, dependency pins,
required imports, forbidden ML/GPU/test distributions and pip consistency.
It verifies the rendered Compose override against the base configuration,
and runs existing Decide controlled-transcript, encryption startup, Bind
single-use, authentication/rate-limit and health disclosure regressions
against the derived test image. Documentation test vectors are copied only
into that descendant, with the source vector SHA-256 checked and the runtime
docs directory required absent. The existing synthetic external-bind fixture
package is copied only into the test descendant; both package files are
hash-checked against the checkout and the runtime examples directory must be
absent. Both human-approval variants of the live decision capture are exercised
in fresh isolated containers before the original Bind test suite. Failure
reports expose only the stage, exception type and bounded traceback frame
locations (and missing module name when applicable), not exception messages,
raw application output, credentials or decision contents. The gate requires
all 40 concrete parameterized Bind cases exactly once, with no failures,
errors or skips. Neither test tools nor the test image are
published. The gate checks actual peer refusal for default loopback binding
and peer access for explicit container-network binding on an internal network
without host port publication.

Real runtime containers are exercised on an internal Docker network with
fresh synthetic PostgreSQL and Redis instances, no host port publication,
no live provider traffic, and temporary credentials. The gate requires
successful startup and authenticated health diagnostics, refuses missing
encryption material and requested ML capabilities, checks PostgreSQL and
Redis outage refusal and recovery, runs the unchanged blocking CPU-profile
dependency audit and additionally audits the exact installed distribution
inventory from the actual Python 3.11 runtime. The exact inventory audit
rejects missing, duplicate, skipped or vulnerable packages; it cannot
silently substitute a second host-side dependency resolution. The same
runtime image is scanned for fixable critical vulnerabilities with the
existing Trivy settings.
Evidence includes source/image identity, size, package inventory, JUnit,
startup refusals, HTTP probe results and SHA-256 hashes of the reports.

These are proposed CI requirements until the workflow succeeds. This
does not establish production readiness, live inference, full ML parity,
end-to-end external effect, multi-architecture support, a complete
vulnerability absence guarantee, or a measured reduction against the
current full image. The historical external 20.1 GB observation is not a
same-source comparator; measure both profiles under the same conditions
before claiming a percentage reduction. The new workflow is a separate
review gate; repository branch protection is not changed.

The existing CAGE historical audit router is unchanged. New Docker,
dependency and workflow paths are intentionally outside its reviewed
product-only allowlist, so the historical audit may still be invoked.
Its missing-original failure is not a successful evidence verification.
