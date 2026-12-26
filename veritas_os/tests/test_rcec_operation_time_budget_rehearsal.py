"""06C3E3 timing counterexamples; test-only, no runtime clock or authority.

The E2 fixture uses synthetic UTC. Real elapsed duration is projected onto
that fixture only for a post-check arithmetic comparison. Host UTC sampling
below is a separate test with explicitly synthetic health/uncertainty.
Neither test establishes a trusted clock, hard I/O deadline or live gate.
"""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import asyncio
import time

import pytest

from scripts.validation.rcec_historical_current_capability_rehearsal import (
    RCECPreEffectCompositionError, RCECPreEffectCompositionHold,
    RCECMeasuredCompletionHold, rehearse_with_measured_completion,
    rehearse_historical_current_capability,
)
from scripts.validation import rcec_historical_current_capability_rehearsal as composition
from veritas_os.policy.required_control_clock import (
    RCECClockError,
    RCECClockSample,
    RCECValidityWindow,
    observe_rcec_clock_window,
)
from veritas_os.tests.test_rcec_historical_current_capability_rehearsal import (
    api_risk_source, consumable, issued, no_write, scenario,
)

pytestmark = pytest.mark.slow


def _host_sample():
    # Actual host clocks; health and zero uncertainty are fixture assertions.
    now = datetime.now(timezone.utc)
    return RCECClockSample(now, time.monotonic_ns() // 1000, now, 0)


def test_host_elapsed_budget_rejects_late_completion(record_property):
    started = _host_sample()
    acquired = _host_sample()
    time.sleep(0.025)
    finished = _host_sample()
    elapsed = finished.monotonic_us - started.monotonic_us
    assert elapsed > 10_000
    with pytest.raises(RCECClockError) as caught:
        observe_rcec_clock_window(
            started=started, acquired=acquired, finished=finished,
            historical_consumed_at=started.wall_time - timedelta(seconds=1),
            validity_windows=(RCECValidityWindow(
                "synthetic_window", started.wall_time - timedelta(seconds=1),
                started.wall_time + timedelta(seconds=60), "operation",
            ),),
            operation_budget_us=10_000,
        )
    # A host clock discontinuity is also a refusal, not an expiry proof.
    assert str(caught.value) in {
        "RCEC_CLOCK_OPERATION_BUDGET_EXCEEDED",
        "RCEC_CLOCK_ROLLBACK",
        "RCEC_CLOCK_ELAPSED_DISAGREEMENT",
    }
    record_property("clock_kind", "HOST_SAMPLES_SYNTHETIC_HEALTH")
    record_property("elapsed_us", elapsed)
    record_property("disposition", "REFUSED")
    record_property("execution_authority", "false")


@pytest.mark.asyncio
async def test_e2_precomputed_finish_cannot_attest_actual_duration(
    consumable, no_write, record_property, monkeypatch,
):
    artifact, opts, verifier, _ = await scenario(consumable)
    started, acquired = opts["started"], opts["acquired"]
    supplied_finish = opts["finished"]
    budget = supplied_finish.monotonic_us - started.monotonic_us
    opts["operation_budget_us"] = budget
    original_verify = verifier.verify

    def delayed_verify(evidence):
        time.sleep(0.15)
        return original_verify(evidence)

    monkeypatch.setattr(verifier, "verify", delayed_verify)
    before = opts["presented_historical_record"].model_dump_json()
    measured_start = time.monotonic_ns()
    with pytest.raises(RCECPreEffectCompositionHold) as caught:
        rehearse_historical_current_capability(artifact, **opts)
    elapsed_us = (time.monotonic_ns() - measured_start) // 1000
    assert caught.value.observation.disposition == "HOLD"
    assert len(verifier.calls) == 1
    assert opts["presented_historical_record"].model_dump_json() == before
    assert elapsed_us > supplied_finish.monotonic_us - acquired.monotonic_us

    # E2 still HOLDs on supplied samples. This is a counterexample to claiming
    # that E2 measures actual completion. Project measured duration onto the
    # synthetic timeline, retaining the original pre-acquisition cost.
    measured_finish = replace(
        acquired,
        wall_time=acquired.wall_time + timedelta(microseconds=elapsed_us),
        monotonic_us=acquired.monotonic_us + elapsed_us,
    )
    historical = datetime.fromisoformat(opts["expected_historical_body"].consumed_at)
    profile = opts["profiles"][0]
    windows = (RCECValidityWindow(
        "required_profile", datetime.fromisoformat(profile.valid_from),
        datetime.fromisoformat(profile.valid_until), "operation",
    ),)
    with pytest.raises(RCECClockError, match="^RCEC_CLOCK_OPERATION_BUDGET_EXCEEDED$"):
        observe_rcec_clock_window(
            started=started, acquired=acquired, finished=measured_finish,
            historical_consumed_at=historical, validity_windows=windows,
            operation_budget_us=budget,
        )
    # Separate illustrative expiry bound, fixed relative to acquisition.
    # A very slow host may hit the current-segment limit first.
    expiry_window = (RCECValidityWindow(
        "synthetic_short_window", acquired.wall_time - timedelta(seconds=1),
        acquired.wall_time + timedelta(milliseconds=110), "current",
    ),)
    with pytest.raises(RCECClockError) as expiry:
        observe_rcec_clock_window(
            started=started, acquired=acquired, finished=measured_finish,
            historical_consumed_at=historical, validity_windows=expiry_window,
            operation_budget_us=30_000_000,
        )
    assert str(expiry.value) in {
        "RCEC_CLOCK_OUTSIDE_VALIDITY", "RCEC_CLOCK_CURRENT_SEGMENT_EXCEEDED",
        "RCEC_CLOCK_OPERATION_BUDGET_EXCEEDED",
    }
    record_property("clock_kind", "MEASURED_ELAPSED_ON_SYNTHETIC_UTC")
    record_property("elapsed_us", elapsed_us)
    record_property("original_budget_us", budget)
    record_property("e2_disposition", "HOLD")
    record_property("postcheck_disposition", "REFUSED")
    record_property("execution_authority", "false")


@pytest.mark.asyncio
async def test_e4_actual_delayed_e2_refuses_after_hold(consumable, no_write, monkeypatch):
    artifact, opts, verifier, _ = await scenario(consumable)
    started, acquired, supplied_finish = (
        opts.pop("started"), opts.pop("acquired"), opts.pop("finished"),
    )
    opts.pop("operation_budget_us")
    budget = supplied_finish.monotonic_us - started.monotonic_us
    events = []
    original_verify = verifier.verify

    def delayed_verify(evidence):
        events.append("verify")
        # Exceed the entire budget independently of CI host performance.
        time.sleep((budget + 50_000) / 1_000_000)
        return original_verify(evidence)

    monkeypatch.setattr(verifier, "verify", delayed_verify)

    def clock():
        if not events:
            events.append("start")
            return started
        if events == ["start"]:
            events.append("acquire")
            return acquired
        assert events == ["start", "acquire", "load", "verify"]
        events.append("finish")
        # Deliberately supply the same stale completion coordinate as E3.
        # The independently measured local elapsed duration must refuse it.
        return supplied_finish

    def load(sample):
        assert sample is acquired
        events.append("load")
        return opts

    with pytest.raises(RCECPreEffectCompositionError,
                       match="^RCEC_MEASURED_COMPLETION_REFUSED$"):
        rehearse_with_measured_completion(
            artifact, read_clock=clock, load_inputs=load, operation_budget_us=budget,
        )
    assert events == ["start", "acquire", "load", "verify", "finish"]
    assert len(verifier.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", [
    "bounded", "wall_late", "mono_late", "uncertainty", "rollback",
    "clock_error", "reserved", "unexpected_return", "cancel", "local_budget",
])
async def test_e4_owned_timing_contract_with_stubbed_e2(
    consumable, no_write, monkeypatch, mode,
):
    # Deterministic wrapper controls, NOT an end-to-end real-time success.
    artifact, opts, _, _ = await scenario(consumable)
    started, acquired, horizon = (
        opts.pop("started"), opts.pop("acquired"), opts.pop("finished"),
    )
    opts.pop("operation_budget_us")
    budget = horizon.monotonic_us - started.monotonic_us
    finished = replace(acquired, wall_time=acquired.wall_time + timedelta(milliseconds=50),
                       monotonic_us=acquired.monotonic_us + 50_000)
    if mode == "wall_late":
        finished = replace(finished, wall_time=horizon.wall_time + timedelta(microseconds=1))
    elif mode == "mono_late":
        finished = replace(finished, monotonic_us=horizon.monotonic_us + 1)
    elif mode == "uncertainty":
        finished = replace(finished, uncertainty_us=500_000)
    elif mode == "rollback":
        finished = replace(finished, monotonic_us=acquired.monotonic_us - 1)
    events = []
    ticks = iter((0, 200_000_000, 300_000_001 if mode == "local_budget" else 250_000_000))
    monkeypatch.setattr(composition, "monotonic_ns", lambda: next(ticks))

    def clock():
        if not events:
            events.append("start")
            return started
        if events == ["start"]:
            events.append("acquire")
            return acquired
        assert events == ["start", "acquire", "load", "e2"]
        events.append("finish")
        if mode == "clock_error":
            raise RuntimeError("private clock detail")
        return finished

    def load(sample):
        assert sample is acquired
        events.append("load")
        return {**opts, "operation_budget_us": 30_000_000} if mode == "reserved" else opts

    def fake_e2(value, **kwargs):
        events.append("e2")
        assert value is artifact
        assert kwargs["started"] is started and kwargs["acquired"] is acquired
        assert kwargs["finished"] == horizon and kwargs["operation_budget_us"] == budget
        if mode == "unexpected_return":
            return None
        if mode == "cancel":
            raise asyncio.CancelledError()
        observation = composition.RCECPreEffectCompositionObservation(
            "synthetic", "synthetic", "synthetic", "synthetic", "synthetic",
            "synthetic", None, (),
        )
        raise RCECPreEffectCompositionHold(observation)

    monkeypatch.setattr(composition, "rehearse_historical_current_capability", fake_e2)
    def invoke():
        rehearse_with_measured_completion(
            artifact, read_clock=clock, load_inputs=load, operation_budget_us=budget,
        )

    if mode == "bounded":
        with pytest.raises(RCECMeasuredCompletionHold) as caught:
            invoke()
        assert caught.value.observation.disposition == "HOLD"
        assert caught.value.timing.operation_monotonic_elapsed_us == 250_000
    elif mode == "reserved":
        with pytest.raises(RCECPreEffectCompositionError,
                           match="^RCEC_MEASURED_INPUTS_OR_HORIZON_REFUSED$"):
            invoke()
        assert events == ["start", "acquire", "load"]
        return
    elif mode == "unexpected_return":
        with pytest.raises(RCECPreEffectCompositionError,
                           match="^RCEC_MEASURED_UNEXPECTED_RETURN$"):
            invoke()
        assert events == ["start", "acquire", "load", "e2"]
        return
    elif mode == "cancel":
        with pytest.raises(asyncio.CancelledError):
            invoke()
        assert events == ["start", "acquire", "load", "e2"]
        return
    else:
        with pytest.raises(RCECPreEffectCompositionError,
                           match="^RCEC_MEASURED_COMPLETION_REFUSED$"):
            invoke()
    assert events == ["start", "acquire", "load", "e2", "finish"]
