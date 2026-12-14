"""Keep disposable caller reservations outside the shared PostgreSQL restore."""

from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from time import time
from typing import Literal

import psycopg
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


@dataclass(frozen=True)
class ReleaseRequest:
    """Exact recovery target to which the fixture approver binds its signature."""

    scope: str
    generation: int
    snapshot_digest: str

    def signing_payload(self, expires_at: int) -> bytes:
        """Encode a release statement in a distinct signature domain."""
        return json.dumps([
            "etr07-reservation-recovery-release/v1",
            self.scope, self.generation, self.snapshot_digest, expires_at,
        ], separators=(",", ":")).encode("utf-8")


@dataclass(frozen=True)
class ReleaseApproval:
    """A signature and its signed expiry."""

    expires_at: int
    signature: bytes


def snapshot_digest(rows: list[tuple[str, ...]]) -> str:
    """Hash all exact reservation identities in deterministic order."""
    canonical = json.dumps(sorted(rows), separators=(",", ":")).encode("utf-8")
    return sha256(canonical).hexdigest()



@contextmanager
def recovery_record(path: Path) -> Iterator[sqlite3.Connection]:
    """Lock the existing independent record without recreating it on failure."""
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True)) as record, record:
        record.execute("PRAGMA synchronous = FULL")
        record.execute("BEGIN IMMEDIATE")
        yield record


def initialize(path: Path, checkpoint: Path, scope: str, approver_key: bytes) -> None:
    """Provision an empty record once for a new disposable rehearsal."""
    with path.open("xb"):
        pass
    with recovery_record(path) as record:
        record.execute("""
            CREATE TABLE recovery (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                pending INTEGER NOT NULL,
                generation INTEGER NOT NULL,
                scope TEXT NOT NULL,
                approver_key BLOB NOT NULL
            )
        """)
        record.execute("INSERT INTO recovery VALUES (1, 0, 0, ?, ?)", (scope, approver_key))
        record.execute("""
            CREATE TABLE reservation (
                realm TEXT NOT NULL,
                operation_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                role_id TEXT NOT NULL,
                authorization_id TEXT NOT NULL,
                authorization_hash TEXT NOT NULL,
                PRIMARY KEY (realm, operation_id)
            )
        """)

        with checkpoint.open("xb"):
            pass
        with recovery_record(checkpoint) as anchor:
            anchor.execute("CREATE TABLE checkpoint (id INTEGER PRIMARY KEY CHECK (id = 1), digest TEXT NOT NULL)")
            anchor.execute("INSERT INTO checkpoint VALUES (1, ?)", (record_digest(record),))


def record_digest(record: sqlite3.Connection) -> str:
    """Bind the checkpoint to the gate, generation, trust pin and reservations."""
    state = record.execute(
        "SELECT pending, generation, scope, approver_key FROM recovery WHERE id = 1",
    ).fetchone()
    if state is None or not isinstance(state[3], bytes):
        raise sqlite3.DatabaseError("fixture recovery state or pinned key is missing")
    pending, generation, scope, key = state
    payload = json.dumps([
        "etr07-reservation-checkpoint/v1", pending, generation, scope, key.hex(),
        snapshot_digest(record.execute("SELECT * FROM reservation").fetchall()),
    ], separators=(",", ":")).encode("utf-8")
    return sha256(payload).hexdigest()


@contextmanager
def checked_record(path: Path, checkpoint: Path) -> Iterator[sqlite3.Connection | None]:
    """Advance the out-of-restore checkpoint only from its exact current record."""
    with recovery_record(path) as record, recovery_record(checkpoint) as anchor:
        previous = record_digest(record)
        if anchor.execute("SELECT digest FROM checkpoint WHERE id = 1").fetchone() != (previous,):
            yield None
            return
        yield record
        current = record_digest(record)
        if current != previous:
            # The anchor commits before the record. A partial commit blocks dispatch.
            anchor.execute("UPDATE checkpoint SET digest = ? WHERE id = 1", (current,))


