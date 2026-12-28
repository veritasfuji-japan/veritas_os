"""Four fresh Python processes, direct synthetic mTLS, no signing relay.

Trusted same-user fixture only. No process sandbox, independent administration,
live UTC, host attestation, production credential or execution authority.
"""
from contextlib import closing, contextmanager, ExitStack
from dataclasses import asdict, replace
import json
import os
import ssl
import sqlite3
from pathlib import Path
from queue import Queue
import subprocess
import sys
from uuid import uuid4
from threading import Thread
from time import monotonic_ns, sleep

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.validation import trustlog_cross_host_preflight_v1 as preflight
from scripts.validation import trustlog_cross_host_local_measurement_v1 as local
from scripts.validation import trustlog_measured_public_config_v1 as measured
from scripts.validation import trustlog_provider_identity_separation_v1 as separation
from scripts.validation import trustlog_rehearsal_provider_service_v1 as service
from scripts.validation import trustlog_rehearsal_provider_transport_v1 as wire
from veritas_os.audit import signed_epoch_status as native_status
from veritas_os.audit import custody_head_https_service as custody_https
from veritas_os.audit import durable_head_history as native_history
from veritas_os.audit import durable_epoch_store as epoch_store
from veritas_os.audit.trust_epoch_pins import TrustEpochError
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
    digest, _policy_bytes, _t3a_source_bindings, _t3b_endpoint, _t2_reissue,
)

_MODULE = "veritas_os.tests.test_trustlog_four_process_rehearsal"
_PATH = _MODULE.replace(".", "/") + ".py"
_ROLES = ("clock", "status", "custody", "verifier")
_ROOT = Path(__file__).resolve().parents[2]
_LIMIT = 131072
_UNAVAILABLE = {"clock_provider_unavailable": "clock", "status_provider_unavailable": "status"}
_TLS_FAULTS = {"wrong_server_pin", "unlisted_client"}
_IDENTITY_FAULTS = _TLS_FAULTS | {"replayed_status"}
_HISTORY_FAULTS = {"custody_history_rollback", "epoch_history_divergence"}
_TRANSPORT_FAULTS = {"transport_interruption", "slow_response"}


