"""Real-PostgreSQL contention tests for authorization consume-once semantics."""

from __future__ import annotations

import asyncio
import hashlib
import os
from uuid import uuid4

import pytest

from veritas_os.tests.test_rcec_consumption_record_v2 import fields as readback_fields

from veritas_os.policy.live_adapter_bind_authorization_consumption_store import (
    PostgresAtomicAuthorizationConsumptionStore,
    build_authorization_consumption_record,
)
from veritas_os.storage.db import close_pool, get_pool
from veritas_os.policy.native_bind_authorization_consumption import (
    consume_native_bind_authorization,
    NativeAuthorizationConsumptionResult,
    NativeAuthorizationConsumptionError,
)
from veritas_os.tests.test_native_bind_authorization_consumption import (
    consumable as native_consumable_fixture,
    issued as native_issued_fixture,
    api_risk_source as native_source_fixture,
)

from veritas_os.policy.rcec_consumption_record_v2 import (
    RCECConsumptionRecordV2,
    build_rcec_consumption_record_v2,
)
from veritas_os.policy.rcec_postgres_writer import _persist_rcec_consumption_record
from veritas_os.policy.required_control_evidence_commitment import RequiredControlCommitmentBody
from veritas_os.policy.live_adapter_bind_authorization_consumption_store import (
    AuthorizationConsumptionStoreError,
)
from veritas_os.tests.test_rcec_consumption_record_v2 import fields as rcec_fields_fixture

consumable = native_consumable_fixture
issued = native_issued_fixture
api_risk_source = native_source_fixture

pytestmark = [pytest.mark.postgresql, pytest.mark.contention]


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _require_real_postgresql() -> None:
    url = os.getenv("VERITAS_DATABASE_URL", "")
    if not url.startswith("postgresql"):
        pytest.skip("real PostgreSQL service container is required")


def _record(
    token: str,
    *,
    authorization_id: str | None = None,
    idempotency_key: str | None = None,
):
    auth_hash = _digest("authorization:" + token)
    return build_authorization_consumption_record(
        live_adapter_bind_authorization_id=(
            authorization_id or f"laba:v1:sha256:{auth_hash}"
        ),
        live_adapter_bind_authorization_hash=auth_hash,
        idempotency_key=(
            idempotency_key or f"laba-idem:v1:sha256:{_digest('idem:' + token)}"
        ),
        bind_context_hash=_digest("bind-context:" + token),
        execution_intent_id="intent:" + token,
        execution_intent_hash=_digest("intent:" + token),
        endpoint_identity_binding_digest=_digest("endpoint:" + token),
        credential_reference_digest=_digest("credential:" + token),
        credential_scope_binding_digest=_digest("scope:" + token),
        consumed_at="2026-08-23T06:00:00+00:00",
    )


async def _count_rows(
    *, authorization_id: str | None = None, idempotency_key: str | None = None
) -> int:
    pool = await get_pool()
    async with pool.connection() as conn:
        if authorization_id is not None:
            cur = await conn.execute(
                "SELECT count(*) FROM bind_authorization_consumptions "
                "WHERE authorization_id = %s",
                (authorization_id,),
            )
        elif idempotency_key is not None:
            cur = await conn.execute(
                "SELECT count(*) FROM bind_authorization_consumptions "
                "WHERE idempotency_key = %s",
                (idempotency_key,),
            )
        else:
            raise AssertionError("one lookup key is required")
        row = await cur.fetchone()
    return int(row[0]) if row else 0


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "query", "evidence", "legacy", "duplicate_outer", "duplicate_nested",
    "column_mismatch", "rehashed_history", "missing",
])
async def test_real_postgres_rcec_readback_fixture(readback_fields, case):
    """Synthetic rows only; this does not exercise the unmerged 04B writer."""
    from datetime import datetime

    from veritas_os.policy.live_adapter_bind_authorization_consumption_store import (
        AuthorizationConsumptionStoreError,
    )
    from veritas_os.policy.rcec_consumption_record_v2 import build_rcec_consumption_record_v2
    from veritas_os.policy.rcec_postgres_reader import _read_rcec_consumption_record
    from veritas_os.policy.required_control_evidence_commitment import RequiredControlCommitmentBody

    _require_real_postgresql()
    token = uuid4().hex
    body = RequiredControlCommitmentBody.model_validate({
        **readback_fields,
        "authorization_id": "rcec-readback-auth:" + token,
        "idempotency_key": "rcec-readback-idem:" + token,
        "capability_class": "AUTHORITATIVE_EVIDENCE" if case == "evidence" else "AUTHORITATIVE_QUERY",
    })
    record = build_rcec_consumption_record_v2(body)
    try:
        pool = await get_pool()
        if case == "legacy":
            record = _record(token, authorization_id=body.authorization_id, idempotency_key=body.idempotency_key)
        elif case == "rehashed_history":
            record = build_rcec_consumption_record_v2(RequiredControlCommitmentBody.model_validate({
                **body.model_dump(), "route_id": "changed-route",
            }))
        raw = record.model_dump_json()
        if case == "duplicate_outer":
            raw = '{"format_version":"v1",' + raw[1:]
        if case == "duplicate_nested":
            modified = raw.replace('"required_control_commitment":{', '"required_control_commitment":{"required":false,', 1)
            assert modified != raw
            raw = modified
        if case != "missing":
            async with pool.connection() as conn:
                await conn.execute(
                    "INSERT INTO bind_authorization_consumptions "
                    "(consumption_id, consumption_hash, authorization_id, authorization_hash, "
                    "idempotency_key, bind_context_hash, execution_intent_id, execution_intent_hash, "
                    "consumed_at, record) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,CAST(%s AS json))",
                    (
                        record.consumption_id, record.consumption_hash,
                        record.live_adapter_bind_authorization_id, record.live_adapter_bind_authorization_hash,
                        record.idempotency_key, "0" * 64 if case == "column_mismatch" else record.bind_context_hash,
                        record.execution_intent_id, record.execution_intent_hash,
                        datetime.fromisoformat(record.consumed_at), raw,
                    ),
                )
        if case in {"query", "evidence"}:
            assert await _read_rcec_consumption_record(expected_historical_body=body) == record
            assert await _read_rcec_consumption_record(expected_historical_body=body) == record
        else:
            with pytest.raises(AuthorizationConsumptionStoreError, match="RCEC_V2_READ_FAILED_OR_INVALID"):
                await _read_rcec_consumption_record(expected_historical_body=body)
        assert await _count_rows(authorization_id=body.authorization_id) == (0 if case == "missing" else 1)
        if case == "legacy":
            assert await PostgresAtomicAuthorizationConsumptionStore().get(body.authorization_id) == record
    finally:
        await close_pool()


