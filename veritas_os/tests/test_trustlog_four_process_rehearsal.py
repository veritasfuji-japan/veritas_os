"""Four fresh Python processes, direct synthetic mTLS, no signing relay.

Trusted same-user fixture only. No process sandbox, independent administration,
live UTC, host attestation, production credential or execution authority.
"""
from contextlib import contextmanager, ExitStack
from dataclasses import asdict
import json
import os
from pathlib import Path
from queue import Queue
import subprocess
import sys
from threading import Thread
from time import monotonic_ns

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.validation import trustlog_cross_host_preflight_v1 as preflight
from scripts.validation import trustlog_cross_host_local_measurement_v1 as local
from scripts.validation import trustlog_measured_public_config_v1 as measured
from scripts.validation import trustlog_provider_identity_separation_v1 as separation
from scripts.validation import trustlog_rehearsal_provider_service_v1 as service
from scripts.validation import trustlog_rehearsal_provider_transport_v1 as wire
from veritas_os.audit.authenticated_epoch_observation import EpochStatusSource
from veritas_os.audit.custody_tls_access import CustodyClientAccess, CustodyClientIdentity
from veritas_os.audit.durable_head_history import CustodyScope, HistoryPin
from veritas_os.audit.observed_ledger_linkage import SourceObservationError
from veritas_os.audit.operational_epoch_observation import OperationalEpochContext
from veritas_os.audit.signed_clock_observation import SignedClockPolicy
from veritas_os.audit.signed_epoch_status import EpochStatusPolicy
from veritas_os.audit.trust_epoch_pins import TrustEpochAnchor
from veritas_os.tests.test_trustlog_measured_integrated_rehearsal import (
    caller_separated, separated, provision, plan, profile, settings, epoch_case,
    identities, sample, https_case, tls_material,  # noqa: F401
    digest, _policy_bytes, _t3a_source_bindings, _t3b_endpoint,
)

_MODULE = "veritas_os.tests.test_trustlog_four_process_rehearsal"
_PATH = _MODULE.replace(".", "/") + ".py"
_ROLES = ("clock", "status", "custody", "verifier")
_ROOT = Path(__file__).resolve().parents[2]
_LIMIT = 131072
_UNAVAILABLE = {"clock_provider_unavailable": "clock", "status_provider_unavailable": "status"}


def _expected_counts(scenario):
    if scenario == "clock_provider_unavailable":
        return {"clock": 0, "status": 0}
    if scenario == "status_provider_unavailable":
        return {"clock": 1, "status": 0}
    assert scenario in ("active", "second_custody_status_revoked")
    return dict.fromkeys(("clock", "status"), 4 if scenario == "active" else 3)


def _public(value, key):
    result = asdict(value)
    result[key] = result[key].hex()
    return result


def _identity(value):
    return {"cert_path": str(value.cert_path), "key_path": str(value.key_path),
            "server_leaf_sha256": value.server_leaf_sha256}


def _decode_identity(value):
    return CustodyClientIdentity(Path(value["cert_path"]), Path(value["key_path"]),
                                 value["server_leaf_sha256"])


def _access(value):
    return CustodyClientAccess(value["client_ca_pem"], tuple(value["allowed_client_sha256"]))


def _policy(value, cls):
    data = dict(value)
    data["public_key"] = bytes.fromhex(data["public_key"])
    return cls(**data)


def _write(stream, value):
    raw = preflight.canonical_plan(value)
    assert 0 < len(raw) < _LIMIT
    stream.write(raw.decode("ascii") + "\n")
    stream.flush()


def _read(stream):
    line = stream.readline(_LIMIT + 1)
    if not line or len(line) > _LIMIT or not line.endswith("\n"):
        raise OSError("four_process_channel_unavailable")
    raw = line[:-1].encode("ascii")
    value = json.loads(raw, object_pairs_hook=preflight._unique, parse_constant=preflight._constant)
    assert preflight.canonical_plan(value) == raw
    return value


