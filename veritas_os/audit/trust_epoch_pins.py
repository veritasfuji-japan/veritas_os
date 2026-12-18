"""Offline, independently pinned TrustLog trust epoch verification.

This is evidence configuration validation, not runtime activation or authority.
Custody/root key migration is deliberately outside this profile.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from veritas_os.audit.durable_head_history import CustodyScope, HistoryPin
from veritas_os.audit.freshness_bound_snapshot import _bytes, _digest, _identifier, _number, _parse
from veritas_os.audit.signed_clock_observation import SignedClockPolicy
from veritas_os.security.hash import sha256_hex

DOMAIN = "veritas.trustlog.trust-epoch/v1"
MAX_EPOCHS = 128
MAX_RECORD_BYTES = 4096
_SIG = re.compile(r"[0-9a-f]{128}")
_FIELDS = frozenset({
    "domain", "deployment_id", "ledger_id", "epoch", "previous_sha256",
    "operation", "custody_key_sha256", "witness_key_sha256",
    "clock_policy_sha256", "clock_key_sha256", "history_pin",
    "issued_at", "expires_at",
})
_ROLES = ("custody_key_sha256", "witness_key_sha256", "clock_key_sha256")


class TrustEpochError(ValueError):
    """No current TrustLog trust profile may be returned."""


@dataclass(frozen=True)
class TrustEpochAnchor:
    """Independently retained root, genesis and exact current record pins."""

    deployment_id: str
    ledger_id: str
    root_public_key: bytes
    genesis_sha256: str
    expected_epoch: int
    expected_sha256: str

    def __post_init__(self) -> None:
        if (
            not _identifier(self.deployment_id) or not _identifier(self.ledger_id)
            or type(self.root_public_key) is not bytes or len(self.root_public_key) != 32
            or not _digest(self.genesis_sha256) or not _digest(self.expected_sha256)
            or not _number(self.expected_epoch, 1, MAX_EPOCHS)
        ):
            raise TrustEpochError("trust_epoch_anchor_invalid")


def _decode(raw: bytes, anchor: TrustEpochAnchor) -> tuple[dict[str, Any], HistoryPin]:
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_RECORD_BYTES:
        raise TrustEpochError("trust_epoch_record_invalid")
    try:
        env = _parse(raw)
        if type(env) is not dict or set(env) != {"payload", "signature"}:
            raise ValueError("envelope")
        p, sig = env["payload"], env["signature"]
        if (
            type(p) is not dict or set(p) != _FIELDS or p["domain"] != DOMAIN
            or p["deployment_id"] != anchor.deployment_id or p["ledger_id"] != anchor.ledger_id
            or not _number(p["epoch"], 1, MAX_EPOCHS)
            or (p["previous_sha256"] is not None and not _digest(p["previous_sha256"]))
            or p["operation"] not in ("GENESIS", "RENEW", "ROTATE", "REVOKE")
            or not all(_digest(p[k]) for k in (*_ROLES, "clock_policy_sha256"))
            or len({p[k] for k in _ROLES} | {sha256_hex(anchor.root_public_key)}) != 4
            or not _number(p["issued_at"]) or not _number(p["expires_at"], 1)
            or p["issued_at"] >= p["expires_at"]
            or type(sig) is not str or not _SIG.fullmatch(sig) or _bytes(env) != raw
        ):
            raise ValueError("payload")
        pin_data = p["history_pin"]
        if type(pin_data) is not dict or set(pin_data) != {
            "sequence", "receipt_sha256", "transition_sha256",
        }:
            raise ValueError("pin")
        pin = HistoryPin(**pin_data)
        if pin.sequence == 0:
            raise ValueError("genesis history pin")
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError) as exc:
        raise TrustEpochError("trust_epoch_record_invalid") from exc
    try:
        Ed25519PublicKey.from_public_bytes(anchor.root_public_key).verify(
            bytes.fromhex(sig), _bytes(p),
        )
    except (ValueError, InvalidSignature) as exc:
        raise TrustEpochError("trust_epoch_signature_invalid") from exc
    return p, pin


def _validate_pinned_epoch_history(
    records: tuple[bytes, ...], anchor: TrustEpochAnchor,
) -> tuple[dict[str, Any], HistoryPin]:
    """Authenticate exact history, including terminal revoked records.

    No current-time, role-configuration or activation verdict is implied.
    """
    if (
        type(anchor) is not TrustEpochAnchor or type(records) is not tuple
        or len(records) != anchor.expected_epoch
    ):
        raise TrustEpochError("trust_epoch_configuration_invalid")
    if any(type(raw) is not bytes or not 0 < len(raw) <= MAX_RECORD_BYTES for raw in records):
        raise TrustEpochError("trust_epoch_record_invalid")
    if sha256_hex(records[0]) != anchor.genesis_sha256:
        raise TrustEpochError("trust_epoch_genesis_mismatch")
    if sha256_hex(records[-1]) != anchor.expected_sha256:
        raise TrustEpochError("trust_epoch_current_pin_mismatch")

    previous: dict[str, Any] | None = None
    previous_pin: HistoryPin | None = None
    previous_digest = None
    seen_keys: set[str] = set()
    for epoch, raw in enumerate(records, 1):
        p, pin = _decode(raw, anchor)
        if p["epoch"] != epoch or p["previous_sha256"] != previous_digest:
            raise TrustEpochError("trust_epoch_predecessor_mismatch")
        if previous is None:
            if p["operation"] != "GENESIS":
                raise TrustEpochError("trust_epoch_genesis_invalid")
        else:
            assert previous_pin is not None
            if previous["operation"] == "REVOKE":
                raise TrustEpochError("trust_epoch_revocation_terminal")
            if p["operation"] == "GENESIS" or p["issued_at"] <= previous["issued_at"]:
                raise TrustEpochError("trust_epoch_transition_invalid")
            if p["custody_key_sha256"] != previous["custody_key_sha256"]:
                raise TrustEpochError("custody_key_migration_required")
            if pin.sequence < previous_pin.sequence or (
                pin.sequence == previous_pin.sequence and pin != previous_pin
            ):
                raise TrustEpochError("trust_epoch_history_pin_regressed")
            changed = {role for role in _ROLES if p[role] != previous[role]}
            if any(p[role] in seen_keys for role in changed):
                raise TrustEpochError("trust_epoch_retired_key_reuse")
            policy_changed = p["clock_policy_sha256"] != previous["clock_policy_sha256"]
            if p["operation"] == "REVOKE":
                if changed or policy_changed or pin != previous_pin:
                    raise TrustEpochError("trust_epoch_revocation_invalid")
            elif p["operation"] == "RENEW":
                if changed or policy_changed:
                    raise TrustEpochError("trust_epoch_renewal_invalid")
            elif not changed:
                raise TrustEpochError("trust_epoch_rotation_invalid")
            if "clock_key_sha256" in changed and not policy_changed:
                raise TrustEpochError("trust_epoch_clock_policy_unchanged")
            if "witness_key_sha256" in changed and pin.sequence <= previous_pin.sequence:
                raise TrustEpochError("trust_epoch_witness_pin_not_advanced")
        seen_keys.update(p[role] for role in _ROLES)
        previous, previous_pin, previous_digest = p, pin, sha256_hex(raw)

    assert previous is not None and previous_pin is not None
    return previous, previous_pin


def verify_current_trust_epoch(
    records: tuple[bytes, ...],
    *,
    anchor: TrustEpochAnchor,
    custody_scope: CustodyScope,
    expected_history_pin: HistoryPin,
    witness_public_key: bytes,
    clock_policy: SignedClockPolicy,
    earliest_utc: int,
    latest_utc: int,
    max_epoch_age_seconds: int,
    max_clock_uncertainty_seconds: int,
) -> dict[str, Any]:
    """Verify bounded history and exact current profile against external pins.

    Epoch records, genesis/current pins and time are independently supplied.
    The result is an audit summary; it cannot activate a key or update pins.
    """
    if (
        type(anchor) is not TrustEpochAnchor or type(records) is not tuple
        or len(records) != anchor.expected_epoch
        or type(custody_scope) is not CustodyScope
        or custody_scope.deployment_id != anchor.deployment_id
        or custody_scope.ledger_id != anchor.ledger_id
        or type(expected_history_pin) is not HistoryPin or expected_history_pin.sequence == 0
        or type(witness_public_key) is not bytes or len(witness_public_key) != 32
        or type(clock_policy) is not SignedClockPolicy
        or not _number(earliest_utc) or not _number(latest_utc)
        or not _number(max_epoch_age_seconds, 1)
        or not _number(max_clock_uncertainty_seconds)
        or not 0 <= latest_utc - earliest_utc <= max_clock_uncertainty_seconds
    ):
        raise TrustEpochError("trust_epoch_configuration_invalid")
    previous, previous_pin = _validate_pinned_epoch_history(records, anchor)
    if previous["operation"] == "REVOKE":
        raise TrustEpochError("trust_epoch_revoked")
    if (
        earliest_utc < previous["issued_at"] or latest_utc >= previous["expires_at"]
        or latest_utc - previous["issued_at"] >= max_epoch_age_seconds
    ):
        raise TrustEpochError("trust_epoch_not_current")
    if (
        previous_pin != expected_history_pin
        or previous["custody_key_sha256"] != sha256_hex(custody_scope.public_key)
        or previous["witness_key_sha256"] != sha256_hex(witness_public_key)
        or previous["clock_key_sha256"] != sha256_hex(clock_policy.public_key)
        or previous["clock_policy_sha256"] != clock_policy.identity()
    ):
        raise TrustEpochError("trust_epoch_profile_mismatch")
    return {
        "scope": "pinned_trust_epoch_configuration_only",
        "epoch": anchor.expected_epoch,
        "epoch_sha256": anchor.expected_sha256,
        "history_pin": {
            "sequence": previous_pin.sequence,
            "receipt_sha256": previous_pin.receipt_sha256,
            "transition_sha256": previous_pin.transition_sha256,
        },
        "signed_history_valid": True,
        "exact_current_profile_matched": True,
        "current_at_supplied_interval": True,
        "live_revocation_verified": False,
        "independent_clock_authenticated": False,
        "custody_history_verified": False,
        "runtime_activation": False,
        "execution_authority": False,
    }