def _expected_counts(scenario):
    if scenario == "clock_provider_unavailable":
        return {"clock": 0, "status": 0}
    if scenario == "status_provider_unavailable":
        return {"clock": 1, "status": 0}
    if scenario in _TLS_FAULTS:
        return {"clock": 0, "status": 0}
    if scenario == "replayed_status":
        return {"clock": 3, "status": 3}
    if scenario in _HISTORY_FAULTS or scenario in _TRANSPORT_FAULTS:
        return {"clock": 3, "status": 2}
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
        generated_faults, admitted_raw = [], []
        original_frame = wire._frame
        original_parse = service._parse_request
        def capture(request, plan, pin, kind, policy, manifest_sha256=None, authenticated_peer=None):
            parsed = original_parse(request, plan, pin, kind, policy,
                                    manifest_sha256, authenticated_peer)
            assert authenticated_peer is not None
            admitted.append({"request_sha256": digest(request), "caller": authenticated_peer[0],
                             "client_leaf_sha256": authenticated_peer[1]})
            admitted_raw.append(request)
            return parsed

        def fault_frame(artifact):
            frame = original_frame(artifact)
            if len(admitted_raw) != 3:
                return frame
            # Only the second custody status observation, after the actual
            # service admitted the caller and generated both signatures.
            request = admitted_raw[-1]
            assert json.loads(request)["caller"] == "custody"
            assert len(calls) == 3 and len(artifact) > 32
            assert json.loads(artifact)["receipt"]["request_sha256"] == digest(request)
            started = monotonic_ns()
            if cfg["scenario"] == "transport_interruption":
                output = frame[:4 + 32]  # preserve the genuine full length header
            else:
                sleep(2.0)  # real delay; original client deadline is 1500 ms
                output = frame
            generated_faults.append({"request": request.decode("ascii"),
                "response": artifact.decode("ascii"), "response_sha256": digest(artifact),
                "declared_size": len(artifact), "frame_to_send_hex": output.hex(),
                "delay_ns": monotonic_ns() - started})
            return output

        service._parse_request = capture
        if cfg["scenario"] in _TRANSPORT_FAULTS and role == "status":
            wire._frame = fault_frame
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
            def open_service():
                return service.open_caller_manifest_provider_service(
                    plan_raw=raw, expected_sha256=pin, policy=policy, signer=signer, observe=observe,
                    manifest_raw=manifest, expected_manifest_sha256=manifest_pin, **settings)

            if cfg.get("expect_session_reuse") is True:
                # Fresh interpreter, same retained directory and exact old
                # configuration. The real startup path must refuse before yield.
                directory = settings["session_directory"]
                before = {p.name: p.read_bytes().decode("ascii") for p in directory.iterdir()}
                emit("ready")
                assert _read(sys.stdin) == {"kind": "start"}
                try:
                    with open_service():
                        raise AssertionError("old session yielded listener")
                except service.ProviderServiceError as exc:
                    assert str(exc) == "provider_session_already_used"
                    error = str(exc)
                after = {p.name: p.read_bytes().decode("ascii") for p in directory.iterdir()}
                assert before == after and len(before) == 1
                assert not calls and not admitted
                finished(error=error, listener_yielded=False, observations=0,
                         authenticated_requests=[], markers_before=before, markers_after=after)
                return

            with open_service() as listener:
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
                    if cfg["scenario"] == "clock_provider_unavailable" or cfg["scenario"] in _TLS_FAULTS:
                        # Idle providers remain listening until the operation ends.
                        assert cfg["connections"] == 0
                        assert _read(sys.stdin) == {"kind": "stop"}
        finally:
            service._parse_request = original_parse
            wire._frame = original_frame
        finished(results=results, authenticated_requests=admitted, observations=len(calls),
                 generated_faults=generated_faults)
        return

    assert role in ("custody", "verifier") and "signer" not in cfg
    assert set(cfg["policies"]) == {"clock", "status"}
    clock = _policy(cfg["policies"]["clock"], SignedClockPolicy)
    status = _policy(cfg["policies"]["status"], EpochStatusPolicy)
    callbacks, transcripts, returned = {}, [], []
    attempts, transport_faults = [], []
    identity_faults, replay_faults, http_reads = [], [], []
    prior_status = []
    history_events = []
    original_read_history = custody_https.read_pinned_head
    original_epoch = custody_https.observe_authenticated_epoch
    original_verify = native_status._verify_assertion
    original_require_server = CustodyClientIdentity.require_server
    original_require_peer = CustodyClientAccess.require_peer
    original_configure = CustodyClientIdentity.configure
    original_read_head = custody_https.read_request_head
    scenario = cfg["scenario"]

    def capture_verify(raw_status, **kwargs):
        try:
            return original_verify(raw_status, **kwargs)
        except native_status.EpochStatusError as exc:
            if scenario == "replayed_status" and role == "custody":
                replay_faults.append({"artifact_sha256": digest(raw_status),
                    "challenge": kwargs["challenge"], "nonce": kwargs["nonce"],
                    "error": str(exc)})
            raise

    def capture_server(identity, conn):
        peer = conn.getpeercert(binary_form=True)
        try:
            return original_require_server(identity, conn)
        except ValueError as exc:
            identity_faults.append({"check": "server_pin", "error": str(exc),
                "expected_sha256": identity.server_leaf_sha256, "peer_der": peer.hex(),
                "peer_sha256": digest(peer)})
            raise

    def capture_peer(access, conn):
        peer = conn.getpeercert(binary_form=True)
        try:
            return original_require_peer(access, conn)
        except ValueError as exc:
            identity_faults.append({"check": "client_allowlist", "error": str(exc),
                "allowed_sha256": list(access.allowed_client_sha256),
                "peer_der": peer.hex(), "peer_sha256": digest(peer)})
            raise

    def configure_unlisted(identity, context):
        # Deliberate test-only fault AFTER measured configuration/staging.
        # No production verifier or server allowlist is replaced.
        alternate = _decode_identity(cfg["fault_identity"])
        assert identity.server_leaf_sha256 == alternate.server_leaf_sha256
        return original_configure(alternate, context)

    def capture_head(*args, **kwargs):
        result = original_read_head(*args, **kwargs)
        if result is not None:
            http_reads.append("HTTP_HEAD_READ")
        return result

    def capture_history(path, **kwargs):
        # First observation is genuine measured input. Only the second
        # read uses the separate, genuine older SQLite export.
        call = len(history_events) + 1
        assert call in (1, 2)
        selected = path if call == 1 else Path(cfg["fault_history_path"])
        event = {"call": call, "check": "custody_history",
                 "measured_sha256": digest(path.read_bytes()),
                 "selected_sha256": digest(selected.read_bytes()),
                 "expected_pin": asdict(kwargs["expected_head"])}
        try:
            receipt = original_read_history(selected, **kwargs)
        except native_history.CustodyHistoryError as exc:
            history_events.append(event | {"result": "REFUSE", "error": str(exc)})
            raise
        history_events.append(event | {"result": "ACCEPT", "receipt_sha256": digest(receipt)})
        return receipt

    def capture_epoch(context, source):
        call = len(history_events) + 1
        assert call in (1, 2)
        selected = context.retained_path if call == 1 else Path(cfg["fault_history_path"])
        event = {"call": call, "check": "epoch_history",
                 "source_sha256": digest(context.source_path.read_bytes()),
                 "measured_sha256": digest(context.retained_path.read_bytes()),
                 "selected_sha256": digest(selected.read_bytes()),
                 "expected_epoch": context.anchor.expected_epoch,
                 "expected_sha256": context.anchor.expected_sha256}
        try:
            records, assertion = original_epoch(replace(context, retained_path=selected), source)
        except TrustEpochError as exc:
            history_events.append(event | {"result": "REFUSE", "error": str(exc)})
            raise
        history_events.append(event | {"result": "ACCEPT", "records_sha256": [digest(x) for x in records],
                                      "status_artifact_sha256": assertion.assertion_sha256})
        return records, assertion

    if scenario == "custody_history_rollback" and role == "custody":
        custody_https.read_pinned_head = capture_history
    if scenario == "epoch_history_divergence" and role == "custody":
        custody_https.observe_authenticated_epoch = capture_epoch
    if scenario == "replayed_status" and role == "custody":
        native_status._verify_assertion = capture_verify
    if scenario == "wrong_server_pin" and role == "verifier":
        CustodyClientIdentity.require_server = capture_server
    if scenario == "unlisted_client":
        if role == "verifier":
            CustodyClientIdentity.configure = configure_unlisted
        else:
            CustodyClientAccess.require_peer = capture_peer
    if scenario in _TLS_FAULTS and role == "custody":
        custody_https.read_request_head = capture_head
    original_request = wire._request
    original_read_exact = wire._read_exact
    original_unwrap = wire._unwrap_agreed_response

    def capture_fault_request(endpoint, data, *args, **kwargs):
        obj = json.loads(data)
        if role != "custody" or endpoint.kind != "status":
            return original_request(endpoint, data, *args, **kwargs)
        reads = []

        class ReadProbe:
            # Observe actual TLS recv bytes, delegating without alteration.
            def __init__(self, conn, chunks):
                self.conn, self.chunks = conn, chunks

            def settimeout(self, value):
                return self.conn.settimeout(value)

            def recv(self, size):
                chunk = self.conn.recv(size)
                self.chunks.append(chunk)
                return chunk

        def traced_read(conn, deadline, size):
            chunks = []
            outcome = "COMPLETE"
            try:
                return original_read_exact(ReadProbe(conn, chunks), deadline, size)
            except (OSError, wire.ProviderTransportError) as exc:
                outcome = type(exc).__name__
                raise
            finally:
                reads.append({"requested_bytes": size, "received_hex": b"".join(chunks).hex(),
                              "outcome": outcome})

        started = monotonic_ns()
        wire._read_exact = traced_read
        try:
            return original_request(endpoint, data, *args, **kwargs)
        except (OSError, wire.ProviderTransportError) as exc:
            transport_faults.append({"kind": endpoint.kind, "caller": role,
                "port": endpoint.port, "request": data.decode("ascii"),
                "request_sha256": digest(data), "challenge": obj["challenge"], "nonce": obj["nonce"],
                "timeout_ms": endpoint.timeout_ms, "elapsed_ns": monotonic_ns() - started,
                "error": type(exc).__name__, "reason": str(exc) if isinstance(exc, wire.ProviderTransportError) else
                    "socket_or_absolute_deadline_timeout" if isinstance(exc, TimeoutError) else "other_os_error",
                "reads": reads})
            raise
        finally:
            wire._read_exact = original_read_exact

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
    elif cfg["scenario"] in _TRANSPORT_FAULTS:
        wire._request = capture_fault_request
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
                    if scenario == "transport_interruption":
                        assert str(exc) == "provider_frame_incomplete"
                        outcome = "FRAME_INCOMPLETE"
                    else:
                        assert str(exc) == "provider_transport_unavailable"
                        outcome = "TRANSPORT_UNAVAILABLE"
                    raise
                finally:
                    if cfg["scenario"] in _UNAVAILABLE or scenario in _TRANSPORT_FAULTS:
                        attempts.append({"kind": kind, "caller": role, "challenge": challenge,
                                         "nonce": nonce, "outcome": outcome,
                                         "elapsed_ns": monotonic_ns() - started})
                returned.append({"kind": kind, "challenge": challenge, "nonce": nonce,
                                 "artifact_sha256": digest(artifact), "fixture_caller": role})
                if scenario == "replayed_status" and role == "custody" and kind == "status":
                    if not prior_status:
                        prior_status.append(artifact)
                    else:
                        # Actual new wire receipt verified; deliberately replay
                        # the earlier native bytes at the observer callback seam.
                        assert len(prior_status) == 1 and prior_status[0] != artifact
                        replay_faults.append({"replayed_sha256": digest(prior_status[0]),
                            "fresh_transport_sha256": digest(artifact),
                            "challenge": challenge, "nonce": nonce})
                        return prior_status[0]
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
                if scenario == "wrong_server_pin":
                    # A real alternate leaf, same trusted CA and key, loaded
                    # into the already measured synthetic server's TLS context.
                    # Original staged files and pins are left unchanged.
                    listener._tls.load_cert_chain(Path(cfg["fault_server_cert"]), config["tls_key_path"])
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
                     attempts=attempts, transport_faults=transport_faults,
                         identity_faults=identity_faults, replay_faults=replay_faults, http_reads=http_reads,
                         history_events=history_events)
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
                         attempts=attempts, transport_faults=transport_faults,
                         identity_faults=identity_faults, replay_faults=replay_faults, http_reads=http_reads,
                         history_events=history_events)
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
                         attempts=attempts, transport_faults=transport_faults,
                         identity_faults=identity_faults, replay_faults=replay_faults, http_reads=http_reads,
                         history_events=history_events)
    finally:
        wire._unwrap_agreed_response = original_unwrap
        wire._request = original_request
        wire._read_exact = original_read_exact
        native_status._verify_assertion = original_verify
        CustodyClientIdentity.require_server = original_require_server
        CustodyClientAccess.require_peer = original_require_peer
        CustodyClientIdentity.configure = original_configure
        custody_https.read_request_head = original_read_head
        custody_https.read_pinned_head = original_read_history
        custody_https.observe_authenticated_epoch = original_epoch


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
                                      "clock_provider_unavailable", "status_provider_unavailable",
                                      "replayed_status", "wrong_server_pin", "unlisted_client",
                                      "custody_history_rollback", "epoch_history_divergence",
                                      "transport_interruption", "slow_response"])
