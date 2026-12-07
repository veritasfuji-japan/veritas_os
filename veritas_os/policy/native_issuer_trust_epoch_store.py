"""Trusted PostgreSQL writer for issuer trust epochs.

Bootstrap is a privileged operator action, not trust-on-first-use. This store
requires a trusted DB and writer; it does not defend against a DB owner,
untrusted direct SQL writers, or restoring an earlier database snapshot.
"""
from __future__ import annotations

from contextlib import asynccontextmanager

from veritas_os.policy.native_issuer_trust_epoch import (
    IssuerTrustEpoch,
    IssuerTrustEpochError,
    IssuerTrustTransition,
    verify_issuer_trust_transition,
)
from veritas_os.storage import sandbox_restore


async def _restore_guard(conn) -> None:
    await conn.execute(sandbox_restore.LOCK_SHARED)
    cursor = await conn.execute(sandbox_restore.RECOVERY_PENDING)
    if await cursor.fetchone() != (False,):
        raise IssuerTrustEpochError("ETR_RESTORE_PENDING")


class PostgresIssuerTrustEpochStore:
    """Serialize updates by root, committing state and history together."""

    async def bootstrap(self, genesis: IssuerTrustEpoch) -> None:
        from veritas_os.storage.db import get_pool

        if type(genesis) is not IssuerTrustEpoch or genesis.epoch != 1 or genesis.revoked:
            raise IssuerTrustEpochError("ETR_GENESIS_INVALID")
        try:
            pool = await get_pool()
            async with pool.connection() as conn, conn.transaction():
                await _restore_guard(conn)
                cursor = await conn.execute(
                    """INSERT INTO public.issuer_trust_roots
                       (root_id, epoch, trust_digest, rotation_key_digest, revoked, issuer_key_fingerprints)
                       VALUES (%s, %s, %s, %s, %s, %s)
                       ON CONFLICT DO NOTHING RETURNING root_id""",
                    (genesis.root_id, genesis.epoch, genesis.trust_digest,
                     genesis.rotation_key_digest, genesis.revoked, list(genesis.issuer_key_fingerprints)),
                )
                if await cursor.fetchone() != (genesis.root_id,):
                    raise IssuerTrustEpochError("ETR_ROOT_EXISTS")
                await conn.execute(
                    """INSERT INTO public.issuer_trust_epoch_history
                       (root_id, epoch, trust_digest, operation, issuer_key_fingerprints)
                       VALUES (%s, 1, %s, 'GENESIS', %s)""",
                    (genesis.root_id, genesis.trust_digest, list(genesis.issuer_key_fingerprints)),
                )
        except IssuerTrustEpochError:
            raise
        except Exception:
            raise IssuerTrustEpochError("ETR_STORAGE_UNKNOWN") from None

    async def get(self, root_id: str) -> IssuerTrustEpoch:
        from veritas_os.storage.db import get_pool

        try:
            pool = await get_pool()
            async with pool.connection() as conn, conn.transaction():
                await _restore_guard(conn)
                cursor = await conn.execute(
                    """SELECT root_id, epoch, trust_digest, rotation_key_digest, revoked, issuer_key_fingerprints
                       FROM public.issuer_trust_roots WHERE root_id = %s""",
                    (root_id,),
                )
                row = await cursor.fetchone()
                if row is None:
                    raise IssuerTrustEpochError("ETR_ROOT_REQUIRED")
                return IssuerTrustEpoch(*row[:5], issuer_key_fingerprints=tuple(row[5]))
        except IssuerTrustEpochError:
            raise
        except Exception:
            raise IssuerTrustEpochError("ETR_STORAGE_UNKNOWN") from None

    @asynccontextmanager
    async def fence(self, root_id: str, *, include_connection: bool = False):
        """Hold a shared row lock through one bounded trusted operation.

        The writer's FOR UPDATE conflicts with this lock. A live connection
        and transaction are required; this is not a provider-side fence.
        Exceptions from the protected operation propagate unchanged.
        """
        from veritas_os.storage.db import get_pool

        pool = await get_pool()
        async with pool.connection(timeout=5) as conn, conn.transaction():
            await conn.execute("SET LOCAL lock_timeout = '5s'")
            await _restore_guard(conn)
            cursor = await conn.execute(
                """SELECT root_id, epoch, trust_digest, rotation_key_digest, revoked, issuer_key_fingerprints
                   FROM public.issuer_trust_roots WHERE root_id = %s FOR SHARE""",
                (root_id,),
            )
            row = await cursor.fetchone()
            if row is None:
                raise IssuerTrustEpochError("ETR_ROOT_REQUIRED")
            current = IssuerTrustEpoch(*row[:5], issuer_key_fingerprints=tuple(row[5]))
            yield (current, conn) if include_connection else current

    async def apply(
        self, root_id: str, transition: IssuerTrustTransition, signature: bytes,
        *, rotation_public_key: bytes,
    ) -> IssuerTrustEpoch:
        from veritas_os.storage.db import get_pool

        try:
            pool = await get_pool()
            async with pool.connection() as conn, conn.transaction():
                await _restore_guard(conn)
                cursor = await conn.execute(
                    """SELECT root_id, epoch, trust_digest, rotation_key_digest, revoked, issuer_key_fingerprints
                       FROM public.issuer_trust_roots WHERE root_id = %s FOR UPDATE""",
                    (root_id,),
                )
                row = await cursor.fetchone()
                if row is None:
                    raise IssuerTrustEpochError("ETR_ROOT_REQUIRED")
                current = IssuerTrustEpoch(*row[:5], issuer_key_fingerprints=tuple(row[5]))
                successor = verify_issuer_trust_transition(
                    current, transition, signature, rotation_public_key=rotation_public_key,
                )
                if transition.operation == "ROTATE":
                    cursor = await conn.execute(
                        """SELECT 1 FROM public.issuer_trust_epoch_history
                           WHERE root_id = %s AND trust_digest = %s LIMIT 1""",
                        (root_id, successor.trust_digest),
                    )
                    if await cursor.fetchone() is not None:
                        raise IssuerTrustEpochError("ETR_RETIRED_DIGEST")
                if transition.operation == "ROTATE" and successor.issuer_key_fingerprints:
                    # A retained active key is allowed; a previously removed key is not.
                    introduced = sorted(set(successor.issuer_key_fingerprints) - set(current.issuer_key_fingerprints))
                    if introduced:
                        cursor = await conn.execute(
                            """SELECT 1 FROM public.issuer_trust_epoch_history
                               WHERE root_id = %s AND issuer_key_fingerprints && %s::text[] LIMIT 1""",
                            (root_id, introduced),
                        )
                        if await cursor.fetchone() is not None:
                            raise IssuerTrustEpochError("ETR_RETIRED_KEY")
                await conn.execute(
                    """INSERT INTO public.issuer_trust_epoch_history
                       (root_id, epoch, previous_digest, trust_digest, operation, signature, issuer_key_fingerprints)
                       VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                    (root_id, successor.epoch, current.trust_digest,
                     successor.trust_digest, transition.operation, signature, list(successor.issuer_key_fingerprints)),
                )
                cursor = await conn.execute(
                    """UPDATE public.issuer_trust_roots
                       SET epoch = %s, trust_digest = %s, revoked = %s, issuer_key_fingerprints = %s
                       WHERE root_id = %s AND epoch = %s AND trust_digest = %s
                         AND rotation_key_digest = %s AND revoked = false
                       RETURNING epoch""",
                    (successor.epoch, successor.trust_digest, successor.revoked, list(successor.issuer_key_fingerprints),
                     root_id, current.epoch, current.trust_digest, current.rotation_key_digest),
                )
                if await cursor.fetchone() != (successor.epoch,):
                    raise IssuerTrustEpochError("ETR_COMPARE_AND_SWAP_REJECTED")
            return successor
        except IssuerTrustEpochError:
            raise
        except Exception:
            raise IssuerTrustEpochError("ETR_STORAGE_UNKNOWN") from None
