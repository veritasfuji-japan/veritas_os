"""Actual epoch stores, signed time and operational snapshot boundary tests."""
from __future__ import annotations

from dataclasses import asdict, replace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from veritas_os.audit import durable_epoch_store as store
from veritas_os.audit import operational_snapshot_verification as op
from veritas_os.audit.operational_epoch_observation import (
    OperationalEpochContext,
    read_observed_epoch_records,
)
from veritas_os.audit.observed_ledger_linkage import SourceObservationError
from veritas_os.audit.trust_epoch_pins import DOMAIN, TrustEpochAnchor, TrustEpochError
from veritas_os.security.hash import canonical_json_dumps, sha256_hex
from veritas_os.tests.test_custody_head_https_service import _running, settings
from veritas_os.tests.test_https_pinned_head_observer import _service, case as https_case, tls_material
from veritas_os.tests.test_operational_snapshot_verification import profile
from veritas_os.tests.test_signed_clock_observation import sample


@pytest.fixture
def epoch_case(tmp_path, profile):
    args, *_ = profile
    root = Ed25519PrivateKey.generate()
    scope = args["custody_scope"]
    clock = args["clock_policy"]
    directory = tmp_path / "independent"
    directory.mkdir(mode=0o700)
    source = tmp_path / "epoch.sqlite"
    retained = directory / "epoch.sqlite"
    timing = dict(earliest_utc=120, latest_utc=122, max_epoch_age_seconds=60,
                  max_clock_uncertainty_seconds=5)

    def sign(p):
        payload = canonical_json_dumps(p).encode()
        return canonical_json_dumps({
            "payload": p, "signature": root.sign(payload).hex(),
        }).encode()

    def build(**updates):
        p = {
            "domain": DOMAIN, "deployment_id": scope.deployment_id,
            "ledger_id": scope.ledger_id, "epoch": 1, "previous_sha256": None,
            "operation": "GENESIS", "custody_key_sha256": sha256_hex(scope.public_key),
            "witness_key_sha256": sha256_hex(args["trusted_witness_key"]),
            "clock_key_sha256": sha256_hex(clock.public_key),
            "clock_policy_sha256": clock.identity(), "history_pin": asdict(args["expected_pin"]),
            "issued_at": 110, "expires_at": 200, **updates,
        }
        raw = sign(p)
        anchor = TrustEpochAnchor(
            scope.deployment_id, scope.ledger_id, root.public_key().public_bytes_raw(),
            sha256_hex(raw), 1, sha256_hex(raw),
        )
        for path in (source, retained):
            store.create_epoch_store(path, anchor=anchor, genesis_record=raw, **timing)
        context = OperationalEpochContext(source, retained, anchor, 60)

        def advance(*paths, **changes):
            record = sign({**p, "epoch": 2, "previous_sha256": sha256_hex(raw),
                           "operation": "RENEW", "issued_at": 111, **changes})
            successor = replace(anchor, expected_epoch=2, expected_sha256=sha256_hex(record))
            for path in paths:
                store.advance_epoch_store(
                    path, previous=anchor, successor=successor, record=record, **timing,
                )
            return replace(context, anchor=successor)

        return context, raw, advance

    return build


def _verify(profile, tls_material, context, **updates):
    args, receipt, *_ = profile
    with _service(tls_material, [receipt]) as (port, ca, requests):
        result = op.verify_operational_snapshot(**(args | {
            "port": port, "ca_pem": ca, "epoch_context": context, **updates,
        }))
    assert len(requests) == 2
    return result


def test_actual_custody_service_epoch_bound_read_only(profile, settings, epoch_case):
    args, _, _, _, calls, _ = profile
    config, ca, server_calls = settings
    context, raw, _ = epoch_case()
    files = [args[k] for k in ("snapshot_path", "witness_json_path", "history_path")]
    files += [context.source_path, context.retained_path]
    before = [p.read_bytes() for p in files]
    with _running(config) as port:
        report = op.verify_operational_snapshot(**(args | {
            "port": port, "ca_pem": ca, "epoch_context": context,
        }))
    assert report["profile"] == op.EPOCH_PROFILE
    assert report["bounded_snapshot_checks_ok"]
    assert report["exact_epoch_histories_matched_twice"]
    assert report["epoch_current_at_observed_intervals"]
    assert report["trust_epoch_pin"]["sha256"] == sha256_hex(raw)
    assert len(calls) == len(server_calls) == 2
    assert [p.read_bytes() for p in files] == before
    for field in ("live_revocation_verified", "runtime_activation", "execution_authority",
                  "live_freshness_verified", "independent_administration_verified"):
        assert report[field] is False


def test_legacy_profile_cannot_claim_epoch_checks(profile, tls_material):
    result = _verify(profile, tls_material, None)
    assert result["profile"] == op.PROFILE
    assert "exact_epoch_histories_matched_twice" not in result