def test_four_process_measured_rehearsal(provision, caller_separated, tmp_path, identities, profile,
                                         identity_profile, scenario, record_property):
    _run_four_process(provision, caller_separated, tmp_path, identities, profile,
                      identity_profile, scenario, record_property)


def _run_four_process(provision, caller_separated, tmp_path, identities, profile,
                      identity_profile, scenario, record_property, *, recovery_state=None,
                      reuse_session_directories=False):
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
    custody_fault, verifier_fault, fault_public = {}, {}, {}
    if scenario == "wrong_server_pin":
        origin = server["cert_path"]
        alternate = _t2_reissue(origin, origin.parent, tmp_path / "alternate-server.pem", "server")
        old, new = separation._cert(origin.read_bytes()), separation._cert(alternate.read_bytes())
        assert old["der_sha256"] != new["der_sha256"] and old["spki_sha256"] == new["spki_sha256"]
        custody_fault = {"fault_server_cert": str(alternate)}
        fault_public = {"original_pem": origin.read_text(), "alternate_pem": alternate.read_text(),
                        "ca_pem": ca}
    elif scenario == "unlisted_client":
        unlisted = identities[2]
        assert digest(ssl.PEM_cert_to_DER_cert(unlisted.cert_path.read_text())) not in access.allowed_client_sha256
        verifier_fault = {"fault_identity": _identity(unlisted)}
        fault_public = {"original_pem": approved.cert_path.read_text(),
                        "alternate_pem": unlisted.cert_path.read_text(), "ca_pem": access.client_ca_pem}
    elif scenario == "custody_history_rollback":
        alternate = tmp_path / "t3d3-older-history.sqlite"
        alternate.write_bytes(profile[3])
        alternate.chmod(0o400)
        def history_rows(path):
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                pin_value, _, _ = native_history._history(db, args["custody_scope"])
                rows = [{"receipt": receipt.decode("ascii"), "transition": transition.decode("ascii")}
                        for receipt, transition in db.execute(
                            "SELECT receipt, transition FROM history ORDER BY sequence")]
            return asdict(pin_value), rows
        current_pin, current_rows = history_rows(materials["custody"] / "input-custody_history")
        old_pin, old_rows = history_rows(alternate)
        assert current_pin == asdict(args["expected_pin"])
        assert old_pin["sequence"] == 1 and current_pin["sequence"] == 2
        assert old_rows == current_rows[:1]
        fault_public = {"current_pin": current_pin, "alternate_pin": old_pin,
                        "current_rows": current_rows, "alternate_rows": old_rows,
                        "custody_public_key": args["custody_scope"].public_key.hex(),
                        "alternate_sha256": digest(alternate.read_bytes())}
        custody_fault = {"fault_history_path": str(alternate)}
    elif scenario == "epoch_history_divergence":
        alternate = tmp_path / "t3d3-epoch-alternate.sqlite"
        def epoch_rows(path):
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                return tuple(x[0] for x in db.execute("SELECT record FROM epoch_records ORDER BY epoch"))
        current_records = epoch_rows(epoch.source_path)
        other_records = epoch_rows(alternate)
        assert len(current_records) == len(other_records) == 2
        assert current_records[0] == other_records[0] and current_records[1] != other_records[1]
        other_anchor = replace(epoch.anchor, expected_sha256=digest(other_records[-1]))
        for path, anchor, records in ((epoch.source_path, epoch.anchor, current_records),
                                      (alternate, other_anchor, other_records)):
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                assert epoch_store._records(db, anchor) == records
        fault_public = {"current_records": [x.decode("ascii") for x in current_records],
                        "alternate_records": [x.decode("ascii") for x in other_records],
                        "root_public_key": epoch.anchor.root_public_key.hex(),
                        "alternate_sha256": digest(alternate.read_bytes())}
        custody_fault = {"fault_history_path": str(alternate)}
    with ExitStack() as stack:
        for kind, policy, signer in (("clock", clock, clock_signer), ("status", status, status_signer)):
            material = tls[kind]
            directory = tmp_path / (kind + "-process-session")
            if reuse_session_directories:
                assert recovery_state is not None and directory.is_dir()
                assert _markers(directory) == recovery_state["old_markers"][kind]
            else:
                directory.mkdir(mode=0o700)
            settings = dict(expected_sha256=pin, policy=policy, access=material.access,
                            cert_path=material.cert_path, port=0, timeout_ms=5000,
                            max_observations=4, max_connections=4)
            service_pin = service.service_identity(**settings)
            config = common | {"role": kind, "policies": {kind: policies[kind]},
                "signer": signer.private_bytes_raw().hex(),
                "connections": expected[kind] + int(scenario in _TRANSPORT_FAULTS and kind == "status"),
                "service": {"cert_path": str(material.cert_path), "key_path": str(material.key_path),
                            "access": asdict(material.access), "port": 0, "timeout_ms": 5000,
                            "max_observations": 4, "max_connections": 4,
                            "expected_service_sha256": service_pin, "session_directory": str(directory)}}
            if recovery_state is not None and not reuse_session_directories:
                # Never serialize this private configuration into evidence.
                recovery_state["old_configs"][kind] = config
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
             "access": asdict(access)} | custody_fault))
        ports["custody"] = launched["custody"][1]("ready")["port"]
        assert len(set(ports.values())) == 3
        launched["verifier"] = stack.enter_context(_launch("verifier", caller_config("verifier") |
            {"port": ports["custody"], "ca": ca, "identity": _identity(approved),
             "max_operation_elapsed_ms": args["max_operation_elapsed_ms"]} | verifier_fault))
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
        idle = ("clock", "status") if scenario in _TLS_FAULTS else ("status",) if unavailable == "clock" else ()
        for kind in idle:
            assert launched[kind][0].poll() is None
            _write(launched[kind][0].stdin, {"kind": "stop"})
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
        fault_connection = scenario in _TRANSPORT_FAULTS and kind == "status"
        if fault_connection:
            assert results[kind]["results"][:2] == ["ARTIFACT_SENT"] * 2
            assert len(results[kind]["results"]) == 3
            assert results[kind]["results"][2] in ("ARTIFACT_SENT", "DELIVERY_UNKNOWN")
        else:
            assert results[kind]["results"] == ["ARTIFACT_SENT"] * expected[kind]
        assert results[kind]["observations"] == expected[kind] + int(fault_connection)
        marker_rows = _markers(tmp_path / (kind + "-process-session"))
        assert len(marker_rows) == (2 if reuse_session_directories else 1)
        if recovery_state is not None:
            if reuse_session_directories:
                old = recovery_state["old_markers"][kind]
                assert all(marker_rows[name] == value for name, value in old.items())
                recovery_state["new_markers"][kind] = marker_rows
            else:
                recovery_state["old_markers"][kind] = marker_rows

    # Correlate by exact request hash, in provider admission order.
    transcripts = [x for role in ("custody", "verifier") for x in results[role]["transcripts"]]
    returned = [x for role in ("custody", "verifier") for x in results[role]["returned"]]
    admitted = [x for kind in ("clock", "status") for x in results[kind]["authenticated_requests"]]
    fault_admission = None
    generated_fault = None
    if scenario in _TRANSPORT_FAULTS:
        assert results["clock"]["generated_faults"] == []
        assert len(results["status"]["generated_faults"]) == 1
        generated_fault = results["status"]["generated_faults"][0]
        fault_admission = admitted.pop()
        assert fault_admission["request_sha256"] == digest(generated_fault["request"].encode("ascii"))
        assert fault_admission["caller"] == "custody"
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
    if scenario in _TRANSPORT_FAULTS:
        assert preflight.SCENARIOS[scenario] == verdict == "REFUSE"
        assert len(results["custody"]["transport_faults"]) == 1
        assert results["verifier"]["transport_faults"] == []
        fault = results["custody"]["transport_faults"][0]
        assert fault["request"] == generated_fault["request"]
        assert fault["request_sha256"] == fault_admission["request_sha256"]
        req = json.loads(fault["request"])
        assert req["caller"] == fault_admission["caller"] == "custody"
        assert req["client_leaf_sha256"] == fault_admission["client_leaf_sha256"]
        assert fault["kind"] == "status" and fault["port"] == ports["status"]
        assert fault["timeout_ms"] == 1500
        assert fault["request_sha256"] not in by_request
        assert generated_fault["response_sha256"] == digest(generated_fault["response"].encode("ascii"))
        frame = bytes.fromhex(generated_fault["frame_to_send_hex"])
        response = generated_fault["response"].encode("ascii")
        assert int.from_bytes(frame[:4], "big") == generated_fault["declared_size"] == len(response)
        attempts = results["custody"]["attempts"]
        assert [(x["kind"], x["outcome"]) for x in attempts[:3]] == [
            ("clock", "ARTIFACT_RETURNED"), ("status", "ARTIFACT_RETURNED"), ("clock", "ARTIFACT_RETURNED")]
        assert len(attempts) == 4 and attempts[-1]["kind"] == "status"
        assert (attempts[-1]["challenge"], attempts[-1]["nonce"]) == (req["challenge"], req["nonce"])
        assert 0 <= fault["elapsed_ns"] <= attempts[-1]["elapsed_ns"]
        assert len({x["challenge"] for x in returned} | {req["challenge"]}) == 6
        assert len({x["nonce"] for x in returned} | {req["nonce"]}) == 6
        if scenario == "transport_interruption":
            assert frame == len(response).to_bytes(4, "big") + response[:32]
            assert fault["error"] == "ProviderTransportError" and fault["reason"] == "provider_frame_incomplete"
            assert fault["reads"] == [
                {"requested_bytes": 4, "received_hex": frame[:4].hex(), "outcome": "COMPLETE"},
                {"requested_bytes": len(response), "received_hex": response[:32].hex(),
                 "outcome": "ProviderTransportError"}]
            assert attempts[-1]["outcome"] == "FRAME_INCOMPLETE"
        else:
            assert frame == len(response).to_bytes(4, "big") + response
            assert generated_fault["delay_ns"] >= 2_000_000_000
            assert fault["error"] == "TimeoutError" and fault["reason"] == "socket_or_absolute_deadline_timeout"
            assert fault["elapsed_ns"] >= 1_490_000_000  # 10ms observation tolerance only
            assert fault["reads"] == [{"requested_bytes": 4, "received_hex": "", "outcome": "TimeoutError"}]
            assert attempts[-1]["outcome"] == "TRANSPORT_UNAVAILABLE"
        assert [(x["kind"], x["outcome"]) for x in results["verifier"]["attempts"]] == [
            ("clock", "ARTIFACT_RETURNED"), ("status", "ARTIFACT_RETURNED")]
        evidence.update(format="trustlog-t3d4-synthetic-transcript/v1",
                        generated_fault=generated_fault, fault_admission=fault_admission,
                        transport_fault=fault, custody_attempts=attempts,
                        failed_response_accepted=False)
        record_property("t3d4_synthetic_transcript", preflight.canonical_plan(evidence).decode("ascii"))
    elif scenario in _HISTORY_FAULTS:
        assert preflight.SCENARIOS[scenario] == verdict == "REFUSE"
        assert results["verifier"]["history_events"] == []
        events = results["custody"]["history_events"]
        assert len(events) == 2
        first, second = events
        assert (first["call"], first["result"], second["call"], second["result"]) == (1, "ACCEPT", 2, "REFUSE")
        plan_obj = json.loads(raw)
        input_name = "custody_history" if scenario == "custody_history_rollback" else "custody_epoch_retained"
        assert first["measured_sha256"] == second["measured_sha256"] == plan_obj["input_sha256"][input_name]
        assert first["selected_sha256"] == first["measured_sha256"]
        assert second["selected_sha256"] == fault_public["alternate_sha256"] != first["selected_sha256"]
        assert digest(Path(custody_fault["fault_history_path"]).read_bytes()) == fault_public["alternate_sha256"]
        if scenario == "custody_history_rollback":
            assert first["check"] == second["check"] == "custody_history"
            assert first["expected_pin"] == second["expected_pin"] == fault_public["current_pin"]
            assert first["receipt_sha256"] == plan_obj["pins"]["receipt_sha256"]
            assert second["error"] == "current_pin_mismatch"
        else:
            assert first["check"] == second["check"] == "epoch_history"
            assert first["source_sha256"] == second["source_sha256"] == plan_obj["input_sha256"]["custody_epoch_source"]
            assert first["expected_epoch"] == second["expected_epoch"] == plan_obj["epoch"] == 2
            assert first["expected_sha256"] == second["expected_sha256"] == plan_obj["pins"]["epoch_sha256"]
            assert first["records_sha256"] == [plan_obj["pins"]["genesis_sha256"], plan_obj["pins"]["epoch_sha256"]]
            assert first["status_artifact_sha256"] == next(x["artifact_sha256"] for x in returned
                if x["kind"] == "status" and x["fixture_caller"] == "custody")
            assert second["error"] == "trust_epoch_current_pin_mismatch"
        assert [(x["kind"], x["fixture_caller"]) for x in results["custody"]["returned"]] == [
            ("clock", "custody"), ("status", "custody"), ("clock", "custody")]
        assert [(x["kind"], x["fixture_caller"]) for x in results["verifier"]["returned"]] == [
            ("clock", "verifier"), ("status", "verifier")]
        evidence.update(format="trustlog-t3d3-synthetic-transcript/v1",
                        history_events=events, fault_public=fault_public)
        record_property("t3d3_synthetic_transcript", preflight.canonical_plan(evidence).decode("ascii"))
    elif scenario in _IDENTITY_FAULTS:
        evidence.update(format="trustlog-t3d2-synthetic-transcript/v1")
        assert preflight.SCENARIOS[scenario] == verdict == "REFUSE"
        if scenario == "replayed_status":
            assert results["verifier"]["replay_faults"] == []
            replay = results["custody"]["replay_faults"]
            assert len(replay) == 2
            injected, rejection = replay
            custody_status = [x for x in returned if x["kind"] == "status" and x["fixture_caller"] == "custody"]
            assert len(custody_status) == 2
            assert injected == {"replayed_sha256": custody_status[0]["artifact_sha256"],
                                "fresh_transport_sha256": custody_status[1]["artifact_sha256"],
                                "challenge": custody_status[1]["challenge"], "nonce": custody_status[1]["nonce"]}
            assert rejection == {"artifact_sha256": injected["replayed_sha256"],
                                 "challenge": injected["challenge"], "nonce": injected["nonce"],
                                 "error": "epoch_status_binding_mismatch"}
            assert custody_status[0]["challenge"] != injected["challenge"]
            assert custody_status[0]["nonce"] != injected["nonce"]
            evidence.update(replay_faults=replay, fault_public={})
        else:
            assert results["custody"]["http_reads"] == []
            assert not transcripts and not returned and not admitted
            if scenario == "wrong_server_pin":
                faults = results["verifier"]["identity_faults"]
                assert results["custody"]["identity_faults"] == []
                assert len(faults) == 1
                fault = faults[0]
                assert fault["check"] == "server_pin" and fault["error"] == "custody_server_pin_mismatch"
                assert fault["expected_sha256"] == json.loads(raw)["pins"]["server_leaf_sha256"]
            else:
                faults = results["custody"]["identity_faults"]
                assert results["verifier"]["identity_faults"] == []
                assert len(faults) == 1
                fault = faults[0]
                assert fault["check"] == "client_allowlist" and fault["error"] == "custody_client_not_allowed"
                assert fault["allowed_sha256"] == [json.loads(raw)["pins"]["client_leaf_sha256"]]
            assert bytes.fromhex(fault["peer_der"]) == ssl.PEM_cert_to_DER_cert(fault_public["alternate_pem"])
            assert digest(bytes.fromhex(fault["peer_der"])) == fault["peer_sha256"]
            evidence.update(identity_faults=faults, fault_public=fault_public, custody_http_heads_read=0)
        record_property("t3d2_synthetic_transcript", preflight.canonical_plan(evidence).decode("ascii"))
    elif unavailable is None:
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