@pytest.mark.asyncio
async def test_real_postgres_allows_exactly_one_concurrent_consumer() -> None:
    """32 concurrent workers racing one authorization produce one winner."""
    _require_real_postgresql()
    token = uuid4().hex
    record = _record(token)
    store = PostgresAtomicAuthorizationConsumptionStore()

    try:
        # Create and close pool workers on this test's event loop. Opening once
        # also keeps the race focused on consumption, not lazy pool creation.
        await get_pool()
        outcomes = await asyncio.gather(*(store.consume_once(record) for _ in range(32)))

        assert outcomes.count(True) == 1
        assert outcomes.count(False) == 31
        assert (
            await _count_rows(authorization_id=record.live_adapter_bind_authorization_id)
            == 1
        )
    finally:
        await close_pool()


@pytest.mark.asyncio
async def test_real_postgres_idempotency_key_is_unique_across_authorizations() -> None:
    """Different authorization IDs cannot consume the same idempotency key."""
    _require_real_postgresql()
    token = uuid4().hex
    shared_idempotency_key = f"laba-idem:v1:sha256:{_digest('shared:' + token)}"
    first = _record(
        token + ":a",
        idempotency_key=shared_idempotency_key,
    )
    second = _record(
        token + ":b",
        idempotency_key=shared_idempotency_key,
    )
    assert (
        first.live_adapter_bind_authorization_id
        != second.live_adapter_bind_authorization_id
    )

    store = PostgresAtomicAuthorizationConsumptionStore()
    try:
        await get_pool()
        outcomes = await asyncio.gather(
            store.consume_once(first),
            store.consume_once(second),
        )

        assert sorted(outcomes) == [False, True]
        assert await _count_rows(idempotency_key=shared_idempotency_key) == 1
    finally:
        await close_pool()


@pytest.mark.skipif(
    not os.getenv("VERITAS_DATABASE_URL", "").startswith("postgresql"),
    reason="real PostgreSQL service container is required",
)
@pytest.mark.asyncio
async def test_native_v2_real_verification_and_postgres_race(consumable) -> None:
    """Genuine API lineage, real signatures and four full consumers: one row."""
    authorization, inputs, _ = consumable
    try:
        await get_pool()
        store = PostgresAtomicAuthorizationConsumptionStore()
        outcomes = await asyncio.gather(
            *(
                consume_native_bind_authorization(
                    authorization,
                    **inputs,
                    consumption_store=store,
                )
                for _ in range(4)
            ),
            return_exceptions=True,
        )
        winners = [
            x for x in outcomes if isinstance(x, NativeAuthorizationConsumptionResult)
        ]
        assert len(winners) == 1, outcomes
        assert winners[0].durable_store_used
        losers = [
            x for x in outcomes if isinstance(x, NativeAuthorizationConsumptionError)
        ]
        assert len(losers) == 3
        assert all(str(x) == "NABC_ALREADY_CONSUMED" for x in losers)
        assert await _count_rows(authorization_id=authorization.authorization_id) == 1
        assert await _count_rows(idempotency_key=authorization.idempotency_key) == 1
        assert not winners[0].credential_material_accessed
        assert not winners[0].bind_invoked
        assert not winners[0].external_action_executed
    finally:
        await close_pool()


rcec_fields = rcec_fields_fixture


def _rcec_body(rcec_fields, token, **changes):
    return RequiredControlCommitmentBody.model_validate({
        **rcec_fields,
        "authorization_id": "rcec-test-auth:" + token,
        "idempotency_key": "rcec-test-idem:" + token,
        **changes,
    })


@pytest.mark.asyncio
@pytest.mark.parametrize("capability", ["AUTHORITATIVE_QUERY", "AUTHORITATIVE_EVIDENCE"])
async def test_real_postgres_rcec_v2_atomic_row(rcec_fields, capability):
    """One row contains both consumption lineage and the complete commitment."""
    _require_real_postgresql()
    body = _rcec_body(rcec_fields, uuid4().hex, capability_class=capability)
    record = build_rcec_consumption_record_v2(body)
    try:
        pool = await get_pool()
        assert await _persist_rcec_consumption_record(record, expected_historical_body=body) is True
        assert await _persist_rcec_consumption_record(record, expected_historical_body=body) is False
        async with pool.connection() as conn:
            cur = await conn.execute(
                "SELECT consumption_id, consumption_hash, authorization_id, authorization_hash, "
                "idempotency_key, bind_context_hash, execution_intent_id, execution_intent_hash, "
                "consumed_at, record FROM bind_authorization_consumptions WHERE authorization_id=%s",
                (body.authorization_id,),
            )
            rows = await cur.fetchall()
        assert len(rows) == 1
        row = rows[0]
        assert row[:8] == (
            record.consumption_id, record.consumption_hash, body.authorization_id,
            body.authorization_hash, body.idempotency_key, body.bind_context_hash,
            body.execution_intent_id, body.execution_intent_hash,
        )
        from datetime import datetime

        assert row[8] == datetime.fromisoformat(record.consumed_at)
        assert RCECConsumptionRecordV2.model_validate(row[9]) == record
        # An older v1 reader must fail closed, not reinterpret the v2 row.
        with pytest.raises(AuthorizationConsumptionStoreError, match="LABAC_POSTGRES_CONSUMPTION_READ_FAILED"):
            await PostgresAtomicAuthorizationConsumptionStore().get(body.authorization_id)
    finally:
        await close_pool()


