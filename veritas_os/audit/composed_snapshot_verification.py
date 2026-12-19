"""Explicit composed verification of a bounded, signed local snapshot.

No live API, automatic trust discovery, external key enrollment or authority.
"""
from __future__ import annotations

import base64
from collections.abc import Callable
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from veritas_os.audit.artifact_linkage import ArtifactLinkageResult
from veritas_os.audit.freshness_bound_snapshot import (
    MAX_REFERENCE_BYTES,
    _digest,
    _number,
    _parse,
    _require_current,
    _verify_head,
)
from veritas_os.audit.observed_ledger_linkage import (
    HeadObservation,
    SourceObservationError,
    _verify_observed_sources,
)
from veritas_os.audit.pinned_ledger_linkage import _verify_pinned_ledger_linkages
from veritas_os.audit.trustlog_verify import (
    _compute_full_entry_hash,
    _env_flag,
    _verify_witness_entries,
)
from veritas_os.security.hash import sha256_hex


class ComposedSnapshotError(ValueError):
    """An explicit composed-snapshot precondition failed."""


def _witness_verifier(raw_key: bytes) -> Callable[[dict[str, Any]], bool]:
    key = Ed25519PublicKey.from_public_bytes(raw_key)
    fingerprint = sha256_hex(raw_key.hex())[:16]

    def verify(entry: dict[str, Any]) -> bool:
        # A row may not select the key/backend of this verification profile.
        if entry.get("signer_type", "file") != "file":
            return False
        if entry.get("signer_key_id", fingerprint) != fingerprint:
            return False
        meta = entry.get("signer_metadata")
        if meta is not None:
            if (
                type(meta) is not dict
                or meta.get("signer_type") != "file"
                or meta.get("signer_key_id") != fingerprint
                or meta.get("signature_algorithm") != "ed25519"
                or meta.get("public_key_fingerprint") != fingerprint
            ):
                return False
        digest = entry.get("payload_hash")
        encoded = entry.get("signature")
        if not _digest(digest) or type(encoded) is not str or len(encoded) != 88:
            return False
        try:
            signature = base64.b64decode(encoded, altchars=b"-_", validate=True)
            if len(signature) != 64 or base64.urlsafe_b64encode(signature).decode() != encoded:
                return False
            key.verify(signature, digest.encode("ascii"))
        except (InvalidSignature, ValueError, TypeError):
            return False
        return True

    return verify


