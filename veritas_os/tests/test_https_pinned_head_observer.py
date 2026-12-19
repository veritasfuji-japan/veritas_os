"""Real loopback TLS and pinned-head composition counterexamples."""
from __future__ import annotations

import base64
from contextlib import contextmanager
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import ssl
import subprocess
import threading

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from veritas_os.audit import composed_snapshot_verification as composed
from veritas_os.audit import https_pinned_head_observer as https
from veritas_os.audit.freshness_bound_snapshot import DOMAIN, SnapshotHeadError
from veritas_os.audit.observed_ledger_linkage import SourceObservationError
from veritas_os.audit.trustlog_verify import _compute_full_entry_hash
from veritas_os.logging.encryption import encrypt, generate_key
from veritas_os.security.hash import canonical_json_dumps, sha256_hex, sha256_of_canonical_json


def _raw(value):
    return canonical_json_dumps(value).encode()


@pytest.fixture
def case(tmp_path, monkeypatch):
    monkeypatch.setenv("VERITAS_ENCRYPTION_KEY_PROVIDER", "env")
    monkeypatch.setenv("VERITAS_ENCRYPTION_KEY", generate_key())
    for flag in (
        "VERITAS_TRUSTLOG_VERIFY_MIRROR_REMOTE",
        "VERITAS_TRUSTLOG_VERIFY_MIRROR_S3_STRICT",
        "VERITAS_TRUSTLOG_VERIFY_MIRROR_S3_REQUIRE_LEGAL_HOLD",
    ):
        monkeypatch.setenv(flag, "0")
    custody, witness = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    row = {"request_id": "r-1", "sha256_prev": None, "value": 1}
    row["sha256"] = _compute_full_entry_hash(row, None)
    decision = {"request_id": "r-1"}
    digest = sha256_of_canonical_json(decision)
    entry = {
        "decision_payload": decision, "payload_hash": digest,
        "signature": base64.urlsafe_b64encode(witness.sign(digest.encode())).decode(),
        "previous_hash": None, "full_payload_hash": sha256_of_canonical_json(row),
        "artifact_ref": {
            "artifact_ref": "fixture:1", "artifact_type": "trustlog_full",
            "artifact_storage_backend": "trustlog_full_ledger",
            "artifact_locator": "request_id:r-1",
            "artifact_hash_algorithm": "sha256_canonical_json",
        },
    }
    snapshot = (encrypt(json.dumps(row)) + "\n").encode()
    refs = _raw([entry])
    sp, wp = tmp_path / "snapshot.jsonl", tmp_path / "witness.json"
    sp.write_bytes(snapshot)
    wp.write_bytes(refs)
    payload = {
        "domain": DOMAIN, "deployment_id": "d-1", "ledger_id": "l-1",
        "sequence": 2, "snapshot_sha256": sha256_hex(snapshot),
        "snapshot_bytes": len(snapshot), "row_count": 1,
        "references_sha256": sha256_hex(refs), "reference_count": 1,
        "observed_at": 100, "issued_at": 110, "expires_at": 200,
    }

    def sign(p):
        return _raw({"payload": p, "signature": custody.sign(_raw(p)).hex()})

    receipt = sign(payload)
    config = https.HttpsPinnedHeadObserver(
        hostname="localhost", port=443, ca_pem="fixture",
        trusted_custody_key=custody.public_key().public_bytes_raw(),
        expected_head_sha256=sha256_hex(receipt), expected_sequence=2,
        deployment_id="d-1", ledger_id="l-1",
        observe_utc_interval=lambda: (120, 125),
        max_snapshot_age_seconds=60, max_clock_uncertainty_seconds=5,
    )
    args = {
        "snapshot_path": sp, "witness_json_path": wp,
        "trusted_custody_key": config.trusted_custody_key,
        "trusted_witness_key": witness.public_key().public_bytes_raw(),
        "expected_head_sha256": config.expected_head_sha256,
        "expected_sequence": 2, "deployment_id": "d-1", "ledger_id": "l-1",
        "max_snapshot_age_seconds": 60, "max_clock_uncertainty_seconds": 5,
    }
    return config, receipt, payload, sign, args


def _certs(folder):
    folder.mkdir(parents=True)
    ca, ca_key = folder / "ca.pem", folder / "ca.key"
    cert, key, csr = folder / "server.pem", folder / "server.key", folder / "server.csr"
    ext = folder / "ext.cnf"
    ext.write_text("subjectAltName=DNS:localhost\nextendedKeyUsage=serverAuth\n")
    for command in (
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
         "-keyout", str(ca_key), "-out", str(ca), "-subj", "/CN=Fixture CA"],
        ["openssl", "req", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key),
         "-out", str(csr), "-subj", "/CN=localhost"],
        ["openssl", "x509", "-req", "-days", "1", "-in", str(csr), "-CA", str(ca),
         "-CAkey", str(ca_key), "-CAcreateserial", "-out", str(cert), "-extfile", str(ext)],
    ):
        subprocess.run(command, check=True, capture_output=True)
    return ca.read_text(), cert, key


@pytest.fixture
def tls_material(tmp_path):
    return _certs(tmp_path / "tls")