@pytest.mark.asyncio
@pytest.mark.parametrize("shared", ["authorization_id", "idempotency_key"])
async def test_real_postgres_rcec_cross_version_uniqueness(rcec_fields, shared):
    """The v1 and v2 namespaces still share BOTH existing uniqueness indexes."""
    _require_real_postgresql()
    token = uuid4().hex
    body = _rcec_body(rcec_fields, token)
    v2 = build_rcec_consumption_record_v2(body)
    v1 = _record(
        token + ":legacy",
        authorization_id=body.authorization_id if shared == "authorization_id" else None,
        idempotency_key=body.idempotency_key if shared == "idempotency_key" else None,
    )
    try:
        await get_pool()
        outcomes = await asyncio.gather(
            PostgresAtomicAuthorizationConsumptionStore().consume_once(v1),
            _persist_rcec_consumption_record(v2, expected_historical_body=body),
        )
        assert sorted(outcomes) == [False, True]
        assert await _count_rows(**{shared: getattr(body, shared)}) == 1
    finally:
        await close_pool()


@pytest.mark.asyncio
async def test_real_postgres_rcec_invalid_history_writes_nothing(rcec_fields):
    _require_real_postgresql()
    body = _rcec_body(rcec_fields, uuid4().hex)
    record = build_rcec_consumption_record_v2(body)
    different = RequiredControlCommitmentBody.model_validate({
        **body.model_dump(), "route_id": "different-route",
    })
    try:
        await get_pool()
        with pytest.raises(AuthorizationConsumptionStoreError, match="RCEC_V2_RECORD_INVALID"):
            await _persist_rcec_consumption_record(record, expected_historical_body=different)
        assert await _count_rows(authorization_id=body.authorization_id) == 0
        assert await _count_rows(idempotency_key=body.idempotency_key) == 0
    finally:
        await close_pool()


# RCEC-05A: existing production storage primitives, synthetic historical
# inputs, real PostgreSQL transactions. No authorization or dispatch is run.
@pytest.mark.asyncio
@pytest.mark.parametrize("capability", ["AUTHORITATIVE_QUERY", "AUTHORITATIVE_EVIDENCE"])
async def test_real_postgres_rcec_integrated_roundtrip(rcec_fields, capability):
    """Read back the actual writer's committed row through a fresh pool."""
    from veritas_os.policy.rcec_postgres_reader import _read_rcec_consumption_record

    _require_real_postgresql()
    body = _rcec_body(rcec_fields, uuid4().hex, capability_class=capability)
    record = build_rcec_consumption_record_v2(body)
    try:
        assert await _persist_rcec_consumption_record(
            record, expected_historical_body=body
        ) is True
        await close_pool()
        # Pool replacement, not a PostgreSQL server restart or crash.
        assert await _read_rcec_consumption_record(expected_historical_body=body) == record
        assert await _persist_rcec_consumption_record(
            record, expected_historical_body=body
        ) is False
        assert await _read_rcec_consumption_record(expected_historical_body=body) == record
        assert await _count_rows(authorization_id=body.authorization_id) == 1
        assert await _count_rows(idempotency_key=body.idempotency_key) == 1
    finally:
        await close_pool()


