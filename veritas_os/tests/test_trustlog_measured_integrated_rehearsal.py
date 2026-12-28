"""Same-host synthetic integration of measured inputs/configuration and real mTLS.

No independent administration, live UTC, or execution authority is claimed.
"""
from contextlib import closing, contextmanager, ExitStack
from dataclasses import asdict, replace
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import socket
import ssl
import subprocess
import sys
from threading import Thread

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from scripts.validation import trustlog_cross_host_preflight_v1 as preflight
from scripts.validation import trustlog_cross_host_local_measurement_v1 as local
from scripts.validation import trustlog_measured_public_config_v1 as measured
from scripts.validation import trustlog_provider_identity_separation_v1 as separation
from veritas_os.audit.custody_tls_access import CustodyClientAccess, CustodyClientIdentity
from veritas_os.tests.test_https_pinned_head_observer import _certs
from scripts.validation import trustlog_rehearsal_provider_service_v1 as service
from scripts.validation import trustlog_rehearsal_provider_transport_v1 as wire
from veritas_os.audit.authenticated_epoch_observation import EpochStatusSource
from veritas_os.audit.observed_ledger_linkage import SourceObservationError
from veritas_os.audit.signed_clock_observation import SignedClockPolicy, CLOCK_DOMAIN
from veritas_os.audit.signed_epoch_status import EpochStatusPolicy, STATUS_DOMAIN
from veritas_os.tests.test_trustlog_cross_host_preflight import plan  # noqa: F401
from veritas_os.tests.test_https_pinned_head_observer import case as https_case, tls_material  # noqa: F401
from veritas_os.tests.test_operational_snapshot_verification import profile  # noqa: F401
from veritas_os.tests.test_epoch_bound_operational_snapshot import epoch_case  # noqa: F401
from veritas_os.tests.test_custody_head_https_service import settings  # noqa: F401
from veritas_os.tests.test_custody_mtls_access import identities  # noqa: F401


def digest(raw):
    return sha256(raw).hexdigest()


@pytest.fixture
def sample():
    # The existing profile and epoch fixtures must use the exact same
    # clock policy that the wire service will use.
    signer = Ed25519PrivateKey.generate()
    policy = SignedClockPolicy("clock.test", "utc.test",
                               signer.public_key().public_bytes_raw(), 100, 2000, 3)

    def signed(challenge, nonce, *, updates=None, signer_override=None):
        payload = {"domain": CLOCK_DOMAIN, "provider_id": policy.provider_id,
                   "source_clock_id": policy.source_clock_id,
                   "challenge_id": challenge, "challenge_nonce_hash": digest(nonce.encode()),
                   "utc_time": "1970-01-01T00:02:00.100Z", "uncertainty_ms": 50}
        payload.update(updates or {})
        return preflight.canonical_plan({"payload": payload,
            "signature": (signer_override or signer).sign(preflight.canonical_plan(payload)).hex()})

    signed.signer = signer
    return policy, signed


def _policy_bytes(policy):
    data = asdict(policy)
    data["public_key"] = policy.public_key.hex()
    data["domain"] = CLOCK_DOMAIN if type(policy) is SignedClockPolicy else STATUS_DOMAIN
    raw = preflight.canonical_plan(data)
    assert digest(raw) == policy.identity()
    return raw


# These imports are the actual file-backed modules used in this rehearsal.
# Scope is explicitly bounded; this is not an interpreter or dependency attestation.
_T3A_SOURCE_MODULES = (
    "scripts.validation.trustlog_cross_host_preflight_v1",
    "scripts.validation.trustlog_cross_host_local_measurement_v1",
    "scripts.validation.trustlog_measured_role_inputs_v1",
    "scripts.validation.trustlog_measured_public_config_v1",
    "scripts.validation.trustlog_measured_tls_identity_v1",
    "scripts.validation.trustlog_provider_identity_separation_v1",
    "scripts.validation.trustlog_rehearsal_provider_transport_v1",
    "scripts.validation.trustlog_rehearsal_provider_service_v1",
    "veritas_os.audit.custody_head_https_service",
    "veritas_os.audit.operational_snapshot_verification",
    "veritas_os.audit.signed_clock_observation",
    "veritas_os.audit.signed_epoch_status",
    "veritas_os.governance.external_clock_evidence",
    "veritas_os.tests.test_trustlog_measured_integrated_rehearsal",
)


def _t3a_source_bindings(repo, expected):
    local._check_source(repo, expected)
    result = {}
    for name in _T3A_SOURCE_MODULES:
        # Pytest imports the test module under its package name in this suite.
        module = sys.modules[name]
        relative = name.replace(".", "/") + ".py"
        path = repo / relative
        assert Path(module.__file__).resolve() == path.resolve()
        raw = path.read_bytes()
        assert raw == local._git(repo, "show", expected + ":" + relative)
        result[relative] = digest(raw)
    local._check_source(repo, expected)
    return result


@pytest.fixture
def provision(tmp_path, plan, profile, settings, epoch_case, identities, sample, request):
    args, receipt, _, _, _, _ = profile
    server, ca, _ = settings
    epoch, genesis, advance = epoch_case()
    callspec = getattr(request.node, "callspec", None)
    if (callspec is not None and callspec.params.get("identity_profile") == "process_separated"
            and callspec.params.get("scenario") == "epoch_history_divergence"):
        # Two genuine root-signed renewals of the same genesis. Pin only
        # branch A; keep branch B as an untrusted, separate fault fixture.
        alternate = tmp_path / "t3d3-epoch-alternate.sqlite"
        alternate.write_bytes(epoch.retained_path.read_bytes())
        epoch = advance(epoch.source_path, epoch.retained_path, expires_at=201)
        other = advance(alternate, expires_at=202)
        assert epoch.anchor.expected_epoch == other.anchor.expected_epoch == 2
        assert epoch.anchor.expected_sha256 != other.anchor.expected_sha256
        alternate.chmod(0o400)
    access, approved, _, _ = identities
    clock, signed = sample
    status_signer = Ed25519PrivateKey.generate()
    status = EpochStatusPolicy("status.test", status_signer.public_key().public_bytes_raw(), 2000)
    scope, head, anchor = args["custody_scope"], args["expected_pin"], epoch.anchor
    # Only the explicitly selected agreed profile in dedicated CI uses
    # the externally fixed actual checkout. Retain existing fixture
    # repositories for historical/ordinary regression contexts.
    expected_source = os.environ.get("VERITAS_TRUSTLOG_REHEARSAL_SOURCE_COMMIT")
    callspec = getattr(request.node, "callspec", None)
    agreed = callspec is not None and callspec.params.get("identity_profile") in ("agreed", "caller_separated", "process_separated")
    if agreed and expected_source is not None:
        repo = Path(__file__).resolve().parents[2]
        assert preflight._COMMIT.fullmatch(expected_source)
        local._check_source(repo, expected_source)
        source_commit = expected_source
    else:
        repo = tmp_path / "source-repo"
        repo.mkdir()
        def git(*argv):
            return subprocess.check_output(["git", "-C", str(repo), *argv], stderr=subprocess.DEVNULL).strip()
        git("init")
        (repo / "source.txt").write_text("synthetic integration fixture\n")
        git("add", "source.txt")
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "-m", "fixture")
        source_commit = git("rev-parse", "HEAD").decode()
    plan.update(source_commit=source_commit,
                deployment_id=scope.deployment_id, ledger_id=scope.ledger_id,
                sequence=head.sequence, epoch=anchor.expected_epoch)
    keys = {"root": anchor.root_public_key, "custody": scope.public_key,
            "witness": args["trusted_witness_key"], "clock": clock.public_key,
            "status": status.public_key}
    with closing(sqlite3.connect(args["history_path"].as_uri() + "?mode=ro", uri=True)) as db:
        transition = db.execute("SELECT transition FROM history WHERE sequence=?", (head.sequence,)).fetchone()[0]
    with closing(sqlite3.connect(epoch.source_path.as_uri() + "?mode=ro", uri=True)) as db:
        current_epoch_record = db.execute("SELECT record FROM epoch_records WHERE epoch=?",
                                         (anchor.expected_epoch,)).fetchone()[0]
    # Use exact DER certificate bytes, not PEM text, for leaf pins.
    import ssl
    pins = {"receipt_sha256": receipt, "transition_sha256": transition,
            "genesis_sha256": genesis, "epoch_sha256": current_epoch_record,
            "clock_policy_sha256": _policy_bytes(clock),
            "status_policy_sha256": _policy_bytes(status),
            "server_leaf_sha256": ssl.PEM_cert_to_DER_cert(server["cert_path"].read_text()),
            "client_leaf_sha256": ssl.PEM_cert_to_DER_cert(approved.cert_path.read_text()),
            "server_ca_sha256": ca.encode("ascii"),
            "client_ca_sha256": access.client_ca_pem.encode("ascii")}
    plan["key_sha256"] = {k: digest(v) for k, v in keys.items()}
    plan["pins"] = {k: digest(v) for k, v in pins.items()}
    assert plan["pins"]["receipt_sha256"] == head.receipt_sha256
    assert plan["pins"]["transition_sha256"] == head.transition_sha256
    assert plan["pins"]["epoch_sha256"] == anchor.expected_sha256
    assert plan["pins"]["client_leaf_sha256"] == access.allowed_client_sha256[0]
    materials = {}
    originals = {}
    for role in ("verifier", "custody"):
        folder = tmp_path / role
        folder.mkdir(mode=0o700)
        sources = {role + "_history": args["history_path"],
                   role + "_epoch_source": epoch.source_path,
                   role + "_epoch_retained": epoch.retained_path}
        if role == "verifier":
            sources.update(snapshot=args["snapshot_path"], witness=args["witness_json_path"])
        for name, path in sources.items():
            raw = path.read_bytes()
            target = folder / ("input-" + name)
            target.write_bytes(raw)
            plan["input_sha256"][name] = digest(raw)
            originals[target] = digest(raw)
        for prefix, group in (("key-", keys), ("pin-", pins)):
            for name, value in group.items():
                target = folder / (prefix + name)
                target.write_bytes(value)
                originals[target] = digest(value)
        materials[role] = folder
    raw = preflight.canonical_plan(plan)
    pin = digest(raw)
    preflight.validate_plan(raw, pin)
    return (raw, pin, repo, materials, originals, args, server, epoch,
            clock, signed.signer, status, status_signer, access, approved, ca)