@pytest.mark.parametrize("scenario", ["source", "retained", "both", "revocation"])
def test_change_during_final_clock_refuses(profile, tls_material, epoch_case, scenario):
    args, receipt, _, _, calls, _ = profile
    context, _, advance = epoch_case()
    request = args["request_clock_sample"]

    def changed(c, n):
        if calls:
            paths = ((context.source_path,) if scenario == "source" else
                     (context.retained_path,) if scenario == "retained" else
                     (context.source_path, context.retained_path))
            advance(*paths, **({"operation": "REVOKE"} if scenario == "revocation" else {}))
        return request(c, n)

    with _service(tls_material, [receipt]) as (port, ca, requests):
        with pytest.raises(SourceObservationError, match="head_observation_unavailable"):
            op.verify_operational_snapshot(**(args | {
                "port": port, "ca_pem": ca, "epoch_context": context,
                "request_clock_sample": changed,
            }))
    assert len(requests) == len(calls) == 2


def test_initial_revoked_exact_pin_refuses(profile, tls_material, epoch_case):
    args, receipt, *_ = profile
    context, _, advance = epoch_case()
    revoked = advance(context.source_path, context.retained_path, operation="REVOKE")
    assert len(read_observed_epoch_records(revoked)) == 2
    with _service(tls_material, [receipt]) as (port, ca, requests):
        with pytest.raises(SourceObservationError, match="head_observation_unavailable"):
            op.verify_operational_snapshot(**(args | {
                "port": port, "ca_pem": ca, "epoch_context": revoked,
            }))
    assert len(requests) == 1


@pytest.mark.parametrize("scenario", ["missing_source", "missing_retained", "fork", "profile", "expiry"])
def test_initial_epoch_refusal(profile, tls_material, epoch_case, scenario):
    args, receipt, *_ = profile
    updates = {}
    if scenario == "profile":
        updates["witness_key_sha256"] = "a" * 64
    elif scenario == "expiry":
        updates["expires_at"] = 123
        updates["issued_at"] = 110
        # Use an admissible epoch and a separate stricter current-age limit
        # below, avoiding a fixture that fails before the operational call.
    context, _, advance = epoch_case(**updates)
    if scenario == "missing_source":
        context.source_path.unlink()
    elif scenario == "missing_retained":
        context.retained_path.unlink()
    elif scenario == "fork":
        context = advance(context.source_path, expires_at=201)
        advance(context.retained_path, expires_at=202)
    elif scenario == "expiry":
        context = replace(context, max_epoch_age_seconds=10)
    with _service(tls_material, [receipt]) as (port, ca, requests):
        with pytest.raises(SourceObservationError, match="head_observation_unavailable"):
            op.verify_operational_snapshot(**(args | {
                "port": port, "ca_pem": ca, "epoch_context": context,
            }))
    assert len(requests) == 1


def test_epoch_expiry_during_final_observation(profile, tls_material, epoch_case):
    args, receipt, *_ = profile
    context, _, _ = epoch_case(expires_at=126)
    with _service(tls_material, [receipt]) as (port, ca, requests):
        with pytest.raises(SourceObservationError, match="head_observation_unavailable"):
            op.verify_operational_snapshot(**(args | {
                "port": port, "ca_pem": ca, "epoch_context": context,
            }))
    assert len(requests) == 2


@pytest.mark.parametrize("scenario", ["same_path", "relative", "zero_age"])
def test_invalid_epoch_context(epoch_case, scenario):
    context, _, _ = epoch_case()
    updates = ({"retained_path": context.source_path} if scenario == "same_path" else
               {"retained_path": context.retained_path.relative_to(context.retained_path.parent)}
               if scenario == "relative" else {"max_epoch_age_seconds": 0})
    with pytest.raises(TrustEpochError, match="epoch_observation_configuration_invalid"):
        replace(context, **updates)


@pytest.mark.parametrize("scenario", ["scope", "root_collision", "other_source", "wrong_type"])
def test_operational_config_refusal_before_transport(profile, epoch_case, scenario):
    args, *_ = profile
    context, _, _ = epoch_case()
    if scenario == "scope":
        context = replace(context, anchor=replace(context.anchor, ledger_id="other"))
    elif scenario == "root_collision":
        context = replace(context, anchor=replace(
            context.anchor, root_public_key=args["clock_policy"].public_key,
        ))
    elif scenario == "other_source":
        context = replace(context, source_path=args["history_path"])
    else:
        context = {}
    with pytest.raises(op.OperationalVerificationError, match="operational_epoch_configuration_invalid"):
        op.verify_operational_snapshot(**(args | {"epoch_context": context}))


def test_epoch_success_does_not_promote_failed_mirror(profile, tls_material, epoch_case):
    context, _, _ = epoch_case()
    report = _verify(profile, tls_material, context, require_s3_metadata=True)
    assert report["exact_epoch_histories_matched_twice"]
    assert not report["bounded_snapshot_checks_ok"]
    assert not report["remote_s3_metadata_coverage"]
    assert not report["execution_authority"]