@pytest.mark.asyncio
@pytest.mark.parametrize("shared", ["authorization_id", "idempotency_key"])
async def test_real_postgres_rcec_integrated_v2_race(rcec_fields, shared):
    """Two distinct v2 histories, sixteen attempts, one durable winner."""
    from veritas_os.policy.rcec_postgres_reader import _read_rcec_consumption_record

    _require_real_postgresql()
    token = uuid4().hex
    first = _rcec_body(rcec_fields, token + ":a")
    second = _rcec_body(
        rcec_fields, token + ":b", **{shared: getattr(first, shared)}
    )
    bodies = (first, second)
    records = tuple(build_rcec_consumption_record_v2(body) for body in bodies)
    assert records[0].consumption_id != records[1].consumption_id
    gate = asyncio.Event()

    async def attempt(index):
        await gate.wait()
        return await _persist_rcec_consumption_record(
            records[index], expected_historical_body=bodies[index]
        )

    try:
        await get_pool()
        tasks = [asyncio.create_task(attempt(i % 2)) for i in range(16)]
        gate.set()
        outcomes = await asyncio.gather(*tasks, return_exceptions=True)
        assert all(type(value) is bool for value in outcomes), outcomes
        assert outcomes.count(True) == 1 and outcomes.count(False) == 15
        winner = outcomes.index(True) % 2
        loser = 1 - winner
        await close_pool()
        assert await _read_rcec_consumption_record(
            expected_historical_body=bodies[winner]
        ) == records[winner]
        with pytest.raises(AuthorizationConsumptionStoreError, match="RCEC_V2_READ_FAILED_OR_INVALID"):
            await _read_rcec_consumption_record(expected_historical_body=bodies[loser])
        assert await _count_rows(**{shared: getattr(first, shared)}) == 1
        assert await _count_rows(authorization_id=bodies[winner].authorization_id) == 1
        assert await _count_rows(idempotency_key=bodies[winner].idempotency_key) == 1
    finally:
        await close_pool()


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["before_commit", "after_commit"])
async def test_real_postgres_rcec_integrated_fault_boundary(rcec_fields, monkeypatch, phase):
    """Actual DB rollback/commit; injected Python errors, not network ACK loss."""
    from contextlib import asynccontextmanager

    from veritas_os.policy.rcec_postgres_reader import _read_rcec_consumption_record
    from veritas_os.storage import db

    _require_real_postgresql()
    body = _rcec_body(rcec_fields, uuid4().hex)
    record = build_rcec_consumption_record_v2(body)
    events = []
    try:
        real_pool = await get_pool()

        class ObservedConnection:
            def __init__(self, conn):
                self.conn = conn

            @property
            def info(self):
                return self.conn.info

            async def execute(self, sql, params=None):
                if sql.startswith("INSERT INTO bind_authorization_consumptions"):
                    events.append("insert")
                return await self.conn.execute(sql, params)

            @asynccontextmanager
            async def transaction(self):
                async with self.conn.transaction():
                    yield
                    if phase == "before_commit":
                        events.append("injected_before_commit")
                        raise RuntimeError("synthetic failure inside real transaction")
                events.append("real_transaction_exit")

        class ObservedPool:
            @asynccontextmanager
            async def connection(self):
                events.append("connection")
                async with real_pool.connection() as conn:
                    yield ObservedConnection(conn)
                events.append("real_pool_exit")
                if phase == "after_commit":
                    events.append("injected_after_commit")
                    raise RuntimeError("synthetic caller acknowledgement loss")

        async def get_observed_pool():
            return ObservedPool()

        with monkeypatch.context() as patch:
            patch.setattr(db, "get_pool", get_observed_pool)
            with pytest.raises(AuthorizationConsumptionStoreError) as caught:
                await _persist_rcec_consumption_record(record, expected_historical_body=body)
            assert str(caught.value) == "RCEC_V2_STORE_FAILED_OR_UNKNOWN"
        assert events.count("insert") == 1 and events.count("connection") == 1
        if phase == "before_commit":
            assert events == ["connection", "insert", "injected_before_commit"]
        else:
            assert events == [
                "connection", "insert", "real_transaction_exit",
                "real_pool_exit", "injected_after_commit",
            ]
        # Read-only observation from a new pool. Never retry the unknown write.
        await close_pool()
        if phase == "before_commit":
            assert await _count_rows(authorization_id=body.authorization_id) == 0
            assert await _count_rows(idempotency_key=body.idempotency_key) == 0
            with pytest.raises(AuthorizationConsumptionStoreError, match="RCEC_V2_READ_FAILED_OR_INVALID"):
                await _read_rcec_consumption_record(expected_historical_body=body)
        else:
            assert await _count_rows(authorization_id=body.authorization_id) == 1
            assert await _count_rows(idempotency_key=body.idempotency_key) == 1
            assert await _read_rcec_consumption_record(expected_historical_body=body) == record
    finally:
        await close_pool()


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["column", "coordinated_rehash"])
async def test_real_postgres_rcec_integrated_corruption_rejected(rcec_fields, mutation):
    """Test-only mutation of our unique synthetic row; reader never repairs."""
    from veritas_os.policy.rcec_postgres_reader import _read_rcec_consumption_record
    from psycopg.types.json import Jsonb

    _require_real_postgresql()
    body = _rcec_body(rcec_fields, uuid4().hex)
    record = build_rcec_consumption_record_v2(body)
    try:
        assert await _persist_rcec_consumption_record(
            record, expected_historical_body=body
        ) is True
        assert await _read_rcec_consumption_record(expected_historical_body=body) == record
        pool = await get_pool()
        async with pool.connection() as conn:
            if mutation == "column":
                cur = await conn.execute(
                    "UPDATE bind_authorization_consumptions SET bind_context_hash=%s "
                    "WHERE consumption_id=%s AND authorization_id=%s RETURNING consumption_id",
                    ("0" * 64, record.consumption_id, body.authorization_id),
                )
                assert await cur.fetchone() == (record.consumption_id,)
            else:
                altered_body = RequiredControlCommitmentBody.model_validate({
                    **body.model_dump(), "route_id": "changed-route",
                })
                altered = build_rcec_consumption_record_v2(altered_body)
                cur = await conn.execute(
                    "UPDATE bind_authorization_consumptions SET consumption_id=%s, "
                    "consumption_hash=%s, record=%s WHERE consumption_id=%s AND authorization_id=%s "
                    "RETURNING consumption_id",
                    (altered.consumption_id, altered.consumption_hash,
                     Jsonb(altered.model_dump(mode="json")), record.consumption_id,
                     body.authorization_id),
                )
                assert await cur.fetchone() == (altered.consumption_id,)
        await close_pool()
        with pytest.raises(AuthorizationConsumptionStoreError, match="RCEC_V2_READ_FAILED_OR_INVALID"):
            await _read_rcec_consumption_record(expected_historical_body=body)
        assert await _count_rows(authorization_id=body.authorization_id) == 1
        assert await _count_rows(idempotency_key=body.idempotency_key) == 1
    finally:
        await close_pool()


