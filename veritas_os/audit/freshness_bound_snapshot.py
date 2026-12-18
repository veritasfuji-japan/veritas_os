"""Offline verification against an independently pinned signed snapshot head.

A caller-provided observation interval is not a trusted clock implementation.
This module does not discover or advance the independent head.
"""
from __future__ import annotations

import json
import re
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from veritas_os.audit.pinned_ledger_linkage import (
    MAX_REFERENCES,
    MAX_ROWS,
    MAX_SNAPSHOT_BYTES,
    _finite_float,
    _reject_constant,
    _unique_object,
    verify_pinned_ledger_linkages,
)
from veritas_os.security.hash import canonical_json_dumps, sha256_hex

DOMAIN = "veritas.trustlog.pinned-snapshot-head/v1"
MAX_RECEIPT_BYTES = 8192
MAX_REFERENCE_BYTES = 4 * 1024 * 1024
_MAX_INT = 2**53 - 1
_DIGEST = re.compile(r"[0-9a-f]{64}")
_SIGNATURE = re.compile(r"[0-9a-f]{128}")
_IDENTIFIER = re.compile(r"[A-Za-z0-9._:/-]{1,128}")
_FIELDS = frozenset({
    "domain", "deployment_id", "ledger_id", "sequence",
    "snapshot_sha256", "snapshot_bytes", "row_count",
    "references_sha256", "reference_count",
    "observed_at", "issued_at", "expires_at",
})


class SnapshotHeadError(ValueError):
    """A signed-head precondition or snapshot binding did not hold."""


def _digest(value: Any) -> bool:
    return type(value) is str and bool(_DIGEST.fullmatch(value))


def _number(value: Any, minimum: int = 0, maximum: int = _MAX_INT) -> bool:
    return type(value) is int and minimum <= value <= maximum


def _identifier(value: Any) -> bool:
    return type(value) is str and bool(_IDENTIFIER.fullmatch(value))


def _bytes(value: Any) -> bytes:
    return canonical_json_dumps(value).encode("utf-8")


def _parse(raw: bytes) -> Any:
    return json.loads(
        raw.decode("utf-8"), object_pairs_hook=_unique_object,
        parse_constant=_reject_constant, parse_float=_finite_float,
    )


def _verify_head(
    receipt: bytes, *, trusted_public_key: bytes,
    expected_head_sha256: str, expected_sequence: int,
    deployment_id: str, ledger_id: str,
) -> dict[str, Any]:
    if (
        type(trusted_public_key) is not bytes or len(trusted_public_key) != 32
        or not _digest(expected_head_sha256)
        or not _number(expected_sequence, 1)
        or not _identifier(deployment_id) or not _identifier(ledger_id)
    ):
        raise SnapshotHeadError("independent_pins_required")
    if type(receipt) is not bytes or not 0 < len(receipt) <= MAX_RECEIPT_BYTES:
        raise SnapshotHeadError("receipt_invalid")
    if sha256_hex(receipt) != expected_head_sha256:
        raise SnapshotHeadError("head_pin_mismatch")
    try:
        envelope = _parse(receipt)
        if type(envelope) is not dict or set(envelope) != {"payload", "signature"}:
            raise ValueError("envelope")
        p = envelope["payload"]
        sig = envelope["signature"]
        if (
            type(p) is not dict or set(p) != _FIELDS
            or p["domain"] != DOMAIN
            or not _identifier(p["deployment_id"]) or not _identifier(p["ledger_id"])
            or not _number(p["sequence"], 1)
            or not _digest(p["snapshot_sha256"])
            or not _digest(p["references_sha256"])
            or not _number(p["snapshot_bytes"], 1, MAX_SNAPSHOT_BYTES)
            or not _number(p["row_count"], 1, MAX_ROWS)
            or not _number(p["reference_count"], 1, MAX_REFERENCES)
            or not all(_number(p[k]) for k in ("observed_at", "issued_at", "expires_at"))
            or not p["observed_at"] <= p["issued_at"] < p["expires_at"]
            or type(sig) is not str or not _SIGNATURE.fullmatch(sig)
            or receipt != _bytes(envelope)
        ):
            raise ValueError("receipt shape")
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError) as exc:
        raise SnapshotHeadError("receipt_invalid") from exc
    try:
        Ed25519PublicKey.from_public_bytes(trusted_public_key).verify(
            bytes.fromhex(sig), _bytes(p),
        )
    except (InvalidSignature, ValueError) as exc:
        raise SnapshotHeadError("signature_invalid") from exc
    if p["deployment_id"] != deployment_id or p["ledger_id"] != ledger_id:
        raise SnapshotHeadError("scope_mismatch")
    if p["sequence"] != expected_sequence:
        raise SnapshotHeadError("sequence_mismatch")
    return p