def matching_reservations(record: sqlite3.Connection, store: psycopg.Connection) -> bool:
    """Compare every exact reservation while holding the shared store write lock."""
    store.execute("SET LOCAL lock_timeout = '2s'")
    store.execute("LOCK TABLE public.fixture_dispatch_reservation IN SHARE ROW EXCLUSIVE MODE")
    shared = store.execute("""
        SELECT realm, operation_id, user_id, role_id, authorization_id, authorization_hash
        FROM public.fixture_dispatch_reservation
    """).fetchall()
    return sorted(shared) == sorted(record.execute("SELECT * FROM reservation").fetchall())


def reserve_dispatch(
    dsn: str, path: Path, checkpoint: Path, realm: str, identity: tuple[str, ...],
) -> int | Literal[False] | None:
    """Return the new reservation generation, False for reconciliation, or None to block."""
    entry = (realm, *identity)
    with checked_record(path, checkpoint) as record:
        if record is None:
            return None
        with psycopg.connect(dsn, connect_timeout=2) as store:
            state = record.execute("SELECT pending, generation FROM recovery WHERE id = 1").fetchone()
            existing = record.execute(
                "SELECT * FROM reservation WHERE realm = ? AND operation_id = ?", entry[:2],
            ).fetchone()
            if existing is not None:
                return False if existing == entry else None
            if state is None or state[0] != 0 or not matching_reservations(record, store):
                return None
            store.execute("""
                INSERT INTO public.fixture_dispatch_reservation
                    (realm, operation_id, user_id, role_id, authorization_id, authorization_hash)
                VALUES (%s, %s, %s, %s, %s, %s)
            """, entry)
        # PostgreSQL commits first. Sending also requires the anchor and record
        # commits. A partial update leaves a mismatch and blocks new sends.
        record.execute("INSERT INTO reservation VALUES (?, ?, ?, ?, ?, ?)", entry)
    return state[1]


@contextmanager
def fence_dispatch(
    dsn: str, path: Path, checkpoint: Path, generation: int, realm: str, identity: tuple[str, ...],
) -> Iterator[bool]:
    """Serialize the initial HTTP send with the gate transition and store restore."""
    with checked_record(path, checkpoint) as record:
        if record is None:
            yield False
            return
        state = record.execute("SELECT pending, generation FROM recovery WHERE id = 1").fetchone()
        entry = record.execute(
            "SELECT * FROM reservation WHERE realm = ? AND operation_id = ?", (realm, identity[0]),
        ).fetchone()
        if state != (0, generation) or entry != (realm, *identity):
            yield False
            return
        with psycopg.connect(dsn, connect_timeout=2) as store:
            yield matching_reservations(record, store)


def mark_pending(path: Path, checkpoint: Path) -> ReleaseRequest:
    """Close the gate and issue the exact challenge for a new recovery generation."""
    with checked_record(path, checkpoint) as record:
        if record is None:
            raise RuntimeError("fixture recovery record differs from checkpoint")
        updated = record.execute("""
            UPDATE recovery SET pending = 1, generation = generation + 1
            WHERE id = 1 AND pending = 0 RETURNING scope, generation
        """).fetchone()
        if updated is None:
            raise RuntimeError("expected an open fixture recovery gate")
        return ReleaseRequest(*updated, snapshot_digest(record.execute("SELECT * FROM reservation").fetchall()))


def release_recovery(
    dsn: str, path: Path, checkpoint: Path, approval: ReleaseApproval | None,
) -> bool:
    """Release once using the pinned approver and the current recovery challenge."""
    if approval is None:
        return False
    with checked_record(path, checkpoint) as record, psycopg.connect(dsn, connect_timeout=2) as store:
        if record is None:
            return False
        state = record.execute("SELECT scope, generation, approver_key FROM recovery WHERE id = 1 AND pending = 1").fetchone()
        if state is None or not matching_reservations(record, store):
            return False
        scope, generation, approver_key = state
        request = ReleaseRequest(scope, generation, snapshot_digest(record.execute("SELECT * FROM reservation").fetchall()))
        try:
            Ed25519PublicKey.from_public_bytes(approver_key).verify(
                approval.signature, request.signing_payload(approval.expires_at),
            )
        except (InvalidSignature, ValueError):
            return False
        if approval.expires_at <= time():
            return False
        return record.execute(
            "UPDATE recovery SET pending = 0 WHERE id = 1 AND pending = 1 AND generation = ?", (generation,),
        ).rowcount == 1
