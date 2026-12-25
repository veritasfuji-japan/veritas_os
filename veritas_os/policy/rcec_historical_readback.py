"""RCEC-06C2C: isolated custody-to-PostgreSQL comparison, always HOLD.

A review-owned loader and externally provisioned pin are trust assumptions.
No request integration, historical native reconstruction, current validity,
commit acknowledgement, retry, ownership, credential resolution or dispatch.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import NoReturn

from veritas_os.policy.rcec_historical_custody import (
    RCECCustodyPin,
    _expected_sources,
    verify_rcec_historical_custody,
)
from veritas_os.policy.rcec_consumption_record_v2 import verify_rcec_consumption_record_v2
from veritas_os.policy.rcec_postgres_reader import _read_rcec_consumption_record


@dataclass(frozen=True)
class RCECHistoricalCustodyBytes:
    """Untrusted loader result; verification is mandatory on every call."""

    raw_envelope: bytes
    evidence_objects: dict[str, bytes]


@dataclass(frozen=True)
class RCECHistoricalReadbackObservation:
    """Non-authorizing diagnostic only; never a reusable trusted proof."""

    envelope_sha256: str
    custodian_key_sha256: str
    commitment_hash: str
    consumption_id: str
    consumption_hash: str


class RCECHistoricalReadbackError(ValueError):
    """Sanitized refusal; no permission or retry implication."""


class RCECHistoricalReadbackHold(RCECHistoricalReadbackError):
    def __init__(self, observation: RCECHistoricalReadbackObservation):
        super().__init__("RCEC_HISTORY_MATCH_HOLD")
        self.observation = observation


async def rehearse_rcec_historical_readback(
    *,
    pin: RCECCustodyPin,
    load_history: Callable[[RCECCustodyPin], Awaitable[RCECHistoricalCustodyBytes]],
) -> NoReturn:
    """Load and authenticate history before reading any DB record.

    Trusted caller must provide independent pin configuration and a bounded,
    independent source loader. This helper cannot establish their provenance
    or enforce a full operation deadline; those are future integration gates.
    The caller cannot pass a presented row, expected body, prior observation
    or reader override. Cancellation propagates; no automatic retry/fallback.
    """
    try:
        _expected_sources(pin)
    except Exception:
        raise RCECHistoricalReadbackError("RCEC_HISTORY_PIN_INVALID") from None

    try:
        supplied = await load_history(pin)
    except Exception:
        raise RCECHistoricalReadbackError("RCEC_HISTORY_SOURCE_UNAVAILABLE") from None

    try:
        if type(supplied) is not RCECHistoricalCustodyBytes:
            raise ValueError("raw custody bytes required")
        history = verify_rcec_historical_custody(
            supplied.raw_envelope, evidence_objects=supplied.evidence_objects, pin=pin,
        )
        expected_body = history.historical_body
    except Exception:
        raise RCECHistoricalReadbackError("RCEC_HISTORY_CUSTODY_INVALID") from None

    try:
        record = await _read_rcec_consumption_record(expected_historical_body=expected_body)
        checked = verify_rcec_consumption_record_v2(
            record, expected_historical_body=expected_body,
        )
        if (
            checked.consumption_id != history.consumption_id
            or checked.consumption_hash != history.consumption_hash
            or checked.required_control_commitment.commitment_hash != history.commitment_hash
        ):
            raise ValueError("historical readback mismatch")
    except Exception:
        raise RCECHistoricalReadbackError("RCEC_HISTORY_READ_FAILED_OR_INVALID") from None

    # Even a matching independently pinned historical record cannot promote
    # an unknown write acknowledgement or create a runtime authority.
    raise RCECHistoricalReadbackHold(RCECHistoricalReadbackObservation(
        envelope_sha256=history.envelope_sha256,
        custodian_key_sha256=history.custodian_key_sha256,
        commitment_hash=history.commitment_hash,
        consumption_id=checked.consumption_id,
        consumption_hash=checked.consumption_hash,
    ))
