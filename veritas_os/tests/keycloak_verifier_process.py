"""Disposable reconciliation worker, with provider GET-only callbacks.

The trusted lab harness supplies public anchors and read credentials. This
is a process-isolation rehearsal, not independent provider attestation.
"""
import asyncio
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit

import httpx
from psycopg.errors import InsufficientPrivilege
from psycopg_pool import AsyncConnectionPool

from veritas_os.policy.bind_effect_reconciliation import PostgresAtomicEffectStateStore
from veritas_os.policy.keycloak_dispatch_reservation import get_keycloak_dispatch_intent
from veritas_os.policy.keycloak_reconciliation import (
    AUDIT_PAGE_LIMIT, confirm_keycloak_reconciliation, read_verified_keycloak_confirmation,
    _match_audit_event,
)
from veritas_os.policy.keycloak_reconciliation_observation import (
    KeycloakReconciliationObservation, archive_keycloak_reconciliation_observation,
)
from veritas_os.policy.keycloak_receipt_outcome import (
    publish_keycloak_receipts, read_verified_keycloak_receipts,
)
from veritas_os.security.hash import sha256_of_canonical_json
from veritas_os.storage import db
from veritas_os.tests.keycloak_issuer_process import MAX_INPUT, decode

_STAGE = "startup"


def mark(stage):
    global _STAGE
    _STAGE = stage


