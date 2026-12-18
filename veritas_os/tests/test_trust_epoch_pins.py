"""Signed epoch pin, retirement and revocation counterexamples."""
from __future__ import annotations

from dataclasses import asdict, replace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from veritas_os.audit import trust_epoch_pins as epoch
from veritas_os.audit.durable_head_history import CustodyScope, HistoryPin
from veritas_os.audit.signed_clock_observation import SignedClockPolicy
from veritas_os.security.hash import canonical_json_dumps, sha256_hex


def _key():
    return Ed25519PrivateKey.generate().public_key().public_bytes_raw()


@pytest.fixture
def case():
    root = Ed25519PrivateKey.generate()
    custody = CustodyScope("d1", "l1", _key())
    witness = _key()
    clock = SignedClockPolicy("clock", "utc", _key(), 50, 500, 2)
    pin = HistoryPin(1, "a" * 64, "b" * 64)

    def sign(payload, signer=root):
        raw = canonical_json_dumps(payload).encode()
        return canonical_json_dumps({
            "payload": payload, "signature": signer.sign(raw).hex(),
        }).encode()

    p = {
        "domain": epoch.DOMAIN, "deployment_id": "d1", "ledger_id": "l1",
        "epoch": 1, "previous_sha256": None, "operation": "GENESIS",
        "custody_key_sha256": sha256_hex(custody.public_key),
        "witness_key_sha256": sha256_hex(witness),
        "clock_key_sha256": sha256_hex(clock.public_key),
        "clock_policy_sha256": clock.identity(),
        "history_pin": asdict(pin), "issued_at": 100, "expires_at": 200,
    }
    first = sign(p)

    def verify(records=(first,), **overrides):
        anchor = epoch.TrustEpochAnchor(
            "d1", "l1", root.public_key().public_bytes_raw(),
            sha256_hex(first), len(records), sha256_hex(records[-1]),
        )
        config = dict(anchor=anchor, custody_scope=custody, expected_history_pin=pin,
                      witness_public_key=witness, clock_policy=clock,
                      earliest_utc=120, latest_utc=122, max_epoch_age_seconds=60,
                      max_clock_uncertainty_seconds=5)
        return epoch.verify_current_trust_epoch(records, **(config | overrides))

    def successor(previous=first, *, payload=p, **updates):
        return {**payload, "epoch": payload["epoch"] + 1,
                "previous_sha256": sha256_hex(previous), "operation": "RENEW",
                "issued_at": payload["issued_at"] + 1, **updates}

    return root, p, first, sign, verify, successor, pin, witness, clock


def test_genesis_and_renewal(case):
    _, _, first, sign, verify, successor, *_ = case
    for records in ((first,), (first, sign(successor()))):
        report = verify(records)
        assert report["epoch"] == len(records)
        assert report["exact_current_profile_matched"]
        assert report["current_at_supplied_interval"]
        for field in ("live_revocation_verified", "custody_history_verified",
                      "independent_clock_authenticated", "runtime_activation",
                      "execution_authority"):
            assert report[field] is False


def test_witness_rotation_requires_new_pin_and_rejects_old_key(case):
    _, _, first, sign, verify, successor, _, _, _ = case
    witness = _key()
    pin = HistoryPin(2, "c" * 64, "d" * 64)
    p = successor(operation="ROTATE", witness_key_sha256=sha256_hex(witness),
                  history_pin=asdict(pin))
    records = (first, sign(p))
    assert verify(records, witness_public_key=witness, expected_history_pin=pin)["epoch"] == 2
    with pytest.raises(epoch.TrustEpochError, match="trust_epoch_profile_mismatch"):
        verify(records, expected_history_pin=pin)


def test_clock_rotation_and_old_policy_refusal(case):
    _, _, first, sign, verify, successor, _, _, clock = case
    new = replace(clock, public_key=_key())
    p = successor(operation="ROTATE", clock_key_sha256=sha256_hex(new.public_key),
                  clock_policy_sha256=new.identity())
    records = (first, sign(p))
    assert verify(records, clock_policy=new)["epoch"] == 2
    with pytest.raises(epoch.TrustEpochError, match="trust_epoch_profile_mismatch"):
        verify(records)


@pytest.mark.parametrize("scenario", [
    "wrong_parent", "skip", "old_issuance", "renewal_key", "rotate_nothing",
    "custody_rotation", "witness_same_pin", "clock_policy_unchanged",
    "same_sequence_fork", "revocation_changes_key",
])
def test_signed_invalid_transitions(case, scenario):
    _, _, first, sign, verify, successor, _, _, _ = case
    p = successor()
    reason = "trust_epoch_transition_invalid"
    if scenario == "wrong_parent":
        p["previous_sha256"] = "f" * 64
        reason = "trust_epoch_predecessor_mismatch"
    elif scenario == "skip":
        p["epoch"] = 3
        reason = "trust_epoch_predecessor_mismatch"
    elif scenario == "old_issuance":
        p["issued_at"] = 100
    elif scenario == "renewal_key":
        p["witness_key_sha256"] = sha256_hex(_key())
        reason = "trust_epoch_renewal_invalid"
    elif scenario == "rotate_nothing":
        p["operation"] = "ROTATE"
        reason = "trust_epoch_rotation_invalid"
    elif scenario == "custody_rotation":
        p.update(operation="ROTATE", custody_key_sha256=sha256_hex(_key()))
        reason = "custody_key_migration_required"
    elif scenario == "witness_same_pin":
        p.update(operation="ROTATE", witness_key_sha256=sha256_hex(_key()))
        reason = "trust_epoch_witness_pin_not_advanced"
    elif scenario == "clock_policy_unchanged":
        p.update(operation="ROTATE", clock_key_sha256=sha256_hex(_key()))
        reason = "trust_epoch_clock_policy_unchanged"
    elif scenario == "same_sequence_fork":
        p["history_pin"] = asdict(HistoryPin(1, "e" * 64, "f" * 64))
        reason = "trust_epoch_history_pin_regressed"
    else:
        p.update(operation="REVOKE", witness_key_sha256=sha256_hex(_key()))
        reason = "trust_epoch_revocation_invalid"
    with pytest.raises(epoch.TrustEpochError, match=reason):
        verify((first, sign(p)))


