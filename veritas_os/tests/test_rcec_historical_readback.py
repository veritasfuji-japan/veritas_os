"""RCEC-06C2C ordering and error tests with fake I/O, not real DB proof."""
import asyncio
from dataclasses import replace

import pytest

from veritas_os.policy.rcec_historical_readback import (
    RCECHistoricalCustodyBytes,
    RCECHistoricalReadbackError,
    RCECHistoricalReadbackHold,
    rehearse_rcec_historical_readback,
)
from veritas_os.policy.rcec_consumption_record_v2 import build_rcec_consumption_record_v2
from veritas_os.policy.required_control_evidence_commitment import RequiredControlCommitmentBody
from veritas_os.storage import db
from veritas_os.tests.test_rcec_consumption_record_v2 import fields  # noqa: F401
from veritas_os.tests.test_rcec_historical_custody import fixture_bundle, sign
from veritas_os.tests.test_rcec_postgres_reader import fake_pool, row_for


@pytest.mark.asyncio
@pytest.mark.parametrize("capability", ["AUTHORITATIVE_QUERY", "AUTHORITATIVE_EVIDENCE"])
@pytest.mark.parametrize("approval", [True, False])
async def test_custody_then_strict_select_then_hold(fields, monkeypatch, capability, approval):
    _, payload, raw, objects, pin = fixture_bundle(fields, capability, approval)
    body = RequiredControlCommitmentBody.model_validate(payload["historical_body"])
    record = build_rcec_consumption_record_v2(body)
    events = fake_pool(monkeypatch, [row_for(record)])

    async def load(expected):
        assert expected == pin
        assert not events
        events.append("source")
        return RCECHistoricalCustodyBytes(raw, objects)

    with pytest.raises(RCECHistoricalReadbackHold, match="^RCEC_HISTORY_MATCH_HOLD$") as caught:
        await rehearse_rcec_historical_readback(pin=pin, load_history=load)
    observed = caught.value.observation
    assert observed.consumption_hash == record.consumption_hash
    assert observed.envelope_sha256 == pin.envelope_sha256
    assert not hasattr(observed, "execution_authority")
    queries = [event for event in events if isinstance(event, tuple)]
    assert events[:2] == ["source", "pool"]
    assert events.count("pool") == 1
    assert len(queries) == 1 and queries[0][0].startswith("SELECT ")
    assert queries[0][1] == (body.authorization_id,)
    assert events[-1] == "exit"


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,reason", [
    ("pin", "PIN_INVALID"), ("outage", "SOURCE_UNAVAILABLE"),
    ("wrong_type", "CUSTODY_INVALID"), ("wrong_envelope", "CUSTODY_INVALID"),
    ("missing_object", "CUSTODY_INVALID"), ("resigned", "CUSTODY_INVALID"),
])
async def test_bad_source_never_accesses_db(fields, monkeypatch, mode, reason):
    key, payload, raw, objects, pin = fixture_bundle(fields)
    calls = []

    async def forbidden_pool():
        calls.append("db")
        raise AssertionError("database must not be reached")

    monkeypatch.setattr(db, "get_pool", forbidden_pool)
    if mode == "pin":
        pin = replace(pin, envelope_sha256="")

    async def load(expected):
        calls.append("source")
        if mode == "outage":
            raise OSError("synthetic private source address")
        if mode == "wrong_type":
            return payload
        if mode == "wrong_envelope":
            return RCECHistoricalCustodyBytes(b"bad", objects)
        if mode == "missing_object":
            return RCECHistoricalCustodyBytes(raw, {})
        if mode == "resigned":
            return RCECHistoricalCustodyBytes(
                sign({**payload, "published_at": "2030-01-01T00:00:03+00:00"}, key), objects,
            )
        return RCECHistoricalCustodyBytes(raw, objects)

    with pytest.raises(RCECHistoricalReadbackError, match=f"^RCEC_HISTORY_{reason}$"):
        await rehearse_rcec_historical_readback(pin=pin, load_history=load)
    assert calls == ([] if mode == "pin" else ["source"])


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["pool", "execute", "exit", "missing", "substitution"])
async def test_db_failure_never_retries_or_reloads(fields, monkeypatch, mode):
    _, payload, raw, objects, pin = fixture_bundle(fields)
    body = RequiredControlCommitmentBody.model_validate(payload["historical_body"])
    if mode == "substitution":
        body = RequiredControlCommitmentBody.model_validate({
            **body.model_dump(), "route_id": "different-route",
        })
    record = build_rcec_consumption_record_v2(body)
    events = fake_pool(
        monkeypatch, [] if mode == "missing" else [row_for(record)],
        mode if mode in {"pool", "execute", "exit"} else None,
    )

    async def load(expected):
        events.append("source")
        return RCECHistoricalCustodyBytes(raw, objects)

    with pytest.raises(RCECHistoricalReadbackError, match="^RCEC_HISTORY_READ_FAILED_OR_INVALID$") as caught:
        await rehearse_rcec_historical_readback(pin=pin, load_history=load)
    assert type(caught.value) is RCECHistoricalReadbackError
    assert events.count("source") == events.count("pool") == 1
    assert sum(isinstance(event, tuple) for event in events) <= 1


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["source", "db"])
async def test_cancellation_propagates_without_retry(fields, monkeypatch, stage):
    _, _, raw, objects, pin = fixture_bundle(fields)
    calls = []

    async def pool():
        calls.append("db")
        raise asyncio.CancelledError

    monkeypatch.setattr(db, "get_pool", pool)

    async def load(expected):
        calls.append("source")
        if stage == "source":
            raise asyncio.CancelledError
        return RCECHistoricalCustodyBytes(raw, objects)

    with pytest.raises(asyncio.CancelledError):
        await rehearse_rcec_historical_readback(pin=pin, load_history=load)
    assert calls == (["source"] if stage == "source" else ["source", "db"])
