"""Signed clock samples, outward intervals and actual TLS composition."""
from __future__ import annotations

from dataclasses import replace
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from veritas_os.audit import composed_snapshot_verification as composed
from veritas_os.audit import signed_clock_observation as clock
from veritas_os.audit.observed_ledger_linkage import SourceObservationError
from veritas_os.security.hash import canonical_json_dumps
from veritas_os.tests.test_https_pinned_head_observer import (
    _service,
    case as https_case,
    tls_material,
)


def _bytes(value):
    return canonical_json_dumps(value).encode()


@pytest.fixture
def sample():
    key = Ed25519PrivateKey.generate()
    policy = clock.SignedClockPolicy(
        "clock.test", "utc.test", key.public_key().public_bytes_raw(), 100, 500, 2,
    )

    def signed(challenge, nonce, *, updates=None, signer=None):
        payload = {
            "domain": clock.CLOCK_DOMAIN, "provider_id": policy.provider_id,
            "source_clock_id": policy.source_clock_id, "challenge_id": challenge,
            "challenge_nonce_hash": sha256(nonce.encode()).hexdigest(),
            "utc_time": "1970-01-01T00:02:00.100Z", "uncertainty_ms": 50,
        }
        payload.update(updates or {})
        return _bytes({
            "payload": payload,
            "signature": (signer or key).sign(_bytes(payload)).hex(),
        })

    return policy, signed


def _ticks(monkeypatch, *values):
    times = iter(values)
    monkeypatch.setattr(clock, "monotonic_ns", lambda: next(times))


def test_outward_interval_and_two_fresh_challenges(sample, monkeypatch):
    policy, signed = sample
    _ticks(monkeypatch, 0, 100_000_000, 200_000_000,
           1_000_000_000, 1_100_000_000, 1_200_000_000)
    challenges = []

    def request(challenge, nonce):
        challenges.append((challenge, nonce))
        return signed(challenge, nonce)

    observe = clock.make_clock_interval_observer(policy=policy, request_sample=request)
    assert observe() == (120, 121)
    assert observe() == (120, 121)
    assert len(set(challenges)) == 2
    assert all(len(nonce) == 64 for _, nonce in challenges)
    with pytest.raises(clock.ClockObservationError, match="clock_observer_exhausted"):
        observe()


def test_fractional_lower_and_upper_rounded_outwards(sample, monkeypatch):
    policy, signed = sample
    _ticks(monkeypatch, 0, 100_000_000, 200_000_000)
    observe = clock.make_clock_interval_observer(
        policy=policy,
        request_sample=lambda c, n: signed(c, n, updates={
            "utc_time": "1970-01-01T00:02:00.010Z",
        }),
    )
    assert observe() == (119, 121)


@pytest.mark.parametrize("updates", [
    {"domain": "other"},
    {"provider_id": "other"},
    {"source_clock_id": "other"},
    {"utc_time": "1970-01-01T00:02:00"},
    {"utc_time": "1970-01-01T01:02:00+01:00"},
    {"utc_time": "1970-02-30T00:00:00Z"},
    {"uncertainty_ms": True},
    {"uncertainty_ms": -1},
    {"uncertainty_ms": 101},
    {"unexpected": True},
])
def test_signed_but_invalid_provider_sample(sample, updates):
    policy, signed = sample
    observe = clock.make_clock_interval_observer(
        policy=policy, request_sample=lambda c, n: signed(c, n, updates=updates),
    )
    with pytest.raises(ValueError, match="external_clock_provider_verification_failed"):
        observe()