def _require_current(
    p: dict[str, Any], *,
    earliest_utc: int, latest_utc: int,
    max_snapshot_age_seconds: int, max_clock_uncertainty_seconds: int,
) -> None:
    """Apply the same half-open observation policy at each boundary."""
    if (
        not _number(earliest_utc) or not _number(latest_utc)
        or not _number(max_snapshot_age_seconds, 1)
        or not _number(max_clock_uncertainty_seconds)
        or not earliest_utc <= latest_utc
        or latest_utc - earliest_utc > max_clock_uncertainty_seconds
    ):
        raise SnapshotHeadError("observation_interval_invalid")
    if (
        earliest_utc < p["issued_at"] or latest_utc >= p["expires_at"]
        or latest_utc - p["observed_at"] >= max_snapshot_age_seconds
    ):
        raise SnapshotHeadError("head_not_current_at_observation")


def verify_freshness_bound_linkages(
    *,
    receipt: bytes,
    encrypted_snapshot: bytes,
    references_json: bytes,
    trusted_public_key: bytes,
    expected_head_sha256: str,
    expected_sequence: int,
    deployment_id: str,
    ledger_id: str,
    earliest_utc: int,
    latest_utc: int,
    max_snapshot_age_seconds: int,
    max_clock_uncertainty_seconds: int,
) -> dict[str, Any]:
    """Verify the exact signed head and observation interval before linkage.

    All pins, scope, time interval and limits are independently supplied.
    Freshness is relative to that interval, not proof of the live ledger,
    elapsed verification time, or an authenticated UTC provider.
    """
    p = _verify_head(
        receipt, trusted_public_key=trusted_public_key,
        expected_head_sha256=expected_head_sha256,
        expected_sequence=expected_sequence,
        deployment_id=deployment_id, ledger_id=ledger_id,
    )
    _require_current(
        p, earliest_utc=earliest_utc, latest_utc=latest_utc,
        max_snapshot_age_seconds=max_snapshot_age_seconds,
        max_clock_uncertainty_seconds=max_clock_uncertainty_seconds,
    )
    if (
        type(encrypted_snapshot) is not bytes
        or len(encrypted_snapshot) != p["snapshot_bytes"]
        or sha256_hex(encrypted_snapshot) != p["snapshot_sha256"]
    ):
        raise SnapshotHeadError("snapshot_binding_mismatch")
    if (
        type(references_json) is not bytes or not 0 < len(references_json) <= MAX_REFERENCE_BYTES
        or sha256_hex(references_json) != p["references_sha256"]
    ):
        raise SnapshotHeadError("reference_binding_mismatch")
    try:
        entries = _parse(references_json)
    except (ValueError, TypeError, OverflowError, RecursionError) as exc:
        raise SnapshotHeadError("references_invalid") from exc
    if type(entries) is not list or len(entries) != p["reference_count"]:
        raise SnapshotHeadError("reference_count_mismatch")
    linkage = verify_pinned_ledger_linkages(
        entries, encrypted_snapshot=encrypted_snapshot,
        expected_snapshot_sha256=p["snapshot_sha256"],
    )
    if linkage["rows_decrypted"] != p["row_count"]:
        raise SnapshotHeadError("snapshot_row_count_mismatch")
    return {
        "scope": "signed_pinned_snapshot_at_supplied_observation_interval",
        "head_sha256": expected_head_sha256,
        "sequence": expected_sequence,
        "deployment_id": deployment_id,
        "ledger_id": ledger_id,
        "references_sha256": p["references_sha256"],
        "earliest_utc": earliest_utc,
        "latest_utc": latest_utc,
        "head_signature_verified": True,
        "exact_head_pin_matched": True,
        "fresh_at_supplied_interval": True,
        "linkage": linkage,
        "live_freshness_verified": False,
        "independent_clock_authenticated": False,
        "latest_head_discovered": False,
        "history_continuity_verified": False,
        "ledger_chain_verified": False,
        "witness_signature_verified": False,
        "mirror_verified": False,
        "execution_authority": False,
    }
