"""Bounded, separate custody history for signed TrustLog snapshot heads.

No TrustLog persistence, signer enrollment, live API, or authority changes.
The caller supplies independent exact pins; this store cannot mint them.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
import os
from pathlib import Path
import re
import sqlite3
import stat
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from veritas_os.audit.freshness_bound_snapshot import (
    MAX_RECEIPT_BYTES,
    _bytes,
    _digest,
    _identifier,
    _number,
    _parse,
    _require_current,
    _verify_head,
)
from veritas_os.security.hash import sha256_hex

TRANSITION_DOMAIN = "veritas.trustlog.custody-transition/v1"
MAX_HISTORY = 4096
MAX_TRANSITION_BYTES = 2048
_SIGNATURE = re.compile(r"[0-9a-f]{128}")
_TRANSITION_FIELDS = frozenset({
    "domain", "deployment_id", "ledger_id", "sequence",
    "previous_transition_sha256", "receipt_sha256",
})


class CustodyHistoryError(ValueError):
    """No positive custody history result can be returned."""


@dataclass(frozen=True)
class CustodyScope:
    """Independently configured scope and public key, never loaded as trust."""

    deployment_id: str
    ledger_id: str
    public_key: bytes

    def __post_init__(self) -> None:
        if (
            not _identifier(self.deployment_id) or not _identifier(self.ledger_id)
            or type(self.public_key) is not bytes or len(self.public_key) != 32
        ):
            raise CustodyHistoryError("custody_scope_invalid")


@dataclass(frozen=True)
class HistoryPin:
    """Exact retained head identity; sequence zero explicitly denotes genesis."""

    sequence: int
    receipt_sha256: str | None
    transition_sha256: str | None

    def __post_init__(self) -> None:
        if not _number(self.sequence, 0, MAX_HISTORY):
            raise CustodyHistoryError("history_pin_invalid")
        if self.sequence == 0:
            valid = self.receipt_sha256 is None and self.transition_sha256 is None
        else:
            valid = _digest(self.receipt_sha256) and _digest(self.transition_sha256)
        if not valid:
            raise CustodyHistoryError("history_pin_invalid")


GENESIS = HistoryPin(0, None, None)


def _path_check(path: Path, *, writing: bool) -> None:
    if not isinstance(path, Path) or not path.is_absolute():
        raise CustodyHistoryError("absolute_custody_path_required")
    parent = path.parent.lstat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_mode & 0o022:
        raise CustodyHistoryError("custody_directory_unsafe")
    if writing and parent.st_uid != os.geteuid():
        raise CustodyHistoryError("custody_writer_not_owner")


def _connect(path: Path, *, writing: bool) -> sqlite3.Connection:
    _path_check(path, writing=writing)
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
        or info.st_mode & 0o022
        or (writing and info.st_uid != os.geteuid())
    ):
        raise CustodyHistoryError("custody_file_unsafe")
    mode = "rw" if writing else "ro"
    conn = sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True,
                           timeout=5, isolation_level=None)
    try:
        if writing:
            conn.execute("PRAGMA synchronous=FULL")
        else:
            conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA trusted_schema=OFF")
        return conn
    except sqlite3.Error:
        conn.close()
        raise


def create_history(path: Path, *, scope: CustodyScope) -> None:
    """Explicit exclusive initialization; never recreate an existing store."""
    if type(scope) is not CustodyScope:
        raise CustodyHistoryError("custody_scope_invalid")
    _path_check(path, writing=True)
    if not hasattr(os, "O_NOFOLLOW"):
        raise CustodyHistoryError("custody_platform_unsupported")
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    os.close(fd)
    with closing(_connect(path, writing=True)) as conn:
        conn.executescript("""
            PRAGMA journal_mode=DELETE;
            BEGIN IMMEDIATE;
            CREATE TABLE config (
                id INTEGER PRIMARY KEY CHECK(id=1),
                deployment_id TEXT NOT NULL, ledger_id TEXT NOT NULL,
                public_key BLOB NOT NULL CHECK(length(public_key)=32)
            );
            CREATE TABLE history (
                sequence INTEGER PRIMARY KEY CHECK(sequence BETWEEN 1 AND 4096),
                receipt BLOB NOT NULL CHECK(length(receipt) BETWEEN 1 AND 8192),
                transition BLOB NOT NULL CHECK(length(transition) BETWEEN 1 AND 2048),
                receipt_sha256 TEXT NOT NULL UNIQUE,
                transition_sha256 TEXT NOT NULL UNIQUE
            );
            CREATE TRIGGER history_no_update BEFORE UPDATE ON history
                BEGIN SELECT RAISE(ABORT, 'APPEND_ONLY'); END;
            CREATE TRIGGER history_no_delete BEFORE DELETE ON history
                BEGIN SELECT RAISE(ABORT, 'APPEND_ONLY'); END;
            CREATE TRIGGER config_no_update BEFORE UPDATE ON config
                BEGIN SELECT RAISE(ABORT, 'IMMUTABLE_CONFIG'); END;
            CREATE TRIGGER config_no_delete BEFORE DELETE ON config
                BEGIN SELECT RAISE(ABORT, 'IMMUTABLE_CONFIG'); END;
        """)
        conn.execute("INSERT INTO config VALUES (1, ?, ?, ?)",
                     (scope.deployment_id, scope.ledger_id, scope.public_key))
        conn.commit()


def _validate_transition(
    raw: bytes, *, scope: CustodyScope, previous: HistoryPin, receipt_digest: str,
) -> None:
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_TRANSITION_BYTES:
        raise CustodyHistoryError("transition_invalid")
    try:
        env = _parse(raw)
        if type(env) is not dict or set(env) != {"payload", "signature"}:
            raise ValueError("envelope")
        payload, sig = env["payload"], env["signature"]
        if (
            type(payload) is not dict or set(payload) != _TRANSITION_FIELDS
            or payload["domain"] != TRANSITION_DOMAIN
            or payload["deployment_id"] != scope.deployment_id
            or payload["ledger_id"] != scope.ledger_id
            or not _number(payload["sequence"], 1, MAX_HISTORY)
            or payload["sequence"] != previous.sequence + 1
            or payload["previous_transition_sha256"] != previous.transition_sha256
            or payload["receipt_sha256"] != receipt_digest
            or type(sig) is not str or not _SIGNATURE.fullmatch(sig)
            or _bytes(env) != raw
        ):
            raise ValueError("transition binding")
        Ed25519PublicKey.from_public_bytes(scope.public_key).verify(
            bytes.fromhex(sig), _bytes(payload),
        )
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError, InvalidSignature) as exc:
        raise CustodyHistoryError("transition_invalid") from exc


def _validate_successor(
    receipt: bytes, transition: bytes, *,
    scope: CustodyScope, previous: HistoryPin, previous_payload: dict[str, Any] | None,
) -> tuple[HistoryPin, dict[str, Any]]:
    if previous.sequence >= MAX_HISTORY:
        raise CustodyHistoryError("history_capacity_reached")
    if type(receipt) is not bytes or not 0 < len(receipt) <= MAX_RECEIPT_BYTES:
        raise CustodyHistoryError("receipt_invalid")
    digest = sha256_hex(receipt)
    payload = _verify_head(
        receipt, trusted_public_key=scope.public_key,
        expected_head_sha256=digest, expected_sequence=previous.sequence + 1,
        deployment_id=scope.deployment_id, ledger_id=scope.ledger_id,
    )
    _validate_transition(transition, scope=scope, previous=previous, receipt_digest=digest)
    if previous_payload is not None and (
        payload["issued_at"] <= previous_payload["issued_at"]
        or payload["observed_at"] < previous_payload["observed_at"]
        or payload["row_count"] < previous_payload["row_count"]
        or payload["reference_count"] < previous_payload["reference_count"]
    ):
        raise CustodyHistoryError("head_metadata_regressed")
    return HistoryPin(previous.sequence + 1, digest, sha256_hex(transition)), payload


def _history(
    conn: sqlite3.Connection, scope: CustodyScope,
) -> tuple[HistoryPin, bytes | None, dict[str, Any] | None]:
    config = conn.execute(
        "SELECT id, deployment_id, ledger_id, public_key FROM config LIMIT 2"
    ).fetchall()
    if config != [(1, scope.deployment_id, scope.ledger_id, scope.public_key)]:
        raise CustodyHistoryError("custody_scope_mismatch")
    count = conn.execute("SELECT count(*) FROM history").fetchone()[0]
    if not _number(count, 0, MAX_HISTORY):
        raise CustodyHistoryError("history_capacity_reached")
    # Refuse oversized/non-BLOB persisted data before materializing it.
    bad = conn.execute(
        "SELECT 1 FROM history WHERE typeof(receipt)!='blob' "
        "OR length(receipt) NOT BETWEEN 1 AND ? "
        "OR typeof(transition)!='blob' OR length(transition) NOT BETWEEN 1 AND ? "
        "OR length(receipt_sha256)!=64 OR length(transition_sha256)!=64 LIMIT 1",
        (MAX_RECEIPT_BYTES, MAX_TRANSITION_BYTES),
    ).fetchone()
    if bad is not None:
        raise CustodyHistoryError("history_record_invalid")
    previous, receipt, payload = GENESIS, None, None
    seen = 0
    for seq, raw, transition, digest, transition_digest in conn.execute(
        "SELECT sequence, receipt, transition, receipt_sha256, transition_sha256 "
        "FROM history ORDER BY sequence LIMIT ?", (MAX_HISTORY + 1,),
    ):
        pin, new_payload = _validate_successor(
            raw, transition, scope=scope, previous=previous, previous_payload=payload,
        )
        if (seq, digest, transition_digest) != (
            pin.sequence, pin.receipt_sha256, pin.transition_sha256,
        ):
            raise CustodyHistoryError("history_record_mismatch")
        previous, receipt, payload = pin, raw, new_payload
        seen += 1
    if seen != count:
        raise CustodyHistoryError("history_count_mismatch")
    return previous, receipt, payload


def publish_successor(
    path: Path, *, scope: CustodyScope, expected_previous: HistoryPin,
    receipt: bytes, transition: bytes,
    earliest_utc: int, latest_utc: int,
    max_snapshot_age_seconds: int, max_clock_uncertainty_seconds: int,
) -> HistoryPin:
    """Compare-and-append under one write transaction; no automatic retry."""
    if type(scope) is not CustodyScope or type(expected_previous) is not HistoryPin:
        raise CustodyHistoryError("independent_pins_required")
    with closing(_connect(path, writing=True)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        previous, _, payload = _history(conn, scope)
        if previous != expected_previous:
            raise CustodyHistoryError("previous_pin_mismatch")
        pin, new_payload = _validate_successor(
            receipt, transition, scope=scope, previous=previous, previous_payload=payload,
        )
        _require_current(
            new_payload, earliest_utc=earliest_utc, latest_utc=latest_utc,
            max_snapshot_age_seconds=max_snapshot_age_seconds,
            max_clock_uncertainty_seconds=max_clock_uncertainty_seconds,
        )
        conn.execute(
            "INSERT INTO history VALUES (?, ?, ?, ?, ?)",
            (pin.sequence, receipt, transition, pin.receipt_sha256, pin.transition_sha256),
        )
        conn.commit()
        return pin


def read_pinned_head(
    path: Path, *, scope: CustodyScope, expected_head: HistoryPin,
    earliest_utc: int, latest_utc: int,
    max_snapshot_age_seconds: int, max_clock_uncertainty_seconds: int,
) -> bytes:
    """Read exact receipt after revalidating the entire retained history."""
    if (
        type(scope) is not CustodyScope or type(expected_head) is not HistoryPin
        or expected_head.sequence == 0
    ):
        raise CustodyHistoryError("independent_pins_required")
    with closing(_connect(path, writing=False)) as conn:
        conn.execute("BEGIN")
        actual, receipt, payload = _history(conn, scope)
        if actual != expected_head or receipt is None or payload is None:
            raise CustodyHistoryError("current_pin_mismatch")
        _require_current(
            payload, earliest_utc=earliest_utc, latest_utc=latest_utc,
            max_snapshot_age_seconds=max_snapshot_age_seconds,
            max_clock_uncertainty_seconds=max_clock_uncertainty_seconds,
        )
        conn.commit()
        return receipt
