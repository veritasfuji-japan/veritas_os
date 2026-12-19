"""Explicit operator-owned certificate access policy for TrustLog HTTPS.

Transport authentication only: no evidence validation or execution authority.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import ssl

from veritas_os.audit.freshness_bound_snapshot import _digest
from veritas_os.security.hash import sha256_hex


class CustodyTLSAccessError(ValueError):
    """Certificate access configuration or peer authentication refused."""


@dataclass(frozen=True)
class CustodyClientAccess:
    """Separate client CA and exact allowed leaf certificate DER digests."""

    client_ca_pem: str
    allowed_client_sha256: tuple[str, ...]

    def __post_init__(self) -> None:
        if (
            type(self.client_ca_pem) is not str
            or not 0 < len(self.client_ca_pem) <= 65536
            or type(self.allowed_client_sha256) is not tuple
            or not 1 <= len(self.allowed_client_sha256) <= 64
            or any(not _digest(item) for item in self.allowed_client_sha256)
            or len(set(self.allowed_client_sha256)) != len(self.allowed_client_sha256)
        ):
            raise CustodyTLSAccessError("custody_client_access_invalid")

    def configure(self, context: ssl.SSLContext) -> None:
        """Apply explicit client trust roots; require client authentication."""
        context.load_verify_locations(cadata=self.client_ca_pem)
        context.verify_mode = ssl.CERT_REQUIRED
        context.options |= ssl.OP_NO_TICKET

    def require_peer(self, connection: ssl.SSLSocket) -> None:
        """Require the authenticated peer's exact allowed leaf identity."""
        certificate = connection.getpeercert(binary_form=True)
        if not certificate or sha256_hex(certificate) not in self.allowed_client_sha256:
            raise CustodyTLSAccessError("custody_client_not_allowed")


@dataclass(frozen=True)
class CustodyClientIdentity:
    """Explicit client chain/private-key paths and independent server leaf pin."""

    cert_path: Path
    key_path: Path
    server_leaf_sha256: str

    def __post_init__(self) -> None:
        if (
            not isinstance(self.cert_path, Path) or not self.cert_path.is_absolute()
            or not isinstance(self.key_path, Path) or not self.key_path.is_absolute()
            or self.cert_path == self.key_path or not _digest(self.server_leaf_sha256)
        ):
            raise CustodyTLSAccessError("custody_client_identity_invalid")

    def configure(self, context: ssl.SSLContext) -> None:
        """Load the operator's identity; no ambient client credential fallback."""
        context.load_cert_chain(self.cert_path, self.key_path)

    def require_server(self, connection: ssl.SSLSocket | None) -> None:
        """Check exact leaf after TLS chain/hostname validation and before GET."""
        certificate = connection.getpeercert(binary_form=True) if connection else None
        if not certificate or sha256_hex(certificate) != self.server_leaf_sha256:
            raise CustodyTLSAccessError("custody_server_pin_mismatch")
