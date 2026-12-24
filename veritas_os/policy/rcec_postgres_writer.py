"""RCEC-04B: unconnected, trusted-storage primitive for a v2 row.

No API, enrollment, proof verification, ownership or dispatch is implemented
here. Both inputs are historical values; expected history must come from a
future independently verified native path. A matching model/hash is not
provenance. Do not expose this primitive to request-controlled inputs.
"""
from __future__ import annotations

from veritas_os.policy.live_adapter_bind_authorization_consumption_store import (
    AuthorizationConsumptionStoreError,
)
from veritas_os.policy.rcec_consumption_record_v2 import (
    RCECConsumptionRecordV2,
    verify_rcec_consumption_record_v2,
)
from veritas_os.policy.required_control_evidence_commitment import (
    RequiredControlCommitmentBody,
)


async def _persist_rcec_consumption_record(
    record: RCECConsumptionRecordV2,
    *,
    expected_historical_body: RequiredControlCommitmentBody,
) -> bool:
    """Persist one complete versioned record in the shared consumption table.

    True: a top-level transaction completed and inserted one row.
    False: an existing uniqueness constraint prevented insertion.
    An exception/cancellation is not a retry grant; after attempting the write
    the caller must stop and treat the outcome as consumed or unknown.
    The return value is a storage observation only, not execution permission.
    No caller-supplied connection or nested transaction is supported.
    """
    try:
        checked = verify_rcec_consumption_record_v2(
            record, expected_historical_body=expected_historical_body
        )
    except Exception:
        raise AuthorizationConsumptionStoreError("RCEC_V2_RECORD_INVALID") from None

    try:
        from psycopg.pq import TransactionStatus
        from psycopg.types.json import Jsonb

        from veritas_os.storage.db import get_pool

        pool = await get_pool()
        async with pool.connection() as conn:
            # A savepoint release is not a durable commit. Refuse an already
            # active transaction rather than acknowledging a nested write.
            if conn.info.transaction_status != TransactionStatus.IDLE:
                raise AuthorizationConsumptionStoreError("RCEC_V2_NON_IDLE_CONNECTION")
            async with conn.transaction():
                await conn.execute("SET LOCAL synchronous_commit = on")
                cur = await conn.execute(
                    "INSERT INTO bind_authorization_consumptions "
                    "(consumption_id, consumption_hash, authorization_id, "
                    "authorization_hash, idempotency_key, bind_context_hash, "
                    "execution_intent_id, execution_intent_hash, consumed_at, record) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                    "ON CONFLICT DO NOTHING RETURNING consumption_id",
                    (
                        checked.consumption_id,
                        checked.consumption_hash,
                        checked.live_adapter_bind_authorization_id,
                        checked.live_adapter_bind_authorization_hash,
                        checked.idempotency_key,
                        checked.bind_context_hash,
                        checked.execution_intent_id,
                        checked.execution_intent_hash,
                        checked.consumed_at,
                        Jsonb(checked.model_dump(mode="json")),
                    ),
                )
                row = await cur.fetchone()
                if row is not None and row[0] != checked.consumption_id:
                    raise AuthorizationConsumptionStoreError("RCEC_V2_RETURN_ID_MISMATCH")
                inserted = row is not None
        # Do not acknowledge insertion until BOTH context exits succeeded.
        return inserted
    except Exception:
        # Never disclose SQL, DSN, input or a credential from a driver error.
        # No retry, ownership reconstruction, release or compensating delete.
        raise AuthorizationConsumptionStoreError("RCEC_V2_STORE_FAILED_OR_UNKNOWN") from None
