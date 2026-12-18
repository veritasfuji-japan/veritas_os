"""Actual Ed25519 status assertions, challenge and independent pin refusal."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Lock

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from veritas_os.audit import signed_epoch_status as status
from veritas_os.audit import durable_epoch_store as store
from veritas_os.audit.trust_epoch_pins import TrustEpochAnchor, TrustEpochError
from veritas_os.security.hash import canonical_json_dumps, sha256_hex
from veritas_os.tests.test_durable_epoch_store import retained
from veritas_os.tests.test_trust_epoch_pins import case


@pytest.fixture
def provider(case):
    root, _, first, *_ = case
    signer = Ed25519PrivateKey.generate()
    policy = status.EpochStatusPolicy("independent-status", signer.public_key().public_bytes_raw(), 500)
    anchor = TrustEpochAnchor(
        "d1", "l1", root.public_key().public_bytes_raw(), sha256_hex(first), 1, sha256_hex(first),
    )

    def sign(challenge, nonce, *, changes=None, key=signer):
        payload = {
            "domain": status.STATUS_DOMAIN, "provider_id": policy.provider_id,
            "policy_sha256": policy.identity(), "deployment_id": anchor.deployment_id,
            "ledger_id": anchor.ledger_id, "root_key_sha256": sha256_hex(anchor.root_public_key),
            "genesis_sha256": anchor.genesis_sha256, "epoch": anchor.expected_epoch,
            "epoch_sha256": anchor.expected_sha256, "status": "ACTIVE",
            "challenge_id": challenge, "challenge_nonce_hash": sha256_hex(nonce.encode("ascii")),
            **(changes or {}),
        }
        return canonical_json_dumps({
            "payload": payload,
            "signature": key.sign(canonical_json_dumps(payload).encode()).hex(),
        }).encode()

    def observer(request=sign, **updates):
        return status.make_epoch_status_observer(**({
            "policy": policy, "anchor": anchor, "records": (first,), "request_status": request,
        } | updates))

    return policy, anchor, sign, observer


def test_two_fresh_signed_assertions(provider):
    policy, anchor, sign, observer = provider
    calls = []

    def request(c, n):
        raw = sign(c, n)
        calls.append((c, n, raw))
        return raw

    observe = observer(request)
    first, second = observe(), observe()
    assert first.epoch == second.epoch == anchor.expected_epoch
    assert first.epoch_sha256 == second.epoch_sha256 == anchor.expected_sha256
    assert first.policy_sha256 == policy.identity()
    assert first.assertion_sha256 == sha256_hex(calls[0][2])
    assert second.assertion_sha256 == sha256_hex(calls[1][2])
    assert calls[0][0] != calls[1][0] and calls[0][1] != calls[1][1]
    assert first.provider_assertion_authenticated
    assert not first.independent_administration_verified
    assert not first.continuous_validity_verified and not first.execution_authority
    with pytest.raises(status.EpochStatusError, match="observer_exhausted"):
        observe()
    assert len(calls) == 2


@pytest.mark.parametrize("changes,reason", [
    ({"domain": "other"}, "binding_mismatch"),
    ({"provider_id": "other"}, "binding_mismatch"),
    ({"policy_sha256": "0" * 64}, "binding_mismatch"),
    ({"deployment_id": "other"}, "binding_mismatch"),
    ({"ledger_id": "other"}, "binding_mismatch"),
    ({"root_key_sha256": "0" * 64}, "binding_mismatch"),
    ({"genesis_sha256": "0" * 64}, "binding_mismatch"),
    ({"challenge_id": "old"}, "binding_mismatch"),
    ({"challenge_nonce_hash": "0" * 64}, "binding_mismatch"),
    ({"epoch": 2}, "pin_mismatch"),
    ({"epoch": True}, "pin_mismatch"),
    ({"epoch_sha256": "0" * 64}, "pin_mismatch"),
    ({"status": "REVOKED"}, "not_active"),
    ({"status": "UNKNOWN"}, "not_active"),
])
def test_valid_signature_does_not_override_exact_bindings(provider, changes, reason):
    _, _, sign, observer = provider
    observe = observer(lambda c, n: sign(c, n, changes=changes))
    with pytest.raises(status.EpochStatusError, match=reason):
        observe()


@pytest.mark.parametrize("scenario", ["wrong_key", "noncanonical", "duplicate", "oversize", "not_bytes"])
def test_malformed_or_untrusted_artifact(provider, scenario):
    _, _, sign, observer = provider

    def request(c, n):
        if scenario == "wrong_key":
            return sign(c, n, key=Ed25519PrivateKey.generate())
        if scenario == "noncanonical":
            return sign(c, n) + b"\n"
        if scenario == "duplicate":
            return b'{"payload":{},"payload":{},"signature":""}'
        if scenario == "oversize":
            return b"x" * (status.MAX_STATUS_BYTES + 1)
        return {}

    with pytest.raises(status.EpochStatusError, match="artifact_invalid"):
        observer(request)()


@pytest.mark.parametrize("scenario", ["root", "witness", "clock", "custody"])
def test_existing_role_key_not_status_signer(provider, case, scenario):
    policy, anchor, _, observer = provider
    _, _, _, _, _, _, _, witness, clock = case
    # Recover the fixture custody digest via its signed record, but use
    # a separate case for raw custody key collision in the test below.
    if scenario == "custody":
        # Witness and custody are both checked in the same role loop.
        # Use a signed genesis that explicitly binds the available key
        # as custody and a new witness key.
        _, payload, _, sign, *_ = case
        changed = {**payload, "custody_key_sha256": sha256_hex(witness),
                   "witness_key_sha256": "0" * 64}
        raw = sign(changed)
        new_anchor = replace(anchor, genesis_sha256=sha256_hex(raw), expected_sha256=sha256_hex(raw))
        with pytest.raises(status.EpochStatusError, match="key_collision"):
            observer(policy=replace(policy, public_key=witness), anchor=new_anchor, records=(raw,))
        return
    key = anchor.root_public_key if scenario == "root" else witness if scenario == "witness" else clock.public_key
    with pytest.raises(status.EpochStatusError, match="key_collision"):
        observer(policy=replace(policy, public_key=key))


def test_retired_clock_key_cannot_be_status_signer(provider, case):
    policy, anchor, _, observer = provider
    _, _, first, sign, _, successor, _, _, clock = case
    new = replace(clock, public_key=Ed25519PrivateKey.generate().public_key().public_bytes_raw())
    raw = sign(successor(operation="ROTATE", clock_key_sha256=sha256_hex(new.public_key),
                         clock_policy_sha256=new.identity()))
    second = replace(anchor, expected_epoch=2, expected_sha256=sha256_hex(raw))
    with pytest.raises(status.EpochStatusError, match="key_collision"):
        observer(policy=replace(policy, public_key=clock.public_key),
                 anchor=second, records=(first, raw))


def test_revoked_anchor_refused_before_transport(provider, case):
    _, anchor, _, observer = provider
    _, _, first, sign, _, successor, *_ = case
    raw = sign(successor(operation="REVOKE"))
    revoked = replace(anchor, expected_epoch=2, expected_sha256=sha256_hex(raw))
    with pytest.raises(status.EpochStatusError, match="anchor_revoked"):
        observer(lambda *_: pytest.fail("transport reached"), anchor=revoked, records=(first, raw))


def test_invalid_history_refused_before_transport(provider):
    _, _, _, observer = provider
    with pytest.raises(TrustEpochError):
        observer(lambda *_: pytest.fail("transport reached"), records=(b"{}",))


def test_replay_after_success_refused(provider):
    _, _, sign, observer = provider
    cached = []

    def request(c, n):
        if not cached:
            cached.append(sign(c, n))
        return cached[0]

    observe = observer(request)
    observe()
    with pytest.raises(status.EpochStatusError, match="binding_mismatch"):
        observe()


def test_failure_consumes_budget_and_never_returns_cached_success(provider):
    _, _, sign, observer = provider
    calls = []

    def request(c, n):
        calls.append(c)
        if len(calls) == 1:
            return sign(c, n)
        raise OSError("private transport details")

    observe = observer(request)
    observe()
    with pytest.raises(status.EpochStatusError, match="provider_unavailable") as exc:
        observe()
    assert "private" not in str(exc.value)
    with pytest.raises(status.EpochStatusError, match="observer_exhausted"):
        observe()
    assert len(calls) == 2


@pytest.mark.parametrize("elapsed", [-1, 500_000_001])
def test_monotonic_elapsed_refusal(provider, monkeypatch, elapsed):
    _, _, _, observer = provider
    ticks = iter((1, 1 + elapsed))
    monkeypatch.setattr(status, "monotonic_ns", lambda: next(ticks))
    with pytest.raises(status.EpochStatusError, match="elapsed_exceeded"):
        observer()()


def test_provider_reports_actual_advanced_store(provider, retained):
    _, _, sign, observer = provider
    path, previous, _, next_record, advance, _, _ = retained
    current = previous

    def request(c, n):
        records = store.load_retained_epoch_records(path, anchor=current)
        return sign(c, n, changes={"epoch": len(records), "epoch_sha256": sha256_hex(records[-1])})

    observe = observer(request)
    assert observe().epoch == 1
    current, raw = next_record()
    advance(current, raw)
    with pytest.raises(status.EpochStatusError, match="pin_mismatch"):
        observe()


def test_concurrent_attempt_budget(provider):
    _, _, sign, observer = provider
    lock = Lock()
    calls = []

    def request(c, n):
        with lock:
            calls.append(c)
        return sign(c, n)

    observe = observer(request)

    def run(_):
        try:
            observe()
        except status.EpochStatusError as exc:
            assert str(exc) == "epoch_status_observer_exhausted"
            return False
        return True

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(run, range(4)))
    assert sum(results) == len(set(calls)) == 2


@pytest.mark.parametrize("updates", [
    {"provider_id": ""}, {"public_key": b"x"}, {"max_elapsed_ms": True},
])
def test_invalid_policy(provider, updates):
    policy, *_ = provider
    with pytest.raises(status.EpochStatusError, match="policy_invalid"):
        replace(policy, **updates)
