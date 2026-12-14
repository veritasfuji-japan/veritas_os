"""Disposable Keycloak caller with a durable before-send reservation."""

from argparse import ArgumentParser
from contextlib import closing, nullcontext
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
from rehearse_keycloak_reservation_recovery import fence_dispatch
from rehearse_keycloak_reservation_recovery import reserve_dispatch as reserve_shared_dispatch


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


def run(journal_path: Path, *, require_shared: bool, pause_before_send: bool = False) -> None:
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
            store = (
                os.environ["ETR07_SHARED_RESERVATION_DSN"],
                Path(os.environ["ETR07_RESERVATION_RECOVERY_RECORD"]),
                Path(os.environ["ETR07_RESERVATION_CHECKPOINT"]),
            )
            shared_reserved = reserve_shared_dispatch(*store, request["realm"], identity)
        except (KeyError, psycopg.Error, sqlite3.Error):
            shared_reserved = None
        if shared_reserved is None:
            print(json.dumps({"dispatches": 0, "observation": "UNKNOWN"}), flush=True)
            return
    if shared_reserved is False or not reserve_dispatch(journal_path, identity):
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

    if pause_before_send:
        print(json.dumps({"dispatches": 0, "observation": "RESERVED"}), flush=True)
        if sys.stdin.readline() != "continue\n":
            return

    endpoint = f"/realms/{request['realm']}/veritas-fixture-execution/users/{UUID(user_id)}/roles/{UUID(role_id)}"
    tls_dir = Path(os.environ["ETR07_TLS_DIR"])
    tls = ssl.create_default_context(cafile=tls_dir / "ca.pem")
    tls.load_cert_chain(tls_dir / "client.pem", tls_dir / "client.key")
    origin = urlsplit(_ORIGIN)
    with closing(HTTPSConnection(origin.hostname, origin.port, timeout=25, context=tls)) as caller:
        fence = (
            fence_dispatch(*store, shared_reserved, request["realm"], identity)
            if require_shared else nullcontext(True)
        )
        sent = False
        try:
            with fence as permitted:
                if permitted:
                    caller.request("POST", endpoint, body=request["body"].encode("utf-8"), headers=request["headers"])
                    sent = True
                    print(json.dumps({"dispatches": 1, "observation": "SENT"}), flush=True)
        except (psycopg.Error, sqlite3.Error):
            if sent:
                raise
        if not sent:
            print(json.dumps({"dispatches": 0, "observation": "UNKNOWN"}), flush=True)
            return
        # Wait for the test controller before reading the response. The crash test kills this process here.
        sys.stdin.read(1)
        with caller.getresponse() as response:
            print(json.dumps({"http_status": response.status}), flush=True)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("journal", type=Path)
    parser.add_argument("--require-shared-reservation", action="store_true")
    parser.add_argument("--pause-before-send", action="store_true")
    arguments = parser.parse_args()
    run(
        arguments.journal, require_shared=arguments.require_shared_reservation,
        pause_before_send=arguments.pause_before_send,
    )