# RCEC-05B: a separate, disposable PostgreSQL instance, never the existing
# service container. The dedicated CI lane already runs this test module.
@pytest.mark.asyncio
async def test_real_postgres_rcec_server_restart(rcec_fields, monkeypatch, record_property):
    """Actual graceful server stop/start, same volume, fresh pool, no effect."""
    import json
    import re
    import subprocess
    import sys
    from pathlib import Path

    from psycopg import AsyncConnection, OperationalError
    from veritas_os.policy.rcec_postgres_reader import _read_rcec_consumption_record

    # This destructive infrastructure operation is NOT a generic PG test.
    # A local or unrelated CI invocation may not stop/start any container.
    if os.getenv("GITHUB_WORKFLOW") != "Bind Authorization Consumption PostgreSQL":
        pytest.skip("dedicated disposable PostgreSQL restart CI lane only")
    assert os.getenv("GITHUB_ACTIONS") == "true"
    assert os.getenv("GITHUB_JOB") == "consumption-contention"
    assert os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
    assert os.getenv("VERITAS_DATABASE_URL") == (
        "postgresql+psycopg://veritas:veritas_test@localhost:5432/veritas_test"
    )
    root = Path(__file__).resolve().parents[2]
    assert (root / "alembic.ini").is_file()
    assert subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=root, text=True
    ).strip() == os.environ["GITHUB_SHA"]

    def docker(*args, timeout=30):
        return subprocess.run(
            ["docker", "--host", "unix:///var/run/docker.sock", *args],
            check=True, capture_output=True, text=True, timeout=timeout,
        ).stdout.strip()

    async def ready(dsn):
        # Bounded retries of a readiness query only; never retry a write.
        for _ in range(40):
            try:
                conn = await AsyncConnection.connect(dsn, connect_timeout=2, autocommit=True)
                async with conn:
                    cur = await conn.execute("SELECT 1")
                    if await cur.fetchone() == (1,):
                        return
            except OperationalError:
                pass
            await asyncio.sleep(0.5)
        raise AssertionError("isolated PostgreSQL readiness failed")

    async def server_identity(dsn):
        conn = await AsyncConnection.connect(dsn, connect_timeout=2, autocommit=True)
        async with conn:
            cur = await conn.execute(
                "SELECT pg_postmaster_start_time(), system_identifier::text, "
                "current_database(), pg_is_in_recovery(), "
                "current_setting('fsync'), current_setting('full_page_writes'), "
                "current_setting('data_directory') FROM pg_control_system()"
            )
            identity = await cur.fetchone()
        assert identity is not None
        assert identity[2:] == (
            "rcec_restart", False, "on", "on", "/var/lib/postgresql/data",
        )
        return identity

    async def raw_digest(authorization_id):
        pool = await get_pool()
        async with pool.connection() as conn:
            cursor = await conn.execute(
                "SELECT record::text FROM bind_authorization_consumptions "
                "WHERE authorization_id=%s", (authorization_id,),
            )
            rows = await cursor.fetchall()
        assert len(rows) == 1 and type(rows[0][0]) is str
        return hashlib.sha256(rows[0][0].encode("utf-8")).hexdigest()

    token = uuid4().hex
    name = "veritas-rcec-restart-" + token
    label = "io.veritas.rcec.restart"
    # Use the already provisioned CI image; no external image pull.
    image = docker("image", "inspect", "--format", "{{.Id}}", "postgres:16")
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", image)
    container_id = None
    await close_pool()
    try:
        created = docker(
            "create", "--pull=never", "--name", name, "--label", label + "=" + token,
            "--publish", "127.0.0.1::5432", "--env", "POSTGRES_USER=rcec_restart",
            "--env", "POSTGRES_PASSWORD=rcec_test_only", "--env", "POSTGRES_DB=rcec_restart",
            image,
        )
        assert re.fullmatch(r"[0-9a-f]{64}", created)
        container_id = created
        assert docker("inspect", "--format", '{{index .Config.Labels "io.veritas.rcec.restart"}}',
                      container_id) == token
        assert docker("inspect", "--format", "{{.Image}}", container_id) == image
        mounts = json.loads(docker("inspect", "--format", "{{json .Mounts}}", container_id))
        data_mounts = [mount for mount in mounts if mount["Destination"] == "/var/lib/postgresql/data"]
        assert len(data_mounts) == 1 and data_mounts[0]["Type"] == "volume"
        volume = data_mounts[0]["Name"]
        assert volume
        docker("start", container_id)
        binding = docker("port", container_id, "5432/tcp")
        assert re.fullmatch(r"127\.0\.0\.1:[0-9]{1,5}", binding)
        port = int(binding.rsplit(":", 1)[1])
        assert 1024 <= port <= 65535 and port != 5432
        dsn = f"postgresql://rcec_restart:rcec_test_only@127.0.0.1:{port}/rcec_restart"
        await ready(dsn)
        before = await server_identity(dsn)
        record_property("source_sha", os.environ["GITHUB_SHA"])
        record_property("image_id", image)
        record_property("container_id", container_id)
        record_property("data_volume", volume)
        record_property("system_identifier", before[1])
        record_property("postmaster_started_before", before[0].isoformat())
        record_property("loopback_port_before", str(port))
        record_property("fsync_full_page_writes", "on/on")

        # Only the disposable database receives migrations and synthetic writes.
        with monkeypatch.context() as patch:
            patch.setenv("VERITAS_DATABASE_URL", dsn)
            patch.setenv("VERITAS_DB_POOL_MIN_SIZE", "1")
            patch.setenv("VERITAS_DB_POOL_MAX_SIZE", "2")
            patch.setenv("VERITAS_DB_CONNECT_TIMEOUT", "2")
            patch.setenv("VERITAS_DB_STATEMENT_TIMEOUT_MS", "5000")
            try:
                subprocess.run(
                    [sys.executable, "-m", "alembic", "upgrade", "head"],
                    cwd=root, check=True, timeout=120,
                )
                bodies = [
                    _rcec_body(rcec_fields, token + ":" + capability,
                               capability_class=capability)
                    for capability in ("AUTHORITATIVE_QUERY", "AUTHORITATIVE_EVIDENCE")
                ]
                records = [build_rcec_consumption_record_v2(body) for body in bodies]
                digests = []
                for body, record in zip(bodies, records, strict=True):
                    assert await _persist_rcec_consumption_record(
                        record, expected_historical_body=body
                    ) is True
                    assert await _read_rcec_consumption_record(expected_historical_body=body) == record
                    digests.append(await raw_digest(body.authorization_id))
                await close_pool()

                # Docker stop/start is an actual graceful PostgreSQL server
                # restart, not an API or connection pool replacement.
                docker("stop", "--time", "10", container_id, timeout=30)
                assert docker("inspect", "--format", "{{.State.Running}}", container_id) == "false"
                assert docker("inspect", "--format", "{{.State.ExitCode}}", container_id) == "0"
                record_property("container_stopped", "true")
                record_property("graceful_exit_code", "0")
                with pytest.raises(OperationalError):
                    await AsyncConnection.connect(dsn, connect_timeout=2)
                with pytest.raises(AuthorizationConsumptionStoreError,
                                   match="^RCEC_V2_READ_FAILED_OR_INVALID$"):
                    await asyncio.wait_for(
                        _read_rcec_consumption_record(expected_historical_body=bodies[0]),
                        timeout=45,
                    )
                await close_pool()
                record_property("offline_read_refused", "true")

                # One new history attempted while the server is stopped.
                # Never retry this unknown write, even after recovery.
                offline = _rcec_body(rcec_fields, token + ":offline")
                offline_record = build_rcec_consumption_record_v2(offline)
                with pytest.raises(AuthorizationConsumptionStoreError,
                                   match="^RCEC_V2_STORE_FAILED_OR_UNKNOWN$"):
                    await asyncio.wait_for(
                        _persist_rcec_consumption_record(
                            offline_record, expected_historical_body=offline
                        ), timeout=45,
                    )
                await close_pool()
                record_property("offline_write_refused", "true")

                docker("start", container_id)
                assert docker("inspect", "--format", "{{.State.Running}}", container_id) == "true"
                # A dynamically published host port can change after stop/start.
                # Re-discover only from this exact container, not an arbitrary DSN.
                assert docker("inspect", "--format",
                              '{{index .Config.Labels "io.veritas.rcec.restart"}}',
                              container_id) == token
                assert docker("inspect", "--format", "{{.Image}}", container_id) == image
                assert json.loads(docker(
                    "inspect", "--format", "{{json .Mounts}}", container_id
                )) == mounts
                restarted_binding = docker("port", container_id, "5432/tcp")
                assert re.fullmatch(r"127\.0\.0\.1:[0-9]{1,5}", restarted_binding)
                restarted_port = int(restarted_binding.rsplit(":", 1)[1])
                assert 1024 <= restarted_port <= 65535 and restarted_port != 5432
                restarted_dsn = (
                    f"postgresql://rcec_restart:rcec_test_only@127.0.0.1:"
                    f"{restarted_port}/rcec_restart"
                )
                await ready(restarted_dsn)
                after = await server_identity(restarted_dsn)
                assert after[0] > before[0] and after[1:] == before[1:]
                # Change the application's DSN only after the same cluster is proven.
                # The outage pool has already been closed; the next read opens a new one.
                patch.setenv("VERITAS_DATABASE_URL", restarted_dsn)
                record_property("loopback_port_after", str(restarted_port))
                record_property("postmaster_started_after", after[0].isoformat())
                record_property("same_data_volume_and_system", "true")

                for body, record, digest in zip(bodies, records, digests, strict=True):
                    assert await _read_rcec_consumption_record(expected_historical_body=body) == record
                    assert await raw_digest(body.authorization_id) == digest
                    # This is a negative replay control for a KNOWN committed
                    # history, not a retry of the unknown offline attempt.
                    assert await _persist_rcec_consumption_record(
                        record, expected_historical_body=body
                    ) is False
                    assert await _count_rows(authorization_id=body.authorization_id) == 1
                    assert await _count_rows(idempotency_key=body.idempotency_key) == 1
                    assert await raw_digest(body.authorization_id) == digest
                    record_property(body.capability_class + "_consumption_hash", record.consumption_hash)
                    record_property(body.capability_class + "_raw_json_sha256", digest)
                    record_property(body.capability_class + "_replay_refused", "true")
                assert await _count_rows(authorization_id=offline.authorization_id) == 0
                assert await _count_rows(idempotency_key=offline.idempotency_key) == 0
                with pytest.raises(AuthorizationConsumptionStoreError,
                                   match="^RCEC_V2_READ_FAILED_OR_INVALID$"):
                    await _read_rcec_consumption_record(expected_historical_body=offline)
                record_property("offline_attempt_rows", "0")
                record_property("offline_attempt_retried", "false")
                record_property("execution_authority", "false")
            finally:
                await close_pool()
    finally:
        if container_id is not None:
            # Only the container created above and its anonymous volume.
            docker("rm", "--force", "--volumes", container_id)