def _sources(repo, expected):
    if expected is None:
        return None
    assert repo.resolve() == _ROOT
    sources = _t3a_source_bindings(repo, expected)
    raw = Path(__file__).read_bytes()
    assert raw == local._git(repo, "show", expected + ":" + _PATH)
    sources[_PATH] = digest(raw)
    return sources


def _worker(role, cfg):
    assert role in _ROLES and cfg["role"] == role
    raw, pin = cfg["plan"].encode("ascii"), cfg["plan_sha256"]
    manifest, manifest_pin = cfg["manifest"].encode("ascii"), cfg["manifest_sha256"]
    plan = json.loads(raw)
    separation.validate_caller_manifest(raw, pin, manifest, manifest_pin)
    repo = Path(cfg["repo"])
    expected_source = cfg["expected_source"]
    if expected_source is not None:
        assert plan["source_commit"] == expected_source
    sources = _sources(repo, expected_source)
    def emit(kind, **kwargs):
        _write(sys.stdout, {"kind": kind, "role": role, "pid": os.getpid(), **kwargs})
    def finished(**kwargs):
        assert _sources(repo, expected_source) == sources
        emit("finished", source_bindings=sources, **kwargs)

    if role in ("clock", "status"):
        assert set(cfg["policies"]) == {role}
        policy = _policy(cfg["policies"][role], SignedClockPolicy if role == "clock" else EpochStatusPolicy)
        signer = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(cfg["signer"]))
        calls, admitted, results = [], [], []
        original_parse = service._parse_request
        def capture(request, plan, pin, kind, policy, manifest_sha256=None, authenticated_peer=None):
            parsed = original_parse(request, plan, pin, kind, policy,
                                    manifest_sha256, authenticated_peer)
            assert authenticated_peer is not None
            admitted.append({"request_sha256": digest(request), "caller": authenticated_peer[0],
                             "client_leaf_sha256": authenticated_peer[1]})
            return parsed
        service._parse_request = capture
        def observe():
            calls.append(role)
            if role == "clock":
                return "1970-01-01T00:02:00.100Z", 50
            revoked = cfg["scenario"] == "second_custody_status_revoked" and len(calls) == 3
            return {"deployment_id": plan["deployment_id"], "ledger_id": plan["ledger_id"],
                    "root_key_sha256": plan["key_sha256"]["root"],
                    "genesis_sha256": plan["pins"]["genesis_sha256"], "epoch": plan["epoch"],
                    "epoch_sha256": plan["pins"]["epoch_sha256"],
                    "status": "REVOKED" if revoked else "ACTIVE"}
        try:
            settings = dict(cfg["service"])
            settings["cert_path"] = Path(settings["cert_path"])
            settings["key_path"] = Path(settings["key_path"])
            settings["access"] = _access(settings["access"])
            settings["session_directory"] = Path(settings["session_directory"])
            with service.open_caller_manifest_provider_service(
                    plan_raw=raw, expected_sha256=pin, policy=policy, signer=signer, observe=observe,
                    manifest_raw=manifest, expected_manifest_sha256=manifest_pin, **settings) as listener:
                emit("ready", port=listener.port)
                # Startup coordination is outside the observation/connection
                # lifetime. The parent never relays observation requests.
                assert _read(sys.stdin) == {"kind": "start"}
                if cfg["scenario"] in _UNAVAILABLE and _UNAVAILABLE[cfg["scenario"]] == role:
                    # Deliberately close the real listener and finish this
                    # worker BEFORE verifier operation begins.
                    assert cfg["connections"] == 0
                else:
                    for _ in range(cfg["connections"]):
                        results.append(listener.serve_one())
                    if cfg["scenario"] == "clock_provider_unavailable":
                        # The unaffected status provider must remain listening.
                        # Do not fabricate an observation or wait for a timeout.
                        assert role == "status" and cfg["connections"] == 0
                        assert _read(sys.stdin) == {"kind": "stop"}
        finally:
            service._parse_request = original_parse
        finished(results=results, authenticated_requests=admitted, observations=len(calls))
        return

    assert role in ("custody", "verifier") and "signer" not in cfg
    assert set(cfg["policies"]) == {"clock", "status"}
    clock = _policy(cfg["policies"]["clock"], SignedClockPolicy)
    status = _policy(cfg["policies"]["status"], EpochStatusPolicy)
    callbacks, transcripts, returned = {}, [], []
    attempts, transport_faults = [], []
    original_request = wire._request
    original_unwrap = wire._unwrap_agreed_response

    def capture_transport(endpoint, data, *args, **kwargs):
        # Delegate to the actual pinned transport; record OS connection
        # refusal, never manufacture the failure or return a substitute.
        started = monotonic_ns()
        try:
            return original_request(endpoint, data, *args, **kwargs)
        except ConnectionRefusedError:
            obj = json.loads(data)
            transport_faults.append({"kind": endpoint.kind, "caller": role,
                                     "port": endpoint.port, "request": data.decode("ascii"),
                                     "request_sha256": digest(data),
                                     "challenge": obj["challenge"], "nonce": obj["nonce"],
                                     "elapsed_ns": monotonic_ns() - started,
                                     "error": "ConnectionRefusedError"})
            raise

    if cfg["scenario"] in _UNAVAILABLE:
        wire._request = capture_transport
    def capture(response, request, manifest_sha256, policy):
        artifact = original_unwrap(response, request, manifest_sha256, policy)
        transcripts.append({"request": request.decode("ascii"), "response": response.decode("ascii"),
                            "artifact_sha256": digest(artifact)})
        return artifact
    wire._unwrap_agreed_response = capture
    try:
        for kind, policy in (("clock", clock), ("status", status)):
            values = dict(cfg["endpoints"][kind]["endpoint"])
            for key in ("client_cert", "client_key"):
                values[key] = Path(values[key])
            endpoint = wire.Endpoint(**values)
            cb = wire.bind_caller_manifest_provider(raw, pin, policy, endpoint, caller=role,
                manifest_raw=manifest, expected_manifest_sha256=manifest_pin,
                expected_endpoint_sha256=cfg["endpoints"][kind]["pin"])
            def request(challenge, nonce, cb=cb, kind=kind):
                started = monotonic_ns()
                outcome = "ERROR"
                try:
                    artifact = cb(challenge, nonce)
                    outcome = "ARTIFACT_RETURNED"
                except wire.ProviderTransportError as exc:
                    assert str(exc) == "provider_transport_unavailable"
                    outcome = "TRANSPORT_UNAVAILABLE"
                    raise
                finally:
                    if cfg["scenario"] in _UNAVAILABLE:
                        attempts.append({"kind": kind, "caller": role, "challenge": challenge,
                                         "nonce": nonce, "outcome": outcome,
                                         "elapsed_ns": monotonic_ns() - started})
                returned.append({"kind": kind, "challenge": challenge, "nonce": nonce,
                                 "artifact_sha256": digest(artifact), "fixture_caller": role})
                return artifact
            callbacks[kind] = request
        anchor = dict(cfg["anchor"])
        anchor["root_public_key"] = bytes.fromhex(anchor["root_public_key"])
        scope = dict(cfg["scope"])
        scope["public_key"] = bytes.fromhex(scope["public_key"])
        directory = Path(cfg["directory"])
        epoch = OperationalEpochContext(directory / ("input-" + role + "_epoch_source"),
            directory / ("input-" + role + "_epoch_retained"),
            TrustEpochAnchor(**anchor), cfg["max_epoch_age_seconds"])
        common = {"epoch_context": epoch, "trusted_witness_key": bytes.fromhex(cfg["witness"]),
                  "history_path": directory / ("input-" + role + "_history"),
                  "clock_policy": clock, "request_clock_sample": callbacks["clock"],
                  "status_source": EpochStatusSource(status, callbacks["status"]),
                  "max_snapshot_age_seconds": cfg["max_snapshot_age_seconds"],
                  "max_clock_uncertainty_seconds": cfg["max_clock_uncertainty_seconds"]}
        if role == "custody":
            config = common | {"scope": CustodyScope(**scope), "expected_head": HistoryPin(**cfg["pin"]),
                "cert_path": Path(cfg["cert_path"]), "tls_key_path": Path(cfg["tls_key_path"]),
                "client_access": _access(cfg["access"])}
            with measured.open_bound_custody(raw, pin, repo, directory, config) as listener:
                thread = Thread(target=listener.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
                thread.start()
                try:
                    emit("ready", port=listener.server_port)
                    assert _read(sys.stdin) == {"kind": "stop"}
                finally:
                    listener.shutdown()
                    thread.join(timeout=5)
                    assert not thread.is_alive()
            finished(transcripts=transcripts, returned=returned,
                     attempts=attempts, transport_faults=transport_faults)
        else:
            config = common | {"custody_scope": CustodyScope(**scope), "expected_pin": HistoryPin(**cfg["pin"]),
                "snapshot_path": directory / "input-snapshot", "witness_json_path": directory / "input-witness",
                "hostname": "localhost", "port": cfg["port"], "ca_pem": cfg["ca"],
                "client_identity": _decode_identity(cfg["identity"]),
                "max_operation_elapsed_ms": cfg["max_operation_elapsed_ms"], "require_s3_metadata": False}
            emit("ready")
            assert _read(sys.stdin) == {"kind": "start"}
            try:
                report = measured.verify_bound_configuration(raw, pin, repo, directory, config)
            except SourceObservationError as exc:
                assert str(exc) == "head_observation_unavailable"
                finished(verdict="REFUSE", report=None, transcripts=transcripts, returned=returned,
                         attempts=attempts, transport_faults=transport_faults)
            else:
                fields = ("bounded_snapshot_checks_ok", "signed_history_and_https_matched_twice",
                          "exact_epoch_histories_matched_twice", "server_leaf_pin_matched_twice",
                          "fresh_active_status_assertions_matched_twice")
                for field in fields:
                    assert report[field] is True
                for field in ("execution_authority", "independent_administration_verified",
                              "independent_clock_authenticated", "live_revocation_verified"):
                    assert report[field] is False
                assert report["status_assertion_sha256"] == [x["artifact_sha256"] for x in returned
                                                            if x["kind"] == "status"]
                finished(verdict="ACCEPT", report={field: report[field] for field in fields},
                         transcripts=transcripts, returned=returned,
                         attempts=attempts, transport_faults=transport_faults)
    finally:
        wire._unwrap_agreed_response = original_unwrap
        wire._request = original_request


@contextmanager
def _launch(role, config):
    # No fork of the parent's signing closures. Inherited pipe is setup/control
    # and post-operation evidence only, never a provider response relay.
    env = {"VERITAS_RUNTIME_NAMESPACE": "test", "PYTHONUNBUFFERED": "1"}
    for key in ("PATH", "SYSTEMROOT", "LANG", "LC_ALL"):
        if key in os.environ:
            env[key] = os.environ[key]
    if role == "verifier":
        # The https_case fixture generates a fresh synthetic at-rest key
        # per case. The child must decrypt the exact original snapshot
        # using that key, not plaintext, a new key or inherited ambient
        # production configuration. Only this verifier receives it.
        assert os.environ.get("VERITAS_ENCRYPTION_KEY_PROVIDER") == "env"
        env["VERITAS_ENCRYPTION_KEY_PROVIDER"] = "env"
        env["VERITAS_ENCRYPTION_KEY"] = os.environ["VERITAS_ENCRYPTION_KEY"]
    messages = Queue(maxsize=4)
    child = subprocess.Popen([sys.executable, "-m", _MODULE, role], cwd=_ROOT,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env=env, text=True, encoding="ascii", close_fds=True)
    assert child.stdin is not None and child.stdout is not None
    def reader():
        try:
            for _ in range(2):
                messages.put_nowait(_read(child.stdout))
            # Require EOF after the final message; do not silently accept extras.
            messages.put_nowait({"kind": "eof"} if child.stdout.read(1) == "" else {"kind": "extra"})
        except (OSError, ValueError, AssertionError) as exc:
            messages.put_nowait({"kind": "channel_error", "error": type(exc).__name__})
    thread = Thread(target=reader, daemon=True)
    thread.start()
    try:
        _write(child.stdin, config)
        def receive(kind, timeout=40):
            message = messages.get(timeout=timeout)
            assert message.get("kind") == kind, (role, message.get("kind"), message.get("error"))
            assert message["pid"] == child.pid and message["role"] == role
            return message
        def finish():
            result = receive("finished")
            assert child.wait(timeout=10) == 0
            assert messages.get(timeout=5) == {"kind": "eof"}
            return result
        yield child, receive, finish
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)
        thread.join(timeout=5)
        child.stdin.close()
        child.stdout.close()
        assert not thread.is_alive()
        assert child.poll() is not None