@pytest.mark.parametrize("scenario,reason", [
    ("wrong_key", "external_clock_provider_verification_failed"),
    ("challenge", "external_clock_challenge_identifier_mismatch"),
    ("nonce", "external_clock_challenge_nonce_mismatch"),
    ("noncanonical", "clock_artifact_invalid"),
    ("duplicate", "clock_artifact_invalid"),
    ("oversized", "clock_artifact_invalid"),
    ("unavailable", "clock_provider_unavailable"),
])
def test_native_authentication_and_transport_refusal(sample, scenario, reason):
    policy, signed = sample

    def request(c, n):
        if scenario == "wrong_key":
            return signed(c, n, signer=Ed25519PrivateKey.generate())
        if scenario == "challenge":
            return signed(c, n, updates={"challenge_id": "other"})
        if scenario == "nonce":
            return signed(c, n, updates={"challenge_nonce_hash": "a" * 64})
        if scenario == "noncanonical":
            return signed(c, n) + b"\n"
        if scenario == "duplicate":
            return b'{"payload":{},"payload":{},"signature":""}'
        if scenario == "oversized":
            return b"x" * 4097
        raise OSError("offline")

    observe = clock.make_clock_interval_observer(policy=policy, request_sample=request)
    with pytest.raises(ValueError, match=reason):
        observe()


def test_replay_of_first_valid_signed_sample_refused(sample):
    policy, signed = sample
    cache = []

    def request(c, n):
        if not cache:
            cache.append(signed(c, n))
        return cache[0]

    observe = clock.make_clock_interval_observer(policy=policy, request_sample=request)
    assert observe()[0] == 120
    with pytest.raises(ValueError, match="external_clock_challenge_identifier_mismatch"):
        observe()
    with pytest.raises(clock.ClockObservationError, match="clock_observer_exhausted"):
        observe()


@pytest.mark.parametrize("ticks,reason", [
    ((1_000_000_000, 900_000_000), "external_clock_monotonic_rtt_negative"),
    ((0, 600_000_000), "external_clock_monotonic_rtt_excessive"),
    ((0, 200_000_000, 600_000_000), "clock_elapsed_exceeded"),
])
def test_elapsed_bounds(sample, monkeypatch, ticks, reason):
    policy, signed = sample
    _ticks(monkeypatch, *ticks)
    observe = clock.make_clock_interval_observer(policy=policy, request_sample=signed)
    with pytest.raises(ValueError, match=reason):
        observe()


def test_independent_interval_limit(sample, monkeypatch):
    policy, signed = sample
    _ticks(monkeypatch, 0, 100_000_000, 200_000_000)
    observe = clock.make_clock_interval_observer(
        policy=replace(policy, max_interval_seconds=1),
        request_sample=lambda c, n: signed(c, n, updates={
            "utc_time": "1970-01-01T00:02:00.010Z",
        }),
    )
    with pytest.raises(clock.ClockObservationError, match="clock_interval_excessive"):
        observe()


@pytest.mark.parametrize("scenario", ["valid", "expired", "replay"])
def test_signed_clock_with_real_tls_composed_verifier(https_case, tls_material, sample, scenario):
    config, receipt, _, _, args = https_case
    policy, signed = sample
    # Use a real signed clock sample with an independent ephemeral key, not
    # a claim of a real independent UTC provider.
    calls = []

    def request(c, n):
        if calls and scenario == "replay":
            return calls[0]
        stamp = "1970-01-01T00:02:00.100Z"
        if calls:
            stamp = ("1970-01-01T00:03:20.100Z" if scenario == "expired"
                     else "1970-01-01T00:02:06.100Z")
        raw = signed(c, n, updates={"utc_time": stamp})
        calls.append(raw)
        return raw

    observe = clock.make_clock_interval_observer(policy=policy, request_sample=request)
    with _service(tls_material, [receipt]) as (port, ca, requests):
        observer = replace(config, port=port, ca_pem=ca, observe_utc_interval=observe)
        if scenario == "valid":
            result = composed.verify_composed_observed_snapshot(**args, observe_head=observer)
            assert result["bounded_snapshot_checks_ok"]
            assert not result["execution_authority"]
            assert not result["independent_clock_authenticated"]
        else:
            with pytest.raises(SourceObservationError, match="head_observation_unavailable"):
                composed.verify_composed_observed_snapshot(**args, observe_head=observer)
        assert requests == ["/v1/trustlog/snapshot-head/latest"] * 2
