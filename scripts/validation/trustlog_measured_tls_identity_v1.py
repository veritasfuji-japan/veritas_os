"""Load exactly the measured TLS certificate bytes in a synthetic rehearsal.

Trusted local operator and private temporary directory required. No hostile
same-user/root protection, secure erasure, or whole-runtime attestation.
"""
from __future__ import annotations

from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.validation import trustlog_cross_host_local_measurement_v1 as local
from scripts.validation import trustlog_cross_host_preflight_v1 as preflight


def _capture(path):
    if not isinstance(path, Path) or not path.is_absolute():
        raise preflight.PlanError("tls_identity_path_invalid")
    fd = local._directory(path.parent)
    try:
        _, identity, raw = local._read_at(fd, path.name, local.MAX_PUBLIC_BYTES, keep=True)
        return identity, raw
    finally:
        os.close(fd)


def _write_private(path, raw):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                           os.O_NOFOLLOW, 0o600), "wb") as stream:
        stream.write(raw)


def load_measured_identity(context, cert_path, key_path, require_certificate_digest):
    """Check captured certificate digest before loading that exact copy.

    The supplied check must compare against an independently retained
    configuration pin. The key is bounded and copied, not independently
    pinned: OpenSSL must verify that it matches the certificate. No key
    bytes/digest or private path is emitted. Original files are not opened
    again by OpenSSL. The context is not returned until cleanup succeeds.
    """
    cert_identity, cert = _capture(cert_path)
    key_identity, key = _capture(key_path)
    if cert_identity[:2] == key_identity[:2]:
        raise preflight.PlanError("tls_identity_file_alias")
    require_certificate_digest(sha256(cert).hexdigest())
    with TemporaryDirectory(prefix="veritas-rehearsal-tls-") as directory:
        base = Path(directory)
        cert_copy, key_copy = base / "cert.pem", base / "key.pem"
        _write_private(cert_copy, cert)
        _write_private(key_copy, key)
        context.load_cert_chain(cert_copy, key_copy, password=lambda: b"")
