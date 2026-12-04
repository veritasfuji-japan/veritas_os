"""Trusted one-shot CI worker, not an agent-facing API.

The trusted harness supplies the disposable deployment and event. Only this
principal's database password crosses stdin; no signing or provider material.
"""
import asyncio
from dataclasses import asdict
import json
import os
from pathlib import Path
import sys

from psycopg.errors import InsufficientPrivilege
from psycopg_pool import AsyncConnectionPool

from veritas_os.policy.keycloak_proposal_association import (
    associate_keycloak_proposal,
    get_keycloak_proposal_association,
)
from veritas_os.policy.keycloak_proposal_ipc import ProposalIPCReceipt
from veritas_os.policy.keycloak_role_grant_binding import (
    KeycloakLabDeployment,
    KeycloakRoleGrantTarget,
)
from veritas_os.storage import db

DENIALS = {
    "issue": "UPDATE public.bind_keycloak_issuance_claims SET state=state",
    "consume": "INSERT INTO public.bind_authorization_consumptions SELECT * FROM public.bind_authorization_consumptions",
    "reserve": "INSERT INTO public.bind_sandbox_dispatch_order SELECT * FROM public.bind_sandbox_dispatch_order",
    "confirm": "SELECT * FROM public.confirm_keycloak_effect(NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL)",
    "receipt": "SELECT public.archive_keycloak_receipt_bundle(NULL,NULL,NULL,NULL,NULL,NULL)",
}


async def run(payload):
    assert set(payload) == {"password", "event_id", "proposal_id", "deployment"}
    assert os.getuid() == os.getgid() == 65534
    assert "PGPASSWORD" not in os.environ and "VERITAS_DATABASE_URL" not in os.environ
    assert not Path("/var/run/docker.sock").exists()
    assert not Path("/run/issuer-key").exists()
    assert not Path("/run/writer-token").exists()
    status = dict(
        line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines()
        if ":" in line
    )
    assert int(status["CapEff"].strip(), 16) == 0
    assert status["NoNewPrivs"].strip() == "1"
    deployment_data = payload["deployment"].copy()
    target = KeycloakRoleGrantTarget(**deployment_data.pop("target"))
    deployment = KeycloakLabDeployment(target=target, **deployment_data)
    assert deployment.require_proposal_association and deployment.require_issuance_claim
    receipt = ProposalIPCReceipt("PROPOSAL_ONLY", payload["proposal_id"])
    async with AsyncConnectionPool(
        conninfo="",
        kwargs={
            "host": os.environ["PGHOST"], "port": os.environ["PGPORT"],
            "dbname": os.environ["PGDATABASE"], "user": os.environ["PGUSER"],
            "password": payload["password"], "connect_timeout": 5,
        },
        min_size=1, max_size=2, open=False,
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

        async def restricted_pool():
            return pool

        # Process-local test wiring, no owner connection or shared host memory.
        original = db.get_pool
        db.get_pool = restricted_pool
        try:
            record = await associate_keycloak_proposal(
                receipt=receipt, event_id=payload["event_id"], deployment=deployment,
            )
            assert record is not None
            assert await get_keycloak_proposal_association(
                record.business_event_key, deployment=deployment,
            ) == record
            assert await associate_keycloak_proposal(
                receipt=receipt, event_id=payload["event_id"], deployment=deployment,
            ) is None
            denials = []
            for label, statement in DENIALS.items():
                try:
                    async with pool.connection() as conn:
                        await conn.execute(statement)
                except InsufficientPrivilege as exc:
                    assert exc.sqlstate == "42501"
                    denials.append(label)
                else:
                    raise RuntimeError("association privilege probe unexpectedly succeeded")
        finally:
            db.get_pool = original
    return {
        "association": asdict(record),
        "duplicate_rejected": True,
        "denials": denials,
        "pid_namespace": os.readlink("/proc/self/ns/pid"),
        "mount_namespace": os.readlink("/proc/self/ns/mnt"),
        "network_namespace": os.readlink("/proc/self/ns/net"),
    }


def main():
    try:
        print(json.dumps({"ready": "association"}), flush=True)
        assert sys.stdin.readline(16) == "begin\n"
        raw = sys.stdin.readline(65537)
        assert 0 < len(raw) <= 65536 and raw.endswith("\n")
        report = asyncio.run(run(json.loads(raw)))
        print(json.dumps(report), flush=True)
        assert sys.stdin.readline(16) == "finish\n"
        print(json.dumps({"finished": "association"}), flush=True)
    except Exception:
        # Never include input, passwords or connection details in logs.
        raise SystemExit("isolated association worker failed") from None


if __name__ == "__main__":
    main()
