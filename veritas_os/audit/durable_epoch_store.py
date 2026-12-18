"""Separate durable retention of independently approved TrustLog epoch pins.

Retains authenticated records, including terminal revocations. No live
activation, automatic pin discovery, or primary TrustLog storage changes.
"""
from __future__ import annotations

from contextlib import closing
import os
from pathlib import Path
import sqlite3
from typing import Any

from veritas_os.audit.durable_head_history import _connect, _path_check
from veritas_os.audit.freshness_bound_snapshot import _number
from veritas_os.audit.trust_epoch_pins import (
    MAX_EPOCHS,
    MAX_RECORD_BYTES,
    TrustEpochAnchor,
    TrustEpochError,
    _validate_pinned_epoch_history,
)
from veritas_os.security.hash import sha256_hex


def _scope(anchor: TrustEpochAnchor) -> tuple[str, str, bytes, str]:
    if type(anchor) is not TrustEpochAnchor:
        raise TrustEpochError("trust_epoch_anchor_invalid")
    return (
        anchor.deployment_id, anchor.ledger_id,
        anchor.root_public_key, anchor.genesis_sha256,
    )


def _require_admission_time(
    payload: dict[str, Any], *, earliest_utc: int, latest_utc: int,
    max_epoch_age_seconds: int, max_clock_uncertainty_seconds: int,
) -> None:
    if (
        not _number(earliest_utc) or not _number(latest_utc)
        or not _number(max_epoch_age_seconds, 1)
        or not _number(max_clock_uncertainty_seconds)
        or not 0 <= latest_utc - earliest_utc <= max_clock_uncertainty_seconds
    ):
        raise TrustEpochError("epoch_store_time_invalid")
    if earliest_utc < payload["issued_at"]:
        raise TrustEpochError("epoch_store_record_not_current")
    # An authenticated terminal revocation is retained even if expired.
    # It is never a positive current configuration.
    if payload["operation"] != "REVOKE" and (
        latest_utc >= payload["expires_at"]
        or latest_utc - payload["issued_at"] >= max_epoch_age_seconds
    ):
        raise TrustEpochError("epoch_store_record_not_current")


def _records(conn: sqlite3.Connection, anchor: TrustEpochAnchor) -> tuple[bytes, ...]:
    config = conn.execute(
        "SELECT id, deployment_id, ledger_id, root_key, genesis_digest FROM epoch_config LIMIT 2"
    ).fetchall()
    if config != [(1, *_scope(anchor))]:
        raise TrustEpochError("epoch_store_scope_mismatch")
    count = conn.execute("SELECT count(*) FROM epoch_records").fetchone()[0]
    if count != anchor.expected_epoch:
        raise TrustEpochError("epoch_store_current_pin_mismatch")
    bad = conn.execute(
        "SELECT 1 FROM epoch_records WHERE typeof(record)!='blob' "
        "OR length(record) NOT BETWEEN 1 AND ? "
        "OR typeof(digest)!='text' OR length(digest)!=64 LIMIT 1",
        (MAX_RECORD_BYTES,),
    ).fetchone()
    if bad is not None:
        raise TrustEpochError("epoch_store_record_invalid")
    result = []
    for sequence, record, digest in conn.execute(
        "SELECT epoch, record, digest FROM epoch_records ORDER BY epoch LIMIT ?",
        (MAX_EPOCHS + 1,),
    ):
        if sequence != len(result) + 1 or sha256_hex(record) != digest:
            raise TrustEpochError("epoch_store_record_mismatch")
        result.append(record)
    records = tuple(result)
    _validate_pinned_epoch_history(records, anchor)
    return records


