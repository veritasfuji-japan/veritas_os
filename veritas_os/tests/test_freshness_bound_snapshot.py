"""Counterexamples for the signed offline snapshot head boundary."""
from __future__ import annotations

import json

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from veritas_os.audit import freshness_bound_snapshot as f
from veritas_os.logging.encryption import encrypt, generate_key
from veritas_os.security.hash import canonical_json_dumps, sha256_hex, sha256_of_canonical_json


def _bytes(value):
    return canonical_json_dumps(value).encode()


def _public(key):
    return key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw,
    )


def _sign(payload, key):
    return _bytes({"payload": payload, "signature": key.sign(_bytes(payload)).hex()})


@pytest.fixture
def case(monkeypatch):
    monkeypatch.setenv("VERITAS_ENCRYPTION_KEY_PROVIDER", "env")
    monkeypatch.setenv("VERITAS_ENCRYPTION_KEY", generate_key())
    row = {"request_id": "r-1", "sha256": sha256_hex("r-1"), "value": 42}
    raw = (encrypt(json.dumps(row)) + "\n").encode()
    refs = _bytes([{
        "full_payload_hash": sha256_of_canonical_json(row),
        "artifact_ref": {
            "artifact_ref": "fixture:r-1",
            "artifact_type": "trustlog_full",
            "artifact_storage_backend": "trustlog_full_ledger",
            "artifact_locator": "request_id:r-1",
            "artifact_hash_algorithm": "sha256_canonical_json",
        },
    }])
    key = Ed25519PrivateKey.generate()
    payload = {
        "domain": f.DOMAIN, "deployment_id": "d-1", "ledger_id": "l-1",
        "sequence": 2, "snapshot_sha256": sha256_hex(raw),
        "snapshot_bytes": len(raw), "row_count": 1,
        "references_sha256": sha256_hex(refs), "reference_count": 1,
        "observed_at": 100, "issued_at": 110, "expires_at": 200,
    }
    receipt = _sign(payload, key)
    args = {
        "receipt": receipt, "encrypted_snapshot": raw, "references_json": refs,
        "trusted_public_key": _public(key), "expected_head_sha256": sha256_hex(receipt),
        "expected_sequence": 2, "deployment_id": "d-1", "ledger_id": "l-1",
        "earliest_utc": 120, "latest_utc": 125,
        "max_snapshot_age_seconds": 60, "max_clock_uncertainty_seconds": 5,
    }
    return args, payload, key


def _replace(args, payload, key):
    args["receipt"] = _sign(payload, key)
    args["expected_head_sha256"] = sha256_hex(args["receipt"])


def test_valid_head_and_linkage_are_only_observation_claims(case):
    args, _, _ = case
    result = f.verify_freshness_bound_linkages(**args)
    assert result["head_signature_verified"] and result["exact_head_pin_matched"]
    assert result["fresh_at_supplied_interval"] and result["linkage"]["linkage_ok"]
    for name in ("live_freshness_verified", "independent_clock_authenticated",
                 "latest_head_discovered", "history_continuity_verified",
                 "ledger_chain_verified", "witness_signature_verified",
                 "mirror_verified", "execution_authority"):
        assert result[name] is False


