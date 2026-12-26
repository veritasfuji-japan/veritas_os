"""06C3C synthetic observations: no live authority, clock trust or replay store."""
from dataclasses import asdict, replace
from datetime import datetime, timedelta
import json

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from veritas_os.policy.rcec_current_authority_status import (
    RCECCurrentAuthorityPin, RCECCurrentAuthorityQuery, RCECCurrentAuthorityStatusError,
    verify_current_authority_status_statement,
)
from veritas_os.policy.required_control_clock import RCECClockSample
from veritas_os.security.hash import canonical_json_dumps, sha256_hex

DOMAIN = b"veritas.rcec-current-authority-revocation/v1\x00"


def canonical(value):
    return canonical_json_dumps(value).encode("utf-8")


def sign(payload, key, domain=DOMAIN):
    return canonical({
        "payload": payload, "signature_ed25519": key.sign(domain + canonical(payload)).hex(),
    })


def fixture():
    key = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
    pub = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    material, artifact = b"synthetic status material", b"synthetic authority artifact"
    now = datetime.fromisoformat("2030-01-01T00:00:10+00:00")
    query = RCECCurrentAuthorityQuery(
        deployment_id="fixture", authorization_id="auth-1", authorization_sha256="a"*64,
        execution_intent_id="intent-1", execution_intent_hash="b"*64,
        bind_context_hash="c"*64, idempotency_key="idempotency-1", route_id="route",
        profile_id="profile", policy_epoch=1, subject_id="authority-1",
        authority_artifact_sha256=sha256_hex(artifact), request_id="request-1",
        challenge="d"*64, source_identity="fixture-source", source_version="v1",
        source_policy_sha256="e"*64, source_epoch=2, source_key_sha256=sha256_hex(pub),
        source_material_sha256=sha256_hex(material), as_of=now.isoformat(),
    )
    payload = {
        "format_version": "veritas.rcec-current-authority-revocation/v1",
        "phase": "CURRENT_PRE_EFFECT", "key_purpose": "CURRENT_AUTHORITY_REVOCATION",
        "query": asdict(query),
        "status": {"state": "NOT_REVOKED", "reason": "fixture",
                   "observed_at": now.isoformat(),
                   "valid_from": (now-timedelta(seconds=1)).isoformat(),
                   "valid_until": (now+timedelta(seconds=2)).isoformat()},
    }
    health = now-timedelta(seconds=2)
    options = dict(
        material=material, authority_artifact=artifact,
        pin=RCECCurrentAuthorityPin(query, pub, 30),
        started=RCECClockSample(now-timedelta(seconds=1), 0, health, 100_000),
        acquired=RCECClockSample(now, 1_000_000, health, 100_000),
        finished=RCECClockSample(now+timedelta(microseconds=500_000), 1_500_000, health, 100_000),
        historical_consumed_at=now-timedelta(seconds=5), operation_budget_us=2_000_000,
    )
    return key, payload, options


def verify(raw, options):
    return verify_current_authority_status_statement(raw, **options)


def test_valid_fixture_remains_hold():
    key, payload, options = fixture()
    raw = sign(payload, key)
    result = verify(raw, options)
    assert result.disposition == "HOLD"
    assert result.response_sha256 == sha256_hex(raw)
    assert not hasattr(result, "revoked")
    assert not hasattr(result, "execution_authority")
    # No stateful replay protection is claimed by this pure verifier.
    assert verify(raw, options) == result


@pytest.mark.parametrize("field", list(RCECCurrentAuthorityQuery.__dataclass_fields__))
def test_resigned_wrong_binding_refuses(field):
    key, payload, options = fixture()
    original = payload["query"][field]
    payload["query"][field] = original + 1 if type(original) is int else "different"
    with pytest.raises(RCECCurrentAuthorityStatusError, match="BINDING_MISMATCH"):
        verify(sign(payload, key), options)


@pytest.mark.parametrize("field,value", [
    ("state", "REVOKED"), ("state", "UNKNOWN"), ("state", "UNAVAILABLE"),
    ("state", None), ("state", True), ("reason", ""),
    ("observed_at", "2030-01-01T00:00:10.000001+00:00"),
    ("observed_at", "2029-12-31T23:59:00+00:00"),
    ("valid_from", "2030-01-01T00:00:10+00:00"),
    ("valid_until", "2030-01-01T00:00:10.600000+00:00"),
    ("valid_until", "2030-01-01T00:00:10.599999+00:00"),
    ("observed_at", "2030-01-01T09:00:10+09:00"),
])
def test_signed_unestablished_status(field, value):
    key, payload, options = fixture()
    payload["status"][field] = value
    with pytest.raises(RCECCurrentAuthorityStatusError, match="UNESTABLISHED"):
        verify(sign(payload, key), options)


