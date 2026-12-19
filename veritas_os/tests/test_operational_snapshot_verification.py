"""Operational composition with real SQLite, TLS and three signing keys."""
from __future__ import annotations

from dataclasses import replace

import pytest

from veritas_os.audit import durable_head_history as history
from veritas_os.audit import operational_snapshot_verification as op
from veritas_os.audit.observed_ledger_linkage import SourceObservationError
from veritas_os.security.hash import sha256_hex
from veritas_os.tests.test_https_pinned_head_observer import (
    _service,
    case as https_case,
    tls_material,
)
from veritas_os.tests.test_signed_clock_observation import sample


@pytest.fixture
def profile(tmp_path, https_case, sample):
    config, receipt, payload, sign, args = https_case
    policy, signed = sample
    scope = history.CustodyScope(
        config.deployment_id, config.ledger_id, config.trusted_custody_key,
    )
    db = tmp_path / "history.sqlite"
    history.create_history(db, scope=scope)

    def publish(previous, raw):
        transition = sign({
            "domain": history.TRANSITION_DOMAIN,
            "deployment_id": scope.deployment_id, "ledger_id": scope.ledger_id,
            "sequence": previous.sequence + 1,
            "previous_transition_sha256": previous.transition_sha256,
            "receipt_sha256": sha256_hex(raw),
        })
        return history.publish_successor(
            db, scope=scope, expected_previous=previous, receipt=raw,
            transition=transition, earliest_utc=120, latest_utc=125,
            max_snapshot_age_seconds=60, max_clock_uncertainty_seconds=5,
        )

    old = sign({**payload, "sequence": 1, "observed_at": 99, "issued_at": 109})
    p1 = publish(history.GENESIS, old)
    backup = db.read_bytes()
    p2 = publish(p1, receipt)
    calls = []

    def request(c, n):
        stamp = "1970-01-01T00:02:00.100Z" if not calls else "1970-01-01T00:02:06.100Z"
        raw = signed(c, n, updates={"utc_time": stamp})
        calls.append(raw)
        return raw

    config_args = {
        "snapshot_path": args["snapshot_path"], "witness_json_path": args["witness_json_path"],
        "history_path": db, "custody_scope": scope, "expected_pin": p2,
        "trusted_witness_key": args["trusted_witness_key"],
        "clock_policy": policy, "request_clock_sample": request,
        "hostname": "localhost", "port": 443, "ca_pem": "fixture",
        "max_snapshot_age_seconds": 60, "max_clock_uncertainty_seconds": 5,
        "max_operation_elapsed_ms": 20_000, "require_s3_metadata": False,
    }
    return config_args, receipt, old, backup, calls, signed


def test_real_full_profile_read_only(profile, tls_material):
    args, receipt, _, _, calls, _ = profile
    files = [args[k] for k in ("snapshot_path", "witness_json_path", "history_path")]
    original = [path.read_bytes() for path in files]
    with _service(tls_material, [receipt]) as (port, ca, requests):
        result = op.verify_operational_snapshot(**(args | {"port": port, "ca_pem": ca}))
    assert result["bounded_snapshot_checks_ok"]
    assert result["signed_history_and_https_matched_twice"]
    assert result["challenge_bound_clock_intervals_used"]
    assert result["history_pin"]["transition_sha256"] == args["expected_pin"].transition_sha256
    assert result["observation_intervals"][0][0] == 120
    assert result["observation_intervals"][1][0] == 126
    assert len(calls) == len(requests) == 2
    assert [path.read_bytes() for path in files] == original
    assert "observations" not in result
    for field in ("source_completeness_verified", "atomic_snapshot_verified",
                  "independent_clock_authenticated", "live_freshness_verified",
                  "independent_administration_verified", "mirror_content_verified",
                  "execution_authority"):
        assert result[field] is False