@contextmanager
def _provider(raw, pin, policy, signer, observe, server, access, approved, ca, directory, count,
              *, manifest_args=None, agreed=False, caller_clients=None):
    directory.mkdir(mode=0o700)
    config = dict(expected_sha256=pin, policy=policy, access=access,
                  cert_path=server["cert_path"], port=0, timeout_ms=5000,
                  max_observations=4, max_connections=4)
    service_pin = service.service_identity(**config)
    opener = service.open_provider_service if manifest_args is None else service.open_manifest_provider_service
    binder = wire.bind_provider if manifest_args is None else wire.bind_manifest_provider
    if agreed:
        assert manifest_args is not None
        opener = service.open_agreed_manifest_provider_service
        binder = wire.bind_agreed_manifest_provider
    if caller_clients is not None:
        assert manifest_args is not None
        opener = service.open_caller_manifest_provider_service
        binder = wire.bind_caller_manifest_provider
    manifest_kwargs = {} if manifest_args is None else manifest_args
    with opener(plan_raw=raw, signer=signer, observe=observe,
            key_path=server["tls_key_path"], expected_service_sha256=service_pin,
            session_directory=directory, **config, **manifest_kwargs) as listener:
        results = []
        def worker():
            for _ in range(count):
                results.append(listener.serve_one())
        thread = Thread(target=worker, daemon=True)
        thread.start()
        try:
            kind = "clock" if type(policy) is SignedClockPolicy else "status"
            endpoint = wire.Endpoint(kind, "localhost", listener.port, ca,
                    digest(ca.encode("ascii")), approved.server_leaf_sha256,
                    approved.cert_path, approved.key_path, 1500)
            endpoint_pin = wire.endpoint_identity(endpoint, pin)
            # Distinct per-role client budgets; common provider enforces
            # global challenge uniqueness and four-observation budget.
            if caller_clients is None:
                callbacks = [binder(raw, pin, policy, endpoint,
                             expected_endpoint_sha256=endpoint_pin, **manifest_kwargs) for _ in range(2)]
            else:
                callbacks = []
                for caller in separation.CALLERS:
                    client = caller_clients[caller]
                    selected = replace(endpoint, client_cert=client.cert_path, client_key=client.key_path)
                    callbacks.append(binder(raw, pin, policy, selected,
                        expected_endpoint_sha256=wire.endpoint_identity(selected, pin),
                        caller=caller, **manifest_kwargs))
            yield callbacks, results
        finally:
            thread.join(timeout=22)
            assert not thread.is_alive()
    assert len(list(directory.iterdir())) == 1


def _separate_material(folder):
    ca, cert, key = _certs(folder / "server")
    client_dir = folder / "client"
    client_dir.mkdir()
    client_ca, ca_key = client_dir / "ca.pem", client_dir / "ca.key"
    client_cert, client_key = client_dir / "client.pem", client_dir / "client.key"
    csr, ext = client_dir / "client.csr", client_dir / "ext.cnf"
    ext.write_text("extendedKeyUsage=clientAuth\n")
    def run(*args):
        subprocess.run(["openssl", *args], check=True, capture_output=True)
    run("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
        "-keyout", str(ca_key), "-out", str(client_ca), "-subj", "/CN=Provider Client CA")
    run("req", "-newkey", "rsa:2048", "-nodes", "-keyout", str(client_key),
        "-out", str(csr), "-subj", "/CN=Provider Client")
    run("x509", "-req", "-days", "1", "-in", str(csr), "-CA", str(client_ca),
        "-CAkey", str(ca_key), "-CAcreateserial", "-out", str(client_cert), "-extfile", str(ext))
    client = CustodyClientIdentity(client_cert, client_key,
                                   digest(ssl.PEM_cert_to_DER_cert(cert.read_text())))
    access = CustodyClientAccess(client_ca.read_text(),
                                (digest(ssl.PEM_cert_to_DER_cert(client_cert.read_text())),))
    return separation.RoleTLS(ca, cert, key, access, client)


@pytest.fixture
def separated(provision, tmp_path):
    raw, pin, _, _, _, _, server, _, _, _, _, _, access, approved, ca = provision
    materials = {"custody": separation.RoleTLS(ca, server["cert_path"], server["tls_key_path"],
                                               access, approved)}
    for kind in ("clock", "status"):
        materials[kind] = _separate_material(tmp_path / (kind + "-tls"))
    manifest = separation.manifest_bytes(pin, materials)
    manifest_pin = digest(manifest)
    separation.require_separation(raw, pin, manifest, manifest_pin, materials)
    return materials, manifest, manifest_pin


@pytest.fixture
def caller_separated(provision, separated, tmp_path):
    raw, pin = provision[:2]
    materials, original, _ = separated
    roles = json.loads(original)["roles"]
    materials = dict(materials)
    clients = {}
    for kind in ("clock", "status"):
        material = materials[kind]
        authority = material.client.cert_path.parent
        folder = tmp_path / (kind + "-verifier-client")
        folder.mkdir(mode=0o700)
        key, csr, cert = folder / "client.key", folder / "client.csr", folder / "client.pem"
        subprocess.run(["openssl", "req", "-newkey", "rsa:2048", "-nodes",
                        "-keyout", str(key), "-out", str(csr), "-subj", "/CN=Fixture Verifier"],
                       check=True, capture_output=True)
        subprocess.run(["openssl", "x509", "-req", "-days", "1", "-in", str(csr),
                        "-CA", str(authority / "ca.pem"), "-CAkey", str(authority / "ca.key"),
                        "-set_serial", "789123456", "-out", str(cert), "-extfile",
                        str(authority / "ext.cnf")], check=True, capture_output=True)
        subprocess.run(["openssl", "verify", "-purpose", "sslclient", "-CAfile",
                        str(authority / "ca.pem"), str(cert)], check=True, capture_output=True)
        verifier = replace(material.client, cert_path=cert, key_path=key)
        roles[kind]["verifier_client_leaf"] = separation._cert(cert.read_bytes())
        clients[kind] = {"custody": material.client, "verifier": verifier}
        materials[kind] = replace(material, access=replace(material.access,
            allowed_client_sha256=separation.caller_pins(roles[kind])))
    manifest = preflight.canonical_plan({"format": separation.CALLER_FORMAT,
                                        "plan_sha256": pin, "roles": roles})
    manifest_pin = digest(manifest)
    assert separation.validate_caller_manifest(raw, pin, manifest, manifest_pin) == roles
    return materials, clients, manifest, manifest_pin