def test_age_includes_completion_uncertainty():
    key, payload, options = fixture()
    payload["status"]["observed_at"] = "2029-12-31T23:59:40+00:00"
    payload["status"]["valid_from"] = "2029-12-31T23:59:39+00:00"
    with pytest.raises(RCECCurrentAuthorityStatusError, match="UNESTABLISHED"):
        verify(sign(payload, key), options)


@pytest.mark.parametrize("mode", ["wrong_key", "historical_domain", "approval_domain", "bad_signature"])
def test_signature_domain_and_key_separation(mode):
    key, payload, options = fixture()
    if mode == "wrong_key":
        raw = sign(payload, Ed25519PrivateKey.from_private_bytes(b"x"*32))
    elif mode == "historical_domain":
        raw = sign(payload, key, b"veritas.rcec-historical-authority-revocation/v1\x00")
    elif mode == "approval_domain":
        raw = sign(payload, key, b"veritas.rcec-current-approval-withdrawal/v1\x00")
    else:
        raw = canonical({"payload": payload, "signature_ed25519": "00"*64})
    with pytest.raises(RCECCurrentAuthorityStatusError, match="SIGNATURE_INVALID"):
        verify(raw, options)


@pytest.mark.parametrize("field,value", [
    ("phase", "CONSUMPTION"), ("key_purpose", "CURRENT_APPROVAL_WITHDRAWAL"),
    ("format_version", "veritas.rcec-historical-authority-revocation/v1"),
])
def test_role_and_phase_binding(field, value):
    key, payload, options = fixture()
    payload[field] = value
    with pytest.raises(RCECCurrentAuthorityStatusError, match="BINDING_MISMATCH"):
        verify(sign(payload, key), options)


def test_old_response_refuses_new_challenge():
    key, payload, options = fixture()
    pin = options["pin"]
    options["pin"] = replace(pin, query=replace(pin.query, challenge="0"*64, request_id="request-2"))
    with pytest.raises(RCECCurrentAuthorityStatusError, match="BINDING_MISMATCH"):
        verify(sign(payload, key), options)


@pytest.mark.parametrize("field", ["material", "authority_artifact"])
def test_raw_material_mismatch(field):
    key, payload, options = fixture()
    options[field] = b"changed"
    with pytest.raises(RCECCurrentAuthorityStatusError, match="MATERIAL_MISMATCH"):
        verify(sign(payload, key), options)


@pytest.mark.parametrize("mode", ["extra", "duplicate", "float", "space", "invalid_utf8", "oversize"])
def test_invalid_encoding(mode):
    key, payload, options = fixture()
    raw = sign(payload, key)
    if mode == "extra":
        raw = canonical({**json.loads(raw), "authority": True})
    elif mode == "duplicate":
        raw = b'{"payload":null,' + raw[1:]
    elif mode == "float":
        raw = raw.replace(b'"source_epoch":2', b'"source_epoch":2.0')
    elif mode == "space":
        raw += b" "
    elif mode == "invalid_utf8":
        raw = b"\xff" + raw
    else:
        raw = b"x" * (32*1024+1)
    with pytest.raises(RCECCurrentAuthorityStatusError, match="ENCODING_INVALID"):
        verify(raw, options)


@pytest.mark.parametrize("mode", ["wrong_acquisition", "rollback", "budget", "health", "historical_order"])
def test_bad_clock_transcript(mode):
    key, payload, options = fixture()
    acquired = options["acquired"]
    if mode == "wrong_acquisition":
        options["acquired"] = replace(acquired, wall_time=acquired.wall_time+timedelta(microseconds=1))
    elif mode == "rollback":
        options["finished"] = replace(options["finished"], monotonic_us=0)
    elif mode == "budget":
        options["operation_budget_us"] = 1
    elif mode == "health":
        options["acquired"] = replace(acquired, health_checked_at=acquired.wall_time-timedelta(seconds=31))
    else:
        options["historical_consumed_at"] = acquired.wall_time
    with pytest.raises(RCECCurrentAuthorityStatusError, match="UNESTABLISHED"):
        verify(sign(payload, key), options)


@pytest.mark.parametrize("change", [
    {"max_age_seconds": True}, {"max_age_seconds": 0}, {"max_age_seconds": 301},
    {"source_public_key": b""}, {"source_public_key": b"x"*32},
])
def test_invalid_pin(change):
    key, payload, options = fixture()
    options["pin"] = replace(options["pin"], **change)
    with pytest.raises(RCECCurrentAuthorityStatusError, match="PIN_INVALID"):
        verify(sign(payload, key), options)
