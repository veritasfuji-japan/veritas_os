"""Synthetic source statements only: no original historical status or native seal."""
from dataclasses import asdict, replace
import json

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from veritas_os.policy.rcec_historical_authority_status import (
    RCECHistoricalStatusError, RCECHistoricalStatusPin, RCECHistoricalStatusQuery,
    compare_historical_authority_status_pair, verify_historical_authority_status_statement,
)
from veritas_os.security.hash import canonical_json_dumps, sha256_hex

DOMAIN = b"veritas.rcec-historical-authority-revocation/v1\x00"


def canonical(data):
    return canonical_json_dumps(data).encode("utf-8")


def sign(payload, key, domain=DOMAIN):
    return canonical({"payload": payload, "signature_ed25519": key.sign(domain + canonical(payload)).hex()})


def bundle(phase="ISSUANCE"):
    key = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
    public = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    snapshot = b"synthetic source snapshot"
    as_of = "2030-01-01T00:00:10+00:00" if phase == "ISSUANCE" else "2030-01-01T00:00:20+00:00"
    query = RCECHistoricalStatusQuery(
        deployment_id="fixture", phase=phase, request_id=phase.lower() + "-query",
        subject_id="authority-evidence-1", authority_artifact_sha256="a"*64,
        execution_intent_hash="b"*64, bind_context_hash="c"*64, as_of=as_of,
        source_identity="fixture-source", source_version="snapshot-v1",
        source_revision="d"*40, source_policy_sha256="e"*64, source_epoch=1,
        source_snapshot_sha256=sha256_hex(snapshot),
    )
    payload = {
        "format_version": "veritas.rcec-historical-authority-revocation/v1",
        "query": asdict(query), "source_key_sha256": sha256_hex(public),
        "status": {"checked": True, "revoked": False, "checked_at": as_of,
                   "valid_until": "2030-01-01T00:01:00+00:00", "reason": "synthetic-status"},
    }
    raw = sign(payload, key)
    return key, payload, raw, snapshot, RCECHistoricalStatusPin(query, sha256_hex(raw), public, 30)


def verify(raw, snapshot, pin):
    return verify_historical_authority_status_statement(raw, snapshot=snapshot, pin=pin)


@pytest.mark.parametrize("phase", ["ISSUANCE", "CONSUMPTION"])
def test_statement_exact_match_is_diagnostic(phase):
    _, _, raw, snapshot, pin = bundle(phase)
    result = verify(raw, snapshot, pin)
    assert result.phase == phase
    assert result.response_sha256 == pin.response_sha256
    assert not hasattr(result, "revoked")
    assert not hasattr(result, "execution_authority")


@pytest.mark.parametrize("field,value", [
    ("deployment_id", "other"), ("phase", "CONSUMPTION"), ("request_id", "other"),
    ("subject_id", "other"), ("authority_artifact_sha256", "0"*64),
    ("execution_intent_hash", "0"*64), ("bind_context_hash", "0"*64),
    ("as_of", "2030-01-01T00:00:11+00:00"), ("source_identity", "other"),
    ("source_version", "other"), ("source_revision", "0"*40),
    ("source_policy_sha256", "0"*64), ("source_epoch", 2), ("source_epoch", True),
    ("source_snapshot_sha256", "0"*64),
])
def test_signed_query_mismatch_even_with_matching_response_pin(field, value):
    key, payload, _, snapshot, pin = bundle()
    payload["query"][field] = value
    raw = sign(payload, key)
    with pytest.raises(RCECHistoricalStatusError, match="^RCEC_HIST_STATUS_BINDING_MISMATCH$"):
        verify(raw, snapshot, replace(pin, response_sha256=sha256_hex(raw)))


@pytest.mark.parametrize("field,value", [
    ("checked", 1), ("checked", False), ("revoked", 0), ("revoked", True), ("revoked", None),
    ("checked_at", "2030-01-01T00:00:11+00:00"),
    ("checked_at", "2029-12-31T23:59:39+00:00"),
    ("checked_at", "2030-01-01T00:00:10"),
    ("valid_until", "2030-01-01T00:00:10+00:00"),
    ("reason", ""), ("reason", 1),
])
def test_signed_invalid_or_unknown_status(field, value):
    key, payload, _, snapshot, pin = bundle()
    payload["status"][field] = value
    raw = sign(payload, key)
    with pytest.raises(RCECHistoricalStatusError, match="^RCEC_HIST_STATUS_UNESTABLISHED$"):
        verify(raw, snapshot, replace(pin, response_sha256=sha256_hex(raw)))


def test_original_offset_timestamp_preserved_and_age_boundary():
    key, payload, _, snapshot, pin = bundle()
    payload["status"]["checked_at"] = "2030-01-01T08:59:40+09:00"
    raw = sign(payload, key)
    result = verify(raw, snapshot, replace(pin, response_sha256=sha256_hex(raw)))
    assert result.checked_at == payload["status"]["checked_at"]


