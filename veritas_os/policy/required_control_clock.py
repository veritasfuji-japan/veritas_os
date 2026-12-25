"""RCEC-06C1: isolated arithmetic over supplied clock samples, not clock trust.

All elapsed and uncertainty coordinates are integer microseconds, avoiding
float rounding at validity boundaries. A future trusted caller must establish
the same monotonic clock domain, clock health provenance, actual sample order,
complete validity intervals and a non-resettable operation budget. No I/O,
clock provider, native verifier, store, ownership, permission or effect path.
The limits below are fixture policy, not a production clock SLA.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

_SECOND = 1_000_000
_MAX_COORDINATE = 2**63 - 1
_MAX_HEALTH_AGE_US = 30 * _SECOND
_MAX_UNCERTAINTY_US = _SECOND
_MAX_CURRENT_SEGMENT_US = _SECOND
_MAX_ELAPSED_DISAGREEMENT_US = _SECOND
_MAX_OPERATION_BUDGET_US = 30 * _SECOND


class RCECClockError(ValueError):
    """Sanitized timing refusal; no permission or clock provenance claim."""


@dataclass(frozen=True)
class RCECClockSample:
    """Externally supplied observation; construction is not authentication."""

    wall_time: datetime
    monotonic_us: int
    health_checked_at: datetime
    uncertainty_us: int


@dataclass(frozen=True)
class RCECValidityWindow:
    """An externally established half-open interval, not an authority grant.

    Operation windows cover all samples; current windows cover acquisition
    through completion. Fresh risk observation timestamps are not themselves
    validity grants and must not be backdated to satisfy these bounds.
    """

    name: str
    valid_from: datetime
    valid_until: datetime
    scope: Literal["operation", "current"]


@dataclass(frozen=True)
class RCECClockObservation:
    """Arithmetic result only; never reusable authority or trusted time."""

    operation_lower: datetime
    operation_upper: datetime
    current_lower: datetime
    current_upper: datetime
    operation_wall_elapsed_us: int
    operation_monotonic_elapsed_us: int
    current_wall_elapsed_us: int
    current_monotonic_elapsed_us: int


def _utc(value: datetime) -> datetime:
    if type(value) is not datetime or value.utcoffset() != timedelta(0):
        raise RCECClockError("RCEC_CLOCK_UTC_REQUIRED")
    return value.astimezone(timezone.utc)


def _elapsed_us(delta: timedelta) -> int:
    return (delta.days * 86400 + delta.seconds) * _SECOND + delta.microseconds


def _coordinate(value: int, maximum: int) -> bool:
    return type(value) is int and 0 <= value <= maximum


def _sample_bounds(sample: RCECClockSample) -> tuple[datetime, datetime, datetime]:
    if type(sample) is not RCECClockSample:
        raise RCECClockError("RCEC_CLOCK_SAMPLE_REQUIRED")
    if not _coordinate(sample.monotonic_us, _MAX_COORDINATE):
        raise RCECClockError("RCEC_CLOCK_MONOTONIC_INVALID")
    if not _coordinate(sample.uncertainty_us, _MAX_UNCERTAINTY_US):
        raise RCECClockError("RCEC_CLOCK_UNCERTAINTY_INVALID")
    now = _utc(sample.wall_time)
    health = _utc(sample.health_checked_at)
    if not 0 <= _elapsed_us(now - health) <= _MAX_HEALTH_AGE_US:
        raise RCECClockError("RCEC_CLOCK_HEALTH_INVALID")
    delta = timedelta(microseconds=sample.uncertainty_us)
    return now, now - delta, now + delta


def _elapsed(
    first: RCECClockSample, last: RCECClockSample,
) -> tuple[int, int]:
    wall = _elapsed_us(_utc(last.wall_time) - _utc(first.wall_time))
    mono = last.monotonic_us - first.monotonic_us
    if wall < 0 or mono < 0 or _utc(last.health_checked_at) < _utc(first.health_checked_at):
        raise RCECClockError("RCEC_CLOCK_ROLLBACK")
    if abs(wall - mono) > _MAX_ELAPSED_DISAGREEMENT_US:
        raise RCECClockError("RCEC_CLOCK_ELAPSED_DISAGREEMENT")
    return wall, mono


def observe_rcec_clock_window(
    *,
    started: RCECClockSample,
    acquired: RCECClockSample,
    finished: RCECClockSample,
    historical_consumed_at: datetime,
    validity_windows: tuple[RCECValidityWindow, ...],
    operation_budget_us: int,
) -> RCECClockObservation:
    """Check a complete supplied three-sample timing transcript.

    Start must be sampled before I/O by the future owner, acquisition at
    the fresh current-input boundary, and finish after the last check.
    Validate all three pairs (including the original start-to-finish budget),
    and use the envelope of uncertainty bounds, not just the last sample.
    Require strict historical-consumption ordering and exclusive expiry.
    A returned diagnostic value authenticates no samples, windows or sources;
    it does not prove that the supplied windows are complete, bound to the
    operation, or still current, nor that a verifier was interrupted on time.
    The caller must preserve the existing unconditional rehearsal HOLD.
    """
    try:
        if not _coordinate(operation_budget_us, _MAX_OPERATION_BUDGET_US) or operation_budget_us == 0:
            raise RCECClockError("RCEC_CLOCK_BUDGET_INVALID")
        bounds = tuple(_sample_bounds(s) for s in (started, acquired, finished))
        _elapsed(started, acquired)
        current_wall, current_mono = _elapsed(acquired, finished)
        operation_wall, operation_mono = _elapsed(started, finished)
        if max(operation_wall, operation_mono) > operation_budget_us:
            raise RCECClockError("RCEC_CLOCK_OPERATION_BUDGET_EXCEEDED")
        if max(current_wall, current_mono) > _MAX_CURRENT_SEGMENT_US:
            raise RCECClockError("RCEC_CLOCK_CURRENT_SEGMENT_EXCEEDED")

        operation_lower = min(b[1] for b in bounds)
        operation_upper = max(b[2] for b in bounds)
        current_lower = min(b[1] for b in bounds[1:])
        current_upper = max(b[2] for b in bounds[1:])
        if _utc(historical_consumed_at) >= operation_lower:
            raise RCECClockError("RCEC_CLOCK_CONSUMPTION_ORDER_INVALID")

        if type(validity_windows) is not tuple or not validity_windows:
            raise RCECClockError("RCEC_CLOCK_WINDOWS_REQUIRED")
        seen = set()
        for window in validity_windows:
            if (
                type(window) is not RCECValidityWindow
                or type(window.name) is not str
                or not window.name.strip()
                or window.name in seen
                or type(window.scope) is not str
                or window.scope not in ("operation", "current")
            ):
                raise RCECClockError("RCEC_CLOCK_WINDOW_INVALID")
            seen.add(window.name)
            valid_from = _utc(window.valid_from)
            valid_until = _utc(window.valid_until)
            if valid_from >= valid_until:
                raise RCECClockError("RCEC_CLOCK_WINDOW_INVALID")
            lower, upper = (
                (operation_lower, operation_upper)
                if window.scope == "operation"
                else (current_lower, current_upper)
            )
            if not (valid_from <= lower and upper < valid_until):
                raise RCECClockError("RCEC_CLOCK_OUTSIDE_VALIDITY")
        return RCECClockObservation(
            operation_lower=operation_lower,
            operation_upper=operation_upper,
            current_lower=current_lower,
            current_upper=current_upper,
            operation_wall_elapsed_us=operation_wall,
            operation_monotonic_elapsed_us=operation_mono,
            current_wall_elapsed_us=current_wall,
            current_monotonic_elapsed_us=current_mono,
        )
    except RCECClockError:
        raise
    except Exception:
        raise RCECClockError("RCEC_CLOCK_INPUT_INVALID") from None
