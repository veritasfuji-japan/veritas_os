"""Keep disposable caller reservations outside the shared PostgreSQL restore."""

from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from time import time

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


def initialize(path: Path, scope: str, approver_key: bytes) -> None:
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


def matching_reservations(record: sqlite3.Connection, store: psycopg.Connection) -> bool:
    """Compare every exact reservation while holding the shared store write lock."""
    store.execute("SET LOCAL lock_timeout = '2s'")
    store.execute("LOCK TABLE public.fixture_dispatch_reservation IN SHARE ROW EXCLUSIVE MODE")
    shared = store.execute("""
        SELECT realm, operation_id, user_id, role_id, authorization_id, authorization_hash
        FROM public.fixture_dispatch_reservation
    """).fetchall()
    return sorted(shared) == sorted(record.execute("SELECT * FROM reservation").fetchall())


def reserve_dispatch(dsn: str, path: Path, realm: str, identity: tuple[str, ...]) -> bool | None:
    """Return True for a new reservation, False for reconciliation, or None to block."""
    entry = (realm, *identity)
    with recovery_record(path) as record:
        with psycopg.connect(dsn, connect_timeout=2) as store:
            state = record.execute("SELECT pending FROM recovery WHERE id = 1").fetchone()
            existing = record.execute(
                "SELECT * FROM reservation WHERE realm = ? AND operation_id = ?", entry[:2],
            ).fetchone()
            if existing is not None:
                return False if existing == entry else None
            if state != (0,) or not matching_reservations(record, store):
                return None
            store.execute("""
                INSERT INTO public.fixture_dispatch_reservation
                    (realm, operation_id, user_id, role_id, authorization_id, authorization_hash)
                VALUES (%s, %s, %s, %s, %s, %s)
            """, entry)
        # PostgreSQL commits first. A failure before this second commit leaves a
        # mismatch that blocks new reservations. Sending requires both commits.
        record.execute("INSERT INTO reservation VALUES (?, ?, ?, ?, ?, ?)", entry)
    return True


def mark_pending(path: Path) -> ReleaseRequest:
    """Close the gate and issue the exact challenge for a new recovery generation."""
    with recovery_record(path) as record:
        updated = record.execute("""
            UPDATE recovery SET pending = 1, generation = generation + 1
            WHERE id = 1 AND pending = 0 RETURNING scope, generation
        """).fetchone()
        if updated is None:
            raise RuntimeError("expected an open fixture recovery gate")
        return ReleaseRequest(*updated, snapshot_digest(record.execute("SELECT * FROM reservation").fetchall()))


def release_recovery(dsn: str, path: Path, approval: ReleaseApproval | None) -> bool:
    """Release once using the pinned approver and the current recovery challenge."""
    if approval is None:
        return False
    with recovery_record(path) as record, psycopg.connect(dsn, connect_timeout=2) as store:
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