@pytest.mark.parametrize("identity_profile", ["process_separated"])
@pytest.mark.parametrize("scenario", ["active", "second_custody_status_revoked",
                                      "clock_provider_unavailable", "status_provider_unavailable"])
def test_four_process_measured_rehearsal(provision, caller_separated, tmp_path,
                                         identity_profile, scenario, record_property):
    (raw, pin, repo, materials, originals, args, server, epoch, clock,
     clock_signer, status, status_signer, access, approved, ca) = provision
    tls, clients, manifest, manifest_pin = caller_separated
    expected = _expected_counts(scenario)
    unavailable = _UNAVAILABLE.get(scenario)
    stopped_before_verifier = None
    source = os.environ.get("VERITAS_TRUSTLOG_REHEARSAL_SOURCE_COMMIT")
    sources = _sources(repo, source)
    common = {"plan": raw.decode("ascii"), "plan_sha256": pin, "manifest": manifest.decode("ascii"),
              "manifest_sha256": manifest_pin, "scenario": scenario,
              "repo": str(repo), "expected_source": source}
    policies = {"clock": _public(clock, "public_key"), "status": _public(status, "public_key")}
    launched, ports, results = {}, {}, {}
    with ExitStack() as stack:
        for kind, policy, signer in (("clock", clock, clock_signer), ("status", status, status_signer)):
            material = tls[kind]
            directory = tmp_path / (kind + "-process-session")
            directory.mkdir(mode=0o700)
            settings = dict(expected_sha256=pin, policy=policy, access=material.access,
                            cert_path=material.cert_path, port=0, timeout_ms=5000,
                            max_observations=4, max_connections=4)
            service_pin = service.service_identity(**settings)
            config = common | {"role": kind, "policies": {kind: policies[kind]},
                "signer": signer.private_bytes_raw().hex(), "connections": expected[kind],
                "service": {"cert_path": str(material.cert_path), "key_path": str(material.key_path),
                            "access": asdict(material.access), "port": 0, "timeout_ms": 5000,
                            "max_observations": 4, "max_connections": 4,
                            "expected_service_sha256": service_pin, "session_directory": str(directory)}}
            launched[kind] = stack.enter_context(_launch(kind, config))
            ports[kind] = launched[kind][1]("ready")["port"]
        assert ports["clock"] != ports["status"]

        def caller_config(role):
            endpoints = {}
            for kind in ("clock", "status"):
                endpoint = _t3b_endpoint(kind, tls[kind], clients[kind][role], ports[kind])
                data = asdict(endpoint)
                for key in ("client_cert", "client_key"):
                    data[key] = str(data[key])
                endpoints[kind] = {"endpoint": data, "pin": wire.endpoint_identity(endpoint, pin)}
            return common | {"role": role, "policies": policies, "endpoints": endpoints,
                "anchor": _public(epoch.anchor, "root_public_key"),
                "max_epoch_age_seconds": epoch.max_epoch_age_seconds,
                "scope": _public(args["custody_scope"], "public_key"), "pin": asdict(args["expected_pin"]),
                "directory": str(materials[role]), "witness": args["trusted_witness_key"].hex(),
                "max_snapshot_age_seconds": args["max_snapshot_age_seconds"],
                "max_clock_uncertainty_seconds": args["max_clock_uncertainty_seconds"]}

        launched["custody"] = stack.enter_context(_launch("custody", caller_config("custody") |
            {"cert_path": str(server["cert_path"]), "tls_key_path": str(server["tls_key_path"]),
             "access": asdict(access)}))
        ports["custody"] = launched["custody"][1]("ready")["port"]
        assert len(set(ports.values())) == 3
        launched["verifier"] = stack.enter_context(_launch("verifier", caller_config("verifier") |
            {"port": ports["custody"], "ca": ca, "identity": _identity(approved),
             "max_operation_elapsed_ms": args["max_operation_elapsed_ms"]}))
        launched["verifier"][1]("ready")
        pids = {role: item[0].pid for role, item in launched.items()}
        assert len(set(pids.values())) == 4 and os.getpid() not in pids.values()
        assert all(item[0].poll() is None for item in launched.values())
        if unavailable is not None:
            _write(launched[unavailable][0].stdin, {"kind": "start"})
            results[unavailable] = launched[unavailable][2]()
            assert launched[unavailable][0].returncode == 0
            assert all(launched[role][0].poll() is None for role in _ROLES if role != unavailable)
            stopped_before_verifier = unavailable
        for role in ("clock", "status", "verifier"):
            if role != unavailable:
                _write(launched[role][0].stdin, {"kind": "start"})
        results["verifier"] = launched["verifier"][2]()
        _write(launched["custody"][0].stdin, {"kind": "stop"})
        if unavailable == "clock":
            assert launched["status"][0].poll() is None
            _write(launched["status"][0].stdin, {"kind": "stop"})
        for role in ("custody", "clock", "status"):
            if role != unavailable:
                results[role] = launched[role][2]()
    assert all(item[0].returncode == 0 for item in launched.values())
    assert all(result["source_bindings"] == sources for result in results.values())
    assert _sources(repo, source) == sources
    assert {path: digest(path.read_bytes()) for path in originals} == originals
    verdict = "ACCEPT" if scenario == "active" else "REFUSE"
    assert results["verifier"]["verdict"] == verdict
    assert (results["verifier"]["report"] is None) == (verdict == "REFUSE")
    for kind in ("clock", "status"):
        assert results[kind]["results"] == ["ARTIFACT_SENT"] * expected[kind]
        assert results[kind]["observations"] == expected[kind]
        assert len(list((tmp_path / (kind + "-process-session")).iterdir())) == 1

    # Correlate by exact request hash, in provider admission order.
    transcripts = [x for role in ("custody", "verifier") for x in results[role]["transcripts"]]
    returned = [x for role in ("custody", "verifier") for x in results[role]["returned"]]
    admitted = [x for kind in ("clock", "status") for x in results[kind]["authenticated_requests"]]
    by_request = {digest(x["request"].encode("ascii")): x for x in transcripts}
    assert len(transcripts) == len(returned) == len(admitted) == len(by_request) == sum(expected.values())
    assert set(by_request) == {x["request_sha256"] for x in admitted}
    ordered = [by_request[x["request_sha256"]] for x in admitted]
    assert len({x["request_sha256"] for x in admitted}) == len(admitted)
    for peer, item in zip(admitted, ordered, strict=True):
        request = json.loads(item["request"])
        assert (peer["caller"], peer["client_leaf_sha256"]) == (request["caller"], request["client_leaf_sha256"])
        matches = [x for x in returned if (x["kind"], x["challenge"], x["nonce"], x["artifact_sha256"]) ==
                   (request["kind"], request["challenge"], request["nonce"], item["artifact_sha256"])]
        assert len(matches) == 1 and matches[0]["fixture_caller"] == request["caller"]
    evidence = {"format": "trustlog-t3c-synthetic-transcript/v1", "scenario": scenario,
                "plan": raw.decode("ascii"), "plan_sha256": pin, "manifest": manifest.decode("ascii"),
                "manifest_sha256": manifest_pin,
                "policies": {"clock": _policy_bytes(clock).decode("ascii"),
                             "status": _policy_bytes(status).decode("ascii")},
                "transcripts": ordered, "returned": returned, "source_bindings": sources,
                "authenticated_requests": admitted,
                "authenticated_peers": [[x["caller"], x["client_leaf_sha256"]] for x in admitted],
                "processes": {role: {"pid": pids[role], "exit_code": launched[role][0].returncode,
                                     "source_bindings": results[role]["source_bindings"]}
                              for role in _ROLES},
                "parent_pid": os.getpid(), "ports": ports, "verdict": verdict,
                "provider_results": {kind: results[kind]["results"] for kind in ("clock", "status")},
                "execution_authority": False, "independent_administration_verified": False,
                "same_host_same_user_fixture": True, "input_hashes_unchanged": True}
    if unavailable is None:
        record_property("t3c_synthetic_transcript", preflight.canonical_plan(evidence).decode("ascii"))
    else:
        attempts = results["custody"]["attempts"]
        faults = results["custody"]["transport_faults"]
        assert results["verifier"]["attempts"] == results["verifier"]["transport_faults"] == []
        assert stopped_before_verifier == unavailable
        assert len(faults) == 1
        fault = faults[0]
        assert fault["kind"] == unavailable and fault["caller"] == "custody"
        assert fault["port"] == ports[unavailable] and fault["error"] == "ConnectionRefusedError"
        assert 0 <= fault["elapsed_ns"] <= attempts[-1]["elapsed_ns"]
        assert (fault["challenge"], fault["nonce"]) == (attempts[-1]["challenge"], attempts[-1]["nonce"])
        expected_attempts = [("clock", "ARTIFACT_RETURNED")] if unavailable == "status" else []
        expected_attempts.append((unavailable, "TRANSPORT_UNAVAILABLE"))
        assert [(x["kind"], x["outcome"]) for x in attempts] == expected_attempts
        assert all(x["caller"] == "custody" and x["elapsed_ns"] >= 0 for x in attempts)
        assert len({x["challenge"] for x in attempts}) == len(attempts)
        assert len({x["nonce"] for x in attempts}) == len(attempts)
        assert len(returned) == len(attempts) - 1
        for item, attempt in zip(returned, attempts[:-1], strict=True):
            assert (item["kind"], item["challenge"], item["nonce"]) == (
                attempt["kind"], attempt["challenge"], attempt["nonce"])
        assert fault["request_sha256"] == digest(fault["request"].encode("ascii"))
        assert fault["request_sha256"] not in by_request
        evidence.update(format="trustlog-t3d1-synthetic-transcript/v1",
                        stopped_before_verifier=stopped_before_verifier,
                        attempts=attempts, transport_faults=faults,
                        unaffected_provider_listening_at_start=True,
                        verifier_returned_artifacts=0)
        record_property("t3d1_synthetic_transcript", preflight.canonical_plan(evidence).decode("ascii"))


if __name__ == "__main__":
    try:
        assert len(sys.argv) == 2 and sys.argv[1] in _ROLES
        _worker(sys.argv[1], _read(sys.stdin))
    except Exception as exc:  # synthetic diagnostic only; never print config or keys
        _write(sys.stdout, {"kind": "error", "error": type(exc).__name__})
        sys.exit(2)
