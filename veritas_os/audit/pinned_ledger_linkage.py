"""Bounded, offline linkage verification of one independently pinned ledger.

No live source resolution, signature/chain verdict, key cache or authority.
"""
from __future__ import annotations

import io
import json
import math
import re
from collections.abc import Callable
from typing import Any

from veritas_os.audit.artifact_linkage import (
    _parse_artifact_reference,
)
from veritas_os.logging.encryption import (
    DecryptionError,
    EncryptionBackendUnavailable,
    EncryptionKeyMissing,
    EncryptionKeyUnavailable,
    decrypt,
)
from veritas_os.security.hash import sha256_hex, sha256_of_canonical_json

MAX_SNAPSHOT_BYTES = 16 * 1024 * 1024
MAX_ROW_BYTES = 1024 * 1024
MAX_ROWS = 16384
MAX_REFERENCES = 4096
_HEX = re.compile(r"[0-9a-fA-F]{64}")
_LOWER_HEX = re.compile(r"[0-9a-f]{64}")


class PinnedLedgerError(ValueError):
    """The snapshot is ineligible; no linkage verdict is returned."""


def _unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate JSON member")
        obj[key] = value
    return obj


def _reject_constant(_value):
    raise ValueError("non-finite JSON constant")


def _finite_float(value):
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("non-finite JSON number")
    return result


def _reference(entry: Any) -> tuple[tuple[str, str] | None, str | None]:
    if not isinstance(entry, dict):
        return None, "invalid_witness_entry"
    expected = entry.get("full_payload_hash")
    if not isinstance(expected, str) or not _HEX.fullmatch(expected):
        return None, "full_payload_hash_invalid"
    try:
        ref = _parse_artifact_reference(entry.get("artifact_ref"))
    except ValueError:
        return None, "malformed_artifact_ref"
    if ref is None or ref.artifact_storage_backend != "trustlog_full_ledger":
        return None, "unsupported_snapshot_reference"
    kind, sep, value = ref.artifact_locator.partition(":")
    value = value.strip()
    if not sep or not value or kind not in {"sha256", "request_id"}:
        return None, "malformed_artifact_ref"
    if kind == "sha256" and not _HEX.fullmatch(value):
        return None, "malformed_artifact_ref"
    return (kind, value), None


def verify_pinned_ledger_linkages(
    entries: list[dict[str, Any]],
    *,
    encrypted_snapshot: bytes,
    expected_snapshot_sha256: str,
) -> dict[str, Any]:
    """Verify explicit references against exact encrypted bytes, once per row.

    The expected digest must come from an independently trusted input. A
    matching digest identifies the supplied bytes, not their provenance or
    currentness. Ambiguous locators and unsupported legacy references fail.
    No successful verdict is returned if any physical snapshot row is invalid.
    """
    return _verify_pinned_ledger_linkages(
        entries, encrypted_snapshot=encrypted_snapshot,
        expected_snapshot_sha256=expected_snapshot_sha256,
    )


def _verify_pinned_ledger_linkages(
    entries: list[dict[str, Any]],
    *,
    encrypted_snapshot: bytes,
    expected_snapshot_sha256: str,
    check_row: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Internal composition hook: check each decoded row before indexing it."""
    if type(encrypted_snapshot) is not bytes or not encrypted_snapshot:
        raise PinnedLedgerError("snapshot_invalid")
    if len(encrypted_snapshot) > MAX_SNAPSHOT_BYTES:
        raise PinnedLedgerError("snapshot_size_limit")
    if (
        not isinstance(expected_snapshot_sha256, str)
        or not _LOWER_HEX.fullmatch(expected_snapshot_sha256)
        or sha256_hex(encrypted_snapshot) != expected_snapshot_sha256
    ):
        raise PinnedLedgerError("snapshot_digest_mismatch")
    if type(entries) is not list or not 1 <= len(entries) <= MAX_REFERENCES:
        raise PinnedLedgerError("reference_count_limit")

    references = [_reference(entry) for entry in entries]
    wanted = {key for key, _ in references if key is not None}
    found: dict[tuple[str, str], str] = {}
    ambiguous: set[tuple[str, str]] = set()
    rows = 0
    for index, raw in enumerate(io.BytesIO(encrypted_snapshot)):
        if index >= MAX_ROWS or len(raw) > MAX_ROW_BYTES:
            raise PinnedLedgerError("snapshot_row_limit")
        try:
            token = raw.decode("utf-8").strip()
            if not token:
                continue
            # decrypt() also accepts plaintext for legacy callers. This
            # explicitly encrypted snapshot profile must not accept it.
            if not token.startswith(("ENC:aesgcm:", "ENC:hmac-ctr:")):
                raise ValueError("not an explicit encrypted token")
            row = json.loads(
                decrypt(token),
                object_pairs_hook=_unique_object,
                parse_constant=_reject_constant,
                parse_float=_finite_float,
            )
            if type(row) is not dict:
                raise ValueError("not a JSON object")
            # Hash every decoded row, including unreferenced rows, to refuse
            # uncanonicalizable data. Retain only digests for requested keys.
            digest = sha256_of_canonical_json(row)
        except (
            DecryptionError, EncryptionKeyMissing, EncryptionKeyUnavailable,
            EncryptionBackendUnavailable, ValueError, TypeError, OverflowError,
            RecursionError,
        ) as exc:
            raise PinnedLedgerError("snapshot_row_invalid") from exc
        if check_row is not None:
            check_row(row)
        rows += 1
        for kind in ("sha256", "request_id"):
            value = row.get(kind)
            if not isinstance(value, str):
                continue
            key = (kind, value)
            if key not in wanted:
                continue
            if key in found:
                ambiguous.add(key)
            else:
                found[key] = digest
    if rows == 0:
        raise PinnedLedgerError("snapshot_empty")

    results = []
    for index, (key, reason) in enumerate(references):
        if reason is None:
            if key in ambiguous:
                reason = "snapshot_locator_ambiguous"
            elif key not in found:
                reason = "artifact_missing"
            elif found[key] != entries[index]["full_payload_hash"]:
                reason = "linkage_hash_mismatch"
        results.append({"index": index, "linkage_ok": reason is None, "reason": reason})
    return {
        "scope": "pinned_encrypted_snapshot_linkage_only",
        "snapshot_sha256": expected_snapshot_sha256,
        "snapshot_bytes": len(encrypted_snapshot),
        "rows_decrypted": rows,
        "references_checked": len(entries),
        "linkage_ok": all(result["linkage_ok"] for result in results),
        "results": results,
        "live_freshness_verified": False,
        "ledger_chain_verified": False,
        "witness_signature_verified": False,
        "mirror_verified": False,
        "execution_authority": False,
    }