def test_retired_key_cannot_return_or_switch_roles(case):
    _, p, first, sign, verify, successor, _, _, clock = case
    new = replace(clock, public_key=_key())
    second_p = successor(operation="ROTATE", clock_key_sha256=sha256_hex(new.public_key),
                         clock_policy_sha256=new.identity())
    second = sign(second_p)
    for changes in (
        {"clock_key_sha256": p["clock_key_sha256"], "clock_policy_sha256": clock.identity()},
        {"witness_key_sha256": p["clock_key_sha256"],
         "history_pin": asdict(HistoryPin(2, "c" * 64, "d" * 64))},
    ):
        third = sign(successor(second, payload=second_p, operation="ROTATE", **changes))
        with pytest.raises(epoch.TrustEpochError, match="trust_epoch_retired_key_reuse"):
            verify((first, second, third))


def test_revocation_terminal(case):
    _, _, first, sign, verify, successor, *_ = case
    revoked_p = successor(operation="REVOKE")
    revoked = sign(revoked_p)
    with pytest.raises(epoch.TrustEpochError, match="trust_epoch_revoked"):
        verify((first, revoked))
    resumed = sign(successor(revoked, payload=revoked_p))
    with pytest.raises(epoch.TrustEpochError, match="trust_epoch_revocation_terminal"):
        verify((first, revoked, resumed))


@pytest.mark.parametrize("scenario", ["wrong_root", "old_current", "wrong_genesis", "fork"])
def test_external_anchor_refusal(case, scenario):
    root, _, first, sign, verify, successor, *_ = case
    second = sign(successor())
    anchor = epoch.TrustEpochAnchor("d1", "l1", root.public_key().public_bytes_raw(),
                                   sha256_hex(first), 2, sha256_hex(second))
    records = (first, second)
    if scenario == "wrong_root":
        anchor = replace(anchor, root_public_key=_key())
        reason = "trust_epoch_signature_invalid"
    elif scenario == "old_current":
        records = (first,)
        reason = "trust_epoch_configuration_invalid"
    elif scenario == "wrong_genesis":
        anchor = replace(anchor, genesis_sha256="0" * 64)
        reason = "trust_epoch_genesis_mismatch"
    else:
        records = (first, sign(successor(expires_at=201)))
        reason = "trust_epoch_current_pin_mismatch"
    with pytest.raises(epoch.TrustEpochError, match=reason):
        verify(records, anchor=anchor)


@pytest.mark.parametrize("overrides,reason", [
    ({"earliest_utc": 99, "latest_utc": 101}, "trust_epoch_not_current"),
    ({"earliest_utc": 199, "latest_utc": 200}, "trust_epoch_not_current"),
    ({"earliest_utc": 158, "latest_utc": 160}, "trust_epoch_not_current"),
    ({"earliest_utc": 120, "latest_utc": 126}, "trust_epoch_configuration_invalid"),
])
def test_half_open_time_limits(case, overrides, reason):
    verify = case[4]
    with pytest.raises(epoch.TrustEpochError, match=reason):
        verify(**overrides)


@pytest.mark.parametrize("scenario", ["root_key_reuse", "role_key_reuse", "noncanonical", "wrong_signature"])
def test_record_shape_and_authentication(case, scenario):
    root, p, first, sign, verify, successor, *_ = case
    next_p = successor()
    if scenario == "root_key_reuse":
        next_p["clock_key_sha256"] = sha256_hex(root.public_key().public_bytes_raw())
    elif scenario == "role_key_reuse":
        next_p["clock_key_sha256"] = p["witness_key_sha256"]
    raw = sign(next_p)
    reason = "trust_epoch_record_invalid"
    if scenario == "noncanonical":
        raw += b"\n"
    elif scenario == "wrong_signature":
        raw = sign(next_p, Ed25519PrivateKey.generate())
        reason = "trust_epoch_signature_invalid"
    with pytest.raises(epoch.TrustEpochError, match=reason):
        verify((first, raw))


def test_pin_advance_and_regression(case):
    _, _, first, sign, verify, successor, pin, *_ = case
    newer = HistoryPin(2, "c" * 64, "d" * 64)
    second_p = successor(history_pin=asdict(newer))
    second = sign(second_p)
    assert verify((first, second), expected_history_pin=newer)["epoch"] == 2
    third = sign(successor(second, payload=second_p, history_pin=asdict(pin)))
    with pytest.raises(epoch.TrustEpochError, match="trust_epoch_history_pin_regressed"):
        verify((first, second, third))


def test_clock_policy_substitution(case):
    verify, clock = case[4], case[-1]
    with pytest.raises(epoch.TrustEpochError, match="trust_epoch_profile_mismatch"):
        verify(clock_policy=replace(clock, max_uncertainty_ms=51))