def _markers(directory):
    result = {}
    for path in directory.iterdir():
        assert path.is_file() and not path.is_symlink() and path.name.endswith(".used")
        data = path.read_bytes()
        assert len(data) <= 4096
        obj = json.loads(data)
        assert preflight.canonical_plan(obj) == data
        result[path.name] = data.decode("ascii")
    return result


@pytest.mark.parametrize("identity_profile", ["process_separated"])
def test_four_process_fresh_session_after_recovery(provision, caller_separated, tmp_path,
                                                    identities, profile, identity_profile, record_property):
    # Same input exports, keys, pins, TLS identities and retained session
    # directories. Only new session ID and dependent plan/manifest digests.
    state = {"old_configs": {}, "old_markers": {}, "new_markers": {}}
    captured = {}
    def retain(phase):
        def capture(name, value):
            assert phase not in captured
            captured[phase] = json.loads(value)
            assert preflight.canonical_plan(captured[phase]).decode("ascii") == value
        return capture

    old_raw, old_pin = provision[:2]
    tls, clients, old_manifest, old_manifest_pin = caller_separated
    _run_four_process(provision, caller_separated, tmp_path, identities, profile, identity_profile,
                      "transport_interruption", retain("failed"), recovery_state=state)
    failed = captured["failed"]
    assert failed["verdict"] == "REFUSE" and failed["failed_response_accepted"] is False
    restart = {}
    for kind in ("clock", "status"):
        config = state["old_configs"][kind] | {"expect_session_reuse": True}
        with _launch(kind, config) as (child, receive, finish):
            receive("ready")
            _write(child.stdin, {"kind": "start"})
            result = finish()
        assert result["error"] == "provider_session_already_used"
        assert result["markers_before"] == result["markers_after"] == state["old_markers"][kind]
        assert result["source_bindings"] == failed["source_bindings"]
        assert result["listener_yielded"] is False and result["observations"] == 0
        assert result["authenticated_requests"] == []
        assert child.returncode == 0
        restart[kind] = result | {"exit_code": child.returncode}
    state["old_configs"].clear()

    new_plan = json.loads(old_raw)
    new_plan["session_id"] = "recovery-" + uuid4().hex
    assert new_plan["session_id"] != json.loads(old_raw)["session_id"]
    new_raw = preflight.canonical_plan(new_plan)
    new_pin = digest(new_raw)
    preflight.validate_plan(new_raw, new_pin)
    manifest_obj = json.loads(old_manifest)
    manifest_obj["plan_sha256"] = new_pin
    new_manifest = preflight.canonical_plan(manifest_obj)
    new_manifest_pin = digest(new_manifest)
    separation.validate_caller_manifest(new_raw, new_pin, new_manifest, new_manifest_pin)
    _run_four_process((new_raw, new_pin, *provision[2:]),
                      (tls, clients, new_manifest, new_manifest_pin), tmp_path, identities, profile,
                      identity_profile, "active", retain("fresh"), recovery_state=state,
                      reuse_session_directories=True)
    fresh = captured["fresh"]
    assert fresh["verdict"] == "ACCEPT"
    assert failed["source_bindings"] == fresh["source_bindings"]
    old_requests = [json.loads(x["request"]) for x in failed["transcripts"]]
    old_requests.append(json.loads(failed["generated_fault"]["request"]))
    fresh_requests = [json.loads(x["request"]) for x in fresh["transcripts"]]
    for name in ("challenge", "nonce"):
        assert len({x[name] for x in old_requests + fresh_requests}) == 14
    assert not ({x["artifact_sha256"] for x in failed["returned"]} |
                {digest(json.loads(failed["generated_fault"]["response"])["artifact"].encode("ascii"))}
                ) & {x["artifact_sha256"] for x in fresh["returned"]}
    prior = failed["generated_fault"]
    old_request = prior["request"].encode("ascii")
    old_response = prior["response"].encode("ascii")
    current = [x for x in fresh["transcripts"] if json.loads(x["request"])["kind"] == "status"
               and json.loads(x["request"])["caller"] == "custody"][-1]
    current_request = current["request"].encode("ascii")
    status = provision[10]
    roles = separation.validate_caller_manifest(new_raw, new_pin, new_manifest, new_manifest_pin)
    peer = ("custody", separation.caller_leaf(roles["status"], "custody")["der_sha256"])
    # Exact old request and old receipt cannot be carried into the fresh session.
    # These two additional controls are local contract invocations, not wire attempts.
    with pytest.raises(service.ProviderServiceError, match="^provider_request_binding_mismatch$"):
        service._parse_request(old_request, new_plan, new_pin, "status", status, new_manifest_pin, peer)
    with pytest.raises(wire.ProviderTransportError, match="^provider_manifest_receipt_invalid$"):
        wire._unwrap_agreed_response(old_response, current_request, new_manifest_pin, status)
    assert wire._unwrap_agreed_response(current["response"].encode("ascii"), current_request,
                                       new_manifest_pin, status)
    evidence = {"format": "trustlog-t3d5-synthetic-transcript/v1",
                "scenario": "fresh_session_after_recovery", "failed": failed, "fresh": fresh,
                "old_markers": state["old_markers"], "new_markers": state["new_markers"],
                "restart_refusals": restart,
                "cross_session_controls": {"old_request_sha256": digest(old_request),
                    "old_response_sha256": digest(old_response), "fresh_request_sha256": digest(current_request),
                    "request_error": "provider_request_binding_mismatch",
                    "receipt_error": "provider_manifest_receipt_invalid",
                    "local_contract_checks_only": True},
                "execution_authority": False, "independent_administration_verified": False,
                "same_host_same_user_fixture": True}
    record_property("t3d5_synthetic_transcript", preflight.canonical_plan(evidence).decode("ascii"))


if __name__ == "__main__":
    try:
        assert len(sys.argv) == 2 and sys.argv[1] in _ROLES
        _worker(sys.argv[1], _read(sys.stdin))
    except Exception as exc:  # synthetic diagnostic only; never print config or keys
        _write(sys.stdout, {"kind": "error", "error": type(exc).__name__})
        sys.exit(2)
