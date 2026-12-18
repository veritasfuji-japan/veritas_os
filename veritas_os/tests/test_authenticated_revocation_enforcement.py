"""Authenticated status enforcement at actual HTTPS and relying-party boundaries."""
from __future__ import annotations

from dataclasses import replace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from veritas_os.audit import custody_head_https_service as service
from veritas_os.audit import operational_snapshot_verification as op
from veritas_os.audit.authenticated_epoch_observation import EpochStatusSource
from veritas_os.audit.observed_ledger_linkage import SourceObservationError
from veritas_os.audit.signed_epoch_status import EpochStatusPolicy, STATUS_DOMAIN
from veritas_os.security.hash import canonical_json_dumps, sha256_hex
from veritas_os.tests.test_custody_head_https_service import _request, _running, settings
from veritas_os.tests.test_epoch_bound_operational_snapshot import epoch_case
from veritas_os.tests.test_https_pinned_head_observer import _service, case as https_case, tls_material
from veritas_os.tests.test_operational_snapshot_verification import profile
from veritas_os.tests.test_signed_clock_observation import sample


@pytest.fixture
def status_case(epoch_case):
    context, _, advance = epoch_case()
    key = Ed25519PrivateKey.generate()
    policy = EpochStatusPolicy("status-provider", key.public_key().public_bytes_raw(), 1000)
    anchor = context.anchor

    def sign(c, n, **changes):
        payload = {
            "domain": STATUS_DOMAIN, "provider_id": policy.provider_id,
            "policy_sha256": policy.identity(), "deployment_id": anchor.deployment_id,
            "ledger_id": anchor.ledger_id, "root_key_sha256": sha256_hex(anchor.root_public_key),
            "genesis_sha256": anchor.genesis_sha256, "epoch": anchor.expected_epoch,
            "epoch_sha256": anchor.expected_sha256, "status": "ACTIVE",
            "challenge_id": c, "challenge_nonce_hash": sha256_hex(n.encode("ascii")),
            **changes,
        }
        return canonical_json_dumps({
            "payload": payload, "signature": key.sign(canonical_json_dumps(payload).encode()).hex(),
        }).encode()

    def source(scenario="active"):
        calls = []

        def request(c, n):
            if calls:
                if scenario == "outage":
                    calls.append((c, n, b""))
                    raise OSError("private details")
                if scenario == "replay":
                    raw = calls[0][2]
                elif scenario == "revoked":
                    raw = sign(c, n, status="REVOKED")
                elif scenario == "unknown":
                    raw = sign(c, n, status="UNKNOWN")
                elif scenario == "advanced":
                    raw = sign(c, n, epoch=2, epoch_sha256="f" * 64)
                elif scenario == "local_change":
                    advance(context.source_path, operation="REVOKE")
                    raw = sign(c, n)
                else:
                    raw = sign(c, n)
            else:
                raw = sign(c, n)
            calls.append((c, n, raw))
            return raw

        return EpochStatusSource(policy, request), calls

    return context, source, advance


def _server_args(profile, settings, status_case, scenario="active"):
    args, *_ = profile
    config, ca, _ = settings
    context, source, _ = status_case
    status_source, calls = source(scenario)
    return config | {
        "epoch_context": context, "status_source": status_source,
        "trusted_witness_key": args["trusted_witness_key"],
    }, ca, calls


def test_both_boundaries_require_four_fresh_assertions(profile, settings, status_case):
    args, receipt, _, _, clock_calls, _ = profile
    context, source, _ = status_case
    config, ca, server_calls = _server_args(profile, settings, status_case)
    client_source, client_calls = source()
    files = [args[k] for k in ("snapshot_path", "witness_json_path", "history_path")]
    files += [context.source_path, context.retained_path]
    before = [p.read_bytes() for p in files]
    with _running(config) as port:
        report = op.verify_operational_snapshot(**(args | {
            "port": port, "ca_pem": ca, "epoch_context": context,
            "status_source": client_source,
        }))
    assert report["profile"] == op.STATUS_PROFILE
    assert report["bounded_snapshot_checks_ok"]
    assert report["fresh_active_status_assertions_matched_twice"]
    assert report["status_assertion_sha256"] == [sha256_hex(c[2]) for c in client_calls]
    assert len(server_calls) == len(client_calls) == len(clock_calls) == 2
    assert len({c[0] for c in server_calls + client_calls}) == 4
    assert len({c[1] for c in server_calls + client_calls}) == 4
    assert [p.read_bytes() for p in files] == before
    for field in ("live_revocation_verified", "continuous_validity_verified",
                  "remote_service_status_enforcement_verified", "execution_authority"):
        assert report[field] is False


