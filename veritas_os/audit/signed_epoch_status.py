"""Challenge-bound signed current-epoch assertions for TrustLog.

A separately pinned provider asserts its current state after a fresh
challenge. No provider enrollment, automatic pin advancement, clock
replacement, activation or execution authority is introduced.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import re
import secrets
from threading import Lock
from time import monotonic_ns
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from veritas_os.audit.freshness_bound_snapshot import _bytes, _identifier, _number, _parse
from veritas_os.audit.trust_epoch_pins import (
    MAX_EPOCHS,
    TrustEpochAnchor,
    _decode,
    _validate_pinned_epoch_history,
)
from veritas_os.security.hash import sha256_hex

STATUS_DOMAIN = "veritas.trustlog.signed-current-epoch-status/v1"
MAX_STATUS_BYTES = 4096
_SIGNATURE = re.compile(r"[0-9a-f]{128}")
_FIELDS = frozenset({
    "domain", "provider_id", "policy_sha256", "deployment_id", "ledger_id",
    "root_key_sha256", "genesis_sha256", "epoch", "epoch_sha256",
    "status", "challenge_id", "challenge_nonce_hash",
})


class EpochStatusError(ValueError):
    """No usable current-epoch assertion can be returned."""


@dataclass(frozen=True)
class EpochStatusPolicy:
    """Operator-pinned status signer and independent elapsed limit."""

    provider_id: str
    public_key: bytes
    max_elapsed_ms: int

    def __post_init__(self) -> None:
        if (
            not _identifier(self.provider_id)
            or type(self.public_key) is not bytes or len(self.public_key) != 32
            or not _number(self.max_elapsed_ms, 1, 10_000)
        ):
            raise EpochStatusError("epoch_status_policy_invalid")

    def identity(self) -> str:
        """Canonical identity of the independently supplied status policy."""
        return sha256_hex(_bytes({
            "domain": STATUS_DOMAIN, "provider_id": self.provider_id,
            "public_key": self.public_key.hex(), "max_elapsed_ms": self.max_elapsed_ms,
        }))


@dataclass(frozen=True)
class EpochStatusObservation:
    """Audit output only; not a portable runtime seal or current-state lease."""

    policy_sha256: str
    assertion_sha256: str
    epoch: int
    epoch_sha256: str
    elapsed_ns: int
    provider_assertion_authenticated: bool = True
    independent_administration_verified: bool = False
    continuous_validity_verified: bool = False
    execution_authority: bool = False


def _verify_assertion(
    raw: bytes, *, policy: EpochStatusPolicy, anchor: TrustEpochAnchor,
    challenge: str, nonce: str,
) -> dict[str, Any]:
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_STATUS_BYTES:
        raise EpochStatusError("epoch_status_artifact_invalid")
    try:
        envelope = _parse(raw)
        if type(envelope) is not dict or set(envelope) != {"payload", "signature"}:
            raise ValueError("envelope")
        payload, signature = envelope["payload"], envelope["signature"]
        if (
            type(payload) is not dict or set(payload) != _FIELDS
            or type(signature) is not str or not _SIGNATURE.fullmatch(signature)
            or _bytes(envelope) != raw
        ):
            raise ValueError("shape")
        Ed25519PublicKey.from_public_bytes(policy.public_key).verify(
            bytes.fromhex(signature), _bytes(payload),
        )
    except (InvalidSignature, ValueError, TypeError, KeyError, OverflowError, RecursionError):
        raise EpochStatusError("epoch_status_artifact_invalid") from None
    if (
        payload["domain"] != STATUS_DOMAIN
        or payload["provider_id"] != policy.provider_id
        or payload["policy_sha256"] != policy.identity()
        or payload["deployment_id"] != anchor.deployment_id
        or payload["ledger_id"] != anchor.ledger_id
        or payload["root_key_sha256"] != sha256_hex(anchor.root_public_key)
        or payload["genesis_sha256"] != anchor.genesis_sha256
        or payload["challenge_id"] != challenge
        or payload["challenge_nonce_hash"] != sha256_hex(nonce.encode("ascii"))
    ):
        raise EpochStatusError("epoch_status_binding_mismatch")
    if (
        not _number(payload["epoch"], 1, MAX_EPOCHS)
        or payload["epoch"] != anchor.expected_epoch
        or payload["epoch_sha256"] != anchor.expected_sha256
    ):
        raise EpochStatusError("epoch_status_pin_mismatch")
    if payload["status"] != "ACTIVE":
        raise EpochStatusError("epoch_status_not_active")
    return payload


def make_epoch_status_observer(
    *,
    policy: EpochStatusPolicy,
    anchor: TrustEpochAnchor,
    records: tuple[bytes, ...],
    request_status: Callable[[str, str], bytes],
) -> Callable[[], EpochStatusObservation]:
    """Create one operation's two-attempt observer, including failed attempts.

    The provider must independently read its current state after receiving
    the challenge, not echo a requested epoch. Its assertion is conditional
    on that contract and conservative local monotonic elapsed measurement.
    This callback boundary refuses late results, not hard transport stalls.
    The epoch's UTC validity and operational profile must be checked separately.
    """
    if (
        type(policy) is not EpochStatusPolicy or type(anchor) is not TrustEpochAnchor
        or not callable(request_status)
    ):
        raise EpochStatusError("epoch_status_configuration_invalid")
    latest, _ = _validate_pinned_epoch_history(records, anchor)
    if latest["operation"] == "REVOKE":
        raise EpochStatusError("epoch_status_anchor_revoked")
    # The status provider is separately pinned, not another use of an
    # existing or retired epoch-role signing key.
    forbidden = {sha256_hex(anchor.root_public_key)}
    for raw in records:
        payload, _ = _decode(raw, anchor)
        forbidden.update(payload[role] for role in (
            "custody_key_sha256", "witness_key_sha256", "clock_key_sha256",
        ))
    if sha256_hex(policy.public_key) in forbidden:
        raise EpochStatusError("epoch_status_key_collision")
    lock = Lock()
    attempts = 0

    def observe() -> EpochStatusObservation:
        nonlocal attempts
        with lock:
            if attempts >= 2:
                raise EpochStatusError("epoch_status_observer_exhausted")
            attempts += 1
        challenge = secrets.token_hex(16)
        nonce = secrets.token_hex(32)
        started = monotonic_ns()
        try:
            raw = request_status(challenge, nonce)
        except Exception:  # noqa: BLE001 -- never use a cached assertion
            raise EpochStatusError("epoch_status_provider_unavailable") from None
        _verify_assertion(raw, policy=policy, anchor=anchor,
                          challenge=challenge, nonce=nonce)
        elapsed = monotonic_ns() - started
        if not 0 <= elapsed <= policy.max_elapsed_ms * 1_000_000:
            raise EpochStatusError("epoch_status_elapsed_exceeded")
        return EpochStatusObservation(
            policy.identity(), sha256_hex(raw), anchor.expected_epoch,
            anchor.expected_sha256, elapsed,
        )

    return observe
