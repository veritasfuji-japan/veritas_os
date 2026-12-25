"""RCEC-06C1 deterministic timing arithmetic, no real clock or effect claims."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from veritas_os.policy.required_control_clock import (
    RCECClockError,
    RCECClockSample,
    RCECValidityWindow,
    observe_rcec_clock_window,
)

T = datetime(2030, 1, 1, tzinfo=timezone.utc)
SECOND = 1_000_000


def at(us):
    return T + timedelta(microseconds=us)


def sample(us, *, mono=None, uncertainty=100_000):
    return RCECClockSample(
        wall_time=at(us),
        monotonic_us=10 * SECOND + (us if mono is None else mono),
        health_checked_at=T - timedelta(seconds=1),
        uncertainty_us=uncertainty,
    )


def inputs():
    return {
        "started": sample(0),
        "acquired": sample(500_000),
        "finished": sample(900_000),
        "historical_consumed_at": at(-2 * SECOND),
        "validity_windows": (
            RCECValidityWindow("authorization", at(-SECOND), at(3 * SECOND), "operation"),
            RCECValidityWindow("current-status", at(300_000), at(2 * SECOND), "current"),
        ),
        "operation_budget_us": SECOND,
    }


def test_valid_transcript_uses_distinct_operation_and_current_bounds():
    result = observe_rcec_clock_window(**inputs())
    assert result.operation_lower == at(-100_000)
    assert result.operation_upper == at(SECOND)
    assert result.current_lower == at(400_000)
    assert result.current_upper == at(SECOND)
    assert result.operation_wall_elapsed_us == result.operation_monotonic_elapsed_us == 900_000
    assert result.current_wall_elapsed_us == result.current_monotonic_elapsed_us == 400_000


@pytest.mark.parametrize("field,value,reason", [
    ("monotonic_us", True, "MONOTONIC_INVALID"),
    ("monotonic_us", -1, "MONOTONIC_INVALID"),
    ("monotonic_us", 2**63, "MONOTONIC_INVALID"),
    ("monotonic_us", 1.5, "MONOTONIC_INVALID"),
    ("monotonic_us", float("nan"), "MONOTONIC_INVALID"),
    ("monotonic_us", float("inf"), "MONOTONIC_INVALID"),
    ("uncertainty_us", False, "UNCERTAINTY_INVALID"),
    ("uncertainty_us", -1, "UNCERTAINTY_INVALID"),
    ("uncertainty_us", SECOND + 1, "UNCERTAINTY_INVALID"),
    ("uncertainty_us", float("nan"), "UNCERTAINTY_INVALID"),
    ("uncertainty_us", float("inf"), "UNCERTAINTY_INVALID"),
    ("uncertainty_us", 0.1, "UNCERTAINTY_INVALID"),
    ("wall_time", T.replace(tzinfo=None), "UTC_REQUIRED"),
    ("wall_time", T.astimezone(timezone(timedelta(hours=9))), "UTC_REQUIRED"),
    ("health_checked_at", T.replace(tzinfo=None), "UTC_REQUIRED"),
    ("health_checked_at", at(1), "HEALTH_INVALID"),
    ("health_checked_at", at(-30 * SECOND - 1), "HEALTH_INVALID"),
])
def test_invalid_sample_fields(field, value, reason):
    args = inputs()
    args["started"] = replace(args["started"], **{field: value})
    with pytest.raises(RCECClockError, match=f"^RCEC_CLOCK_{reason}$"):
        observe_rcec_clock_window(**args)


def test_exact_health_and_uncertainty_limits_are_inclusive():
    args = inputs()
    args["started"] = replace(
        args["started"], health_checked_at=at(-30 * SECOND), uncertainty_us=SECOND,
    )
    assert observe_rcec_clock_window(**args).operation_lower == at(-SECOND)


@pytest.mark.parametrize("field,value", [
    ("started", None), ("acquired", {}), ("finished", "clock"),
])
def test_invalid_sample_type(field, value):
    args = inputs()
    args[field] = value
    with pytest.raises(RCECClockError, match="^RCEC_CLOCK_SAMPLE_REQUIRED$"):
        observe_rcec_clock_window(**args)


@pytest.mark.parametrize("mode", ["wall", "monotonic", "health"])
def test_rollback_between_acquisition_and_completion(mode):
    args = inputs()
    end = args["finished"]
    if mode == "wall":
        end = replace(end, wall_time=at(499_999))
    elif mode == "monotonic":
        end = replace(end, monotonic_us=args["acquired"].monotonic_us - 1)
    else:
        end = replace(end, health_checked_at=at(-SECOND - 1))
    args["finished"] = end
    with pytest.raises(RCECClockError, match="^RCEC_CLOCK_ROLLBACK$"):
        observe_rcec_clock_window(**args)


def test_cumulative_elapsed_disagreement_not_hidden_by_segment_checks():
    args = inputs()
    args["acquired"] = sample(500_000, mono=1_100_000)
    args["finished"] = sample(900_000, mono=2_100_000)
    args["operation_budget_us"] = 3 * SECOND
    with pytest.raises(RCECClockError, match="^RCEC_CLOCK_ELAPSED_DISAGREEMENT$"):
        observe_rcec_clock_window(**args)


@pytest.mark.parametrize("value", [0, -1, True, 30 * SECOND + 1, float("inf"), 1.5])
def test_budget_shape_and_bounds(value):
    args = inputs()
    args["operation_budget_us"] = value
    with pytest.raises(RCECClockError, match="^RCEC_CLOCK_BUDGET_INVALID$"):
        observe_rcec_clock_window(**args)


@pytest.mark.parametrize("mode", ["wall", "monotonic"])
def test_full_budget_not_reset_at_acquisition(mode):
    args = inputs()
    if mode == "wall":
        args["acquired"] = sample(800_000, mono=500_000)
        args["finished"] = sample(SECOND + 1, mono=900_000)
    else:
        args["acquired"] = sample(500_000, mono=800_000)
        args["finished"] = sample(900_000, mono=SECOND + 1)
    with pytest.raises(RCECClockError, match="^RCEC_CLOCK_OPERATION_BUDGET_EXCEEDED$"):
        observe_rcec_clock_window(**args)


@pytest.mark.parametrize("mode", ["wall", "monotonic"])
def test_current_segment_bound_independent_of_full_budget(mode):
    args = inputs()
    args["operation_budget_us"] = 3 * SECOND
    if mode == "wall":
        args["finished"] = sample(1_500_001, mono=900_000)
    else:
        args["finished"] = sample(900_000, mono=1_500_001)
    with pytest.raises(RCECClockError, match="^RCEC_CLOCK_CURRENT_SEGMENT_EXCEEDED$"):
        observe_rcec_clock_window(**args)


def test_exact_elapsed_limits_inclusive():
    args = inputs()
    args["operation_budget_us"] = 2 * SECOND
    args["acquired"] = sample(500_000, mono=SECOND)
    args["finished"] = sample(SECOND, mono=2 * SECOND)
    result = observe_rcec_clock_window(**args)
    assert result.operation_monotonic_elapsed_us == 2 * SECOND
    assert result.current_monotonic_elapsed_us == SECOND
    assert result.operation_wall_elapsed_us == SECOND


def test_intermediate_uncertainty_cannot_be_discarded():
    args = inputs()
    args["acquired"] = sample(500_000, uncertainty=SECOND)
    args["validity_windows"] = (
        RCECValidityWindow("authorization", at(-SECOND), at(1_500_000), "operation"),
    )
    with pytest.raises(RCECClockError, match="^RCEC_CLOCK_OUTSIDE_VALIDITY$"):
        observe_rcec_clock_window(**args)


@pytest.mark.parametrize("value", [-100_000, -99_999, 0])
def test_consumption_must_precede_earliest_possible_start(value):
    args = inputs()
    args["historical_consumed_at"] = at(value)
    with pytest.raises(RCECClockError, match="^RCEC_CLOCK_CONSUMPTION_ORDER_INVALID$"):
        observe_rcec_clock_window(**args)


@pytest.mark.parametrize("scope,lower", [("operation", -100_000), ("current", 400_000)])
def test_not_before_inclusive_expiry_exclusive(scope, lower):
    args = inputs()
    args["validity_windows"] = (RCECValidityWindow("test", at(lower), at(SECOND + 1), scope),)
    observe_rcec_clock_window(**args)
    args["validity_windows"] = (replace(args["validity_windows"][0], valid_until=at(SECOND)),)
    with pytest.raises(RCECClockError, match="^RCEC_CLOCK_OUTSIDE_VALIDITY$"):
        observe_rcec_clock_window(**args)
    args["validity_windows"] = (RCECValidityWindow("test", at(lower + 1), at(2 * SECOND), scope),)
    with pytest.raises(RCECClockError, match="^RCEC_CLOCK_OUTSIDE_VALIDITY$"):
        observe_rcec_clock_window(**args)


@pytest.mark.parametrize("mode", ["empty", "list", "duplicate", "scope", "blank", "inverted", "naive"])
def test_invalid_validity_windows(mode):
    args = inputs()
    first = args["validity_windows"][0]
    reason = "WINDOW_INVALID"
    if mode == "empty":
        args["validity_windows"] = ()
        reason = "WINDOWS_REQUIRED"
    elif mode == "list":
        args["validity_windows"] = [first]
        reason = "WINDOWS_REQUIRED"
    elif mode == "duplicate":
        args["validity_windows"] = (first, first)
    elif mode == "scope":
        args["validity_windows"] = (replace(first, scope="other"),)
    elif mode == "blank":
        args["validity_windows"] = (replace(first, name=" "),)
    elif mode == "inverted":
        args["validity_windows"] = (replace(first, valid_until=first.valid_from),)
    else:
        args["validity_windows"] = (replace(first, valid_from=T.replace(tzinfo=None)),)
        reason = "UTC_REQUIRED"
    with pytest.raises(RCECClockError, match=f"^RCEC_CLOCK_{reason}$"):
        observe_rcec_clock_window(**args)


def test_datetime_overflow_is_sanitized():
    args = inputs()
    args["started"] = RCECClockSample(
        datetime.max.replace(tzinfo=timezone.utc), 0,
        datetime.max.replace(tzinfo=timezone.utc), 1,
    )
    with pytest.raises(RCECClockError, match="^RCEC_CLOCK_INPUT_INVALID$"):
        observe_rcec_clock_window(**args)