async def run(payload):
    mark("decode")
    assert set(payload) == {
        "password", "reader_token", "audit_token", "operation_id",
        "reservation_hash", "deployment", "anchors", "artifact", "read_port",
    }
    deployment = decode(payload["deployment"])
    anchors = decode(payload["anchors"])
    operation = payload["operation_id"]
    port = payload["read_port"]
    assert type(port) is int and 1024 <= port <= 65535
    mark("database")
    async with AsyncConnectionPool(
        conninfo="", kwargs={
            "host": os.environ["PGHOST"], "port": os.environ["PGPORT"],
            "dbname": os.environ["PGDATABASE"], "user": os.environ["PGUSER"],
            "password": payload["password"], "connect_timeout": 5,
        }, min_size=1, max_size=2, open=False,
    ) as pool:
        async with pool.connection() as conn:
            cursor = await conn.execute(
                "SELECT session_user, current_user, rolsuper, rolcreaterole, "
                "rolcreatedb, rolreplication, rolbypassrls FROM pg_catalog.pg_roles "
                "WHERE rolname=current_user"
            )
            assert await cursor.fetchone() == (
                os.environ["PGUSER"], os.environ["PGUSER"], False, False, False, False, False,
            )
        for statement in (
            "UPDATE public.bind_keycloak_issuance_claims SET state=state",
            "INSERT INTO public.bind_authorization_consumptions SELECT * FROM public.bind_authorization_consumptions",
            "SELECT * FROM public.commit_keycloak_dispatch_order(NULL,NULL,NULL)",
        ):
            try:
                async with pool.connection() as conn:
                    await conn.execute(statement)
            except InsufficientPrivilege as exc:
                assert exc.sqlstate == "42501"
            else:
                raise RuntimeError("verifier privilege probe accepted")

        async def restricted_pool():
            return pool

        original = db.get_pool
        db.get_pool = restricted_pool
        try:
            mark("lineage")
            store = PostgresAtomicEffectStateStore()
            row = await store.get(operation)
            intent = await get_keycloak_dispatch_intent(operation)
            assert row is not None and row.record_hash == payload["reservation_hash"]
            assert intent is not None and intent.target == deployment.target
            assert intent.deployment_policy_digest == deployment.digest()
            path = urlsplit(intent.endpoint_url).path
            prefix = f"/admin/realms/{intent.target.realm_name}/"
            audit_path = path.removeprefix(prefix)
            role = {"id": intent.target.role_id, "name": intent.target.role_name}
            requests = []

            async def read_only(request):
                assert request.method == "GET"
                requests.append(request.method)

            # The parent supplies a fixed lab-only GET proxy on the bridge.
            # It remains trusted for transport; this is not end-to-end TLS.
            async with httpx.AsyncClient(
                base_url=f"http://host.docker.internal:{port}", trust_env=False,
                follow_redirects=False, timeout=3, event_hooks={"request": [read_only]},
            ) as client:
                async def events(candidate):
                    assert candidate == intent
                    response = await client.get(
                        prefix + "admin-events",
                        headers={"Authorization": "Bearer " + payload["audit_token"]},
                        params={"resourcePath": audit_path, "max": AUDIT_PAGE_LIMIT},
                    )
                    response.raise_for_status()
                    return response.json()

                async def mappings(candidate):
                    assert candidate == intent
                    response = await client.get(
                        path, headers={"Authorization": "Bearer " + payload["reader_token"]},
                    )
                    response.raise_for_status()
                    return [{key: item[key] for key in ("id", "name")} for item in response.json()]

                mark("observe")
                observed_events = await events(intent)
                observed_mappings = await mappings(intent)
                assert isinstance(observed_events, list) and len(observed_events) < AUDIT_PAGE_LIMIT
                assert observed_mappings.count(role) == 1
                candidates = [event for event in observed_events if
                              event.get("resourcePath") == audit_path and event.get("operationType") == "CREATE"]
                event, = candidates
                observation = KeycloakReconciliationObservation(
                    reservation_record_hash=row.record_hash,
                    approved_reference=intent.approved_reference, attempt_id=intent.attempt_id,
                    audit_event_id=event["id"], audit_event_digest=sha256_of_canonical_json(event),
                    direct_mapping_digest=sha256_of_canonical_json(role),
                    mapping_observed_at=datetime.now(UTC),
                )
                assert _match_audit_event(
                    observed_events, intent=intent, observation=observation, reservation=row,
                    writer_user=deployment.writer_user, writer_client=deployment.writer_client,
                )
                assert await archive_keycloak_reconciliation_observation(operation, observation)

                async def missing(_candidate):
                    return []

                inputs = dict(
                    writer_user=deployment.writer_user, writer_client=deployment.writer_client,
                    read_admin_events=events, lab_deployment=deployment,
                )
                mark("confirm")
                assert await confirm_keycloak_reconciliation(
                    operation, **inputs, read_direct_mappings=missing,
                ) is None
                assert await store.get(operation) == row
                confirmed = await confirm_keycloak_reconciliation(
                    operation, **inputs, read_direct_mappings=mappings,
                )
                assert confirmed is not None
                assert await confirm_keycloak_reconciliation(
                    operation, **inputs, read_direct_mappings=mappings,
                ) is None
                verified = await read_verified_keycloak_confirmation(operation)
                assert verified is not None and verified.record == confirmed

            # Parent tests first-write Reader rejection before instructing the
            # worker to publish; the restricted verifier remains the publisher.
            print(json.dumps({"confirmation_hash": confirmed.reconciliation_evidence_hash}), flush=True)
            mark("receipt_barrier")
            assert await asyncio.wait_for(asyncio.to_thread(sys.stdin.readline, 16), 60) == "continue\n"
            mark("receipt")
            bundle = await publish_keycloak_receipts(operation, payload["artifact"], **anchors)
            assert await publish_keycloak_receipts(operation, payload["artifact"], **anchors) == bundle
            assert await read_verified_keycloak_receipts(operation) == bundle
        finally:
            db.get_pool = original
    return {
        "confirmation_hash": confirmed.reconciliation_evidence_hash,
        "receipt_bundle_hash": bundle.bundle_hash,
        "grant_events": len(candidates), "recovery_post_requests": requests.count("POST"),
        "get_requests": len(requests), "negative_mapping_rejected": True,
        "repeat_confirmation_rejected": True, "receipt_idempotent": True,
        "pid_namespace": os.readlink("/proc/self/ns/pid"),
        "mount_namespace": os.readlink("/proc/self/ns/mnt"),
        "network_namespace": os.readlink("/proc/self/ns/net"),
    }


def main():
    try:
        assert os.getuid() == os.getgid() == 65534
        for path in ("/var/run/docker.sock", "/run/writer-token", "/run/issuer-signing-key"):
            assert not Path(path).exists()
        for name in ("PGPASSWORD", "VERITAS_DATABASE_URL", "KC_BOOTSTRAP_ADMIN_PASSWORD",
                     "KEYCLOAK_WRITER_TOKEN", "ISSUER_SIGNING_KEY"):
            assert name not in os.environ
        status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines()
                      if ":" in line)
        assert int(status["CapEff"].strip(), 16) == 0
        assert status["NoNewPrivs"].strip() == "1"
        print(json.dumps({"ready": "verifier"}), flush=True)
        assert sys.stdin.readline(16) == "begin\n"
        mark("stdin")
        raw = sys.stdin.readline(MAX_INPUT + 1)
        assert 0 < len(raw) <= MAX_INPUT and raw.endswith("\n")
        print(json.dumps(asyncio.run(run(json.loads(raw)))), flush=True)
        assert sys.stdin.readline(16) == "finish\n"
        print(json.dumps({"finished": "verifier"}), flush=True)
    except Exception as exc:
        print(json.dumps({"error": "isolated_verifier_failed", "stage": _STAGE,
                          "exception_type": type(exc).__name__}), flush=True)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
