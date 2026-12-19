"""Load exactly the measured TLS certificate bytes in a synthetic rehearsal.

Trusted local operator and private temporary directory required. No hostile
same-user/root protection, secure erasure, or whole-runtime attestation.
"""
from __future__ import annotations

from hashlib import sha256
import os
import stat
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


def _require_private(path, *, directory=False):
    info = path.lstat()
    expected = 0o700 if directory else 0o600
    kind_ok = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    if (
        not kind_ok or info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) != expected
        or (not directory and info.st_nlink != 1)
    ):
        raise preflight.PlanError("tls_identity_copy_permissions_invalid")


def load_measured_identity(context, cert_path, key_path, require_certificate_digest):
    """Check captured certificate digest before loading that exact copy.

    The supplied check must compare against an independently retained
    configuration pin. The key is bounded and copied, not independently
    pinned: OpenSSL must verify that it matches the certificate. No key
    bytes/digest or private path is emitted. Original files are not opened
    again by OpenSSL. The context is not returned until cleanup succeeds.
    """
    try:
        cert_identity, cert = _capture(cert_path)
        key_identity, key = _capture(key_path)
    except OSError:
        raise preflight.PlanError("tls_identity_capture_unavailable") from None
    if cert_identity[:2] == key_identity[:2]:
        raise preflight.PlanError("tls_identity_file_alias")
    require_certificate_digest(sha256(cert).hexdigest())
    try:
        with TemporaryDirectory(prefix="veritas-rehearsal-tls-") as directory:
            base = Path(directory)
            _require_private(base, directory=True)
            cert_copy, key_copy = base / "cert.pem", base / "key.pem"
            _write_private(cert_copy, cert)
            _require_private(cert_copy)
            _write_private(key_copy, key)
            _require_private(key_copy)
            _require_private(base, directory=True)
            _require_private(cert_copy)
            _require_private(key_copy)
            context.load_cert_chain(cert_copy, key_copy, password=lambda: b"")
        # A returned cleanup routine is not itself evidence of removal.
        try:
            base.lstat()
        except FileNotFoundError:
            pass
        else:
            raise preflight.PlanError("tls_identity_cleanup_incomplete")
    except OSError:
        raise preflight.PlanError("tls_identity_load_or_cleanup_unavailable") from None