@pytest.mark.parametrize("scenario", ["revoked", "unknown", "outage", "replay", "advanced", "local_change"])
def test_service_second_request_refuses_without_cache(profile, settings, status_case, scenario):
    _, receipt, *_ = profile
    config, ca, calls = _server_args(profile, settings, status_case, scenario)
    with _running(config) as port:
        assert _request(port, ca) == (200, receipt, "no-store")
        assert _request(port, ca) == (503, b'{"error":"head_unavailable"}', "no-store")
        assert _request(port, ca) == (503, b'{"error":"head_unavailable"}', "no-store")
    assert len(calls) == 2


@pytest.mark.parametrize("scenario", ["revoked", "unknown", "outage", "replay", "advanced", "local_change"])
def test_relying_party_second_observation_refuses(profile, tls_material, status_case, scenario):
    args, receipt, *_ = profile
    context, source, _ = status_case
    status_source, calls = source(scenario)
    # Even a peer that returns valid receipt bytes cannot bypass the
    # relying party's independent status requirement.
    with _service(tls_material, [receipt]) as (port, ca, requests):
        with pytest.raises(SourceObservationError, match="head_observation_unavailable"):
            op.verify_operational_snapshot(**(args | {
                "port": port, "ca_pem": ca, "epoch_context": context,
                "status_source": status_source,
            }))
    assert len(calls) == len(requests) == 2


@pytest.mark.parametrize("missing", ["epoch_context", "status_source", "trusted_witness_key"])
def test_partial_service_configuration_refused(profile, settings, status_case, missing):
    config, _, _ = _server_args(profile, settings, status_case)
    config[missing] = None
    with pytest.raises(service.CustodyServiceError, match="custody_status_configuration_invalid"):
        with service.open_loopback_custody_service(**config):
            pytest.fail("partial configuration opened listener")


@pytest.mark.parametrize("scenario", ["missing_epoch", "wrong_source", "key_collision"])
def test_client_invalid_status_configuration_refused(profile, status_case, scenario):
    args, *_ = profile
    context, source, _ = status_case
    status_source, _ = source()
    if scenario == "missing_epoch":
        context = None
    elif scenario == "wrong_source":
        status_source = {}
    else:
        status_source = replace(status_source, policy=replace(
            status_source.policy, public_key=args["clock_policy"].public_key,
        ))
    with pytest.raises(op.OperationalVerificationError, match="operational_status_configuration_invalid"):
        op.verify_operational_snapshot(**(args | {
            "epoch_context": context, "status_source": status_source,
        }))


def test_service_initial_revoked_epoch_refuses(profile, settings, status_case):
    config, ca, calls = _server_args(profile, settings, status_case)
    context, _, advance = status_case
    config["epoch_context"] = advance(
        context.source_path, context.retained_path, operation="REVOKE",
    )
    with _running(config) as port:
        assert _request(port, ca) == (503, b'{"error":"head_unavailable"}', "no-store")
    assert not calls


def test_status_success_cannot_promote_mirror_failure(profile, tls_material, status_case):
    args, receipt, *_ = profile
    context, source, _ = status_case
    status_source, calls = source()
    with _service(tls_material, [receipt]) as (port, ca, requests):
        report = op.verify_operational_snapshot(**(args | {
            "port": port, "ca_pem": ca, "epoch_context": context,
            "status_source": status_source, "require_s3_metadata": True,
        }))
    assert len(requests) == len(calls) == 2
    assert report["fresh_active_status_assertions_matched_twice"]
    assert not report["bounded_snapshot_checks_ok"]
    assert not report["execution_authority"]