@pytest.mark.parametrize("mode", ["signature", "wrong_key", "domain"])
def test_direct_signature_rejection_after_exact_digest_matches(mode):
    key, payload, _, snapshot, pin = bundle()
    if mode == "signature":
        raw = canonical({"payload": payload, "signature_ed25519": "00"*64})
    elif mode == "wrong_key":
        raw = sign(payload, Ed25519PrivateKey.from_private_bytes(b"x"*32))
    else:
        raw = sign(payload, key, b"other-domain\x00")
    with pytest.raises(RCECHistoricalStatusError, match="^RCEC_HIST_STATUS_SIGNATURE_INVALID$"):
        verify(raw, snapshot, replace(pin, response_sha256=sha256_hex(raw)))


def test_same_key_resign_cannot_replace_exact_pin():
    key, payload, _, snapshot, pin = bundle()
    payload["status"]["reason"] = "different reason"
    changed = sign(payload, key)
    verify(changed, snapshot, replace(pin, response_sha256=sha256_hex(changed)))
    with pytest.raises(RCECHistoricalStatusError, match="^RCEC_HIST_STATUS_RESPONSE_PIN_MISMATCH$"):
        verify(changed, snapshot, pin)


@pytest.mark.parametrize("mode", ["space", "duplicate", "float", "nan", "extra", "utf8", "oversize", "mutable"])
def test_malformed_encoding(mode):
    _, _, raw, snapshot, pin = bundle()
    if mode == "space":
        raw += b" "
    elif mode == "duplicate":
        raw = b'{"payload":null,' + raw[1:]
    elif mode == "float":
        raw = raw.replace(b'"source_epoch":1', b'"source_epoch":1.0')
    elif mode == "nan":
        raw = raw.replace(b'"source_epoch":1', b'"source_epoch":NaN')
    elif mode == "extra":
        raw = canonical({**json.loads(raw), "proof_seal": "fake"})
    elif mode == "utf8":
        raw = b"\xff" + raw
    elif mode == "oversize":
        raw = b"x" * (32 * 1024 + 1)
    else:
        raw = bytearray(raw)
    with pytest.raises(RCECHistoricalStatusError, match="^RCEC_HIST_STATUS_ENCODING_INVALID$"):
        verify(raw, snapshot, replace(pin, response_sha256=sha256_hex(bytes(raw))))


@pytest.mark.parametrize("snapshot,reason", [
    (b"changed", "SNAPSHOT_MISMATCH"), (b"", "ENCODING_INVALID"),
    (b"x"*(2*1024*1024+1), "ENCODING_INVALID"), (bytearray(b"x"), "ENCODING_INVALID"),
])
def test_snapshot_integrity_and_size(snapshot, reason):
    _, _, raw, _, pin = bundle()
    with pytest.raises(RCECHistoricalStatusError, match=f"^RCEC_HIST_STATUS_{reason}$"):
        verify(raw, snapshot, pin)


@pytest.mark.parametrize("change", [
    {"max_age_seconds": True}, {"max_age_seconds": 0}, {"max_age_seconds": 86401},
    {"response_sha256": ""}, {"source_public_key": b""},
])
def test_pin_invalid(change):
    _, _, raw, snapshot, pin = bundle()
    with pytest.raises(RCECHistoricalStatusError, match="^RCEC_HIST_STATUS_PIN_INVALID$"):
        verify(raw, snapshot, replace(pin, **change))


def compare(a, b):
    return compare_historical_authority_status_pair(
        a[2], b[2], issuance_snapshot=a[3], consumption_snapshot=b[3],
        issuance_pin=a[4], consumption_pin=b[4],
    )


def test_distinct_phase_pair():
    a, b = bundle(), bundle("CONSUMPTION")
    result = compare(a, b)
    assert tuple(x.phase for x in result) == ("ISSUANCE", "CONSUMPTION")
    # Same historical snapshot may legitimately underlie two distinct responses.
    assert result[0].snapshot_sha256 == result[1].snapshot_sha256


@pytest.mark.parametrize("mode", ["swapped", "replayed", "same_request", "other_intent", "other_subject", "earlier"])
def test_invalid_pair(mode):
    a, b = bundle(), bundle("CONSUMPTION")
    if mode == "swapped":
        a, b = b, a
    elif mode == "replayed":
        b = a
    else:
        change = {"same_request": {"request_id": a[4].query.request_id},
                  "other_intent": {"execution_intent_hash": "0"*64},
                  "other_subject": {"subject_id": "other"},
                  "earlier": {"as_of": "2030-01-01T00:00:09+00:00"}}[mode]
        b = (*b[:4], replace(b[4], query=replace(b[4].query, **change)))
    with pytest.raises(RCECHistoricalStatusError, match="^RCEC_HIST_STATUS_PAIR_INVALID$"):
        compare(a, b)


def test_raw_phase_swap_against_original_pins():
    a, b = bundle(), bundle("CONSUMPTION")
    with pytest.raises(RCECHistoricalStatusError, match="^RCEC_HIST_STATUS_RESPONSE_PIN_MISMATCH$"):
        compare((*a[:2], b[2], *a[3:]), b)