@pytest.mark.parametrize("identity_profile", ["shared_baseline", "separated", "agreed", "caller_separated"])
@pytest.mark.parametrize("scenario", ["active", "second_custody_status_revoked"])
def test_full_measured_network_path(provision, tmp_path, scenario, identity_profile, request, record_property, monkeypatch):
    (raw, pin, repo, materials, originals, args, server, epoch, clock,
     clock_signer, status, status_signer, access, approved, ca) = provision
    common_tls = separation.RoleTLS(ca, server["cert_path"], server["tls_key_path"], access, approved)
    role_tls = {role: common_tls for role in separation.ROLES}
    manifest_args = None
    caller_clients = {}
    if identity_profile == "caller_separated":
        role_tls, caller_clients, manifest, manifest_pin = request.getfixturevalue("caller_separated")
        manifest_args = {"manifest_raw": manifest, "expected_manifest_sha256": manifest_pin}
        record_property("provider_identity_manifest_sha256", manifest_pin)
    if identity_profile in ("separated", "agreed"):
        role_tls, manifest, manifest_pin = request.getfixturevalue("separated")
        separation.require_separation(raw, pin, manifest, manifest_pin, role_tls)
        manifest_args = {"manifest_raw": manifest, "expected_manifest_sha256": manifest_pin}
        record_property("provider_identity_manifest_sha256", manifest_pin)
    record_property("tls_identity_profile", identity_profile)
    clock_tls, status_tls = role_tls["clock"], role_tls["status"]
    plan = json.loads(raw)
    counts = {"clock": 0, "status": 0}
    artifacts = {"clock": [], "status": []}
    transcripts, returned = [], []
    source_bindings = None
    if identity_profile in ("agreed", "caller_separated"):
        expected_source = os.environ.get("VERITAS_TRUSTLOG_REHEARSAL_SOURCE_COMMIT")
        if expected_source is not None:
            assert plan["source_commit"] == expected_source
            source_bindings = _t3a_source_bindings(repo, expected_source)
        original_unwrap = wire._unwrap_agreed_response

        def capture_verified_response(response, request_raw, manifest_sha256, policy):
            native = original_unwrap(response, request_raw, manifest_sha256, policy)
            # Synthetic public wire data only; no private key, filesystem
            # path, TLS secret or production identifier is captured.
            transcripts.append({"request": request_raw.decode("ascii"),
                                "response": response.decode("ascii"),
                                "artifact_sha256": digest(native)})
            return native

        monkeypatch.setattr(wire, "_unwrap_agreed_response", capture_verified_response)
        authenticated = []
        if identity_profile == "caller_separated":
            original_authenticate = separation.authenticate_caller
            def capture_peer(raw_peer, role):
                peer = original_authenticate(raw_peer, role)
                authenticated.append(peer)
                return peer
            monkeypatch.setattr(separation, "authenticate_caller", capture_peer)
            authenticated_requests = []
            original_parse = service._parse_request

            def capture_request(raw_request, plan, pin, kind, policy,
                                manifest_sha256=None, authenticated_peer=None):
                parsed = original_parse(raw_request, plan, pin, kind, policy,
                                        manifest_sha256, authenticated_peer)
                assert authenticated_peer is not None
                authenticated_requests.append({"request_sha256": digest(raw_request),
                                               "caller": authenticated_peer[0],
                                               "client_leaf_sha256": authenticated_peer[1]})
                return parsed
            monkeypatch.setattr(service, "_parse_request", capture_request)
    def clock_observe():
        counts["clock"] += 1
        return "1970-01-01T00:02:00.100Z", 50
    def status_observe():
        counts["status"] += 1
        revoked = scenario != "active" and counts["status"] == 3
        return {"deployment_id": plan["deployment_id"], "ledger_id": plan["ledger_id"],
                "root_key_sha256": plan["key_sha256"]["root"],
                "genesis_sha256": plan["pins"]["genesis_sha256"], "epoch": plan["epoch"],
                "epoch_sha256": plan["pins"]["epoch_sha256"],
                "status": "REVOKED" if revoked else "ACTIVE"}
    expected = 4 if scenario == "active" else 3
    def captured(kind, cb, caller):
        def request(challenge, nonce):
            artifact = cb(challenge, nonce)
            artifacts[kind].append((challenge, nonce, digest(artifact)))
            if identity_profile in ("agreed", "caller_separated"):
                returned.append({"kind": kind, "challenge": challenge, "nonce": nonce,
                                 "artifact_sha256": digest(artifact), "fixture_caller": caller})
            return artifact
        return request
    with ExitStack() as stack:
        clocks, clock_results = stack.enter_context(_provider(
            raw, pin, clock, clock_signer, clock_observe,
            {"cert_path": clock_tls.cert_path, "tls_key_path": clock_tls.key_path},
            clock_tls.access, clock_tls.client, clock_tls.server_ca,
            tmp_path / "clock-sessions", expected, manifest_args=manifest_args,
            agreed=identity_profile == "agreed", caller_clients=caller_clients.get("clock")))
        statuses, status_results = stack.enter_context(_provider(
            raw, pin, status, status_signer, status_observe,
            {"cert_path": status_tls.cert_path, "tls_key_path": status_tls.key_path},
            status_tls.access, status_tls.client, status_tls.server_ca,
            tmp_path / "status-sessions", expected, manifest_args=manifest_args,
            agreed=identity_profile == "agreed", caller_clients=caller_clients.get("status")))
        common = {"epoch_context": epoch, "trusted_witness_key": args["trusted_witness_key"]}
        custody = stack.enter_context(measured.open_bound_custody(
            raw, pin, repo, materials["custody"], server | common | {
                "client_access": access, "request_clock_sample": captured("clock", clocks[0], "custody"),
                "status_source": EpochStatusSource(status, captured("status", statuses[0], "custody")),
            }))
        worker = Thread(target=custody.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        worker.start()
        try:
            config = args | common | {"port": custody.server_port, "ca_pem": ca,
                "client_identity": approved, "request_clock_sample": captured("clock", clocks[1], "verifier"),
                "status_source": EpochStatusSource(status, captured("status", statuses[1], "verifier"))}
            if scenario == "active":
                report = measured.verify_bound_configuration(raw, pin, repo, materials["verifier"], config)
                for field in ("bounded_snapshot_checks_ok", "signed_history_and_https_matched_twice",
                              "exact_epoch_histories_matched_twice", "server_leaf_pin_matched_twice",
                              "fresh_active_status_assertions_matched_twice"):
                    assert report[field] is True
                for field in ("execution_authority", "independent_administration_verified",
                              "independent_clock_authenticated", "live_revocation_verified"):
                    assert report[field] is False
                assert report["status_assertion_sha256"] == [artifacts["status"][i][2] for i in (1, 3)]
            else:
                with pytest.raises(SourceObservationError, match="head_observation_unavailable"):
                    measured.verify_bound_configuration(raw, pin, repo, materials["verifier"], config)
        finally:
            custody.shutdown()
            worker.join(timeout=5)
            assert not worker.is_alive()
    assert counts == {"clock": expected, "status": expected}
    assert clock_results == status_results == ["ARTIFACT_SENT"] * expected
    for kind, values in artifacts.items():
        assert len(values) == expected
        for index in range(3):
            assert len({v[index] for v in values}) == expected
        record_property(kind + "_artifact_count", expected)
    assert {path: digest(path.read_bytes()) for path in originals} == originals
    if identity_profile in ("agreed", "caller_separated"):
        assert len(transcripts) == len(returned) == expected * 2
        def identity(row):
            return (row["kind"], row["challenge"], row["nonce"], row["artifact_sha256"])
        keys = []
        for row in transcripts:
            obj = json.loads(row["request"])
            keys.append(identity(obj | {"artifact_sha256": row["artifact_sha256"]}))
        assert len(set(keys)) == len(keys)
        assert set(keys) == {identity(row) for row in returned}
        if source_bindings is not None:
            assert _t3a_source_bindings(repo, expected_source) == source_bindings
        evidence = {"format": "trustlog-t3a-synthetic-transcript/v1",
                    "scenario": scenario, "plan": raw.decode("ascii"), "plan_sha256": pin,
                    "manifest": manifest.decode("ascii"), "manifest_sha256": manifest_pin,
                    "policies": {"clock": _policy_bytes(clock).decode("ascii"),
                                 "status": _policy_bytes(status).decode("ascii")},
                    "transcripts": transcripts, "returned": returned,
                    "source_bindings": source_bindings,
                    "execution_authority": False, "independent_administration_verified": False}
        if identity_profile == "caller_separated":
            claims = [(json.loads(x["request"])["caller"], json.loads(x["request"])["client_leaf_sha256"])
                      for x in transcripts]
            assert len(authenticated) == len(claims) == expected * 2
            assert sorted(authenticated) == sorted(claims)
            for item in transcripts:
                obj = json.loads(item["request"])
                matches = [x for x in returned if identity(x) ==
                           identity(obj | {"artifact_sha256": item["artifact_sha256"]})]
                assert len(matches) == 1 and matches[0]["fixture_caller"] == obj["caller"]
            evidence["format"] = "trustlog-t3b-synthetic-transcript/v1"
            assert len(authenticated_requests) == len(transcripts)
            expected_requests = {digest(x["request"].encode("ascii")):
                                 (json.loads(x["request"])["caller"],
                                  json.loads(x["request"])["client_leaf_sha256"])
                                 for x in transcripts}
            assert len(expected_requests) == len(transcripts)
            assert {x["request_sha256"]: (x["caller"], x["client_leaf_sha256"])
                    for x in authenticated_requests} == expected_requests
            evidence["authenticated_peers"] = [list(peer) for peer in authenticated]
            evidence["authenticated_requests"] = authenticated_requests
            record_property("t3b_synthetic_transcript", preflight.canonical_plan(evidence).decode("ascii"))
        else:
            record_property("t3a_synthetic_transcript", preflight.canonical_plan(evidence).decode("ascii"))
    record_property("scenario", scenario)
    record_property("plan_sha256", pin)
    record_property("execution_authority", False)
    record_property("independent_administration_verified", False)


@pytest.mark.parametrize("fault", ["role_swap", "ca_swap", "client_swap", "wrong_pin",
                                  "shared_role", "custody_plan"])
def test_identity_separation_refuses(provision, separated, fault):
    raw, pin = provision[:2]
    materials, manifest, manifest_pin = separated
    materials = dict(materials)
    clock, status = materials["clock"], materials["status"]
    if fault == "role_swap":
        materials["clock"], materials["status"] = status, clock
    elif fault == "ca_swap":
        materials["clock"] = replace(clock, server_ca=status.server_ca)
    elif fault == "client_swap":
        materials["clock"] = replace(clock, client=replace(status.client,
            server_leaf_sha256=clock.client.server_leaf_sha256), access=status.access)
    elif fault == "wrong_pin":
        manifest_pin = "f" * 64
    elif fault == "shared_role":
        materials["clock"] = status
        manifest = separation.manifest_bytes(pin, materials)
        manifest_pin = digest(manifest)
    else:
        materials["custody"], materials["clock"] = clock, materials["custody"]
        manifest = separation.manifest_bytes(pin, materials)
        manifest_pin = digest(manifest)
    reason = {"role_swap": "manifest_material_mismatch", "ca_swap": "manifest_material_mismatch",
              "client_swap": "manifest_material_mismatch", "wrong_pin": "manifest_pin_mismatch",
              "shared_role": "identity_reused", "custody_plan": "custody_plan_mismatch"}[fault]
    with pytest.raises(preflight.PlanError, match=reason):
        separation.require_separation(raw, pin, manifest, manifest_pin, materials)


def _endpoint_for(material, *, port=1):
    return wire.Endpoint("clock", "localhost", port, material.server_ca,
                         digest(material.server_ca.encode("ascii")),
                         material.client.server_leaf_sha256,
                         material.client.cert_path, material.client.key_path, 1500)


@pytest.mark.parametrize("fault", ["ca", "leaf", "client", "whole_role"])
def test_manifest_endpoint_repin_refused(provision, separated, fault, monkeypatch):
    raw, pin = provision[:2]
    policy = provision[8]
    materials, manifest, manifest_pin = separated
    clock, status = materials["clock"], materials["status"]
    endpoint = _endpoint_for(clock)
    if fault == "ca":
        endpoint = replace(endpoint, ca_pem=status.server_ca,
                           ca_sha256=digest(status.server_ca.encode("ascii")))
    elif fault == "leaf":
        endpoint = replace(endpoint, leaf_sha256=status.client.server_leaf_sha256)
    elif fault == "client":
        endpoint = replace(endpoint, client_cert=status.client.cert_path,
                           client_key=status.client.key_path)
    else:
        endpoint = _endpoint_for(status)
    # A perfectly matching NEW endpoint digest cannot replace the old manifest.
    endpoint_pin = wire.endpoint_identity(endpoint, pin)
    monkeypatch.setattr(wire.socket, "socket", lambda *a, **k: pytest.fail("network reached"))
    with pytest.raises(wire.ProviderTransportError, match="provider_manifest_endpoint_mismatch"):
        wire.bind_manifest_provider(raw, pin, policy, endpoint, manifest_raw=manifest,
            expected_manifest_sha256=manifest_pin, expected_endpoint_sha256=endpoint_pin)


@pytest.mark.parametrize("fault", ["server", "client_ca", "allowlist", "whole_role"])
def test_manifest_service_repin_refused(provision, separated, tmp_path, fault, monkeypatch):
    raw, pin = provision[:2]
    policy, signer = provision[8:10]
    materials, manifest, manifest_pin = separated
    clock, status = materials["clock"], materials["status"]
    cert, key, access = clock.cert_path, clock.key_path, clock.access
    if fault in ("server", "whole_role"):
        cert, key = status.cert_path, status.key_path
    if fault == "client_ca":
        access = replace(access, client_ca_pem=status.access.client_ca_pem)
    elif fault == "allowlist":
        access = replace(access, allowed_client_sha256=status.access.allowed_client_sha256)
    elif fault == "whole_role":
        access = status.access
    directory = tmp_path / "refused-session"
    directory.mkdir(mode=0o700)
    config = dict(expected_sha256=pin, policy=policy, access=access, cert_path=cert,
                  port=0, timeout_ms=2000, max_observations=1, max_connections=1)
    service_pin = service.service_identity(**config)
    monkeypatch.setattr(service.socket, "socket", lambda *a, **k: pytest.fail("listener reached"))
    with pytest.raises(service.ProviderServiceError, match="provider_manifest_service_mismatch"):
        with service.open_manifest_provider_service(plan_raw=raw, signer=signer,
                observe=lambda: pytest.fail("observed"), key_path=key,
                expected_service_sha256=service_pin, session_directory=directory,
                manifest_raw=manifest, expected_manifest_sha256=manifest_pin, **config):
            pytest.fail("service admitted")
    assert list(directory.iterdir()) == []


@pytest.mark.parametrize("fault", ["missing_pin", "wrong_pin", "wrong_plan", "extra_field"])
def test_runtime_manifest_requires_exact_public_contract(provision, separated, fault):
    raw, pin = provision[:2]
    materials, manifest, manifest_pin = separated
    endpoint = _endpoint_for(materials["clock"])
    if fault == "missing_pin":
        manifest_pin = None
    elif fault == "wrong_pin":
        manifest_pin = "f" * 64
    else:
        document = json.loads(manifest)
        if fault == "wrong_plan":
            document["plan_sha256"] = "f" * 64
        else:
            document["roles"]["clock"]["extra"] = {}
        manifest = preflight.canonical_plan(document)
        manifest_pin = digest(manifest)
    with pytest.raises(preflight.PlanError, match="provider_identity_manifest_"):
        wire.bind_manifest_provider(raw, pin, provision[8], endpoint, manifest_raw=manifest,
            expected_manifest_sha256=manifest_pin,
            expected_endpoint_sha256=wire.endpoint_identity(endpoint, pin))


def test_manifest_client_mutation_after_bind(provision, separated, monkeypatch):
    raw, pin = provision[:2]
    materials, manifest, manifest_pin = separated
    endpoint = _endpoint_for(materials["clock"])
    request = wire.bind_manifest_provider(raw, pin, provision[8], endpoint, manifest_raw=manifest,
        expected_manifest_sha256=manifest_pin,
        expected_endpoint_sha256=wire.endpoint_identity(endpoint, pin))
    endpoint.client_cert.write_bytes(materials["status"].client.cert_path.read_bytes())
    monkeypatch.setattr(wire.socket, "socket", lambda *a, **k: pytest.fail("network reached"))
    with pytest.raises(wire.ProviderTransportError, match="provider_endpoint_pin_mismatch"):
        request("changed-client", "a" * 64)


def _clock_service_config(provision, material):
    raw, pin = provision[:2]
    policy, signer = provision[8:10]
    config = dict(expected_sha256=pin, policy=policy, access=material.access,
                  cert_path=material.cert_path, port=0, timeout_ms=2000,
                  max_observations=1, max_connections=1)
    return dict(plan_raw=raw, signer=signer, key_path=material.key_path,
                expected_service_sha256=service.service_identity(**config), **config)


def _inconsistent_spki(manifest, field):
    document = json.loads(manifest)
    document["roles"]["clock"][field]["spki_sha256"] = "e" * 64
    changed = preflight.canonical_plan(document)
    return changed, digest(changed)


@pytest.mark.parametrize("field", ["server_ca", "client_leaf", "client_ca", "server_leaf"])
def test_manifest_local_spki_metadata_must_match_certificate(provision, separated, tmp_path, field, monkeypatch):
    raw, pin = provision[:2]
    materials, manifest, _ = separated
    clock = materials["clock"]
    manifest, manifest_pin = _inconsistent_spki(manifest, field)
    monkeypatch.setattr(wire.socket, "socket", lambda *a, **k: pytest.fail("network reached"))
    if field in ("server_ca", "client_leaf"):
        endpoint = _endpoint_for(clock)
        with pytest.raises(wire.ProviderTransportError, match="provider_manifest_local_identity_mismatch"):
            wire.bind_manifest_provider(raw, pin, provision[8], endpoint,
                manifest_raw=manifest, expected_manifest_sha256=manifest_pin,
                expected_endpoint_sha256=wire.endpoint_identity(endpoint, pin))
    else:
        directory = tmp_path / "invalid-local-spki"
        directory.mkdir(mode=0o700)
        with pytest.raises(service.ProviderServiceError, match="provider_manifest_local_identity_mismatch"):
            with service.open_manifest_provider_service(**_clock_service_config(provision, clock),
                    observe=lambda: pytest.fail("observed"), session_directory=directory,
                    manifest_raw=manifest, expected_manifest_sha256=manifest_pin):
                pytest.fail("service admitted")
        assert list(directory.iterdir()) == []


@pytest.mark.parametrize("side", ["client", "server"])
def test_manifest_captured_certificate_substitution_refused(provision, separated, tmp_path, side, monkeypatch):
    raw, pin = provision[:2]
    materials, manifest, manifest_pin = separated
    clock, status = materials["clock"], materials["status"]
    # Inject a different captured certificate at the existing loader seam.
    # This is a deterministic callback negative, not an OS race experiment.
    other = status.client.cert_path if side == "client" else status.cert_path
    def substituted_loader(context, cert_path, key_path, require_certificate_digest):
        require_certificate_digest(digest(other.read_bytes()))
        pytest.fail("substitution admitted")
    monkeypatch.setattr(wire.measured_tls, "load_measured_identity", substituted_loader)
    monkeypatch.setattr(wire.socket, "socket", lambda *a, **k: pytest.fail("network reached"))
    if side == "client":
        endpoint = _endpoint_for(clock)
        request = wire.bind_manifest_provider(raw, pin, provision[8], endpoint,
            manifest_raw=manifest, expected_manifest_sha256=manifest_pin,
            expected_endpoint_sha256=wire.endpoint_identity(endpoint, pin))
        with pytest.raises(wire.ProviderTransportError, match="provider_manifest_client_certificate_mismatch"):
            request("substituted-capture", "b" * 64)
    else:
        directory = tmp_path / "invalid-captured-server"
        directory.mkdir(mode=0o700)
        with pytest.raises(service.ProviderServiceError, match="provider_manifest_server_certificate_mismatch"):
            with service.open_manifest_provider_service(**_clock_service_config(provision, clock),
                    observe=lambda: pytest.fail("observed"), session_directory=directory,
                    manifest_raw=manifest, expected_manifest_sha256=manifest_pin):
                pytest.fail("service admitted")
        assert list(directory.iterdir()) == []


@pytest.mark.parametrize("peer", ["server_leaf", "client_leaf"])
def test_manifest_peer_spki_refused_over_actual_tls(provision, separated, tmp_path, peer):
    raw, pin = provision[:2]
    materials, manifest, manifest_pin = separated
    clock = materials["clock"]
    changed, changed_pin = _inconsistent_spki(manifest, peer)
    # Deliberately inconsistent provisioned public metadata at only one
    # endpoint. Each independently expected manifest is fixed before use.
    client_manifest, client_pin = (changed, changed_pin) if peer == "server_leaf" else (manifest, manifest_pin)
    server_manifest, server_pin = (changed, changed_pin) if peer == "client_leaf" else (manifest, manifest_pin)
    directory = tmp_path / "peer-spki"
    directory.mkdir(mode=0o700)
    observations = []
    results = []
    with service.open_manifest_provider_service(**_clock_service_config(provision, clock),
            observe=lambda: observations.append("unexpected"),
            session_directory=directory, manifest_raw=server_manifest,
            expected_manifest_sha256=server_pin) as listener:
        endpoint = _endpoint_for(clock, port=listener.port)
        request = wire.bind_manifest_provider(raw, pin, provision[8], endpoint,
            manifest_raw=client_manifest, expected_manifest_sha256=client_pin,
            expected_endpoint_sha256=wire.endpoint_identity(endpoint, pin))
        worker = Thread(target=lambda: results.append(listener.serve_one()), daemon=True)
        worker.start()
        try:
            pattern = "provider_manifest_peer_identity_mismatch" if peer == "server_leaf" else "provider_"
            with pytest.raises(wire.ProviderTransportError, match=pattern):
                request("peer-spki", "c" * 64)
        finally:
            worker.join(timeout=5)
            assert not worker.is_alive()
    assert results == ["REFUSED"]
    assert observations == []


# T2: bounded actual socket counterexamples with a positive control.
def _t2_policy(provision, kind):
    return provision[8:10] if kind == "clock" else provision[10:12]


def _t2_service(provision, kind, material, *, connections):
    raw, pin = provision[:2]
    policy, signer = _t2_policy(provision, kind)
    config = dict(expected_sha256=pin, policy=policy, access=material.access,
                  cert_path=material.cert_path, port=0, timeout_ms=3000,
                  max_observations=1, max_connections=connections)
    return dict(plan_raw=raw, signer=signer, key_path=material.key_path,
                expected_service_sha256=service.service_identity(**config), **config)


def _t2_observe(provision, kind, observations):
    plan = json.loads(provision[0])
    def observe():
        observations.append(kind)
        if kind == "clock":
            return "1970-01-01T00:02:00.100Z", 50
        return {"deployment_id": plan["deployment_id"], "ledger_id": plan["ledger_id"],
                "root_key_sha256": plan["key_sha256"]["root"],
                "genesis_sha256": plan["pins"]["genesis_sha256"], "epoch": plan["epoch"],
                "epoch_sha256": plan["pins"]["epoch_sha256"], "status": "ACTIVE"}
    return observe


def _t2_bind(provision, kind, material, port, manifest, manifest_pin, *, agreed=False):
    raw, pin = provision[:2]
    policy, _ = _t2_policy(provision, kind)
    endpoint = replace(_endpoint_for(material, port=port), kind=kind)
    binder = wire.bind_agreed_manifest_provider if agreed else wire.bind_manifest_provider
    return binder(raw, pin, policy, endpoint,
        manifest_raw=manifest, expected_manifest_sha256=manifest_pin,
        expected_endpoint_sha256=wire.endpoint_identity(endpoint, pin))


def _t2_positive(request, provision, kind):
    challenge, nonce = "t2-positive", "d" * 64
    artifact = json.loads(request(challenge, nonce))
    payload = artifact["payload"]
    policy, _ = _t2_policy(provision, kind)
    Ed25519PublicKey.from_public_bytes(policy.public_key).verify(
        bytes.fromhex(artifact["signature"]), preflight.canonical_plan(payload))
    assert payload["domain"] == (CLOCK_DOMAIN if kind == "clock" else STATUS_DOMAIN)
    assert payload["provider_id"] == policy.provider_id
    assert payload["challenge_id"] == challenge
    assert payload["challenge_nonce_hash"] == digest(nonce.encode("ascii"))
    return digest(preflight.canonical_plan(artifact))


@contextmanager
def _t2_listener(provision, kind, material, manifest, manifest_pin, directory,
                 observations, results, *, connections, agreed=False):
    directory.mkdir(mode=0o700)
    opener = service.open_agreed_manifest_provider_service if agreed else service.open_manifest_provider_service
    with opener(
            **_t2_service(provision, kind, material, connections=connections),
            observe=_t2_observe(provision, kind, observations), session_directory=directory,
            manifest_raw=manifest, expected_manifest_sha256=manifest_pin) as listener:
        def worker():
            for _ in range(connections):
                results.append(listener.serve_one())
        thread = Thread(target=worker, daemon=True)
        thread.start()
        try:
            yield listener
        finally:
            thread.join(timeout=connections * 7)
            assert not thread.is_alive()
    assert len(list(directory.iterdir())) == 1


@pytest.mark.parametrize("source", ["clock", "status"])
def test_t2_cross_role_endpoint_actual_tls(provision, separated, tmp_path, source, record_property):
    materials, manifest, manifest_pin = separated
    target = "status" if source == "clock" else "clock"
    observations, results = [], []
    with _t2_listener(provision, target, materials[target], manifest, manifest_pin,
            tmp_path / "cross-role", observations, results, connections=2) as listener:
        # Keep the source role's complete valid TLS configuration and policy,
        # but pin its port to the other role's live listener. Admission passes;
        # the actual TLS connection must refuse, not merely a config comparison.
        wrong = _t2_bind(provision, source, materials[source], listener.port, manifest, manifest_pin)
        with pytest.raises(wire.ProviderTransportError):
            wrong("t2-cross-role", "a" * 64)
        right = _t2_bind(provision, target, materials[target], listener.port, manifest, manifest_pin)
        record_property("positive_artifact_sha256", _t2_positive(right, provision, target))
    assert results == ["REFUSED", "ARTIFACT_SENT"]
    assert observations == [target]
    record_property("cross_role", source + "_to_" + target)
    record_property("manifest_sha256", manifest_pin)


def _t2_raw_request(provision, kind):
    raw, pin = provision[:2]
    policy, _ = _t2_policy(provision, kind)
    return preflight.canonical_plan({
        "format": "trustlog-rehearsal-provider-request/v1", "kind": kind,
        "session_id": json.loads(raw)["session_id"], "plan_sha256": pin,
        "policy_sha256": policy.identity(), "challenge": "t2-raw", "nonce": "b" * 64,
    })


@pytest.mark.parametrize("target", ["clock", "status"])
@pytest.mark.parametrize("fault", ["wrong_client", "unlisted_same_ca", "wrong_request_role"])
def test_t2_raw_tls_refuses_wrong_client_or_request(provision, separated, tmp_path,
                                                 target, fault, record_property, monkeypatch):
    materials, manifest, manifest_pin = separated
    other = "status" if target == "clock" else "clock"
    actual = materials[target]
    client = materials[other].client if fault == "wrong_client" else actual.client
    if fault == "unlisted_same_ca":
        foreign = materials[other].client
        issued = _t2_reissue(foreign.cert_path, actual.client.cert_path.parent,
                             tmp_path / "unlisted-client.pem", "client")
        assert separation._cert(issued.read_bytes())["der_sha256"] not in actual.access.allowed_client_sha256
        client = replace(actual.client, cert_path=issued, key_path=foreign.key_path)
    request_kind = other if fault == "wrong_request_role" else target
    observations, results, parsed, authenticated_leaves = [], [], [], []
    original_parse = service._parse_request
    original_peer = CustodyClientAccess.require_peer

    def record_parse(raw, plan, pin, kind, policy):
        # Observe the actual application parser, without changing its verdict.
        parsed.append(raw)
        return original_parse(raw, plan, pin, kind, policy)

    def record_peer(access, connection):
        # The real OpenSSL-authenticated peer reaches the exact leaf gate.
        authenticated_leaves.append(digest(connection.getpeercert(binary_form=True)))
        return original_peer(access, connection)

    monkeypatch.setattr(service, "_parse_request", record_parse)
    monkeypatch.setattr(CustodyClientAccess, "require_peer", record_peer)
    with _t2_listener(provision, target, actual, manifest, manifest_pin,
            tmp_path / "raw-negative", observations, results, connections=2) as listener:
        # Test-only peer deliberately bypasses the client entrypoint. The real
        # service must enforce peer authentication and request role itself.
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.hostname_checks_common_name = False
        context.load_verify_locations(cadata=actual.server_ca)
        context.load_cert_chain(client.cert_path, client.key_path)
        handshake = False
        sent = False
        response = b""
        negative_raw = _t2_raw_request(provision, request_kind)
        with socket.create_connection(("127.0.0.1", listener.port), timeout=4) as sock:
            try:
                with context.wrap_socket(sock, server_hostname="localhost") as conn:
                    handshake = True
                    assert digest(conn.getpeercert(binary_form=True)) == actual.client.server_leaf_sha256
                    conn.sendall(wire._frame(negative_raw))
                    sent = True
                    response = conn.recv(1)
            except (ssl.SSLError, ConnectionResetError, BrokenPipeError):
                # TLS 1.3 may report client-auth failure after local handshake.
                pass
        assert response == b""
        if fault in ("wrong_request_role", "unlisted_same_ca"):
            assert handshake, "negative must reach authenticated TLS"
        if fault == "wrong_request_role":
            assert sent, "wrong request must actually be sent"
        right = _t2_bind(provision, target, actual, listener.port, manifest, manifest_pin)
        record_property("positive_artifact_sha256", _t2_positive(right, provision, target))
    assert results == ["REFUSED", "ARTIFACT_SENT"]
    assert observations == [target]
    allowed = actual.access.allowed_client_sha256[0]
    if fault == "wrong_client":
        assert authenticated_leaves == [allowed]
        assert len(parsed) == 1
    elif fault == "unlisted_same_ca":
        assert authenticated_leaves == [separation._cert(client.cert_path.read_bytes())["der_sha256"], allowed]
        assert len(parsed) == 1
    else:
        assert authenticated_leaves == [allowed, allowed]
        assert len(parsed) == 2 and parsed[0] == negative_raw
    assert json.loads(parsed[-1])["challenge"] == "t2-positive"
    record_property("fault", fault)
    record_property("target_role", target)
    record_property("peer_leaf_gate_calls", len(authenticated_leaves))
    record_property("request_parser_calls", len(parsed))


def _t2_reissue(origin, authority, issued, side):
    csr = origin.parent / (side + ".csr")
    subprocess.run(["openssl", "x509", "-req", "-days", "1", "-in", str(csr),
                    "-CA", str(authority / "ca.pem"), "-CAkey", str(authority / "ca.key"),
                    "-set_serial", "123456789", "-out", str(issued),
                    "-extfile", str(authority / "ext.cnf")], check=True, capture_output=True)
    subprocess.run(["openssl", "verify", "-purpose", "sslserver" if side == "server" else "sslclient",
                    "-CAfile", str(authority / "ca.pem"), str(issued)], check=True, capture_output=True)
    return issued


@pytest.mark.parametrize("side", ["server", "client"])
def test_t2_real_reissued_certificate_same_spki_refused(provision, separated, tmp_path, side):
    raw, pin = provision[:2]
    materials, _, _ = separated
    materials = dict(materials)
    clock, status = materials["clock"], materials["status"]
    # Reissue the status key's real CSR under the clock role CA. Prove the
    # new cert chains to that CA, DER differs, and SPKI is genuinely reused.
    origin = status.cert_path if side == "server" else status.client.cert_path
    authority = clock.cert_path.parent if side == "server" else clock.client.cert_path.parent
    issued = _t2_reissue(origin, authority, tmp_path / ("reissued-" + side + ".pem"), side)
    before, after = separation._cert(origin.read_bytes()), separation._cert(issued.read_bytes())
    assert before["der_sha256"] != after["der_sha256"]
    assert before["pem_sha256"] != after["pem_sha256"]
    assert before["spki_sha256"] == after["spki_sha256"]
    if side == "server":
        materials["clock"] = replace(clock, cert_path=issued, key_path=status.key_path,
            client=replace(clock.client, server_leaf_sha256=after["der_sha256"]))
    else:
        materials["clock"] = replace(clock, client=replace(clock.client, cert_path=issued,
            key_path=status.client.key_path),
            access=replace(clock.access, allowed_client_sha256=(after["der_sha256"],)))
    candidate = separation.manifest_bytes(pin, materials)
    # All certificate digests remain unique; only the SPKI collision rejects.
    roles = json.loads(candidate)["roles"]
    assert len({v["der_sha256"] for fields in roles.values() for v in fields.values()}) == 12
    with pytest.raises(preflight.PlanError, match="provider_identity_reused"):
        separation.require_separation(raw, pin, candidate, digest(candidate), materials)


def test_t2_diagnostic_nonlocal_manifest_disagreement_not_wire_bound(
        provision, separated, tmp_path, record_property):
    """Known limitation, NOT a safety pass: document cross-manifest acceptance."""
    raw, pin = provision[:2]
    materials, manifest, manifest_pin = separated
    alternate = dict(materials)
    alternate["status"] = _separate_material(tmp_path / "alternate-status")
    changed = separation.manifest_bytes(pin, alternate)
    changed_pin = digest(changed)
    assert changed_pin != manifest_pin
    old = separation.validate_manifest(raw, pin, manifest, manifest_pin)
    new = separation.require_separation(raw, pin, changed, changed_pin, alternate)
    assert old["clock"] == new["clock"] and old["status"] != new["status"]
    observations, results = [], []
    with _t2_listener(provision, "clock", materials["clock"], manifest, manifest_pin,
            tmp_path / "manifest-disagreement", observations, results, connections=1) as listener:
        request = _t2_bind(provision, "clock", materials["clock"], listener.port, changed, changed_pin)
        record_property("observed_artifact_sha256", _t2_positive(request, provision, "clock"))
    assert observations == ["clock"] and results == ["ARTIFACT_SENT"]
    record_property("diagnostic", "DIFFERENT_NONLOCAL_MANIFEST_ACCEPTED")
    record_property("client_manifest_sha256", changed_pin)
    record_property("server_manifest_sha256", manifest_pin)
    record_property("global_manifest_agreement_verified", False)
    record_property("execution_authority", False)


@pytest.mark.parametrize("kind", ["clock", "status"])
@pytest.mark.parametrize("fault", ["different_manifest", "legacy_request"])
def test_t2b_agreed_service_refuses_before_observation(provision, separated, tmp_path,
                                                       kind, fault, record_property):
    raw, pin = provision[:2]
    materials, manifest, manifest_pin = separated
    changed, changed_pin = manifest, manifest_pin
    if fault == "different_manifest":
        other = "status" if kind == "clock" else "clock"
        alternate = dict(materials)
        alternate[other] = _separate_material(tmp_path / "alternate-nonlocal")
        changed = separation.manifest_bytes(pin, alternate)
        changed_pin = digest(changed)
        assert changed_pin != manifest_pin
        separation.require_separation(raw, pin, changed, changed_pin, alternate)
    observations, results = [], []
    with _t2_listener(provision, kind, materials[kind], manifest, manifest_pin,
            tmp_path / "t2b-session", observations, results, connections=2, agreed=True) as listener:
        wrong = _t2_bind(provision, kind, materials[kind], listener.port, changed, changed_pin,
                         agreed=fault != "legacy_request")
        with pytest.raises(wire.ProviderTransportError):
            wrong("t2b-wrong", "a" * 64)
        right = _t2_bind(provision, kind, materials[kind], listener.port, manifest, manifest_pin,
                         agreed=True)
        record_property("positive_artifact_sha256", _t2_positive(right, provision, kind))
    assert results == ["REFUSED", "ARTIFACT_SENT"]
    assert observations == [kind]
    record_property("fault", fault)
    record_property("manifest_sha256", manifest_pin)


@pytest.mark.parametrize("kind", ["clock", "status"])
def test_t2b_agreed_client_never_downgrades(provision, separated, tmp_path, kind):
    materials, manifest, manifest_pin = separated
    observations, results = [], []
    with _t2_listener(provision, kind, materials[kind], manifest, manifest_pin,
            tmp_path / "legacy-session", observations, results, connections=2) as listener:
        strict = _t2_bind(provision, kind, materials[kind], listener.port, manifest, manifest_pin,
                          agreed=True)
        with pytest.raises(wire.ProviderTransportError):
            strict("t2b-v2-to-v1", "a" * 64)
        legacy = _t2_bind(provision, kind, materials[kind], listener.port, manifest, manifest_pin)
        _t2_positive(legacy, provision, kind)
    assert results == ["REFUSED", "ARTIFACT_SENT"]
    assert observations == [kind]


@pytest.mark.parametrize("fault", ["manifest", "request", "artifact", "signature",
                                  "extra", "legacy", "noncanonical", "wrong_signer"])
def test_t2b_signed_receipt_refusal(sample, fault):
    policy, signed = sample
    request = b"exact request bytes"
    manifest_pin = "a" * 64
    artifact = signed("t2b-receipt", "b" * 64)
    receipt = wire.agreement_receipt(request, manifest_pin, artifact)
    def envelope(receipt, signer=signed.signer):
        return {"receipt": receipt, "signature": signer.sign(preflight.canonical_plan(receipt)).hex(),
                "artifact": artifact.decode("ascii")}
    good = preflight.canonical_plan(envelope(receipt))
    assert wire._unwrap_agreed_response(good, request, manifest_pin, policy) == artifact
    obj = envelope(dict(receipt))
    if fault in ("manifest", "request", "artifact"):
        field = fault + "_sha256"
        obj["receipt"][field] = "f" * 64
        obj = envelope(obj["receipt"])  # valid signature, wrong binding
    elif fault == "signature":
        obj["signature"] = "00" * 64
    elif fault == "extra":
        obj["extra"] = True
    elif fault == "wrong_signer":
        obj = envelope(receipt, Ed25519PrivateKey.generate())
    raw = preflight.canonical_plan(obj)
    if fault == "legacy":
        raw = artifact
    elif fault == "noncanonical":
        raw += b" "
    with pytest.raises(wire.ProviderTransportError, match="provider_manifest_receipt_invalid"):
        wire._unwrap_agreed_response(raw, request, manifest_pin, policy)


@pytest.mark.parametrize("fault", ["missing_manifest", "legacy_format", "duplicate_manifest"])
def test_t2b_invalid_request_does_not_consume_observation(provision, separated, fault):
    raw, pin = provision[:2]
    _, _, manifest_pin = separated
    policy, signer = _t2_policy(provision, "clock")
    observations = []
    handle = service._build_handler(raw, pin, policy, signer,
        _t2_observe(provision, "clock", observations), 1, manifest_pin)
    obj = json.loads(_t2_raw_request(provision, "clock"))
    obj.update(format=wire.AGREED_REQUEST, manifest_sha256=manifest_pin)
    good = preflight.canonical_plan(obj)
    bad_obj = dict(obj)
    if fault == "missing_manifest":
        del bad_obj["manifest_sha256"]
    elif fault == "legacy_format":
        bad_obj["format"] = "trustlog-rehearsal-provider-request/v1"
    bad = preflight.canonical_plan(bad_obj)
    if fault == "duplicate_manifest":
        bad = good[:-1] + b',"manifest_sha256":"' + manifest_pin.encode("ascii") + b'"}'
    with pytest.raises(service.ProviderServiceError, match="provider_request_"):
        handle(bad, service.ConnectionDeadline(service.monotonic(), 2))
    assert observations == []
    # Same challenge/nonce must still work: invalid admission did not consume
    # either the observation budget or its replay identity.
    response = handle(good, service.ConnectionDeadline(service.monotonic(), 2))
    native = wire._unwrap_agreed_response(response, good, manifest_pin, policy)
    assert json.loads(native)["payload"]["challenge_id"] == obj["challenge"]
    assert observations == ["clock"]


def test_t2b_receipt_verification_is_inside_original_deadline(provision, separated, tmp_path, monkeypatch):
    materials, manifest, manifest_pin = separated
    observations, results, verified = [], [], []
    original_deadline = wire.ConnectionDeadline
    original_unwrap = wire._unwrap_agreed_response

    class ExpiringAfterReceipt(original_deadline):
        def remaining(self):
            if verified:
                raise TimeoutError("deterministic deadline boundary")
            return super().remaining()

    def verify(*args):
        artifact = original_unwrap(*args)
        verified.append(True)
        return artifact

    # Actual TLS and signature verification, deterministic expiry at the
    # boundary after verification. Not a physical-clock accuracy test.
    monkeypatch.setattr(wire, "ConnectionDeadline", ExpiringAfterReceipt)
    monkeypatch.setattr(wire, "_unwrap_agreed_response", verify)
    with _t2_listener(provision, "clock", materials["clock"], manifest, manifest_pin,
            tmp_path / "deadline-receipt", observations, results, connections=1, agreed=True) as listener:
        request = _t2_bind(provision, "clock", materials["clock"], listener.port, manifest, manifest_pin,
                           agreed=True)
        with pytest.raises(wire.ProviderTransportError, match="provider_transport_unavailable"):
            request("receipt-deadline", "a" * 64)
    assert verified == [True]
    assert results == ["ARTIFACT_SENT"] and observations == ["clock"]


def _t3b_endpoint(kind, material, client, port):
    return replace(_endpoint_for(material, port=port), kind=kind,
                   client_cert=client.cert_path, client_key=client.key_path)


def _t3b_bind(provision, kind, material, client, caller, manifest, manifest_pin, port):
    raw, pin = provision[:2]
    policy, _ = _t2_policy(provision, kind)
    endpoint = _t3b_endpoint(kind, material, client, port)
    return wire.bind_caller_manifest_provider(raw, pin, policy, endpoint, caller=caller,
        manifest_raw=manifest, expected_manifest_sha256=manifest_pin,
        expected_endpoint_sha256=wire.endpoint_identity(endpoint, pin))


@pytest.mark.parametrize("kind", ["clock", "status"])
@pytest.mark.parametrize("caller", separation.CALLERS)
def test_t3b_repin_wrong_caller_refused(provision, caller_separated, kind, caller, monkeypatch):
    materials, clients, manifest, manifest_pin = caller_separated
    other = "verifier" if caller == "custody" else "custody"
    monkeypatch.setattr(wire.socket, "socket", lambda *a, **k: pytest.fail("network reached"))
    with pytest.raises(wire.ProviderTransportError, match="provider_manifest_endpoint_mismatch"):
        _t3b_bind(provision, kind, materials[kind], clients[kind][other], caller,
                  manifest, manifest_pin, 1)


@pytest.mark.parametrize("kind", ["clock", "status"])
@pytest.mark.parametrize("fault", ["custody_as_verifier", "verifier_as_custody",
                                    "caller_only", "leaf_only", "legacy"])
def test_t3b_authenticated_caller_spoof_refused(provision, caller_separated, tmp_path, kind, fault, monkeypatch):
    materials, clients, manifest, manifest_pin = caller_separated
    material = materials[kind]
    caller = "verifier" if fault == "verifier_as_custody" else "custody"
    other = "verifier" if caller == "custody" else "custody"
    credential = clients[kind][caller]
    directory = tmp_path / "caller-spoof"
    directory.mkdir(mode=0o700)
    observations, results, parsed = [], [], []
    original_parse = service._parse_request
    def capture_parse(raw, plan, pin, role, policy, manifest_sha256=None, authenticated_peer=None):
        parsed.append(authenticated_peer)
        return original_parse(raw, plan, pin, role, policy, manifest_sha256, authenticated_peer)
    monkeypatch.setattr(service, "_parse_request", capture_parse)
    with service.open_caller_manifest_provider_service(
            **_t2_service(provision, kind, material, connections=2),
            observe=_t2_observe(provision, kind, observations), session_directory=directory,
            manifest_raw=manifest, expected_manifest_sha256=manifest_pin) as listener:
        def worker():
            for _ in range(2):
                results.append(listener.serve_one())
        thread = Thread(target=worker, daemon=True)
        thread.start()
        try:
            obj = json.loads(_t2_raw_request(provision, kind))
            obj.update(challenge="t2-positive", nonce="d" * 64, manifest_sha256=manifest_pin)
            if fault == "legacy":
                obj["format"] = wire.AGREED_REQUEST
            else:
                claimed_caller = caller if fault == "leaf_only" else other
                claimed_client = credential if fault == "caller_only" else clients[kind][other]
                obj.update(format=wire.CALLER_REQUEST, caller=claimed_caller,
                           client_leaf_sha256=separation._cert(claimed_client.cert_path.read_bytes())["der_sha256"])
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.hostname_checks_common_name = False
            context.load_verify_locations(cadata=material.server_ca)
            context.load_cert_chain(credential.cert_path, credential.key_path)
            with socket.create_connection(("127.0.0.1", listener.port), timeout=4) as sock:
                with context.wrap_socket(sock, server_hostname="localhost") as conn:
                    conn.sendall(wire._frame(preflight.canonical_plan(obj)))
                    assert conn.recv(1) == b""
            right = _t3b_bind(provision, kind, material, credential, caller,
                              manifest, manifest_pin, listener.port)
            # Reuse rejected challenge and nonce on the correct caller.
            _t2_positive(right, provision, kind)
        finally:
            thread.join(timeout=14)
            assert not thread.is_alive()
    peer = (caller, separation._cert(credential.cert_path.read_bytes())["der_sha256"])
    assert parsed == [peer, peer]
    assert results == ["REFUSED", "ARTIFACT_SENT"]
    assert observations == [kind]


@pytest.mark.parametrize("field", ["der_sha256", "spki_sha256"])
def test_t3b_manifest_duplicate_identity_refused(provision, caller_separated, field):
    raw, pin = provision[:2]
    _, _, manifest, _ = caller_separated
    obj = json.loads(manifest)
    obj["roles"]["status"]["verifier_client_leaf"][field] = obj["roles"]["clock"]["client_leaf"][field]
    changed = preflight.canonical_plan(obj)
    with pytest.raises(preflight.PlanError, match="provider_identity_reused"):
        separation.validate_caller_manifest(raw, pin, changed, digest(changed))


@pytest.mark.parametrize("kind", ["clock", "status"])
def test_t3b_service_refuses_incomplete_allowlist(provision, caller_separated, tmp_path, kind, monkeypatch):
    materials, _, manifest, manifest_pin = caller_separated
    material = materials[kind]
    material = replace(material, access=replace(material.access,
                       allowed_client_sha256=material.access.allowed_client_sha256[:1]))
    directory = tmp_path / "incomplete-allowlist"
    directory.mkdir(mode=0o700)
    monkeypatch.setattr(service.socket, "socket", lambda *a, **k: pytest.fail("network reached"))
    with pytest.raises(service.ProviderServiceError, match="provider_manifest_service_mismatch"):
        with service.open_caller_manifest_provider_service(
                **_t2_service(provision, kind, material, connections=1),
                observe=lambda: pytest.fail("observed"), session_directory=directory,
                manifest_raw=manifest, expected_manifest_sha256=manifest_pin):
            pytest.fail("service admitted")
    assert list(directory.iterdir()) == []
