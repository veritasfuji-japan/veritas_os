"""ETR-05A: signed issuer trust transitions, without storage or activation.

The current epoch and rotation public key MUST come from independently
protected configuration. This module is a pure verification contract;
it cannot establish freshness, atomicity or independent key custody.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import re

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from veritas_os.security.hash import canonical_json_dumps, sha256_hex


class IssuerTrustEpochError(ValueError):
    """A trust transition is invalid."""


def _digest(value: str) -> bool:
    return type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _epoch(value: int) -> bool:
    return type(value) is int and 1 <= value <= 2**63 - 1


@dataclass(frozen=True)
class IssuerTrustEpoch:
    root_id: str
    epoch: int
    trust_digest: str
    rotation_key_digest: str
    revoked: bool = False
    issuer_key_fingerprints: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if (
            type(self.root_id) is not str
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", self.root_id)
            or not _epoch(self.epoch)
            or not _digest(self.trust_digest)
            or not _digest(self.rotation_key_digest)
            or type(self.revoked) is not bool
            or type(self.issuer_key_fingerprints) is not tuple
            or len(self.issuer_key_fingerprints) > 64
            or any(not _digest(key) for key in self.issuer_key_fingerprints)
            or tuple(sorted(set(self.issuer_key_fingerprints))) != self.issuer_key_fingerprints
        ):
            raise IssuerTrustEpochError("ETR_EPOCH_INVALID")


@dataclass(frozen=True)
class IssuerTrustTransition:
    previous: IssuerTrustEpoch
    successor: IssuerTrustEpoch
    operation: str


def transition_payload(transition: IssuerTrustTransition) -> bytes:
    """Canonical domain-separated bytes; no signature or caller-provided hash."""
    if (
        type(transition) is not IssuerTrustTransition
        or type(transition.previous) is not IssuerTrustEpoch
        or type(transition.successor) is not IssuerTrustEpoch
        or type(transition.operation) is not str
        or transition.operation not in ("ROTATE", "REVOKE")
    ):
        raise IssuerTrustEpochError("ETR_TRANSITION_INVALID")
    data = asdict(transition)
    keyed = bool(transition.previous.issuer_key_fingerprints or transition.successor.issuer_key_fingerprints)
    if not keyed:
        # Historical v1 signatures remain byte-for-byte verifiable.
        del data["previous"]["issuer_key_fingerprints"]
        del data["successor"]["issuer_key_fingerprints"]
    return canonical_json_dumps({
        "domain": "veritas.native-issuer-trust-transition/v2" if keyed else "veritas.native-issuer-trust-transition/v1",
        **data,
    }).encode("utf-8")


def verify_issuer_trust_transition(
    current: IssuerTrustEpoch,
    transition: IssuerTrustTransition,
    signature: bytes,
    *,
    rotation_public_key: bytes,
) -> IssuerTrustEpoch:
    """Verify exactly one successor against the trusted current state.

    Revocation is terminal in this contract. Rotation of the independent
    rotation authority itself requires a different, explicitly trusted process.
    No wall-clock validity or previously retired key history is asserted here.
    """
    if type(current) is not IssuerTrustEpoch:
        raise IssuerTrustEpochError("ETR_CURRENT_REQUIRED")
    payload = transition_payload(transition)
    successor = transition.successor
    if (
        type(rotation_public_key) is not bytes
        or len(rotation_public_key) != 32
        or sha256_hex(rotation_public_key) != current.rotation_key_digest
    ):
        raise IssuerTrustEpochError("ETR_ROTATION_KEY_MISMATCH")
    if transition.previous != current:
        raise IssuerTrustEpochError("ETR_PREVIOUS_MISMATCH")
    if current.revoked:
        raise IssuerTrustEpochError("ETR_ROOT_REVOKED")
    if (
        successor.root_id != current.root_id
        or successor.rotation_key_digest != current.rotation_key_digest
        or successor.epoch != current.epoch + 1
    ):
        raise IssuerTrustEpochError("ETR_SUCCESSOR_MISMATCH")
    if bool(current.issuer_key_fingerprints) != bool(successor.issuer_key_fingerprints):
        raise IssuerTrustEpochError("ETR_KEY_PROFILE_MISMATCH")
    if transition.operation == "REVOKE" and successor.issuer_key_fingerprints != current.issuer_key_fingerprints:
        raise IssuerTrustEpochError("ETR_REVOCATION_INVALID")
    if transition.operation == "ROTATE":
        if successor.revoked or successor.trust_digest == current.trust_digest:
            raise IssuerTrustEpochError("ETR_ROTATION_INVALID")
    elif not successor.revoked or successor.trust_digest != current.trust_digest:
        raise IssuerTrustEpochError("ETR_REVOCATION_INVALID")
    if type(signature) is not bytes or len(signature) != 64:
        raise IssuerTrustEpochError("ETR_TRANSITION_SIGNATURE_INVALID")
    try:
        Ed25519PublicKey.from_public_bytes(rotation_public_key).verify(signature, payload)
    except (ValueError, InvalidSignature):
        raise IssuerTrustEpochError("ETR_TRANSITION_SIGNATURE_INVALID") from None
    return successor
