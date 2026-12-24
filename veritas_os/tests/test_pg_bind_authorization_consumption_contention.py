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
