"""Bounded external UTC challenge and exact-object proof lifecycle."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import replace
import gc
from threading import Barrier
import weakref

import pytest

from veritas_os.governance import external_clock_evidence as clock
from veritas_os.tests.test_external_clock_evidence import (
    _policy, _register, _reset_runtime_seals, _result, _verify,
)


@pytest.fixture(autouse=True)
def clean_managed():
    with clock._EXTERNAL_CLOCK_CHALLENGE_LOCK:
        clock._MANAGED_EXTERNAL_CLOCK_CHALLENGES.clear()
    yield
    with clock._EXTERNAL_CLOCK_CHALLENGE_LOCK:
        clock._MANAGED_EXTERNAL_CLOCK_CHALLENGES.clear()


def test_many_managed_successes_release_both_registries():
    for _ in range(256):
        with clock.managed_external_clock_challenge(monotonic_now=lambda: 100.0) as (challenge, _):
            proof, _, _ = _verify(challenge=challenge)
            assert clock.validate_verified_external_clock_evidence(proof, trust_policy=_policy()) == []
            del proof
        assert not clock._MANAGED_EXTERNAL_CLOCK_CHALLENGES
    gc.collect()
    assert not clock._VERIFIED_EXTERNAL_CLOCK_REGISTRY
    assert not clock._REGISTERED_EXTERNAL_CLOCK_CHALLENGES


def test_managed_cleanup_after_provider_failure():
    with pytest.raises(ValueError, match="provider_verification_failed"):
        with clock.managed_external_clock_challenge(monotonic_now=lambda: 100.0) as (challenge, _):
            _verify(challenge=challenge, result=_result(challenge, verified=False))
    assert not clock._MANAGED_EXTERNAL_CLOCK_CHALLENGES
    with pytest.raises(ValueError, match="challenge_invalid"):
        _verify(challenge=challenge)


def test_managed_closed_success_cannot_be_replayed():
    with clock.managed_external_clock_challenge(monotonic_now=lambda: 100.0) as (challenge, nonce):
        proof, _, _ = _verify(challenge=challenge)
        with pytest.raises(ValueError, match="challenge_replay"):
            _verify(challenge=challenge)
    with pytest.raises(ValueError, match="challenge_invalid"):
        _verify(challenge=challenge)
    with pytest.raises(ValueError, match="reserved_namespace"):
        _register(challenge_id=challenge.challenge_id, nonce=nonce)
    assert clock.validate_verified_external_clock_evidence(proof, trust_policy=_policy()) == []


def test_generated_namespace_never_reuses_id_even_if_rng_repeats(monkeypatch):
    monkeypatch.setattr(clock.secrets, "token_hex", lambda n: "a" * (2 * n))
    with clock.managed_external_clock_challenge() as (first, _):
        pass
    with clock.managed_external_clock_challenge() as (second, _):
        assert first.challenge_id != second.challenge_id


def test_managed_capacity_refuses_then_recovers(monkeypatch):
    monkeypatch.setattr(clock, "_MAX_MANAGED_CHALLENGES", 2)
    with ExitStack() as stack:
        for _ in range(2):
            stack.enter_context(clock.managed_external_clock_challenge())
        with pytest.raises(ValueError, match="managed_capacity_exceeded"):
            stack.enter_context(clock.managed_external_clock_challenge())
        assert len(clock._MANAGED_EXTERNAL_CLOCK_CHALLENGES) == 2
    with clock.managed_external_clock_challenge():
        assert len(clock._MANAGED_EXTERNAL_CLOCK_CHALLENGES) == 1


def test_legacy_capacity_preserves_process_lifetime_duplicate_refusal(monkeypatch):
    monkeypatch.setattr(clock, "_MAX_LEGACY_CHALLENGES", 1)
    challenge = _register()
    _verify(challenge=challenge)
    with pytest.raises(ValueError, match="challenge_duplicate"):
        _register()
    with pytest.raises(ValueError, match="legacy_capacity_exceeded"):
        _register(challenge_id="another")
    with clock.managed_external_clock_challenge():
        assert len(clock._MANAGED_EXTERNAL_CLOCK_CHALLENGES) == 1


@pytest.mark.parametrize("managed", [False, True])
def test_expiry_at_exact_lifetime_boundary(monkeypatch, managed):
    now = 100.0
    monkeypatch.setattr(clock, "_registry_now", lambda: now)
    with ExitStack() as stack:
        challenge = (
            stack.enter_context(clock.managed_external_clock_challenge(monotonic_now=lambda: 100.0))[0]
            if managed else _register()
        )
        now += clock._CHALLENGE_TTL_SECONDS
        with pytest.raises(ValueError, match="challenge_expired"):
            _verify(challenge=challenge)


def test_expired_managed_slot_reclaimed_without_resurrecting_old_handle(monkeypatch):
    now = 100.0
    monkeypatch.setattr(clock, "_registry_now", lambda: now)
    monkeypatch.setattr(clock, "_MAX_MANAGED_CHALLENGES", 1)
    with clock.managed_external_clock_challenge(monotonic_now=lambda: 100.0) as (old, _):
        now += clock._CHALLENGE_TTL_SECONDS
        with clock.managed_external_clock_challenge() as (new, _):
            assert new.challenge_id != old.challenge_id
            with pytest.raises(ValueError, match="challenge_invalid"):
                _verify(challenge=old)
            assert len(clock._MANAGED_EXTERNAL_CLOCK_CHALLENGES) == 1


def test_registry_monotonic_regression_refused(monkeypatch):
    now = 100.0
    monkeypatch.setattr(clock, "_registry_now", lambda: now)
    challenge = _register()
    now -= 1
    with pytest.raises(ValueError, match="challenge_expired"):
        _verify(challenge=challenge)


def test_exact_copy_cannot_inherit_runtime_seal():
    proof, _, _ = _verify()
    clone = replace(proof)
    assert clone.verification_proof_hash == proof.verification_proof_hash
    assert "external_clock_verification_proof_invalid" in clock.validate_verified_external_clock_evidence(
        clone, trust_policy=_policy(),
    )
    assert clock.validate_verified_external_clock_evidence(proof, trust_policy=_policy()) == []


def test_weak_reference_releases_proof_identity():
    proof, _, _ = _verify()
    key = id(proof)
    reference = weakref.ref(proof)
    assert clock._VERIFIED_EXTERNAL_CLOCK_REGISTRY[key][0]() is proof
    del proof
    gc.collect()
    assert reference() is None
    assert key not in clock._VERIFIED_EXTERNAL_CLOCK_REGISTRY


def test_live_proof_capacity_never_evicts_existing_seal(monkeypatch):
    monkeypatch.setattr(clock, "_MAX_LIVE_PROOFS", 1)
    proof, _, _ = _verify()
    second = _register(challenge_id="second")
    with pytest.raises(ValueError, match="proof_capacity_exceeded"):
        _verify(challenge=second)
    assert clock.validate_verified_external_clock_evidence(proof, trust_policy=_policy()) == []
    del proof
    gc.collect()
    proof, _, _ = _verify(challenge=second)
    assert clock.validate_verified_external_clock_evidence(proof, trust_policy=_policy()) == []


def test_concurrent_consumption_one_success():
    with clock.managed_external_clock_challenge(monotonic_now=lambda: 100.0) as (challenge, _):
        barrier = Barrier(2)

        class Verifier:
            def verify(self, artifact):
                barrier.wait(timeout=5)
                return _result(challenge)

        def compete(_):
            try:
                return clock.verify_external_clock_artifact_to_evidence(
                    {}, challenge=challenge, provider_verifier=Verifier(),
                    trust_policy=_policy(), monotonic_now=lambda: 100.1,
                )
            except ValueError as exc:
                assert str(exc) == "external_clock_challenge_replay"
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(compete, range(2)))
        proofs = [p for p in results if p is not None]
        assert len(proofs) == 1
        assert clock.validate_verified_external_clock_evidence(proofs[0], trust_policy=_policy()) == []


def test_expiry_during_verifier_refuses_seal(monkeypatch):
    now = 100.0
    monkeypatch.setattr(clock, "_registry_now", lambda: now)
    challenge = _register()

    class Verifier:
        def verify(self, artifact):
            nonlocal now
            now += clock._CHALLENGE_TTL_SECONDS
            return _result(challenge)

    with pytest.raises(ValueError, match="challenge_expired"):
        clock.verify_external_clock_artifact_to_evidence(
            {}, challenge=challenge, provider_verifier=Verifier(),
            trust_policy=_policy(), monotonic_now=lambda: 100.1,
        )
    assert not clock._VERIFIED_EXTERNAL_CLOCK_REGISTRY


@pytest.mark.parametrize("kwargs,reason", [
    ({"challenge_id": "x" * 257}, "id_too_long"),
    ({"nonce": "x" * 4097}, "nonce_invalid"),
])
def test_legacy_input_size_limits(kwargs, reason):
    with pytest.raises(ValueError, match=reason):
        _register(**kwargs)
