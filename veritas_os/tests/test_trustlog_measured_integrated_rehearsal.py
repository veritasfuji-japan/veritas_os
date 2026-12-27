"""Same-host synthetic integration of measured inputs/configuration and real mTLS.

No independent administration, live UTC, or execution authority is claimed.
"""
from contextlib import closing, contextmanager, ExitStack
from dataclasses import asdict, replace
from hashlib import sha256
import json
import sqlite3
import ssl
import subprocess
from threading import Thread

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.validation import trustlog_cross_host_preflight_v1 as preflight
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


@pytest.fixture
def provision(tmp_path, plan, profile, settings, epoch_case, identities, sample):
    args, receipt, _, _, _, _ = profile
    server, ca, _ = settings
    epoch, genesis, _ = epoch_case()
    access, approved, _, _ = identities
    clock, signed = sample
    status_signer = Ed25519PrivateKey.generate()
    status = EpochStatusPolicy("status.test", status_signer.public_key().public_bytes_raw(), 2000)
    scope, head, anchor = args["custody_scope"], args["expected_pin"], epoch.anchor
    repo = tmp_path / "source-repo"
    repo.mkdir()
    def git(*argv):
        return subprocess.check_output(["git", "-C", str(repo), *argv], stderr=subprocess.DEVNULL).strip()
    git("init")
    (repo / "source.txt").write_text("synthetic integration fixture\n")
    git("add", "source.txt")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
        "-c", "commit.gpgsign=false", "commit", "-m", "fixture")
    plan.update(source_commit=git("rev-parse", "HEAD").decode(),
                deployment_id=scope.deployment_id, ledger_id=scope.ledger_id,
                sequence=head.sequence, epoch=anchor.expected_epoch)
    keys = {"root": anchor.root_public_key, "custody": scope.public_key,
            "witness": args["trusted_witness_key"], "clock": clock.public_key,
            "status": status.public_key}
    with closing(sqlite3.connect(args["history_path"].as_uri() + "?mode=ro", uri=True)) as db:
        transition = db.execute("SELECT transition FROM history WHERE sequence=?", (head.sequence,)).fetchone()[0]
    # Use exact DER certificate bytes, not PEM text, for leaf pins.
    import ssl
    pins = {"receipt_sha256": receipt, "transition_sha256": transition,
            "genesis_sha256": genesis, "epoch_sha256": genesis,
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
              *, manifest_args=None):
    directory.mkdir(mode=0o700)
    config = dict(expected_sha256=pin, policy=policy, access=access,
                  cert_path=server["cert_path"], port=0, timeout_ms=5000,
                  max_observations=4, max_connections=4)
    service_pin = service.service_identity(**config)
    opener = service.open_provider_service if manifest_args is None else service.open_manifest_provider_service
    binder = wire.bind_provider if manifest_args is None else wire.bind_manifest_provider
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
            callbacks = [binder(raw, pin, policy, endpoint,
                         expected_endpoint_sha256=endpoint_pin, **manifest_kwargs) for _ in range(2)]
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


@pytest.mark.parametrize("identity_profile", ["shared_baseline", "separated"])
@pytest.mark.parametrize("scenario", ["active", "second_custody_status_revoked"])
def test_full_measured_network_path(provision, tmp_path, scenario, identity_profile, request, record_property):
    (raw, pin, repo, materials, originals, args, server, epoch, clock,
     clock_signer, status, status_signer, access, approved, ca) = provision
    common_tls = separation.RoleTLS(ca, server["cert_path"], server["tls_key_path"], access, approved)
    role_tls = {role: common_tls for role in separation.ROLES}
    manifest_args = None
    if identity_profile == "separated":
        role_tls, manifest, manifest_pin = request.getfixturevalue("separated")
        separation.require_separation(raw, pin, manifest, manifest_pin, role_tls)
        manifest_args = {"manifest_raw": manifest, "expected_manifest_sha256": manifest_pin}
        record_property("provider_identity_manifest_sha256", manifest_pin)
    record_property("tls_identity_profile", identity_profile)
    clock_tls, status_tls = role_tls["clock"], role_tls["status"]
    plan = json.loads(raw)
    counts = {"clock": 0, "status": 0}
    artifacts = {"clock": [], "status": []}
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
    def captured(kind, cb):
        def request(challenge, nonce):
            artifact = cb(challenge, nonce)
            artifacts[kind].append((challenge, nonce, digest(artifact)))
            return artifact
        return request
    with ExitStack() as stack:
        clocks, clock_results = stack.enter_context(_provider(
            raw, pin, clock, clock_signer, clock_observe,
            {"cert_path": clock_tls.cert_path, "tls_key_path": clock_tls.key_path},
            clock_tls.access, clock_tls.client, clock_tls.server_ca,
            tmp_path / "clock-sessions", expected, manifest_args=manifest_args))
        statuses, status_results = stack.enter_context(_provider(
            raw, pin, status, status_signer, status_observe,
            {"cert_path": status_tls.cert_path, "tls_key_path": status_tls.key_path},
            status_tls.access, status_tls.client, status_tls.server_ca,
            tmp_path / "status-sessions", expected, manifest_args=manifest_args))
        common = {"epoch_context": epoch, "trusted_witness_key": args["trusted_witness_key"]}
        custody = stack.enter_context(measured.open_bound_custody(
            raw, pin, repo, materials["custody"], server | common | {
                "client_access": access, "request_clock_sample": captured("clock", clocks[0]),
                "status_source": EpochStatusSource(status, captured("status", statuses[0])),
            }))
        worker = Thread(target=custody.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        worker.start()
        try:
            config = args | common | {"port": custody.server_port, "ca_pem": ca,
                "client_identity": approved, "request_clock_sample": captured("clock", clocks[1]),
                "status_source": EpochStatusSource(status, captured("status", statuses[1]))}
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
