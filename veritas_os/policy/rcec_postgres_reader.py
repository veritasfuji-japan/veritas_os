"""RCEC-04C: read-only historical record comparison; no execution grant.

The expected history must be independently reconstructed by a trusted
caller. This primitive is not connected to a runtime, ownership or permit
path, and cannot establish provenance, current validity or retry permission.
"""
from __future__ import annotations

import json
from datetime import datetime

from veritas_os.policy.live_adapter_bind_authorization_consumption_store import (
    AuthorizationConsumptionStoreError,
)
from veritas_os.policy.rcec_consumption_record_v2 import (
    RCECConsumptionRecordV2,
    build_rcec_consumption_record_v2,
)
from veritas_os.policy.required_control_evidence_commitment import (
    RequiredControlCommitmentBody,
    canonical_timestamp,
)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _reject_non_json_constant(value):
    raise ValueError("non-JSON constant")


def _compare_row(row, expected: RCECConsumptionRecordV2) -> RCECConsumptionRecordV2:
    if type(row) is not tuple or len(row) != 10 or type(row[9]) is not str:
        raise ValueError("invalid row shape")
    if any(type(value) is not str for value in row[:8]):
        raise ValueError("invalid column type")
    # The current migrated column is PostgreSQL JSON, not JSONB. Read text
    # before decoding so duplicate keys are not silently discarded by a loader.
    payload = json.loads(
        row[9], object_pairs_hook=_unique_object, parse_constant=_reject_non_json_constant
    )
    if type(payload) is not dict:
        raise ValueError("invalid JSON object")
    record = RCECConsumptionRecordV2.model_validate(payload)
    if row[:8] != (
        record.consumption_id,
        record.consumption_hash,
        record.live_adapter_bind_authorization_id,
        record.live_adapter_bind_authorization_hash,
        record.idempotency_key,
        record.bind_context_hash,
        record.execution_intent_id,
        record.execution_intent_hash,
    ):
        raise ValueError("column lineage mismatch")
    if type(row[8]) is not datetime or canonical_timestamp(row[8]) != record.consumed_at:
        raise ValueError("column timestamp mismatch")
    if record != expected:
        raise ValueError("expected history mismatch")
    return record


async def _read_rcec_consumption_record(
    *, expected_historical_body: RequiredControlCommitmentBody,
) -> RCECConsumptionRecordV2:
    """Read a single v2 row by independently expected authorization identity.

    Snapshot the expected canonical value before I/O. Missing, legacy,
    corrupted, substituted or unreadable rows are errors, never a grant to
    consume again. No fallback, repair, write, or ownership creation.
    """
    try:
        expected = build_rcec_consumption_record_v2(expected_historical_body)
    except Exception:
        raise AuthorizationConsumptionStoreError("RCEC_V2_EXPECTED_HISTORY_INVALID") from None

    try:
        from veritas_os.storage.db import get_pool

        pool = await get_pool()
        async with pool.connection() as conn:
            cursor = await conn.execute(
                "SELECT consumption_id, consumption_hash, authorization_id, "
                "authorization_hash, idempotency_key, bind_context_hash, "
                "execution_intent_id, execution_intent_hash, consumed_at, record::text "
                "FROM bind_authorization_consumptions WHERE authorization_id=%s",
                (expected.live_adapter_bind_authorization_id,),
            )
            row = await cursor.fetchone()
            record = _compare_row(row, expected)
            if await cursor.fetchone() is not None:
                raise ValueError("non-unique result")
        return record
    except Exception:
        # Driver errors and validation errors may contain raw database values.
        raise AuthorizationConsumptionStoreError("RCEC_V2_READ_FAILED_OR_INVALID") from None
