"""ETR-06E-5 reference recovery-release approval consumption boundary."""
from __future__ import annotations

from collections.abc import Callable

from veritas_os.policy.native_issuer_trust_epoch_store import (
    _read_root_snapshot,
    _require_history_integrity,
)
from veritas_os.policy.recovery_release_approval import verify_recovery_release_approval
from veritas_os.policy.recovery_trust_evidence import (
    RecoveryEvidenceContext,
    SignedRecoveryTrustEvidence,
)
from veritas_os.security.hash import sha256_hex
from veritas_os.storage import sandbox_restore


async def consume_reference_recovery_release_approval(
    evidence: SignedRecoveryTrustEvidence,
    approval_signature: bytes,
    *,
    expected_context: RecoveryEvidenceContext,
    evidence_public_key: bytes,
    approver_public_key: bytes,
    issued_at: int,
    expires_at: int,
    clock: Callable[[], int],
) -> None:
    """Record one approval consumption without clearing the restore fence."""
    from veritas_os.storage.db import get_pool

    if type(expected_context) is not RecoveryEvidenceContext:
        raise ValueError("ETR_RECOVERY_EVIDENCE_CONTEXT_INVALID")

    checkpoint = expected_context.history_checkpoint
    pool = await get_pool()
    async with pool.connection(timeout=5) as conn, conn.transaction():
        await conn.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
        await conn.execute("SET LOCAL statement_timeout = '5s'")
        cursor = await conn.execute(sandbox_restore.TRY_LOCK_EXCLUSIVE)
        if await cursor.fetchone() != (True,):
            raise ValueError("ETR_RECOVERY_RELEASE_LOCK_UNAVAILABLE")
        cursor = await conn.execute(sandbox_restore.RESTORE_READY_FOR_REPLAY)
        if await cursor.fetchone() != (True,):
            raise ValueError("ETR_RECOVERY_RELEASE_NOT_READY")

        current, history = await _read_root_snapshot(conn, checkpoint.root_id)
        _require_history_integrity(current, history, expected_context.history_anchor, checkpoint)
        if current.revoked or current.epoch != checkpoint.epoch:
            raise ValueError("ETR_RECOVERY_RELEASE_ROOT_NOT_ELIGIBLE")

        verify_recovery_release_approval(
            evidence, approval_signature, expected_context=expected_context,
            evidence_public_key=evidence_public_key, approver_public_key=approver_public_key,
            issued_at=issued_at, expires_at=expires_at, now=clock(),
        )
        cursor = await conn.execute(
            """INSERT INTO public.reference_recovery_release_consumptions
               (deployment_id, challenge_sha256, root_id, approval_sha256)
               VALUES (%s, %s, %s, %s)
               ON CONFLICT (deployment_id, challenge_sha256) DO NOTHING
               RETURNING challenge_sha256""",
            (
                expected_context.deployment_id, sha256_hex(expected_context.challenge),
                checkpoint.root_id, sha256_hex(approval_signature),
            ),
        )
        if await cursor.fetchone() is None:
            raise ValueError("ETR_RECOVERY_RELEASE_APPROVAL_ALREADY_CONSUMED")
