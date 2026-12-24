"""Storage-boundary unit tests; fake pool failures are not PostgreSQL proof."""
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from veritas_os.policy.live_adapter_bind_authorization_consumption_store import (
    AuthorizationConsumptionStoreError,
    InMemoryAtomicAuthorizationConsumptionStore,
    PostgresAtomicAuthorizationConsumptionStore,
)
from veritas_os.policy.rcec_consumption_record_v2 import build_rcec_consumption_record_v2
from veritas_os.policy.rcec_postgres_writer import _persist_rcec_consumption_record
from veritas_os.policy.required_control_evidence_commitment import RequiredControlCommitmentBody
from veritas_os.storage import db
from veritas_os.tests.test_rcec_consumption_record_v2 import fields as _fields

fields = _fields


@pytest.mark.asyncio
async def test_invalid_record_and_legacy_writers_reject_before_pool(fields, monkeypatch):
    body = RequiredControlCommitmentBody.model_validate(fields)
    record = build_rcec_consumption_record_v2(body)
    calls = []

    async def forbidden_pool():
        calls.append(True)
        raise AssertionError("must not touch pool")

    monkeypatch.setattr(db, "get_pool", forbidden_pool)
    for store in (
        InMemoryAtomicAuthorizationConsumptionStore(),
        PostgresAtomicAuthorizationConsumptionStore(),
    ):
        with pytest.raises(AuthorizationConsumptionStoreError, match="LABAC_V1_RECORD_REQUIRED"):
            await store.consume_once(record)
    other = RequiredControlCommitmentBody.model_validate({**fields, "route_id": "other"})
    for presented, expected in (
        (record, other),
        (record.model_copy(update={"consumption_hash": "0" * 64}), body),
        (record.model_dump(), body),
    ):
        with pytest.raises(AuthorizationConsumptionStoreError, match="RCEC_V2_RECORD_INVALID"):
            await _persist_rcec_consumption_record(presented, expected_historical_body=expected)
    assert calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", [
    "success", "duplicate", "execute_failure", "commit_ack_lost",
    "pool_exit_failure", "non_idle", "wrong_return_id",
])
async def test_write_boundary_context_exits_and_no_retry(fields, monkeypatch, mode):
    pytest.importorskip("psycopg")
    from psycopg.pq import TransactionStatus

    body = RequiredControlCommitmentBody.model_validate(fields)
    record = build_rcec_consumption_record_v2(body)
    events = []

    class Conn:
        info = SimpleNamespace(transaction_status=(
            TransactionStatus.INTRANS if mode == "non_idle" else TransactionStatus.IDLE
        ))

        @asynccontextmanager
        async def transaction(self):
            events.append("begin")
            try:
                yield
            except BaseException:
                events.append("rollback")
                raise
            events.append("commit")
            if mode == "commit_ack_lost":
                raise RuntimeError("synthetic lost acknowledgement, secret")

        async def execute(self, sql, params=None):
            if sql == "SET LOCAL synchronous_commit = on":
                events.append("sync")
                return None
            events.append("insert")
            assert "ON CONFLICT DO NOTHING" in sql
            assert params[-1].obj == record.model_dump(mode="json")
            assert params[0] == record.consumption_id
            if mode == "execute_failure":
                raise RuntimeError("synthetic failure, secret")

            async def fetchone():
                if mode == "duplicate":
                    return None
                return ("wrong",) if mode == "wrong_return_id" else (record.consumption_id,)

            return SimpleNamespace(fetchone=fetchone)

    class Pool:
        @asynccontextmanager
        async def connection(self):
            events.append("connection")
            yield Conn()
            events.append("pool_exit")
            if mode == "pool_exit_failure":
                raise RuntimeError("synthetic pool error, secret")

    async def get_pool():
        return Pool()

    monkeypatch.setattr(db, "get_pool", get_pool)
    if mode in {"success", "duplicate"}:
        result = await _persist_rcec_consumption_record(record, expected_historical_body=body)
        assert result is (mode == "success")
        assert events == ["connection", "begin", "sync", "insert", "commit", "pool_exit"]
    else:
        with pytest.raises(AuthorizationConsumptionStoreError) as caught:
            await _persist_rcec_consumption_record(record, expected_historical_body=body)
        assert str(caught.value) == "RCEC_V2_STORE_FAILED_OR_UNKNOWN"
        assert events.count("insert") == (0 if mode == "non_idle" else 1)
        if mode in {"execute_failure", "wrong_return_id"}:
            assert "rollback" in events and "commit" not in events


@pytest.mark.parametrize("change", [
    "none", "missing_import", "duplicate_import", "other_path",
    "extra_path", "changed_source", "missing_source",
])
def test_bcb_rcec_pq_exact_review_scope(change):
    """An import approval cannot silently authorize another use or writer."""
    from scripts.quality.check_bind_coverage_bypass_resistance_v1 import (
        ROOT,
        _RCEC_PQ_WRITER_PATH,
        _rcec_pq_scope_matches,
    )

    original = {"dependency": "psycopg.pq", "path": _RCEC_PQ_WRITER_PATH}
    rows = [original]
    source = (ROOT / _RCEC_PQ_WRITER_PATH).read_bytes()
    if change == "missing_import":
        rows = []
    elif change == "duplicate_import":
        rows.append(dict(original))
    elif change == "other_path":
        rows = [{**original, "path": "veritas_os/policy/other.py"}]
    elif change == "extra_path":
        rows.append({**original, "path": "veritas_os/policy/other.py"})
    elif change == "changed_source":
        source += b"\n# unreviewed change\n"
    elif change == "missing_source":
        source = None
    assert _rcec_pq_scope_matches(rows, source) is (change == "none")
