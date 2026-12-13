"""Keep disposable caller reservations outside the shared PostgreSQL restore."""

from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3

import psycopg


@contextmanager
def recovery_record(path: Path) -> Iterator[sqlite3.Connection]:
    """Lock the existing independent record without recreating it on failure."""
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True)) as record, record:
        record.execute("PRAGMA synchronous = FULL")
        record.execute("BEGIN IMMEDIATE")
        yield record


def initialize(path: Path) -> None:
    """Provision an empty record once for a new disposable rehearsal."""
    with path.open("xb"):
        pass
    with recovery_record(path) as record:
        record.execute("CREATE TABLE recovery (id INTEGER PRIMARY KEY CHECK (id = 1), pending INTEGER NOT NULL)")
        record.execute("INSERT INTO recovery VALUES (1, 0)")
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


def mark_pending(path: Path) -> None:
    """Close the rehearsal gate before the controller restores a quiesced store."""
    with recovery_record(path) as record:
        changed = record.execute("UPDATE recovery SET pending = 1 WHERE id = 1 AND pending = 0").rowcount
        if changed != 1:
            raise RuntimeError("expected an open fixture recovery gate")


def release_recovery(dsn: str, path: Path) -> bool:
    """Explicitly release this rehearsal's gate after exact snapshot comparison."""
    with recovery_record(path) as record, psycopg.connect(dsn, connect_timeout=2) as store:
        if not matching_reservations(record, store):
            return False
        return record.execute("UPDATE recovery SET pending = 0 WHERE id = 1 AND pending = 1").rowcount == 1
