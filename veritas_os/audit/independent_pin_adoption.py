"""Explicit two-store reconciliation of independently approved epoch pins.

No automatic repair, source writes, live activation or execution authority.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
import sqlite3

from veritas_os.audit.durable_epoch_store import _records, _scope, advance_epoch_store
from veritas_os.audit.durable_head_history import _connect, _path_check
from veritas_os.audit.trust_epoch_pins import (
    MAX_RECORD_BYTES,
    TrustEpochAnchor,
    TrustEpochError,
    _validate_pinned_epoch_history,
)
from veritas_os.security.hash import sha256_hex

PREVIOUS_OBSERVED_BOTH = "PREVIOUS_OBSERVED_BOTH"
ADOPTION_REQUIRED = "SUCCESSOR_RETAINED_ADOPTION_REQUIRED"
SUCCESSOR_OBSERVED_BOTH = "SUCCESSOR_OBSERVED_BOTH"


class PinReconciliationError(ValueError):
    """No reconciled pin can be established."""


@dataclass(frozen=True)
class PinReconciliation:
    """Historical observation only; never a current-profile verdict."""

    status: str
    source_epoch: int
    retained_epoch: int
    candidate_sha256: str
    candidate_revoked: bool
    runtime_activation: bool = False
    execution_authority: bool = False


def _require_distinct(source: Path, retained: Path) -> None:
    _path_check(source, writing=False)
    _path_check(retained, writing=False)
    a, b = source.lstat(), retained.lstat()
    if (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino):
        raise PinReconciliationError("independent_store_required")


def _read_observed(
    conn: sqlite3.Connection, previous: TrustEpochAnchor, candidate: TrustEpochAnchor,
) -> tuple[TrustEpochAnchor, tuple[bytes, ...]]:
    count = conn.execute("SELECT count(*) FROM epoch_records").fetchone()[0]
    if count == previous.expected_epoch:
        anchor = previous
    elif count == candidate.expected_epoch:
        anchor = candidate
    else:
        raise PinReconciliationError("unexpected_epoch_state")
    # Never fall back to the predecessor when the candidate fails verification.
    return anchor, _records(conn, anchor)


def reconcile_epoch_pins(
    *,
    source_path: Path,
    retained_path: Path,
    previous: TrustEpochAnchor,
    candidate: TrustEpochAnchor,
    candidate_record: bytes,
) -> PinReconciliation:
    """Read both stores against exactly two independently approved anchors.

    A previous observation is not proof that a write never occurred.
    Neither store may mint the candidate pin. Any unexpected state fails
    closed. The two read transactions are not a distributed atomic snapshot.
    """
    if (
        _scope(previous) != _scope(candidate)
        or candidate.expected_epoch != previous.expected_epoch + 1
        or type(candidate_record) is not bytes
        or not 0 < len(candidate_record) <= MAX_RECORD_BYTES
        or sha256_hex(candidate_record) != candidate.expected_sha256
    ):
        raise PinReconciliationError("independent_candidate_invalid")
    _require_distinct(source_path, retained_path)
    with closing(_connect(source_path, writing=False)) as source, closing(
        _connect(retained_path, writing=False)
    ) as retained:
        source.execute("BEGIN")
        retained.execute("BEGIN")
        source_anchor, source_records = _read_observed(source, previous, candidate)
        retained_anchor, retained_records = _read_observed(retained, previous, candidate)
        prefix = previous.expected_epoch
        if source_records[:prefix] != retained_records[:prefix]:
            raise PinReconciliationError("epoch_prefix_mismatch")
        payload, _ = _validate_pinned_epoch_history(
            (*source_records[:prefix], candidate_record), candidate,
        )
        for anchor, records in (
            (source_anchor, source_records), (retained_anchor, retained_records),
        ):
            if anchor == candidate and records[-1] != candidate_record:
                raise PinReconciliationError("candidate_record_mismatch")
        if source_anchor == previous and retained_anchor == candidate:
            raise PinReconciliationError("retained_ahead_of_source")
        if source_anchor == previous:
            status = PREVIOUS_OBSERVED_BOTH
        elif retained_anchor == previous:
            status = ADOPTION_REQUIRED
        else:
            status = SUCCESSOR_OBSERVED_BOTH
        source.commit()
        retained.commit()
    return PinReconciliation(
        status, source_anchor.expected_epoch, retained_anchor.expected_epoch,
        candidate.expected_sha256, payload["operation"] == "REVOKE",
    )


def adopt_epoch_pin(
    *,
    source_path: Path,
    retained_path: Path,
    previous: TrustEpochAnchor,
    candidate: TrustEpochAnchor,
    candidate_record: bytes,
    earliest_utc: int,
    latest_utc: int,
    max_epoch_age_seconds: int,
    max_clock_uncertainty_seconds: int,
) -> PinReconciliation:
    """Explicitly append to the independent retained store only.

    No source write, retry or fallback. Reconcile again after any ambiguous
    failure. Return a historical observation, not permission to use a key.
    """
    args = dict(source_path=source_path, retained_path=retained_path,
                previous=previous, candidate=candidate, candidate_record=candidate_record)
    before = reconcile_epoch_pins(**args)
    if before.status != ADOPTION_REQUIRED:
        raise PinReconciliationError("pin_adoption_not_required_or_not_committed")
    # Trusted operator serializes path changes and uses the independent
    # writer boundary. The store itself enforces exact predecessor CAS.
    advance_epoch_store(
        retained_path, previous=previous, successor=candidate,
        record=candidate_record, earliest_utc=earliest_utc, latest_utc=latest_utc,
        max_epoch_age_seconds=max_epoch_age_seconds,
        max_clock_uncertainty_seconds=max_clock_uncertainty_seconds,
    )
    after = reconcile_epoch_pins(**args)
    if after.status != SUCCESSOR_OBSERVED_BOTH:
        raise PinReconciliationError("pin_adoption_outcome_unknown")
    return after
