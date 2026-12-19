"""Captured identity bytes reach OpenSSL, not reopened source paths."""
from hashlib import sha256
import os
import ssl

import pytest

from scripts.validation import trustlog_measured_tls_identity_v1 as measured
from scripts.validation import trustlog_cross_host_preflight_v1 as preflight
from scripts.validation import trustlog_rehearsal_provider_service_v1 as service
from scripts.validation import trustlog_rehearsal_provider_transport_v1 as wire
from veritas_os.tests.test_https_pinned_head_observer import tls_material  # noqa: F401
from veritas_os.tests.test_custody_mtls_access import identities  # noqa: F401
from veritas_os.tests.test_trustlog_cross_host_preflight import plan  # noqa: F401
from veritas_os.tests.test_trustlog_rehearsal_provider_service import options, setup, running, bind


def check(expected):
    def require(actual):
        if actual != expected:
            raise preflight.PlanError("certificate_pin_mismatch")
    return require


@pytest.mark.parametrize("fault", ["cert_symlink", "key_symlink", "cert_hardlink",
                                  "key_hardlink", "empty", "oversize", "missing"])
def test_capture_refuses_before_loading(tmp_path, fault):
    cert, key = tmp_path / "cert", tmp_path / "key"
    cert.write_bytes(b"certificate")
    key.write_bytes(b"private")
    target = tmp_path / "other"
    if fault.endswith("symlink") or fault.endswith("hardlink"):
        path = cert if fault.startswith("cert") else key
        path.rename(target)
        if fault.endswith("symlink"):
            path.symlink_to(target)
        else:
            os.link(target, path)
    elif fault == "empty":
        cert.write_bytes(b"")
    elif fault == "oversize":
        key.write_bytes(b"x" * 65537)
    else:
        key.unlink()
    class Never:
        def load_cert_chain(self, *args, **kwargs):
            pytest.fail("TLS loading reached")
    with pytest.raises((OSError, preflight.PlanError)):
        measured.load_measured_identity(Never(), cert, key, check(sha256(b"certificate").hexdigest()))


def test_captured_bytes_survive_original_replacement(tmp_path):
    cert, key = tmp_path / "cert", tmp_path / "key"
    cert.write_bytes(b"certificate")
    key.write_bytes(b"private")
    paths = []
    class Recorder:
        def load_cert_chain(self, c, k, **kwargs):
            paths.extend((c, k))
            assert c.read_bytes() == b"certificate"
            assert k.read_bytes() == b"private"
            assert c != cert and k != key
            assert c.stat().st_mode & 0o777 == 0o600
            assert k.stat().st_mode & 0o777 == 0o600
            assert c.parent.stat().st_mode & 0o777 == 0o700
    def replace_after_check(digest):
        check(sha256(b"certificate").hexdigest())(digest)
        cert.write_bytes(b"substitute")
        key.write_bytes(b"substitute")
    measured.load_measured_identity(Recorder(), cert, key, replace_after_check)
    assert len(paths) == 2 and all(not p.exists() for p in paths)
    assert not paths[0].parent.exists()


def test_cleanup_after_load_failure(tmp_path):
    cert, key = tmp_path / "cert", tmp_path / "key"
    cert.write_bytes(b"certificate")
    key.write_bytes(b"private")
    paths = []
    class Broken:
        def load_cert_chain(self, c, k, **kwargs):
            paths.extend((c, k))
            raise ssl.SSLError("synthetic failure")
    with pytest.raises(ssl.SSLError):
        measured.load_measured_identity(Broken(), cert, key, check(sha256(b"certificate").hexdigest()))
    assert len(paths) == 2 and all(not p.exists() for p in paths)
    assert not paths[0].parent.exists()


def test_real_openssl_key_mismatch(tls_material, identities):
    _, cert, _ = tls_material
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    with pytest.raises(ssl.SSLError):
        measured.load_measured_identity(context, cert, identities[1].key_path,
                                        check(sha256(cert.read_bytes()).hexdigest()))


def test_service_captured_certificate_checked_before_session_claim(plan, tls_material, identities, monkeypatch):
    args = options(plan, tls_material, identities)
    original = measured._capture
    def substitute(path):
        if path == args["cert_path"]:
            return original(identities[1].cert_path)
        return original(path)
    monkeypatch.setattr(measured, "_capture", substitute)
    with pytest.raises(service.ProviderServiceError, match="service_pin_mismatch"):
        with service.open_provider_service(**args):
            pytest.fail("listener reached")
    assert not list(args["session_directory"].iterdir())


def test_client_captured_certificate_checked_before_connection(plan, tls_material, identities, monkeypatch):
    raw, pin, policy, signer = setup(plan, "clock")
    ca, _, _ = tls_material
    _, approved, unlisted, _ = identities
    endpoint = wire.Endpoint("clock", "localhost", 1, ca, sha256(ca.encode()).hexdigest(),
        approved.server_leaf_sha256, approved.cert_path, approved.key_path, 2000)
    callback = bind(raw, pin, policy, endpoint)
    original = measured._capture
    def substitute(path):
        return original(unlisted.cert_path if path == approved.cert_path else path)
    monkeypatch.setattr(measured, "_capture", substitute)
    with pytest.raises(wire.ProviderTransportError, match="endpoint_pin_mismatch"):
        callback("one", "a" * 64)


def test_real_provider_tls_uses_measured_copies(plan, tls_material, identities, monkeypatch):
    raw, pin, policy, signer = setup(plan, "clock")
    original = measured._write_private
    written = []
    def capture(path, data):
        written.append(path)
        original(path, data)
    monkeypatch.setattr(measured, "_write_private", capture)
    with running(raw, pin, policy, signer, lambda: ("2026-01-01T00:00:00Z", 50),
                 tls_material, identities) as (ep, results):
        assert bind(raw, pin, policy, ep)("one", "a" * 64)
    assert results == ["ARTIFACT_SENT"]
    assert len(written) == 4
    assert all(not p.exists() and not p.parent.exists() for p in written)
