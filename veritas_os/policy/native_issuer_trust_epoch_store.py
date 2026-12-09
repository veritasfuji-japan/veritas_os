"""Trusted PostgreSQL writer for issuer trust epochs.

Bootstrap is a privileged operator action, not trust-on-first-use. This store
requires a trusted DB and writer; it does not defend against a DB owner,
untrusted direct SQL writers, or restoring an earlier database snapshot.
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
import re
from typing import TYPE_CHECKING, Literal

from veritas_os.policy.native_issuer_trust_epoch import (
    IssuerTrustEpoch,
    IssuerTrustEpochError,
    IssuerTrustTransition,
    verify_issuer_trust_transition,
)
from veritas_os.security.hash import canonical_json_dumps, sha256_hex
from veritas_os.storage import sandbox_restore

if TYPE_CHECKING:
    from psycopg import AsyncConnection


async def _restore_guard(conn) -> None:
    await conn.execute(sandbox_restore.LOCK_SHARED)
    cursor = await conn.execute(sandbox_restore.RECOVERY_PENDING)
    if await cursor.fetchone() != (False,):
        raise IssuerTrustEpochError("ETR_RESTORE_PENDING")


@dataclass(frozen=True)
class IssuerHistoryAnchor:
    """Trusted deployment input, never discovered from the database."""

    genesis: IssuerTrustEpoch
    rotation_public_key: bytes

    def __post_init__(self) -> None:
        if (
            type(self.genesis) is not IssuerTrustEpoch
            or self.genesis.epoch != 1 or self.genesis.revoked
            or type(self.rotation_public_key) is not bytes
            or len(self.rotation_public_key) != 32
            or sha256_hex(self.rotation_public_key) != self.genesis.rotation_key_digest
        ):
            raise IssuerTrustEpochError("ETR_HISTORY_ANCHOR_INVALID")


@dataclass(frozen=True)
class IssuerHistoryCheckpoint:
    """Externally pinned exact history prefix; not a freshness service."""

    root_id: str
    epoch: int
    history_digest: str

    def __post_init__(self) -> None:
        if (
            type(self.root_id) is not str
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", self.root_id)
            or type(self.epoch) is not int or not 1 <= self.epoch <= 2**63 - 1
            or type(self.history_digest) is not str
            or not re.fullmatch(r"[0-9a-f]{64}", self.history_digest)
        ):
            raise IssuerTrustEpochError("ETR_CHECKPOINT_INVALID")


def issuer_history_digest(anchor: IssuerHistoryAnchor, rows: list) -> str:
    """Canonical commitment to genesis and ordered six-field history rows.

    This is a commitment function, not an authority to publish checkpoints.
    Callers must obtain the expected commitment independently of the read DB.
    """
    return sha256_hex(canonical_json_dumps({
        "domain": "veritas.issuer-history-checkpoint/v1",
        "genesis": asdict(anchor.genesis),
        "rotation_public_key": anchor.rotation_public_key.hex(),
        "history": rows,
    }).encode("utf-8"))


def _require_checkpoint(
    current: IssuerTrustEpoch, history: list,
    anchor: IssuerHistoryAnchor | None, checkpoint: IssuerHistoryCheckpoint | None,
) -> None:
    if checkpoint is None:
        return
    if anchor is None or current.root_id != checkpoint.root_id:
        raise IssuerTrustEpochError("ETR_CHECKPOINT_MISMATCH")
    if current.epoch < checkpoint.epoch:
        raise IssuerTrustEpochError("ETR_CHECKPOINT_ROLLBACK")
    if issuer_history_digest(anchor, history[:checkpoint.epoch]) != checkpoint.history_digest:
        raise IssuerTrustEpochError("ETR_CHECKPOINT_MISMATCH")


def _require_history_integrity(
    current: IssuerTrustEpoch, history: list, anchor: IssuerHistoryAnchor | None = None,
    checkpoint: IssuerHistoryCheckpoint | None = None,
) -> None:
    """Check structural continuity and, when pinned, historical signatures.

    A supplied checkpoint additionally authenticates the pinned history prefix.
    Rollback newer than that prefix remains outside scope.
    """
    error = "ETR_HISTORY_INCONSISTENT"
    if anchor is not None and (
        current.root_id != anchor.genesis.root_id
        or current.rotation_key_digest != anchor.genesis.rotation_key_digest
    ):
        raise IssuerTrustEpochError("ETR_HISTORY_ANCHOR_MISMATCH")
    if type(history) is not list or len(history) != current.epoch:
        raise IssuerTrustEpochError(error)
    previous = None
    seen_digests = set()
    seen_keys = set()
    for expected_epoch, row in enumerate(history, 1):
        if type(row) is not list or len(row) != 6:
            raise IssuerTrustEpochError(error)
        epoch, previous_digest, digest, operation, signature, keys = row
        if type(epoch) is not int or epoch != expected_epoch or type(keys) is not list:
            raise IssuerTrustEpochError(error)
        try:
            entry = IssuerTrustEpoch(
                current.root_id, epoch, digest, current.rotation_key_digest,
                operation == "REVOKE", tuple(keys),
            )
        except IssuerTrustEpochError:
            raise IssuerTrustEpochError(error) from None
        active_keys = set(entry.issuer_key_fingerprints)
        if previous is None:
            if operation != "GENESIS" or previous_digest is not None or signature is not None:
                raise IssuerTrustEpochError(error)
            if anchor is not None and entry != anchor.genesis:
                raise IssuerTrustEpochError("ETR_HISTORY_ANCHOR_MISMATCH")
        else:
            if (
                previous.revoked or previous_digest != previous.trust_digest
                or operation not in ("ROTATE", "REVOKE")
                or type(signature) is not str or len(signature) != 128
                or bool(active_keys) != bool(previous.issuer_key_fingerprints)
            ):
                raise IssuerTrustEpochError(error)
            if operation == "REVOKE":
                if digest != previous.trust_digest or entry.issuer_key_fingerprints != previous.issuer_key_fingerprints:
                    raise IssuerTrustEpochError(error)
            elif digest in seen_digests or (active_keys - set(previous.issuer_key_fingerprints)) & seen_keys:
                raise IssuerTrustEpochError(error)
            if anchor is not None:
                try:
                    verify_issuer_trust_transition(
                        previous, IssuerTrustTransition(previous, entry, operation),
                        bytes.fromhex(signature), rotation_public_key=anchor.rotation_public_key,
                    )
                except ValueError:
                    raise IssuerTrustEpochError("ETR_HISTORY_SIGNATURE_INVALID") from None
        seen_digests.add(digest)
        seen_keys.update(active_keys)
        previous = entry
    if previous != current:
        raise IssuerTrustEpochError(error)
    _require_checkpoint(current, history, anchor, checkpoint)


# Read root and history in one statement for the unlocked read path. Under a
# root row lock, read history in a subsequent statement so READ COMMITTED sees
# the writer that released the lock, rather than a pre-wait statement snapshot.
_LOCKED_HISTORY_QUERY = """SELECT COALESCE(jsonb_agg(jsonb_build_array(
    h.epoch, h.previous_digest, h.trust_digest, h.operation,
    encode(h.signature, 'hex'), h.issuer_key_fingerprints
) ORDER BY h.epoch), '[]'::jsonb)
FROM public.issuer_trust_epoch_history AS h WHERE h.root_id = %s"""


async def _require_locked_history(
    conn, current: IssuerTrustEpoch, anchor: IssuerHistoryAnchor | None,
    checkpoint: IssuerHistoryCheckpoint | None,
) -> None:
    cursor = await conn.execute(_LOCKED_HISTORY_QUERY, (current.root_id,))
    row = await cursor.fetchone()
    if row is None:
        raise IssuerTrustEpochError("ETR_HISTORY_INCONSISTENT")
    _require_history_integrity(current, row[0], anchor, checkpoint)


async def _read_root_snapshot(
    conn: AsyncConnection, root_id: str,
) -> tuple[IssuerTrustEpoch, list]:
    """Read the current root and ordered history in one statement snapshot."""
    cursor = await conn.execute(
        """SELECT root_id, epoch, trust_digest, rotation_key_digest, revoked, issuer_key_fingerprints,
           (SELECT COALESCE(jsonb_agg(jsonb_build_array(
               h.epoch, h.previous_digest, h.trust_digest, h.operation,
               encode(h.signature, 'hex'), h.issuer_key_fingerprints
           ) ORDER BY h.epoch), '[]'::jsonb)
           FROM public.issuer_trust_epoch_history AS h
           WHERE h.root_id = issuer_trust_roots.root_id)
           FROM public.issuer_trust_roots WHERE root_id = %s""",
        (root_id,),
    )
    row = await cursor.fetchone()
    if row is None:
        raise IssuerTrustEpochError("ETR_ROOT_REQUIRED")
    current = IssuerTrustEpoch(*row[:5], issuer_key_fingerprints=tuple(row[5]))
    return current, row[6]


@dataclass(frozen=True)
class RecoveryTrustObservation:
    """Integrity evidence only. Revocation is reported only after verification."""

    status: Literal["VERIFIED", "BLOCK", "REFUSED", "UNKNOWN"]
    reason: str
    revoked: bool | None = None


async def revalidate_recovery_trust_root(
    root_id: str,
    *,
    history_anchor: IssuerHistoryAnchor | None,
    history_checkpoint: IssuerHistoryCheckpoint | None,
) -> RecoveryTrustObservation:
    """Observe one pending-recovery root against independently provisioned pins.

    The result supplies only integrity evidence. The reader holds the shared
    restore lock in a read-only transaction and never yields that transaction
    or exposes an issuer epoch to an execution or recovery consumer.
    """
    from veritas_os.storage.db import get_pool

    if type(history_anchor) is not IssuerHistoryAnchor:
        return RecoveryTrustObservation("REFUSED", "ETR_HISTORY_ANCHOR_REQUIRED")
    if type(history_checkpoint) is not IssuerHistoryCheckpoint:
        return RecoveryTrustObservation("REFUSED", "ETR_CHECKPOINT_REQUIRED")
    if type(root_id) is not str or root_id != history_anchor.genesis.root_id:
        return RecoveryTrustObservation("BLOCK", "ETR_HISTORY_ANCHOR_MISMATCH")
    if root_id != history_checkpoint.root_id:
        return RecoveryTrustObservation("BLOCK", "ETR_CHECKPOINT_MISMATCH")

    try:
        from psycopg import Error as PsycopgError
    except ImportError:
        return RecoveryTrustObservation("UNKNOWN", "ETR_STORAGE_UNKNOWN")

    try:
        pool = await get_pool()
        async with pool.connection(timeout=5) as conn, conn.transaction():
            await conn.execute("SET TRANSACTION READ ONLY")
            await conn.execute("SET LOCAL statement_timeout = '5s'")
            await conn.execute(sandbox_restore.LOCK_SHARED)
            cursor = await conn.execute(sandbox_restore.RECOVERY_PENDING)
            row = await cursor.fetchone()
            pending = row[0] if row is not None else None
            if pending is False:
                return RecoveryTrustObservation("REFUSED", "ETR_RECOVERY_NOT_PENDING")
            if pending is not True:
                return RecoveryTrustObservation("UNKNOWN", "ETR_RECOVERY_STATUS_UNKNOWN")
            current, history = await _read_root_snapshot(conn, root_id)
            _require_history_integrity(current, history, history_anchor, history_checkpoint)
    except IssuerTrustEpochError as exc:
        return RecoveryTrustObservation("BLOCK", str(exc))
    except (PsycopgError, OSError, RuntimeError, ValueError):
        return RecoveryTrustObservation("UNKNOWN", "ETR_STORAGE_UNKNOWN")

    return RecoveryTrustObservation("VERIFIED", "ETR_RECOVERY_INTEGRITY_VERIFIED", current.revoked)


@dataclass(frozen=True)
class PostgresIssuerTrustEpochStore:
    """Serialize updates; an anchored profile never falls back to structural mode."""

    history_anchor: IssuerHistoryAnchor | None = None
    require_authenticated_history: bool = False
    history_checkpoint: IssuerHistoryCheckpoint | None = None
    require_history_checkpoint: bool = False

    def __post_init__(self) -> None:
        if type(self.require_authenticated_history) is not bool:
            raise IssuerTrustEpochError("ETR_HISTORY_ANCHOR_INVALID")
        if self.history_anchor is not None and type(self.history_anchor) is not IssuerHistoryAnchor:
            raise IssuerTrustEpochError("ETR_HISTORY_ANCHOR_INVALID")
        if self.require_authenticated_history and self.history_anchor is None:
            raise IssuerTrustEpochError("ETR_HISTORY_ANCHOR_REQUIRED")
        if type(self.require_history_checkpoint) is not bool:
            raise IssuerTrustEpochError("ETR_CHECKPOINT_INVALID")
        if self.require_history_checkpoint and self.history_checkpoint is None:
            raise IssuerTrustEpochError("ETR_CHECKPOINT_REQUIRED")
        if self.history_checkpoint is not None and (
            type(self.history_checkpoint) is not IssuerHistoryCheckpoint
            or self.history_anchor is None
            or self.history_checkpoint.root_id != self.history_anchor.genesis.root_id
        ):
            raise IssuerTrustEpochError("ETR_CHECKPOINT_MISMATCH")

    def _require_anchor_root(self, root_id: str) -> None:
        if self.history_anchor is not None and root_id != self.history_anchor.genesis.root_id:
            raise IssuerTrustEpochError("ETR_HISTORY_ANCHOR_MISMATCH")

    async def bootstrap(self, genesis: IssuerTrustEpoch) -> None:
        from veritas_os.storage.db import get_pool

        if type(genesis) is not IssuerTrustEpoch or genesis.epoch != 1 or genesis.revoked:
            raise IssuerTrustEpochError("ETR_GENESIS_INVALID")
        if self.history_anchor is not None and genesis != self.history_anchor.genesis:
            raise IssuerTrustEpochError("ETR_HISTORY_ANCHOR_MISMATCH")
        _require_checkpoint(genesis, [
            [1, None, genesis.trust_digest, "GENESIS", None, list(genesis.issuer_key_fingerprints)],
        ], self.history_anchor, self.history_checkpoint)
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

        self._require_anchor_root(root_id)

        try:
            pool = await get_pool()
            async with pool.connection() as conn, conn.transaction():
                await _restore_guard(conn)
                current, history = await _read_root_snapshot(conn, root_id)
                _require_history_integrity(current, history, self.history_anchor, self.history_checkpoint)
                return current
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

        self._require_anchor_root(root_id)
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
            await _require_locked_history(conn, current, self.history_anchor, self.history_checkpoint)
            yield (current, conn) if include_connection else current

    async def apply(
        self, root_id: str, transition: IssuerTrustTransition, signature: bytes,
        *, rotation_public_key: bytes,
    ) -> IssuerTrustEpoch:
        from veritas_os.storage.db import get_pool

        self._require_anchor_root(root_id)
        if self.history_anchor is not None and rotation_public_key != self.history_anchor.rotation_public_key:
            raise IssuerTrustEpochError("ETR_HISTORY_ANCHOR_MISMATCH")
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
                await _require_locked_history(conn, current, self.history_anchor, self.history_checkpoint)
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