@pytest.mark.parametrize("scenario,reason", [
    ("old_head", "head_pin_mismatch"),
    ("same_sequence_fork", "head_pin_mismatch"),
    ("wrong_sequence", "sequence_mismatch"),
    ("wrong_key", "signature_invalid"),
    ("forged", "signature_invalid"),
    ("wrong_deployment", "scope_mismatch"),
    ("wrong_ledger", "scope_mismatch"),
    ("missing_pin", "independent_pins_required"),
    ("wrong_domain", "receipt_invalid"),
    ("extra_field", "receipt_invalid"),
    ("bool_sequence", "receipt_invalid"),
    ("duplicate_json", "receipt_invalid"),
    ("noncanonical", "receipt_invalid"),
    ("future_issued", "head_not_current_at_observation"),
    ("expiry_edge", "head_not_current_at_observation"),
    ("age_edge", "head_not_current_at_observation"),
    ("reverse_interval", "observation_interval_invalid"),
    ("uncertain_clock", "observation_interval_invalid"),
    ("bool_time", "observation_interval_invalid"),
    ("changed_snapshot", "snapshot_binding_mismatch"),
    ("changed_refs", "reference_binding_mismatch"),
    ("ref_count", "reference_count_mismatch"),
])
def test_preconditions_refuse_before_linkage(case, monkeypatch, scenario, reason):
    args, payload, key = case
    if scenario == "old_head":
        args["receipt"] = _sign({**payload, "sequence": 1}, key)
    elif scenario == "same_sequence_fork":
        args["receipt"] = _sign({**payload, "observed_at": 101}, key)
    elif scenario == "wrong_sequence":
        args["expected_sequence"] = 3
    elif scenario == "wrong_key":
        args["trusted_public_key"] = _public(Ed25519PrivateKey.generate())
    elif scenario == "forged":
        _replace(args, payload, Ed25519PrivateKey.generate())
    elif scenario == "wrong_deployment":
        args["deployment_id"] = "d-2"
    elif scenario == "wrong_ledger":
        args["ledger_id"] = "l-2"
    elif scenario == "missing_pin":
        args["expected_head_sha256"] = ""
    elif scenario == "wrong_domain":
        _replace(args, {**payload, "domain": "other/v1"}, key)
    elif scenario == "extra_field":
        _replace(args, {**payload, "extra": True}, key)
    elif scenario == "bool_sequence":
        _replace(args, {**payload, "sequence": True}, key)
    elif scenario == "duplicate_json":
        args["receipt"] = args["receipt"].replace(b'"sequence":2', b'"sequence":2,"sequence":2')
        args["expected_head_sha256"] = sha256_hex(args["receipt"])
    elif scenario == "noncanonical":
        args["receipt"] += b"\n"
        args["expected_head_sha256"] = sha256_hex(args["receipt"])
    elif scenario == "future_issued":
        args["earliest_utc"], args["latest_utc"] = 109, 110
    elif scenario == "expiry_edge":
        args["earliest_utc"], args["latest_utc"] = 195, 200
        args["max_snapshot_age_seconds"] = 200
    elif scenario == "age_edge":
        args["earliest_utc"], args["latest_utc"] = 155, 160
    elif scenario == "reverse_interval":
        args["earliest_utc"] = 126
    elif scenario == "uncertain_clock":
        args["latest_utc"] = 126
    elif scenario == "bool_time":
        args["earliest_utc"] = True
    elif scenario == "changed_snapshot":
        args["encrypted_snapshot"] += b"x"
    elif scenario == "changed_refs":
        args["references_json"] += b" "
    else:
        _replace(args, {**payload, "reference_count": 2}, key)

    def forbidden(*_args, **_kwargs):
        pytest.fail("linkage must not run before signed preconditions hold")

    monkeypatch.setattr(f, "verify_pinned_ledger_linkages", forbidden)
    with pytest.raises(f.SnapshotHeadError, match=reason):
        f.verify_freshness_bound_linkages(**args)


def test_row_count_binding_is_enforced(case):
    args, payload, key = case
    _replace(args, {**payload, "row_count": 2}, key)
    with pytest.raises(f.SnapshotHeadError, match="snapshot_row_count_mismatch"):
        f.verify_freshness_bound_linkages(**args)


def test_signed_head_cannot_turn_bad_linkage_into_success(case):
    args, payload, key = case
    entries = json.loads(args["references_json"])
    entries[0]["full_payload_hash"] = "a" * 64
    args["references_json"] = _bytes(entries)
    _replace(args, {**payload, "references_sha256": sha256_hex(args["references_json"])}, key)
    result = f.verify_freshness_bound_linkages(**args)
    assert result["head_signature_verified"]
    assert not result["linkage"]["linkage_ok"]
    assert not result["execution_authority"]


def test_signed_invalid_ciphertext_still_refused(case):
    args, payload, key = case
    args["encrypted_snapshot"] = b"ENC:aesgcm:broken\n"
    _replace(args, {**payload, "snapshot_sha256": sha256_hex(args["encrypted_snapshot"]),
                    "snapshot_bytes": len(args["encrypted_snapshot"])}, key)
    with pytest.raises(ValueError, match="snapshot_row_invalid"):
        f.verify_freshness_bound_linkages(**args)
