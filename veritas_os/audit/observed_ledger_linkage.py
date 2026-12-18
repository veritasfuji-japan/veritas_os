"""Read-only local source acquisition and post-verification re-observation.

This is an opt-in linkage boundary, not an atomic live-ledger verdict.
"""
from __future__ import annotations

import os
import stat
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from veritas_os.audit.freshness_bound_snapshot import (
    MAX_REFERENCE_BYTES,
    SnapshotHeadError,
    _require_current,
    _verify_head,
    verify_freshness_bound_linkages,
)
from veritas_os.audit.pinned_ledger_linkage import MAX_SNAPSHOT_BYTES


class SourceObservationError(ValueError):
    """No positive source-observation result can be returned."""


@dataclass(frozen=True)
class HeadObservation:
    """Provided by the independently trusted relying-party observer."""

    receipt: bytes
    head_sha256: str
    sequence: int
    earliest_utc: int
    latest_utc: int


def _identity(info: os.stat_result) -> tuple[int, ...]:
    return (
        info.st_dev, info.st_ino, info.st_mode, info.st_size,
        info.st_mtime_ns, info.st_ctime_ns, info.st_nlink,
    )


def _read_source(path: Path, limit: int) -> tuple[bytes, tuple[int, ...]]:
    """Bound descriptor reads; refuse final symlinks and nonregular files."""
    if not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_NONBLOCK"):
        raise SourceObservationError("source_platform_unsupported")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            before = os.fstat(fd)
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                raise SourceObservationError("source_not_single_regular_file")
            if not 0 < before.st_size <= limit:
                raise SourceObservationError("source_size_limit")
            with os.fdopen(fd, "rb", closefd=False) as stream:
                data = stream.read(limit + 1)
            after = os.fstat(fd)
            current = os.stat(path, follow_symlinks=False)
            if (
                len(data) != before.st_size
                or len(data) > limit
                or _identity(before) != _identity(after)
                or _identity(after) != _identity(current)
            ):
                raise SourceObservationError("source_changed_during_read")
            return data, _identity(after)
        finally:
            os.close(fd)
    except OSError:
        raise SourceObservationError("source_unavailable") from None


def _observe(provider: Callable[[], HeadObservation]) -> HeadObservation:
    try:
        observation = provider()
    except Exception:  # noqa: BLE001 -- unavailable independent observation fails closed
        raise SourceObservationError("head_observation_unavailable") from None
    if type(observation) is not HeadObservation:
        raise SourceObservationError("head_observation_invalid")
    return observation


def verify_observed_ledger_linkages(
    *,
    snapshot_path: Path,
    references_path: Path,
    observe_head: Callable[[], HeadObservation],
    trusted_public_key: bytes,
    deployment_id: str,
    ledger_id: str,
    max_snapshot_age_seconds: int,
    max_clock_uncertainty_seconds: int,
) -> dict[str, Any]:
    """Read configured local files, verify, then re-observe both sources and head.

    The caller must independently authenticate the observer, its clock and
    current pins, and control the configured parent directories. Final-path
    checks are not a defense against a privileged adversarial filesystem.
    The result concerns two observations, not atomicity or freshness at use.
    """
    return _verify_observed_sources(
        snapshot_path=snapshot_path, references_path=references_path,
        observe_head=observe_head, trusted_public_key=trusted_public_key,
        deployment_id=deployment_id, ledger_id=ledger_id,
        max_snapshot_age_seconds=max_snapshot_age_seconds,
        max_clock_uncertainty_seconds=max_clock_uncertainty_seconds,
        verify_snapshot=verify_freshness_bound_linkages,
    )


def _verify_observed_sources(
    *,
    snapshot_path: Path,
    references_path: Path,
    observe_head: Callable[[], HeadObservation],
    trusted_public_key: bytes,
    deployment_id: str,
    ledger_id: str,
    max_snapshot_age_seconds: int,
    max_clock_uncertainty_seconds: int,
    verify_snapshot: Callable[..., dict[str, Any]],
) -> dict[str, Any]:
    """Internal orchestration; all verification precedes the final recheck."""
    scope = {
        "trusted_public_key": trusted_public_key,
        "deployment_id": deployment_id,
        "ledger_id": ledger_id,
    }
    limits = {
        "max_snapshot_age_seconds": max_snapshot_age_seconds,
        "max_clock_uncertainty_seconds": max_clock_uncertainty_seconds,
    }
    first = _observe(observe_head)
    payload = _verify_head(
        first.receipt, expected_head_sha256=first.head_sha256,
        expected_sequence=first.sequence, **scope,
    )
    _require_current(
        payload, earliest_utc=first.earliest_utc, latest_utc=first.latest_utc,
        **limits,
    )
    snapshot, snapshot_id = _read_source(snapshot_path, MAX_SNAPSHOT_BYTES)
    references, references_id = _read_source(references_path, MAX_REFERENCE_BYTES)
    if snapshot_id[:2] == references_id[:2]:
        raise SourceObservationError("source_identity_collision")

    result = verify_snapshot(
        receipt=first.receipt, encrypted_snapshot=snapshot,
        references_json=references, expected_head_sha256=first.head_sha256,
        expected_sequence=first.sequence, earliest_utc=first.earliest_utc,
        latest_utc=first.latest_utc, **scope, **limits,
    )

    # Read the actual source bytes again, not merely a stored stat or digest.
    # No second decryption pass; the exact verified bytes must still match.
    if _read_source(snapshot_path, MAX_SNAPSHOT_BYTES) != (snapshot, snapshot_id):
        raise SourceObservationError("snapshot_changed")
    if _read_source(references_path, MAX_REFERENCE_BYTES) != (references, references_id):
        raise SourceObservationError("references_changed")
    final = _observe(observe_head)
    final_payload = _verify_head(
        final.receipt, expected_head_sha256=final.head_sha256,
        expected_sequence=final.sequence, **scope,
    )
    _require_current(
        final_payload, earliest_utc=final.earliest_utc, latest_utc=final.latest_utc,
        **limits,
    )
    if (
        final.sequence != first.sequence or final.head_sha256 != first.head_sha256
        or final.receipt != first.receipt
    ):
        raise SourceObservationError("head_changed")
    if final.earliest_utc < first.earliest_utc or final.latest_utc < first.latest_utc:
        raise SourceObservationError("observation_time_regressed")

    return {
        "scope": "local_source_two_observations_linkage_only",
        "initial_interval": [first.earliest_utc, first.latest_utc],
        "final_interval": [final.earliest_utc, final.latest_utc],
        "source_bytes_and_identity_matched_twice": True,
        "exact_head_matched_twice": True,
        "fresh_at_supplied_intervals": True,
        "linkage_ok": result["linkage"]["linkage_ok"],
        "initial_verification": result,
        "atomic_snapshot_verified": False,
        "live_freshness_verified": False,
        "independent_clock_authenticated": False,
        "latest_head_discovered": False,
        "history_continuity_verified": False,
        "ledger_chain_verified": False,
        "witness_signature_verified": False,
        "mirror_verified": False,
        "execution_authority": False,
    }
