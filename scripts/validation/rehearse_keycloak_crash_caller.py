"""Disposable Keycloak caller with a durable before-send reservation."""

from argparse import ArgumentParser
from contextlib import closing
from http.client import HTTPSConnection
import json
import os
from pathlib import Path
import sqlite3
import ssl
import sys
from urllib.parse import urlsplit
from uuid import UUID

import psycopg

from rehearse_keycloak_provider_order import _ORIGIN, reconcile_proxy_effect


def reserve_dispatch(journal_path: Path, identity: tuple[str, ...]) -> bool:
    """Commit at most one send reservation, refusing conflicting operation identities."""
    with closing(sqlite3.connect(journal_path)) as journal, journal:
        journal.execute("PRAGMA synchronous = FULL")
        journal.execute("""
            CREATE TABLE IF NOT EXISTS dispatch (
                operation_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                role_id TEXT NOT NULL,
                authorization_id TEXT NOT NULL,
                authorization_hash TEXT NOT NULL
            )
        """)
        inserted = journal.execute(
            "INSERT INTO dispatch VALUES (?, ?, ?, ?, ?) ON CONFLICT(operation_id) DO NOTHING",
            identity,
        )
        if inserted.rowcount == 1:
            return True
        existing = journal.execute("SELECT * FROM dispatch WHERE operation_id = ?", (identity[0],)).fetchone()
        if existing != identity:
            raise ValueError("fixture operation identity conflicts with its durable reservation")
        return False


def reserve_shared_dispatch(dsn: str, realm: str, identity: tuple[str, ...]) -> bool:
    """Commit the one shared reservation before any caller can send."""
    with psycopg.connect(dsn, connect_timeout=2) as store:
        inserted = store.execute(
            """INSERT INTO fixture_dispatch_reservation
               (realm, operation_id, user_id, role_id, authorization_id, authorization_hash)
               VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (realm, operation_id) DO NOTHING""",
            (realm, *identity),
        )
        if inserted.rowcount == 1:
            return True
        existing = store.execute(
            """SELECT operation_id, user_id, role_id, authorization_id, authorization_hash
               FROM fixture_dispatch_reservation WHERE realm = %s AND operation_id = %s""",
            (realm, identity[0]),
        ).fetchone()
        if existing != identity:
            raise ValueError("fixture operation identity conflicts with its shared reservation")
        return False


def run(journal_path: Path, *, require_shared: bool) -> None:
    request = json.loads(sys.stdin.readline())
    identity = tuple(request[key] for key in (
        "operation_id", "user_id", "role_id", "authorization_id", "authorization_hash",
    ))
    operation, user_id, role_id, authorization_id, authorization_hash = identity
    operation_id = UUID(operation)
    if not request["realm"].startswith("etr07-"):
        raise ValueError("expected an isolated Keycloak realm")
    shared_reserved = True
    if require_shared:
        try:
            shared_reserved = reserve_shared_dispatch(
                os.environ["ETR07_SHARED_RESERVATION_DSN"], request["realm"], identity,
            )
        except (KeyError, psycopg.Error):
            print(json.dumps({"dispatches": 0, "observation": "UNKNOWN"}), flush=True)
            return
    if not shared_reserved or not reserve_dispatch(journal_path, identity):
        observation = "UNKNOWN"
        try:
            with psycopg.connect(os.environ["ETR07_FIXTURE_DSN"], connect_timeout=2) as reader:
                observation = reconcile_proxy_effect(
                    reader, operation_id, user_id, role_id, (authorization_id, authorization_hash),
                )
        except psycopg.OperationalError:
            pass
        print(json.dumps({"dispatches": 0, "observation": observation}), flush=True)
        return

    endpoint = f"/realms/{request['realm']}/veritas-fixture-execution/users/{UUID(user_id)}/roles/{UUID(role_id)}"
    tls_dir = Path(os.environ["ETR07_TLS_DIR"])
    tls = ssl.create_default_context(cafile=tls_dir / "ca.pem")
    tls.load_cert_chain(tls_dir / "client.pem", tls_dir / "client.key")
    origin = urlsplit(_ORIGIN)
    with closing(HTTPSConnection(origin.hostname, origin.port, timeout=25, context=tls)) as caller:
        caller.request("POST", endpoint, body=request["body"].encode("utf-8"), headers=request["headers"])
        print(json.dumps({"dispatches": 1, "observation": "SENT"}), flush=True)
        # Wait for the test controller before reading the response. The crash test kills this process here.
        sys.stdin.read(1)
        with caller.getresponse() as response:
            print(json.dumps({"http_status": response.status}), flush=True)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("journal", type=Path)
    parser.add_argument("--require-shared-reservation", action="store_true")
    arguments = parser.parse_args()
    run(arguments.journal, require_shared=arguments.require_shared_reservation)