def _verify_composed_bytes(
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
    verify_signature: Callable[[dict[str, Any]], bool],
    require_s3_metadata: bool,
    s3_client: Any,
) -> dict[str, Any]:
    p = _verify_head(
        receipt, trusted_public_key=trusted_public_key,
        expected_head_sha256=expected_head_sha256, expected_sequence=expected_sequence,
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
        raise ComposedSnapshotError("snapshot_binding_mismatch")
    if (
        type(references_json) is not bytes or not 0 < len(references_json) <= MAX_REFERENCE_BYTES
        or sha256_hex(references_json) != p["references_sha256"]
    ):
        raise ComposedSnapshotError("witness_binding_mismatch")
    try:
        entries = _parse(references_json)
    except (ValueError, TypeError, OverflowError, RecursionError) as exc:
        raise ComposedSnapshotError("witness_invalid") from exc
    if (
        type(entries) is not list or len(entries) != p["reference_count"]
        or any(type(entry) is not dict for entry in entries)
    ):
        raise ComposedSnapshotError("witness_invalid")

    previous = None
    checked_rows = 0

    def check_full_row(row: dict[str, Any]) -> None:
        nonlocal previous, checked_rows
        # Only complete genesis-rooted ledgers qualify; no rotated prefix.
        if (
            "__invalid__" in row or "sha256_prev" not in row
            or row["sha256_prev"] != previous
            or not _digest(row.get("sha256"))
            or _compute_full_entry_hash(row, previous) != row["sha256"]
        ):
            raise ComposedSnapshotError("full_chain_invalid")
        previous = row["sha256"]
        checked_rows += 1

    linkage = _verify_pinned_ledger_linkages(
        entries, encrypted_snapshot=encrypted_snapshot,
        expected_snapshot_sha256=p["snapshot_sha256"],
        check_row=check_full_row,
    )
    if checked_rows != p["row_count"] or checked_rows != linkage["rows_decrypted"]:
        raise ComposedSnapshotError("snapshot_row_count_mismatch")

    def resolved_linkage(index: int, _entry: dict[str, Any]) -> ArtifactLinkageResult:
        result = linkage["results"][index]
        return ArtifactLinkageResult(ok=result["linkage_ok"], reason=result["reason"])

    # Existing witness checks (including configured mirror policy) run for
    # every row against the ordered linkage results from the same bytes.
    witness = _verify_witness_entries(
        entries, verify_signature, linkage_fn=resolved_linkage, s3_client=s3_client,
    )
    mirror = witness["mirror_verification"]
    remote_coverage = (
        witness["mirror_ok"]
        and mirror["status"] == "s3_metadata_verified"
        and mirror["s3_metadata_entries_verified"] == len(entries)
    )
    remote_required = (
        require_s3_metadata
        or _env_flag("VERITAS_TRUSTLOG_VERIFY_MIRROR_REMOTE", default=False)
        or _env_flag("VERITAS_TRUSTLOG_VERIFY_MIRROR_S3_STRICT", default=False)
        or _env_flag("VERITAS_TRUSTLOG_VERIFY_MIRROR_S3_REQUIRE_LEGAL_HOLD", default=False)
    )
    return {
        "scope": "composed_pinned_bytes_checks",
        "linkage": linkage,
        "full_chain_ok": True,
        "full_rows_checked": checked_rows,
        "full_last_hash": previous,
        "witness": witness,
        "remote_s3_metadata_required": remote_required,
        "remote_s3_metadata_coverage": remote_coverage,
        "bounded_snapshot_checks_ok": (
            linkage["linkage_ok"] and witness["ok"]
            and (remote_coverage or not remote_required)
        ),
        "execution_authority": False,
    }


def verify_composed_observed_snapshot(
    *,
    snapshot_path: Path,
    witness_json_path: Path,
    observe_head: Callable[[], HeadObservation],
    trusted_custody_key: bytes,
    trusted_witness_key: bytes,
    expected_head_sha256: str,
    expected_sequence: int,
    deployment_id: str,
    ledger_id: str,
    max_snapshot_age_seconds: int,
    max_clock_uncertainty_seconds: int,
    require_s3_metadata: bool = False,
    s3_client: Any = None,
) -> dict[str, Any]:
    """Compose strict checks and re-observe source/head after all of them.

    The caller provisions independent pins and authenticates the observer,
    time source, mirror configuration and transport. The signed references
    JSON must contain the complete ordered witness objects, not projections.
    Only one explicitly pinned file-backed Ed25519 signer is supported.
    This is not a live API result or a proof of source completeness.
    """
    if (
        type(trusted_custody_key) is not bytes or len(trusted_custody_key) != 32
        or type(trusted_witness_key) is not bytes or len(trusted_witness_key) != 32
        or trusted_custody_key == trusted_witness_key
        or not _digest(expected_head_sha256) or not _number(expected_sequence, 1)
        or type(require_s3_metadata) is not bool
    ):
        raise ComposedSnapshotError("independent_pins_required")
    verify_signature = _witness_verifier(trusted_witness_key)

    def pinned_observation() -> HeadObservation:
        observation = observe_head()
        if (
            type(observation) is not HeadObservation
            or observation.head_sha256 != expected_head_sha256
            or observation.sequence != expected_sequence
        ):
            raise SourceObservationError("independent_head_pin_mismatch")
        return observation

    def composed(**kwargs: Any) -> dict[str, Any]:
        return _verify_composed_bytes(
            **kwargs, verify_signature=verify_signature,
            require_s3_metadata=require_s3_metadata, s3_client=s3_client,
        )

    observed = _verify_observed_sources(
        snapshot_path=snapshot_path, references_path=witness_json_path,
        observe_head=pinned_observation, trusted_public_key=trusted_custody_key,
        deployment_id=deployment_id, ledger_id=ledger_id,
        max_snapshot_age_seconds=max_snapshot_age_seconds,
        max_clock_uncertainty_seconds=max_clock_uncertainty_seconds,
        verify_snapshot=composed,
    )
    checks = observed["initial_verification"]
    return {
        "scope": "composed_local_snapshot_two_observations",
        "bounded_snapshot_checks_ok": checks["bounded_snapshot_checks_ok"],
        "full_chain_ok": checks["full_chain_ok"],
        "witness_chain_ok": checks["witness"]["chain_ok"],
        "witness_signatures_ok": checks["witness"]["signature_ok"],
        "linkage_ok": checks["linkage"]["linkage_ok"],
        "configured_mirror_checks_ok": checks["witness"]["mirror_ok"],
        "remote_s3_metadata_coverage": checks["remote_s3_metadata_coverage"],
        "head_sha256": expected_head_sha256,
        "sequence": expected_sequence,
        "observations": observed,
        "source_completeness_verified": False,
        "live_freshness_verified": False,
        "independent_clock_authenticated": False,
        "atomic_snapshot_verified": False,
        "mirror_content_verified": False,
        "execution_authority": False,
    }
