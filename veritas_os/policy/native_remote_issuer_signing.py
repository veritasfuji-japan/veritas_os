"""Native v2 signing client and bounded one-shot signing service primitive.

The transport must be deployment-authenticated and bounded. The service's
expected payload digest must be provisioned independently of its requester.
This is not a general-purpose signing oracle or a production network service.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from hmac import compare_digest
from typing import Callable

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from veritas_os.policy.live_adapter_bind_authorization_contracts import (
    LiveAdapterBindAuthorizationError,
)

MAX_SIGNING_PAYLOAD = 1024 * 1024


def _require_payload(payload: bytes) -> None:
    if type(payload) is not bytes or not 0 < len(payload) <= MAX_SIGNING_PAYLOAD:
        raise LiveAdapterBindAuthorizationError("ETR_SIGNING_PAYLOAD_INVALID")


@dataclass(frozen=True)
class RemoteNativeIssuerSigner:
    """BindAuthorizationSigner-compatible client; holds no private key."""

    key_id: str
    identity: str
    role: str
    public_key: bytes
    request_signature: Callable[[bytes], bytes]
    algorithm: str = "Ed25519"

    def sign(self, payload: bytes) -> bytes:
        _require_payload(payload)
        try:
            if type(self.public_key) is not bytes or len(self.public_key) != 32:
                raise ValueError("invalid pinned key")
            signature = self.request_signature(payload)
            if type(signature) is not bytes or len(signature) != 64:
                raise ValueError("invalid response")
            Ed25519PublicKey.from_public_bytes(self.public_key).verify(
                signature, payload,
            )
        except (InvalidSignature, ValueError, TypeError, OSError) as exc:
            raise LiveAdapterBindAuthorizationError(
                "ETR_REMOTE_SIGNATURE_REJECTED"
            ) from exc
        return signature


class OneShotNativeSigningService:
    """Sign at most one independently approved exact byte string.

    Single-threaded disposable service only; no durable replay or concurrency
    guarantee. The trusted supervisor must enforce one request at a time.
    The digest must identify a separately approved native v2 payload.
    """

    def __init__(self, private_key: Ed25519PrivateKey, expected_digest: bytes):
        if type(expected_digest) is not bytes or len(expected_digest) != 32:
            raise LiveAdapterBindAuthorizationError("ETR_SIGNING_APPROVAL_REQUIRED")
        self._private_key = private_key
        self._expected_digest = expected_digest
        self._used = False

    def sign(self, payload: bytes) -> bytes:
        _require_payload(payload)
        if self._used:
            raise LiveAdapterBindAuthorizationError("ETR_SIGNING_ALREADY_USED")
        if not compare_digest(sha256(payload).digest(), self._expected_digest):
            raise LiveAdapterBindAuthorizationError("ETR_SIGNING_PAYLOAD_UNAPPROVED")
        self._used = True
        return self._private_key.sign(payload)