@pytest.mark.parametrize("scenario", ["custody_witness", "custody_clock", "witness_clock"])
def test_three_distinct_keys_required(profile, monkeypatch, scenario):
    args, *_ = profile
    if scenario == "custody_witness":
        args["trusted_witness_key"] = args["custody_scope"].public_key
    else:
        key = (args["custody_scope"].public_key if scenario == "custody_clock"
               else args["trusted_witness_key"])
        args["clock_policy"] = replace(args["clock_policy"], public_key=key)

    def forbidden(*_a, **_kw):
        pytest.fail("invalid configuration reached transport")

    monkeypatch.setattr(op, "make_clock_interval_observer", forbidden)
    with pytest.raises(op.OperationalVerificationError, match="operational_configuration_invalid"):
        op.verify_operational_snapshot(**args)


@pytest.mark.parametrize("scenario", ["genesis", "same_path", "zero_elapsed", "wide_clock"])
def test_invalid_configuration(profile, scenario):
    args, *_ = profile
    if scenario == "genesis":
        args["expected_pin"] = history.GENESIS
    elif scenario == "same_path":
        args["history_path"] = args["snapshot_path"]
    elif scenario == "zero_elapsed":
        args["max_operation_elapsed_ms"] = 0
    else:
        args["clock_policy"] = replace(args["clock_policy"], max_interval_seconds=6)
    with pytest.raises(op.OperationalVerificationError, match="operational_configuration_invalid"):
        op.verify_operational_snapshot(**args)


@pytest.mark.parametrize("scenario", [
    "history_restore_initial", "history_restore_final", "transition_pin",
    "remote_old_final", "clock_replay", "clock_expiry", "mirror_drift", "source_tamper",
])
def test_operational_counterexamples(profile, tls_material, monkeypatch, scenario):
    args, receipt, old, backup, calls, signed = profile
    request = args["request_clock_sample"]
    bodies = [receipt, old] if scenario == "remote_old_final" else [receipt]
    if scenario == "history_restore_initial":
        args["history_path"].write_bytes(backup)
    elif scenario == "transition_pin":
        args["expected_pin"] = replace(args["expected_pin"], transition_sha256="a" * 64)
    elif scenario == "source_tamper":
        path = args["snapshot_path"]
        path.write_bytes(path.read_bytes() + b"x")

    def changed(c, n):
        if calls:
            if scenario == "history_restore_final":
                args["history_path"].write_bytes(backup)
            elif scenario == "clock_replay":
                return calls[0]
            elif scenario == "clock_expiry":
                return signed(c, n, updates={"utc_time": "1970-01-01T00:03:20.100Z"})
            elif scenario == "mirror_drift":
                monkeypatch.setenv("VERITAS_TRUSTLOG_VERIFY_MIRROR_REMOTE", "1")
        return request(c, n)

    args["request_clock_sample"] = changed
    with _service(tls_material, bodies) as (port, ca, requests):
        with pytest.raises((SourceObservationError, ValueError)):
            op.verify_operational_snapshot(**(args | {"port": port, "ca_pem": ca}))
    assert len(requests) == (1 if scenario in {
        "history_restore_initial", "transition_pin", "source_tamper",
    } else 2)


def test_required_remote_metadata_cannot_be_promoted(profile, tls_material):
    args, receipt, *_ = profile
    with _service(tls_material, [receipt]) as (port, ca, requests):
        result = op.verify_operational_snapshot(**(args | {
            "port": port, "ca_pem": ca, "require_s3_metadata": True,
        }))
    assert len(requests) == 2
    assert not result["bounded_snapshot_checks_ok"]
    assert not result["remote_s3_metadata_coverage"]
    assert not result["execution_authority"]


def test_operation_elapsed_refuses_before_transport(profile, monkeypatch):
    args, *_ = profile
    ticks = iter((0, 21_000_000_000))
    monkeypatch.setattr(op, "monotonic_ns", lambda: next(ticks))
    with pytest.raises(SourceObservationError, match="head_observation_unavailable"):
        op.verify_operational_snapshot(**args)
