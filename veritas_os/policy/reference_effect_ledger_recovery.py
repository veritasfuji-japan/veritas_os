"""Read-only recovery evidence for the isolated PostgreSQL reference ledger."""

from dataclasses import dataclass
import re
from typing import Literal

from veritas_os.security.hash import canonical_json_dumps, sha256_hex
from veritas_os.storage import sandbox_restore

_MAX_ROWS = 10_000


@dataclass(frozen=True)
class EffectLedgerPin:
    """Exact snapshot commitment supplied by independent custody."""

    provider_id: str
    root_id: str
    row_count: int
    sha256: str

    def __post_init__(self) -> None:
        if (
            any(type(value) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", value)
                for value in (self.provider_id, self.root_id))
            or type(self.row_count) is not int or not 0 <= self.row_count <= _MAX_ROWS
            or type(self.sha256) is not str or not re.fullmatch(r"[0-9a-f]{64}", self.sha256)
        ):
            raise ValueError("PFR_RECOVERY_LEDGER_PIN_INVALID")


@dataclass(frozen=True)
class EffectLedgerObservation:
    """Snapshot integrity evidence only."""

    status: Literal["VERIFIED", "BLOCK", "REFUSED", "UNKNOWN"]
    reason: str


def effect_ledger_digest(provider_id: str, root_id: str, rows: list[tuple]) -> str:
    """Commit to records ordered by canonical authorization UUID."""
    return sha256_hex(canonical_json_dumps({
        "domain": "veritas.reference-effect-ledger-recovery/v1",
        "provider_id": provider_id,
        "root_id": root_id,
        "rows": rows,
    }))


async def observe_recovery_effect_ledger(pin: EffectLedgerPin | None) -> EffectLedgerObservation:
    """Compare a pending-recovery snapshot with the independently supplied pin."""
    from veritas_os.storage.db import get_pool

    if type(pin) is not EffectLedgerPin:
        return EffectLedgerObservation("REFUSED", "PFR_RECOVERY_LEDGER_PIN_REQUIRED")
    try:
        from psycopg.errors import Error
    except ImportError:
        return EffectLedgerObservation("UNKNOWN", "PFR_RECOVERY_LEDGER_UNAVAILABLE")

    try:
        pool = await get_pool()
        async with pool.connection(timeout=5) as conn, conn.transaction():
            await conn.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED, READ ONLY")
            await conn.execute("SET LOCAL statement_timeout = '5s'")
            await conn.execute(sandbox_restore.LOCK_SHARED)
            cursor = await conn.execute(sandbox_restore.RECOVERY_PENDING)
            pending = await cursor.fetchone()
            if pending == (False,):
                return EffectLedgerObservation("REFUSED", "PFR_RECOVERY_NOT_PENDING")
            if pending != (True,):
                return EffectLedgerObservation("UNKNOWN", "PFR_RECOVERY_STATUS_UNKNOWN")
            cursor = await conn.execute(
                """SELECT authorization_id::text, epoch, trust_digest, business_event_id::text,
                          resource_id::text, request_digest
                   FROM public.provider_fence_reference_effects
                   WHERE provider_id = %s AND root_id = %s
                   ORDER BY authorization_id
                   LIMIT %s""",
                (pin.provider_id, pin.root_id, pin.row_count + 1),
            )
            rows = await cursor.fetchall()
    except (Error, OSError, RuntimeError, ValueError):
        return EffectLedgerObservation("UNKNOWN", "PFR_RECOVERY_LEDGER_UNAVAILABLE")

    if len(rows) != pin.row_count or effect_ledger_digest(pin.provider_id, pin.root_id, rows) != pin.sha256:
        return EffectLedgerObservation("BLOCK", "PFR_RECOVERY_LEDGER_MISMATCH")
    return EffectLedgerObservation("VERIFIED", "PFR_RECOVERY_LEDGER_MATCH")
