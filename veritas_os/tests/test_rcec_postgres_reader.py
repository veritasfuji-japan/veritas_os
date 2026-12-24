"""RCEC-04C readback unit cases using a controlled fake pool; not DB proof."""
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from veritas_os.policy.live_adapter_bind_authorization_consumption_store import (
    AuthorizationConsumptionStoreError,
    build_authorization_consumption_record,
)
from veritas_os.policy.rcec_consumption_record_v2 import build_rcec_consumption_record_v2
from veritas_os.policy.rcec_postgres_reader import _read_rcec_consumption_record
from veritas_os.policy.required_control_evidence_commitment import RequiredControlCommitmentBody
from veritas_os.storage import db
from veritas_os.tests.test_rcec_consumption_record_v2 import fields as _fields

fields = _fields


def row_for(record):
    return (
        record.consumption_id, record.consumption_hash,
        record.live_adapter_bind_authorization_id,
        record.live_adapter_bind_authorization_hash,
        record.idempotency_key, record.bind_context_hash,
        record.execution_intent_id, record.execution_intent_hash,
        datetime.fromisoformat(record.consumed_at), record.model_dump_json(),
    )


def fake_pool(monkeypatch, rows, failure=None):
    events = []
    pending = iter(rows)

    async def fetchone():
        events.append("fetch")
        return next(pending, None)

    async def execute(sql, params):
        events.append((sql, params))
        if failure == "execute":
            raise RuntimeError("synthetic private driver message")
        return SimpleNamespace(fetchone=fetchone)

    @asynccontextmanager
    async def connection():
        events.append("connection")
        yield SimpleNamespace(execute=execute)
        events.append("exit")
        if failure == "exit":
            raise RuntimeError("synthetic private driver message")

    async def get_pool():
        events.append("pool")
        if failure == "pool":
            raise RuntimeError("synthetic private driver message")
        return SimpleNamespace(connection=connection)

    monkeypatch.setattr(db, "get_pool", get_pool)
    return events


@pytest.mark.asyncio
@pytest.mark.parametrize("capability", ["AUTHORITATIVE_QUERY", "AUTHORITATIVE_EVIDENCE"])
async def test_readback_valid_historical_record(fields, monkeypatch, capability):
    body = RequiredControlCommitmentBody.model_validate({**fields, "capability_class": capability})
    record = build_rcec_consumption_record_v2(body)
    row = row_for(record)
    offset = timezone(timedelta(hours=9))
    row = (*row[:8], row[8].astimezone(offset), row[9])
    events = fake_pool(monkeypatch, [row])
    assert await _read_rcec_consumption_record(expected_historical_body=body) == record
    queries = [event for event in events if isinstance(event, tuple)]
    assert len(queries) == 1
    sql, params = queries[0]
    assert sql.startswith("SELECT ") and "record::text" in sql
    assert params == (body.authorization_id,)
    assert events[-1] == "exit"


@pytest.mark.asyncio
@pytest.mark.parametrize("index", range(9))
async def test_readback_each_column_mismatch(fields, monkeypatch, index):
    body = RequiredControlCommitmentBody.model_validate(fields)
    row = list(row_for(build_rcec_consumption_record_v2(body)))
    row[index] = "wrong" if index != 8 else row[8] + timedelta(seconds=1)
    fake_pool(monkeypatch, [tuple(row)])
    with pytest.raises(AuthorizationConsumptionStoreError, match="RCEC_V2_READ_FAILED_OR_INVALID"):
        await _read_rcec_consumption_record(expected_historical_body=body)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "missing", "duplicate_row", "legacy", "unknown_version", "missing_version",
    "missing_commitment", "duplicate_outer", "duplicate_nested", "non_json_constant",
    "tampered_hash", "rehashed_history", "other_authorization", "naive_time",
    "decoded_json", "extra_field", "bad_shape",
])
async def test_readback_refuses_invalid_history(fields, monkeypatch, case):
    import json

    body = RequiredControlCommitmentBody.model_validate(fields)
    record = build_rcec_consumption_record_v2(body)
    row = row_for(record)
    data = record.model_dump(mode="json")
    rows = [row]
    if case == "missing":
        rows = []
    elif case == "duplicate_row":
        rows = [row, row]
    elif case == "legacy":
        v1 = build_authorization_consumption_record(**record.model_dump(exclude={
            "format_version", "consumption_state", "single_use_enforced",
            "consumption_id", "consumption_hash", "required_control_commitment",
        }))
        rows = [row_for(v1)]
    elif case in {"rehashed_history", "other_authorization"}:
        change = {"route_id": "other-route"} if case == "rehashed_history" else {
            "authorization_id": "other-authorization",
        }
        changed = RequiredControlCommitmentBody.model_validate({**fields, **change})
        rows = [row_for(build_rcec_consumption_record_v2(changed))]
    elif case == "naive_time":
        rows = [(*row[:8], row[8].replace(tzinfo=None), row[9])]
    elif case == "decoded_json":
        rows = [(*row[:9], data)]
    elif case == "bad_shape":
        rows = [row[:-1]]
    elif case == "duplicate_outer":
        rows = [(*row[:9], '{"format_version":"v1",' + row[9][1:])]
    elif case == "duplicate_nested":
        raw = row[9].replace('"required_control_commitment":{', '"required_control_commitment":{"required":false,', 1)
        assert raw != row[9]
        rows = [(*row[:9], raw)]
    elif case == "non_json_constant":
        rows = [(*row[:9], '{"extra":NaN,' + row[9][1:])]
    else:
        if case == "unknown_version":
            data["format_version"] = "live-adapter-bind-authorization-consumption/v99"
        elif case == "missing_version":
            del data["format_version"]
        elif case == "missing_commitment":
            del data["required_control_commitment"]
        elif case == "tampered_hash":
            data["required_control_commitment"]["evidence_digest"] = "0" * 64
        elif case == "extra_field":
            data["execution_permission"] = True
        rows = [(*row[:9], json.dumps(data))]
    fake_pool(monkeypatch, rows)
    with pytest.raises(AuthorizationConsumptionStoreError, match="RCEC_V2_READ_FAILED_OR_INVALID"):
        await _read_rcec_consumption_record(expected_historical_body=body)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["pool", "execute", "exit"])
async def test_readback_db_failure_never_retries(fields, monkeypatch, failure):
    body = RequiredControlCommitmentBody.model_validate(fields)
    record = build_rcec_consumption_record_v2(body)
    events = fake_pool(monkeypatch, [row_for(record)], failure)
    with pytest.raises(AuthorizationConsumptionStoreError) as caught:
        await _read_rcec_consumption_record(expected_historical_body=body)
    assert str(caught.value) == "RCEC_V2_READ_FAILED_OR_INVALID"
    assert events.count("pool") == 1
    assert sum(isinstance(event, tuple) for event in events) <= 1


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["none", "raw", "invalid_copy"])
async def test_readback_requires_expected_history_before_io(fields, monkeypatch, case):
    body = RequiredControlCommitmentBody.model_validate(fields)
    expected = {"none": None, "raw": fields, "invalid_copy": body.model_copy(
        update={"consumed_at": "invalid"}
    )}[case]
    events = fake_pool(monkeypatch, [])
    with pytest.raises(AuthorizationConsumptionStoreError, match="RCEC_V2_EXPECTED_HISTORY_INVALID"):
        await _read_rcec_consumption_record(expected_historical_body=expected)
    assert events == []