@contextmanager
def _service(material, bodies, *, status=200, content_type="application/json",
             extra_header=None, length=None):
    ca, cert, key = material
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            body = bodies[min(len(requests) - 1, len(bodies) - 1)]
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body) if length is None else length))
            if extra_header is not None:
                self.send_header(*extra_header)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(cert, key)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port, ca, requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_real_tls_composed_two_observations(case, tls_material):
    config, receipt, _, _, args = case
    with _service(tls_material, [receipt]) as (port, ca, requests):
        times = iter(((120, 125), (126, 130)))
        observer = replace(config, port=port, ca_pem=ca,
                           observe_utc_interval=lambda: next(times))
        report = composed.verify_composed_observed_snapshot(**args, observe_head=observer)
        assert report["bounded_snapshot_checks_ok"]
        assert not report["execution_authority"]
        assert not report["independent_clock_authenticated"]
        assert not report["live_freshness_verified"]
        assert requests == [https.HEAD_PATH, https.HEAD_PATH]


@pytest.mark.parametrize("scenario", ["old", "fork"])
def test_real_tls_changed_head_at_final_observation(case, tls_material, scenario):
    config, receipt, payload, sign, args = case
    mutation = {"sequence": 1} if scenario == "old" else {"observed_at": 101}
    other = sign({**payload, **mutation})
    with _service(tls_material, [receipt, other]) as (port, ca, requests):
        observer = replace(config, port=port, ca_pem=ca)
        with pytest.raises(SourceObservationError, match="head_observation_unavailable"):
            composed.verify_composed_observed_snapshot(**args, observe_head=observer)
        assert requests == [https.HEAD_PATH, https.HEAD_PATH]


@pytest.mark.parametrize("scenario", ["redirect", "type", "encoding", "transfer",
                                     "duplicate_length", "oversized", "truncated"])
def test_real_tls_response_refusal(case, tls_material, scenario):
    config, receipt, _, _, _ = case
    options = {}
    if scenario == "redirect":
        options.update(status=302, extra_header=("Location", "https://not-followed.invalid/"))
    elif scenario == "type":
        options["content_type"] = "text/html"
    elif scenario == "encoding":
        options["extra_header"] = ("Content-Encoding", "gzip")
    elif scenario == "transfer":
        options["extra_header"] = ("Transfer-Encoding", "chunked")
    elif scenario == "duplicate_length":
        options["extra_header"] = ("Content-Length", str(len(receipt)))
    elif scenario == "oversized":
        options["length"] = 9000
    else:
        options["length"] = len(receipt) + 1
    with _service(tls_material, [receipt], **options) as (port, ca, requests):
        with pytest.raises(https.HttpsHeadError):
            replace(config, port=port, ca_pem=ca)()
        assert requests == [https.HEAD_PATH]


def test_real_tls_wrong_ca_and_hostname(case, tls_material, tmp_path):
    config, receipt, _, _, _ = case
    wrong_ca, _, _ = _certs(tmp_path / "wrong")
    with _service(tls_material, [receipt]) as (port, ca, requests):
        for updates in ({"ca_pem": wrong_ca}, {"hostname": "127.0.0.1"}):
            wrong = replace(replace(config, port=port, ca_pem=ca), **updates)
            with pytest.raises(https.HttpsHeadError, match="head_transport_unavailable"):
                wrong()
        assert requests == []


@pytest.mark.parametrize("updates", [
    {"hostname": "https://localhost"}, {"hostname": "bad..host"},
    {"port": True}, {"expected_sequence": 0}, {"expected_head_sha256": ""},
    {"trusted_custody_key": b""}, {"timeout_seconds": float("nan")},
])
def test_invalid_configuration_precedes_network(case, monkeypatch, updates):
    config, *_ = case

    def forbidden(*_args):
        pytest.fail("network called with invalid configuration")

    monkeypatch.setattr(https.HttpsPinnedHeadObserver, "_fetch", forbidden)
    with pytest.raises(https.HttpsHeadError, match="independent_https_configuration_required"):
        replace(config, **updates)()


@pytest.mark.parametrize("scenario,reason", [
    ("pin", "head_pin_mismatch"), ("signature", "signature_invalid"),
    ("scope", "scope_mismatch"), ("sequence", "sequence_mismatch"),
    ("expiry", "head_not_current_at_observation"),
    ("uncertainty", "observation_interval_invalid"),
    ("clock_type", "clock_observation_invalid"),
    ("clock_unavailable", "clock_observation_unavailable"),
    ("elapsed", "head_observation_elapsed_exceeded"),
])
def test_authenticated_boundary_counterexamples(case, monkeypatch, scenario, reason):
    config, receipt, _, _, _ = case
    if scenario == "pin":
        config = replace(config, expected_head_sha256="a" * 64)
    elif scenario == "signature":
        config = replace(config, trusted_custody_key=Ed25519PrivateKey.generate().public_key().public_bytes_raw())
    elif scenario == "scope":
        config = replace(config, ledger_id="other")
    elif scenario == "sequence":
        config = replace(config, expected_sequence=3)
    elif scenario == "expiry":
        config = replace(config, observe_utc_interval=lambda: (195, 200), max_snapshot_age_seconds=200)
    elif scenario == "uncertainty":
        config = replace(config, observe_utc_interval=lambda: (120, 126))
    elif scenario == "clock_type":
        config = replace(config, observe_utc_interval=lambda: [120, 125])
    elif scenario == "clock_unavailable":
        def unavailable():
            raise OSError("clock unavailable")
        config = replace(config, observe_utc_interval=unavailable)
    else:
        values = iter((0.0, 6.0))
        monkeypatch.setattr(https.time, "monotonic", lambda: next(values))
    monkeypatch.setattr(https.HttpsPinnedHeadObserver, "_fetch", lambda _self: receipt)
    with pytest.raises((https.HttpsHeadError, SnapshotHeadError), match=reason):
        config()