# RCEC-05C: actual TCP response loss on a test-owned loopback relay. No
# production transport, server setting, writer or reader is modified.
@pytest.mark.asyncio
@pytest.mark.parametrize("capability", ["AUTHORITATIVE_QUERY", "AUTHORITATIVE_EVIDENCE"])
async def test_real_postgres_rcec_tcp_commit_response_loss(
    rcec_fields, monkeypatch, record_property, capability,
):
    """Observe real server CommandComplete(COMMIT), drop it, close client TCP."""
    import struct
    import subprocess
    from pathlib import Path

    from psycopg import AsyncConnection
    from veritas_os.policy.rcec_postgres_reader import _read_rcec_consumption_record

    if os.getenv("GITHUB_WORKFLOW") != "Bind Authorization Consumption PostgreSQL":
        pytest.skip("dedicated PostgreSQL TCP fault CI lane only")
    assert os.getenv("GITHUB_ACTIONS") == "true"
    assert os.getenv("GITHUB_JOB") == "consumption-contention"
    assert os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
    assert os.getenv("VERITAS_DATABASE_URL") == (
        "postgresql+psycopg://veritas:veritas_test@localhost:5432/veritas_test"
    )
    root = Path(__file__).resolve().parents[2]
    assert subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=root, text=True
    ).strip() == os.environ["GITHUB_SHA"]

    # Only the ephemeral CI service and a loopback-only test relay. Disable
    # encryption on these test connections so protocol framing is observable.
    # This is not a change to VERITAS production TLS policy.
    direct_dsn = (
        "postgresql://veritas:veritas_test@127.0.0.1:5432/veritas_test"
        "?sslmode=disable&gssencmode=disable"
    )
    token = uuid4().hex
    control = _rcec_body(rcec_fields, token + ":control", capability_class=capability)
    target = _rcec_body(rcec_fields, token + ":loss", capability_class=capability)
    control_record = build_rcec_consumption_record_v2(control)
    target_record = build_rcec_consumption_record_v2(target)
    # Prepare the synthetic custody pin before the write/ACK-loss experiment.
    from veritas_os.tests.test_rcec_historical_custody import fixture_bundle
    from veritas_os.policy.rcec_historical_readback import (
        RCECHistoricalCustodyBytes, RCECHistoricalReadbackHold,
        rehearse_rcec_historical_readback,
    )

    _, _, custody_raw, custody_objects, custody_pin = fixture_bundle(
        target.model_dump(), capability,
        target.current_human_approval_proof_digest is not None,
    )

    async def load_custody(expected):
        assert expected == custody_pin
        return RCECHistoricalCustodyBytes(custody_raw, custody_objects)

    events = []
    relay_errors = []
    handlers = set()
    armed = False
    dropped = asyncio.Event()

    async def forward_client(source, destination):
        while data := await source.read(65536):
            destination.write(data)
            await destination.drain()

    async def forward_server(source, destination):
        # PostgreSQL backend protocol v3 messages have a type byte and
        # length (including the four length bytes). Do not log payloads.
        while True:
            header = await source.readexactly(5)
            length = struct.unpack("!I", header[1:])[0]
            if not 4 <= length <= 16 * 1024 * 1024:
                raise AssertionError("unexpected backend frame length")
            payload = await source.readexactly(length - 4)
            if header[:1] == b"C":
                if payload == b"INSERT 0 1\x00":
                    events.append("insert_complete")
                elif payload == b"COMMIT\x00":
                    if armed:
                        # The server has completed COMMIT. Never forward
                        # this frame or subsequent ReadyForQuery. Abort the
                        # real client socket before returning from the relay.
                        events.append("commit_complete_withheld")
                        destination.transport.abort()
                        dropped.set()
                        return
                    events.append("commit_complete_forwarded")
            destination.write(header + payload)
            await destination.drain()

    async def handle(client_reader, client_writer):
        task = asyncio.current_task()
        handlers.add(task)
        upstream_writer = None
        pumps = []
        try:
            upstream_reader, upstream_writer = await asyncio.open_connection(
                "127.0.0.1", 5432
            )
            pumps = [
                asyncio.create_task(forward_client(client_reader, upstream_writer)),
                asyncio.create_task(forward_server(upstream_reader, client_writer)),
            ]
            done, _ = await asyncio.wait(pumps, return_when=asyncio.FIRST_COMPLETED)
            for finished in done:
                try:
                    finished.result()
                except (asyncio.IncompleteReadError, ConnectionError):
                    # Ordinary socket closure, including the deliberate cut.
                    pass
                except Exception as exc:
                    relay_errors.append(type(exc).__name__)
        except Exception as exc:
            relay_errors.append(type(exc).__name__)
        finally:
            for pump in pumps:
                pump.cancel()
            if pumps:
                await asyncio.gather(*pumps, return_exceptions=True)
            client_writer.close()
            if upstream_writer is not None:
                upstream_writer.close()
            for writer in (client_writer, upstream_writer):
                if writer is not None:
                    try:
                        await asyncio.wait_for(writer.wait_closed(), timeout=2)
                    except (ConnectionError, TimeoutError):
                        pass
            handlers.discard(task)

    async def observe_direct(body):
        # Independent connection bypasses the fault relay, read-only SQL.
        conn = await AsyncConnection.connect(direct_dsn, connect_timeout=2, autocommit=True)
        async with conn:
            cursor = await conn.execute(
                "SELECT consumption_id, consumption_hash FROM bind_authorization_consumptions "
                "WHERE authorization_id=%s OR idempotency_key=%s",
                (body.authorization_id, body.idempotency_key),
            )
            return await cursor.fetchall()

    await close_pool()
    relay = await asyncio.start_server(handle, "127.0.0.1", 0)
    try:
        assert relay.sockets is not None and len(relay.sockets) == 1
        host, port = relay.sockets[0].getsockname()
        assert host == "127.0.0.1" and port != 5432
        relay_dsn = (
            f"postgresql://veritas:veritas_test@127.0.0.1:{port}/veritas_test"
            "?sslmode=disable&gssencmode=disable"
        )
        assert await observe_direct(control) == []
        assert await observe_direct(target) == []
        with monkeypatch.context() as patch:
            patch.setenv("VERITAS_DATABASE_URL", relay_dsn)
            patch.setenv("VERITAS_DB_POOL_MIN_SIZE", "1")
            patch.setenv("VERITAS_DB_POOL_MAX_SIZE", "1")
            patch.setenv("VERITAS_DB_CONNECT_TIMEOUT", "2")
            patch.setenv("VERITAS_DB_STATEMENT_TIMEOUT_MS", "5000")
            try:
                await get_pool()
                # Positive transport control: the exact same relay can
                # forward a normal COMMIT and the actual writer returns True.
                assert await asyncio.wait_for(
                    _persist_rcec_consumption_record(
                        control_record, expected_historical_body=control
                    ), timeout=20,
                ) is True
                assert events == ["insert_complete", "commit_complete_forwarded"]
                assert await observe_direct(control) == [
                    (control_record.consumption_id, control_record.consumption_hash)
                ]
                events.clear()
                armed = True
                # Exactly one invocation of the real writer. The actual
                # socket fails; no mock driver exception or synthetic return.
                with pytest.raises(AuthorizationConsumptionStoreError,
                                   match="^RCEC_V2_STORE_FAILED_OR_UNKNOWN$"):
                    await asyncio.wait_for(
                        _persist_rcec_consumption_record(
                            target_record, expected_historical_body=target
                        ), timeout=20,
                    )
                assert dropped.is_set()
                assert events == ["insert_complete", "commit_complete_withheld"]
                # Observe the committed row through a separate real TCP path.
                assert await observe_direct(target) == [
                    (target_record.consumption_id, target_record.consumption_hash)
                ]
            finally:
                await close_pool()
    finally:
        relay.close()
        await relay.wait_closed()
        # Close only our own loopback relay connections.
        pending = list(handlers)
        for handler in pending:
            handler.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    assert not relay_errors, relay_errors
    assert events == ["insert_complete", "commit_complete_withheld"]
    # Read back via the original service DSN after the relay is gone.
    # Never invoke the writer again for the unknown target history.
    try:
        assert await _read_rcec_consumption_record(expected_historical_body=target) == target_record
        with pytest.raises(RCECHistoricalReadbackHold, match="^RCEC_HISTORY_MATCH_HOLD$") as custody_hold:
            await rehearse_rcec_historical_readback(pin=custody_pin, load_history=load_custody)
        assert custody_hold.value.observation.consumption_hash == target_record.consumption_hash
        record_property("pinned_custody_readback_result", "RCEC_HISTORY_MATCH_HOLD")
        assert await _count_rows(authorization_id=target.authorization_id) == 1
        assert await _count_rows(idempotency_key=target.idempotency_key) == 1
        assert await _read_rcec_consumption_record(expected_historical_body=control) == control_record
        record_property("source_sha", os.environ["GITHUB_SHA"])
        record_property("capability_class", capability)
        record_property("positive_control_commit_forwarded", "true")
        record_property("server_insert_complete_count", "1")
        record_property("server_commit_complete_withheld_count", "1")
        record_property("client_tcp_aborted", "true")
        record_property("writer_result", "RCEC_V2_STORE_FAILED_OR_UNKNOWN")
        record_property("independent_committed_rows", "1")
        record_property("readback_consumption_hash", target_record.consumption_hash)
        record_property("unknown_write_retried", "false")
        record_property("execution_authority", "false")
    finally:
        await close_pool()


