"""Exercise provider-local revocation ordering in a disposable Keycloak database."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import time
from uuid import uuid4

import httpx
import psycopg

_ORIGIN = "http://127.0.0.1:18080"
_GATE = 962071
_SCHEMA = """
CREATE TABLE etr07_order_fixture (
    user_id varchar(36) NOT NULL,
    role_id varchar(36) NOT NULL,
    revoked boolean NOT NULL DEFAULT false,
    PRIMARY KEY (user_id, role_id)
);
CREATE FUNCTION etr07_check_role_insert() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    is_revoked boolean;
BEGIN
    SELECT revoked INTO is_revoked
        FROM etr07_order_fixture
        WHERE user_id = NEW.user_id AND role_id = NEW.role_id
        FOR SHARE;
    IF FOUND THEN
        IF is_revoked THEN
            RAISE EXCEPTION 'ETR07_FIXTURE_REVOKED' USING ERRCODE = '42501';
        END IF;
        -- The rehearsal can pause the insert after the row lock is held.
        PERFORM pg_advisory_xact_lock(962071);
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER etr07_role_insert BEFORE INSERT ON user_role_mapping
    FOR EACH ROW EXECUTE FUNCTION etr07_check_role_insert();
"""


def wait_for_blocker(conn: psycopg.Connection, blocker_pid: int, waiter_pid: int | None = None) -> int:
    """Wait for PostgreSQL to report a blocked backend, without guessing from sleep."""
    until = time.monotonic() + 12
    while time.monotonic() < until:
        row = conn.execute(
            """SELECT pid FROM pg_stat_activity
               WHERE %s = ANY(pg_blocking_pids(pid))
                 AND (%s::integer IS NULL OR pid = %s)
               LIMIT 1""",
            (blocker_pid, waiter_pid, waiter_pid),
        ).fetchone()
        if row is not None:
            return row[0]
        time.sleep(0.05)
    raise AssertionError("expected PostgreSQL lock contention was not observed")


def revoke(conn: psycopg.Connection, user_id: str, role_id: str) -> None:
    """Commit one test revocation using the same row the role trigger locks."""
    updated = conn.execute(
        "UPDATE etr07_order_fixture SET revoked = true WHERE user_id = %s AND role_id = %s AND NOT revoked",
        (user_id, role_id),
    )
    if updated.rowcount != 1:
        raise AssertionError("expected exactly one fixture revocation")
    conn.commit()


def mapping_count(conn: psycopg.Connection, user_id: str, role_id: str) -> int:
    """Observe committed direct mappings on an independent connection."""
    return conn.execute(
        "SELECT count(*) FROM user_role_mapping WHERE user_id = %s AND role_id = %s",
        (user_id, role_id),
    ).fetchone()[0]


def run() -> None:
    """Create isolated roles, exercise both orderings, and emit checked evidence."""
    dsn = os.environ["ETR07_FIXTURE_DSN"]
    realm = f"etr07-{uuid4().hex}"
    with (
        httpx.Client(base_url=_ORIGIN, timeout=25, trust_env=False) as client,
        psycopg.connect(dsn, autocommit=True) as observer,
        psycopg.connect(dsn) as control,
        psycopg.connect(dsn) as revoker,
        ThreadPoolExecutor(max_workers=2) as pool,
    ):
        token = client.post("/realms/master/protocol/openid-connect/token", data={
            "grant_type": "password", "client_id": "admin-cli", "username": "fixture-admin",
            "password": os.environ["KC_BOOTSTRAP_ADMIN_PASSWORD"],
        }).raise_for_status().json()["access_token"]
        client.headers["Authorization"] = f"Bearer {token}"
        client.post("/admin/realms", json={"realm": realm, "enabled": True}).raise_for_status()
        root = f"/admin/realms/{realm}"
        client.post(f"{root}/clients", json={"clientId": "etr07-client", "enabled": True}).raise_for_status()
        client_id = client.get(f"{root}/clients", params={"clientId": "etr07-client"}).raise_for_status().json()[0]["id"]
        role_path = f"{root}/clients/{client_id}/roles"
        client.post(role_path, json={"name": "etr07-role"}).raise_for_status()
        role = client.get(f"{role_path}/etr07-role").raise_for_status().json()
        role_id = role["id"]
        observer.execute(_SCHEMA)

        evidence = {}
        for order in ("revocation_first", "mutation_first"):
            created = client.post(f"{root}/users", json={"username": order, "enabled": True}).raise_for_status()
            user_id = created.headers["Location"].rsplit("/", 1)[-1]
            endpoint = f"{root}/users/{user_id}/role-mappings/clients/{client_id}"
            observer.execute(
                "INSERT INTO etr07_order_fixture (user_id, role_id) VALUES (%s, %s)", (user_id, role_id),
            )
            assert mapping_count(observer, user_id, role_id) == 0
            if order == "revocation_first":
                control.execute(
                    "UPDATE etr07_order_fixture SET revoked = true WHERE user_id = %s AND role_id = %s",
                    (user_id, role_id),
                )
                effect = pool.submit(client.post, endpoint, json=[role])
                try:
                    wait_for_blocker(observer, control.info.backend_pid)
                finally:
                    control.commit()
                assert 400 <= effect.result(timeout=28).status_code < 600
                expected = 0
            else:
                control.execute("SELECT pg_advisory_xact_lock(%s)", (_GATE,))
                effect = pool.submit(client.post, endpoint, json=[role])
                try:
                    provider_pid = wait_for_blocker(observer, control.info.backend_pid)
                    revocation = pool.submit(revoke, revoker, user_id, role_id)
                    wait_for_blocker(observer, provider_pid, revoker.info.backend_pid)
                    assert mapping_count(observer, user_id, role_id) == 0
                finally:
                    control.commit()
                assert effect.result(timeout=28).status_code == 204
                revocation.result(timeout=15)
                expected = 1
            observed = mapping_count(observer, user_id, role_id)
            assert observed == expected
            assert observer.execute(
                "SELECT revoked FROM etr07_order_fixture WHERE user_id = %s AND role_id = %s", (user_id, role_id),
            ).fetchone() == (True,)
            evidence[order] = {"postgres_lock_observed": True, "committed_role_mappings": observed}

    Path(os.environ["ETR07_EVIDENCE_PATH"]).write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    run()
