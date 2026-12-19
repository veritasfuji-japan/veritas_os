"""Cross-process TrustLog rehearsal; trusted synthetic fixtures, not independent administration."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, replace
import json
import os
from pathlib import Path
from queue import Queue
import subprocess
import sys
from threading import Thread

import pytest

from veritas_os.audit import custody_head_https_service as service
from veritas_os.audit import operational_snapshot_verification as op
from veritas_os.audit.authenticated_epoch_observation import EpochStatusSource
from veritas_os.audit.custody_tls_access import CustodyClientAccess
from veritas_os.audit.durable_head_history import CustodyScope, HistoryPin
from veritas_os.audit.observed_ledger_linkage import SourceObservationError
from veritas_os.audit.operational_epoch_observation import OperationalEpochContext
from veritas_os.audit.signed_clock_observation import SignedClockPolicy
from veritas_os.audit.signed_epoch_status import EpochStatusPolicy
from veritas_os.audit.trust_epoch_pins import TrustEpochAnchor
from veritas_os.security.hash import sha256_hex
from veritas_os.tests.test_authenticated_revocation_enforcement import status_case
from veritas_os.tests.test_custody_head_https_service import settings
from veritas_os.tests.test_custody_mtls_access import identities
from veritas_os.tests.test_epoch_bound_operational_snapshot import epoch_case
from veritas_os.tests.test_https_pinned_head_observer import case as https_case, tls_material
from veritas_os.tests.test_operational_snapshot_verification import profile
from veritas_os.tests.test_signed_clock_observation import sample


def _public_dict(value, key):
    data = asdict(value)
    data[key] = data[key].hex()
    return data


def _read_line(stream, limit):
    line = stream.readline(limit + 1)
    if not line or len(line) > limit or not line.endswith("\n"):
        raise OSError("rehearsal_channel_unavailable")
    return json.loads(line)


def _write_line(stream, message):
    stream.write(json.dumps(message, separators=(",", ":")) + "\n")
    stream.flush()


def _worker():
    # This private inherited-pipe protocol is only a synthetic test fixture.
    # Never accept public input, arbitrary object decoding or production keys.
    config = _read_line(sys.stdin, 131072)
    scope = config["scope"]
    scope["public_key"] = bytes.fromhex(scope["public_key"])
    clock = config["clock"]
    clock["public_key"] = bytes.fromhex(clock["public_key"])
    policy = config["status"]
    policy["public_key"] = bytes.fromhex(policy["public_key"])
    anchor = config["anchor"]
    anchor["root_public_key"] = bytes.fromhex(anchor["root_public_key"])

    def request(kind, challenge, nonce):
        _write_line(sys.stdout, {"kind": kind, "challenge": challenge, "nonce": nonce})
        response = _read_line(sys.stdin, 16384)
        if response.get("ok") is not True:
            raise OSError("rehearsal_provider_unavailable")
        return bytes.fromhex(response["artifact"])

    with service.open_loopback_custody_service(
        history_path=Path(config["history_path"]),
        scope=CustodyScope(**scope),
        expected_head=HistoryPin(**config["pin"]),
        clock_policy=SignedClockPolicy(**clock),
        request_clock_sample=lambda c, n: request("clock", c, n),
        cert_path=Path(config["cert_path"]), tls_key_path=Path(config["tls_key_path"]),
        max_snapshot_age_seconds=60, max_clock_uncertainty_seconds=5,
        epoch_context=OperationalEpochContext(
            Path(config["epoch_source"]), Path(config["epoch_retained"]),
            TrustEpochAnchor(**anchor), 60,
        ),
        status_source=EpochStatusSource(
            EpochStatusPolicy(**policy), lambda c, n: request("status", c, n),
        ),
        trusted_witness_key=bytes.fromhex(config["witness"]),
        client_access=CustodyClientAccess(config["client_ca"], tuple(config["allowed"])),
        max_observations=2, transport_timeout_ms=10000,
    ) as server:
        _write_line(sys.stdout, {"kind": "ready", "pid": os.getpid(), "port": server.server_port})
        server.serve_forever(poll_interval=0.05)


@contextmanager
def _child(config, clock_request, status_request):
    # Fresh interpreter, no fork of the parent's signing closures, no pickle
    # protocol. Only public verification data and synthetic server-key path
    # are passed to the service. Same OS user and host remain in scope.
    env = {"VERITAS_RUNTIME_NAMESPACE": "test", "PYTHONUNBUFFERED": "1"}
    for name in ("PATH", "SYSTEMROOT", "LANG", "LC_ALL"):
        if name in os.environ:
            env[name] = os.environ[name]
    ready = Queue(maxsize=1)
    errors = []
    messages = []
    with subprocess.Popen(
        [sys.executable, "-m", "veritas_os.tests.test_trustlog_cross_process_rehearsal"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, encoding="utf-8", env=env,
    ) as child:
        assert child.stdin is not None and child.stdout is not None

        def relay():
            try:
                first = _read_line(child.stdout, 16384)
                if first.get("kind") != "ready":
                    raise ValueError("unexpected readiness message")
                ready.put_nowait(first)
                while True:
                    line = child.stdout.readline(16385)
                    if not line:
                        return
                    if len(line) > 16384 or not line.endswith("\n"):
                        raise ValueError("invalid provider request")
                    message = json.loads(line)
                    kind = message["kind"]
                    if kind not in ("clock", "status"):
                        raise ValueError("unexpected provider request")
                    if len(messages) >= 4:
                        raise ValueError("provider request budget exhausted")
                    callback = clock_request if kind == "clock" else status_request
                    c, n = message["challenge"], message["nonce"]
                    messages.append((kind, c, n))
                    try:
                        raw = callback(c, n)
                    except OSError:
                        _write_line(child.stdin, {"ok": False})
                    else:
                        _write_line(child.stdin, {"ok": True, "artifact": raw.hex()})
            except (OSError, ValueError, KeyError) as exc:
                errors.append(type(exc).__name__)

        thread = Thread(target=relay, daemon=True)
        try:
            _write_line(child.stdin, config)
            thread.start()
            info = ready.get(timeout=20)
            assert info["pid"] == child.pid != os.getpid()
            yield info, messages
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=5)
            if thread.ident is not None:
                thread.join(timeout=5)
                assert not thread.is_alive()
        assert not errors
        assert child.poll() is not None


def _copy(source, target):
    target.write_bytes(source.read_bytes())
    target.chmod(0o600)
    assert not os.path.samefile(source, target)
    return target


@pytest.mark.parametrize("scenario", ["active", "revoked", "wrong_pin", "unlisted"])
def test_cross_process_operational_rehearsal(
    tmp_path, profile, settings, status_case, identities, scenario, record_property,
):
    args, _, _, _, clock_calls, signed = profile
    context, source, _ = status_case
    server_config, ca, _ = settings
    access, approved, unlisted, _ = identities
    client_status, client_calls = source()
    server_status, server_calls = source("revoked" if scenario == "revoked" else "active")
    folder = tmp_path / "custody-process"
    folder.mkdir(mode=0o700)
    history = _copy(args["history_path"], folder / "history.sqlite")
    epoch_source = _copy(context.source_path, folder / "source.sqlite")
    epoch_retained = _copy(context.retained_path, folder / "retained.sqlite")
    files = [args["snapshot_path"], args["witness_json_path"], args["history_path"],
             context.source_path, context.retained_path, history, epoch_source, epoch_retained]
    before = [sha256_hex(path.read_bytes()) for path in files]
    assert len({(p.stat().st_dev, p.stat().st_ino) for p in files}) == len(files)
    config = {
        "history_path": str(history), "epoch_source": str(epoch_source),
        "epoch_retained": str(epoch_retained),
        "scope": _public_dict(args["custody_scope"], "public_key"),
        "pin": asdict(args["expected_pin"]),
        "clock": _public_dict(args["clock_policy"], "public_key"),
        "status": _public_dict(server_status.policy, "public_key"),
        "anchor": _public_dict(context.anchor, "root_public_key"),
        "witness": args["trusted_witness_key"].hex(),
        "cert_path": str(server_config["cert_path"]),
        "tls_key_path": str(server_config["tls_key_path"]),
        "client_ca": access.client_ca_pem, "allowed": list(access.allowed_client_sha256),
    }
    identity = approved
    if scenario == "wrong_pin":
        identity = replace(approved, server_leaf_sha256="0" * 64)
    elif scenario == "unlisted":
        identity = unlisted
    with _child(config, signed, server_status.request_status) as (info, messages):
        kwargs = args | {
            "port": info["port"], "ca_pem": ca, "epoch_context": context,
            "status_source": client_status, "client_identity": identity,
        }
        if scenario == "active":
            report = op.verify_operational_snapshot(**kwargs)
            assert report["profile"] == op.MTLS_PROFILE
            for field in ("bounded_snapshot_checks_ok", "signed_history_and_https_matched_twice",
                          "exact_epoch_histories_matched_twice", "server_leaf_pin_matched_twice",
                          "fresh_active_status_assertions_matched_twice"):
                assert report[field] is True
            for field in ("independent_administration_verified", "independent_clock_authenticated",
                          "continuous_validity_verified", "mutual_tls_peer_enforcement_verified",
                          "remote_client_access_enforcement_verified", "execution_authority"):
                assert report[field] is False
            assert len(clock_calls) == len(client_calls) == len(server_calls) == 2
            assert report["status_assertion_sha256"] == [sha256_hex(c[2]) for c in client_calls]
        else:
            with pytest.raises(SourceObservationError, match="head_observation_unavailable"):
                op.verify_operational_snapshot(**kwargs)
            expected = 1 if scenario == "revoked" else 0
            assert len(clock_calls) == len(client_calls) == expected
            assert len(server_calls) == (2 if scenario == "revoked" else 0)
        expected_requests = 4 if scenario in ("active", "revoked") else 0
        assert len(messages) == expected_requests
        assert len({(c, n) for _, c, n in messages}) == expected_requests
        assert [kind for kind, _, _ in messages] == ["clock", "status"] * (expected_requests // 2)
        record_property("custody_pid_distinct", True)
        record_property("provider_requests", len(messages))
        record_property("independent_administration_verified", False)
        record_property("execution_authority", False)
    assert [sha256_hex(path.read_bytes()) for path in files] == before
    record_property("eight_distinct_files_unchanged", True)


if __name__ == "__main__":
    _worker()