def create_epoch_store(
    path: Path, *, anchor: TrustEpochAnchor, genesis_record: bytes,
    earliest_utc: int, latest_utc: int,
    max_epoch_age_seconds: int, max_clock_uncertainty_seconds: int,
) -> None:
    """Exclusive initialization; never recover by recreating a missing store."""
    scope = _scope(anchor)
    if anchor.expected_epoch != 1:
        raise TrustEpochError("epoch_store_genesis_required")
    payload, _ = _validate_pinned_epoch_history((genesis_record,), anchor)
    _require_admission_time(
        payload, earliest_utc=earliest_utc, latest_utc=latest_utc,
        max_epoch_age_seconds=max_epoch_age_seconds,
        max_clock_uncertainty_seconds=max_clock_uncertainty_seconds,
    )
    _path_check(path, writing=True)
    if not hasattr(os, "O_NOFOLLOW"):
        raise TrustEpochError("epoch_store_platform_unsupported")
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    os.close(fd)
    with closing(_connect(path, writing=True)) as conn:
        conn.executescript("""
            PRAGMA journal_mode=DELETE;
            BEGIN IMMEDIATE;
            CREATE TABLE epoch_config (
                id INTEGER PRIMARY KEY CHECK(id=1),
                deployment_id TEXT NOT NULL, ledger_id TEXT NOT NULL,
                root_key BLOB NOT NULL CHECK(length(root_key)=32),
                genesis_digest TEXT NOT NULL CHECK(length(genesis_digest)=64)
            );
            CREATE TABLE epoch_records (
                epoch INTEGER PRIMARY KEY CHECK(epoch BETWEEN 1 AND 128),
                record BLOB NOT NULL CHECK(length(record) BETWEEN 1 AND 4096),
                digest TEXT NOT NULL UNIQUE CHECK(length(digest)=64)
            );
            CREATE TRIGGER epoch_records_no_update BEFORE UPDATE ON epoch_records
                BEGIN SELECT RAISE(ABORT, 'APPEND_ONLY'); END;
            CREATE TRIGGER epoch_records_no_delete BEFORE DELETE ON epoch_records
                BEGIN SELECT RAISE(ABORT, 'APPEND_ONLY'); END;
            CREATE TRIGGER epoch_records_no_replace BEFORE INSERT ON epoch_records
                WHEN EXISTS(SELECT 1 FROM epoch_records
                            WHERE epoch=NEW.epoch OR digest=NEW.digest)
                BEGIN SELECT RAISE(ABORT, 'APPEND_ONLY'); END;
            CREATE TRIGGER epoch_config_no_update BEFORE UPDATE ON epoch_config
                BEGIN SELECT RAISE(ABORT, 'IMMUTABLE_CONFIG'); END;
            CREATE TRIGGER epoch_config_no_delete BEFORE DELETE ON epoch_config
                BEGIN SELECT RAISE(ABORT, 'IMMUTABLE_CONFIG'); END;
            CREATE TRIGGER epoch_config_no_replace BEFORE INSERT ON epoch_config
                WHEN EXISTS(SELECT 1 FROM epoch_config)
                BEGIN SELECT RAISE(ABORT, 'IMMUTABLE_CONFIG'); END;
        """)
        conn.execute("INSERT INTO epoch_config VALUES (1, ?, ?, ?, ?)", scope)
        conn.execute("INSERT INTO epoch_records VALUES (1, ?, ?)",
                     (genesis_record, anchor.expected_sha256))
        conn.commit()


def advance_epoch_store(
    path: Path, *, previous: TrustEpochAnchor, successor: TrustEpochAnchor,
    record: bytes, earliest_utc: int, latest_utc: int,
    max_epoch_age_seconds: int, max_clock_uncertainty_seconds: int,
) -> None:
    """Compare and append exactly one independently pinned signed successor.

    Both anchors come from an external approval process. A successful write
    does not update any external pin; an ambiguous result requires an
    independent read/reconciliation, not automatic retry.
    """
    if _scope(previous) != _scope(successor) or (
        successor.expected_epoch != previous.expected_epoch + 1
    ):
        raise TrustEpochError("epoch_store_successor_invalid")
    with closing(_connect(path, writing=True)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        records = _records(conn, previous)
        payload, _ = _validate_pinned_epoch_history((*records, record), successor)
        _require_admission_time(
            payload, earliest_utc=earliest_utc, latest_utc=latest_utc,
            max_epoch_age_seconds=max_epoch_age_seconds,
            max_clock_uncertainty_seconds=max_clock_uncertainty_seconds,
        )
        conn.execute("INSERT INTO epoch_records VALUES (?, ?, ?)",
                     (successor.expected_epoch, record, successor.expected_sha256))
        conn.commit()


def load_retained_epoch_records(
    path: Path, *, anchor: TrustEpochAnchor,
) -> tuple[bytes, ...]:
    """Read exact pinned signed history, not an active-profile verdict.

    Expired and revoked records remain readable for audit. Call the
    current-profile verifier separately with independently trusted time.
    """
    _scope(anchor)
    with closing(_connect(path, writing=False)) as conn:
        conn.execute("BEGIN")
        records = _records(conn, anchor)
        conn.commit()
        return records