# RCEC-06C2C: real PostgreSQL, synthetic custody key and opaque fixture bytes.
@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "query", "evidence", "no_approval", "missing", "deleted",
    "legacy", "column_mismatch", "coordinated_rehash", "invalid_custody",
    "closed_pool",
])
async def test_real_postgres_rcec_pinned_history_readback(rcec_fields, monkeypatch, case):
    """The actual strict reader receives only verified signed-body history."""
    from contextlib import asynccontextmanager
    from psycopg.types.json import Jsonb

    from veritas_os.policy.rcec_historical_readback import (
        RCECHistoricalCustodyBytes, RCECHistoricalReadbackError,
        RCECHistoricalReadbackHold, rehearse_rcec_historical_readback,
    )
    from veritas_os.storage import db
    from veritas_os.tests.test_rcec_historical_custody import fixture_bundle

    _require_real_postgresql()
    token = uuid4().hex
    fields = _rcec_body(rcec_fields, token).model_dump()
    _, payload, raw, objects, pin = fixture_bundle(
        fields, "AUTHORITATIVE_EVIDENCE" if case == "evidence" else "AUTHORITATIVE_QUERY",
        case != "no_approval",
    )
    body = RequiredControlCommitmentBody.model_validate(payload["historical_body"])
    record = build_rcec_consumption_record_v2(body)
    events = []

    async def load(expected):
        assert expected == pin
        events.append("source")
        return RCECHistoricalCustodyBytes(b"invalid" if case == "invalid_custody" else raw, objects)

    async def snapshot():
        pool = await get_pool()
        async with pool.connection() as conn:
            cur = await conn.execute(
                "SELECT consumption_id, consumption_hash, authorization_id, authorization_hash, "
                "idempotency_key, bind_context_hash, execution_intent_id, execution_intent_hash, "
                "consumed_at, record::text, xmin::text FROM bind_authorization_consumptions "
                "WHERE authorization_id=%s OR idempotency_key=%s ORDER BY consumption_id",
                (body.authorization_id, body.idempotency_key),
            )
            return await cur.fetchall()

    try:
        real_pool = await get_pool()
        if case == "legacy":
            legacy = _record(token, authorization_id=body.authorization_id, idempotency_key=body.idempotency_key)
            assert await PostgresAtomicAuthorizationConsumptionStore().consume_once(legacy) is True
        elif case != "missing":
            assert await _persist_rcec_consumption_record(record, expected_historical_body=body) is True

        if case in {"deleted", "column_mismatch", "coordinated_rehash"}:
            async with real_pool.connection() as conn:
                if case == "deleted":
                    cursor = await conn.execute(
                        "DELETE FROM bind_authorization_consumptions WHERE authorization_id=%s "
                        "AND consumption_id=%s RETURNING consumption_id",
                        (body.authorization_id, record.consumption_id),
                    )
                    expected_id = record.consumption_id
                elif case == "column_mismatch":
                    cursor = await conn.execute(
                        "UPDATE bind_authorization_consumptions SET bind_context_hash=%s "
                        "WHERE authorization_id=%s AND consumption_id=%s RETURNING consumption_id",
                        ("0" * 64, body.authorization_id, record.consumption_id),
                    )
                    expected_id = record.consumption_id
                else:
                    changed = RequiredControlCommitmentBody.model_validate({
                        **body.model_dump(), "route_id": "substituted-route",
                    })
                    altered = build_rcec_consumption_record_v2(changed)
                    cursor = await conn.execute(
                        "UPDATE bind_authorization_consumptions SET consumption_id=%s, "
                        "consumption_hash=%s, record=%s WHERE authorization_id=%s AND consumption_id=%s "
                        "RETURNING consumption_id",
                        (altered.consumption_id, altered.consumption_hash,
                         Jsonb(altered.model_dump(mode="json")), body.authorization_id, record.consumption_id),
                    )
                    expected_id = altered.consumption_id
                assert await cursor.fetchone() == (expected_id,)

        before = await snapshot()
        assert len(before) == (0 if case in {"missing", "deleted"} else 1)

        class ObservedConnection:
            def __init__(self, conn):
                self.conn = conn

            async def execute(self, sql, params):
                events.append("select")
                assert sql.startswith("SELECT ") and "record::text" in sql
                assert params == (body.authorization_id,)
                return await self.conn.execute(sql, params)

        class ObservedPool:
            @asynccontextmanager
            async def connection(self):
                events.append("connection")
                async with real_pool.connection() as conn:
                    yield ObservedConnection(conn)

        async def observed_pool():
            events.append("pool")
            return ObservedPool()

        # A closed actual driver pool, not a PostgreSQL server outage.
        if case == "closed_pool":
            await close_pool()

        with monkeypatch.context() as patch:
            patch.setattr(db, "get_pool", observed_pool)
            if case in {"query", "evidence", "no_approval"}:
                with pytest.raises(RCECHistoricalReadbackHold, match="^RCEC_HISTORY_MATCH_HOLD$") as caught:
                    await rehearse_rcec_historical_readback(pin=pin, load_history=load)
                assert caught.value.observation.consumption_hash == record.consumption_hash
                assert caught.value.observation.envelope_sha256 == pin.envelope_sha256
            else:
                reason = "CUSTODY_INVALID" if case == "invalid_custody" else "READ_FAILED_OR_INVALID"
                with pytest.raises(RCECHistoricalReadbackError, match=f"^RCEC_HISTORY_{reason}$") as caught:
                    await rehearse_rcec_historical_readback(pin=pin, load_history=load)
                assert type(caught.value) is RCECHistoricalReadbackError

        if case == "invalid_custody":
            assert events == ["source"]
        elif case == "closed_pool":
            assert events == ["source", "pool", "connection"]
        else:
            assert events == ["source", "pool", "connection", "select"]
        # Compare complete indexed fields, JSON text and row version. No repair,
        # retry, extra row or observed update of the target during the rehearsal.
        assert await snapshot() == before
    finally:
        await close_pool()
