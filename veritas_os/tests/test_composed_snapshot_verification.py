"""Composed pinned checks: real cryptography and fail-closed mutations."""
from __future__ import annotations

import base64
from dataclasses import replace
import json

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from veritas_os.audit import composed_snapshot_verification as c
from veritas_os.audit import observed_ledger_linkage as observed
from veritas_os.audit import pinned_ledger_linkage as pinned
from veritas_os.audit import trustlog_verify as legacy
from veritas_os.audit.freshness_bound_snapshot import DOMAIN, SnapshotHeadError
from veritas_os.logging.encryption import encrypt, generate_key
from veritas_os.security.hash import canonical_json_dumps, sha256_hex, sha256_of_canonical_json


def _raw(value):
    return canonical_json_dumps(value).encode()


def _public(key):
    return key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw,
    )


@pytest.fixture
def case(tmp_path, monkeypatch):
    monkeypatch.setenv("VERITAS_ENCRYPTION_KEY_PROVIDER", "env")
    monkeypatch.setenv("VERITAS_ENCRYPTION_KEY", generate_key())
    for flag in (
        "VERITAS_TRUSTLOG_VERIFY_MIRROR_REMOTE",
        "VERITAS_TRUSTLOG_VERIFY_MIRROR_S3_STRICT",
        "VERITAS_TRUSTLOG_VERIFY_MIRROR_S3_REQUIRE_LEGAL_HOLD",
    ):
        monkeypatch.setenv(flag, "0")
    custody = Ed25519PrivateKey.generate()
    signer = Ed25519PrivateKey.generate()
    rows, entries = [], []
    prev = None
    for i in range(3):
        row = {"request_id": f"r-{i}", "value": i, "sha256_prev": prev}
        row["sha256"] = legacy._compute_full_entry_hash(row, prev)
        prev = row["sha256"]
        rows.append(row)
    prev = None
    for i, row in enumerate(rows):
        decision = {"request_id": row["request_id"]}
        digest = sha256_of_canonical_json(decision)
        entry = {
            "decision_payload": decision, "payload_hash": digest,
            "signature": base64.urlsafe_b64encode(signer.sign(digest.encode())).decode(),
            "previous_hash": prev, "full_payload_hash": sha256_of_canonical_json(row),
            "artifact_ref": {
                "artifact_ref": f"fixture:{i}", "artifact_type": "trustlog_full",
                "artifact_storage_backend": "trustlog_full_ledger",
                "artifact_locator": f"sha256:{row['sha256']}",
                "artifact_hash_algorithm": "sha256_canonical_json",
            },
        }
        prev = sha256_of_canonical_json(entry)
        entries.append(entry)
    args = {
        "snapshot_path": tmp_path / "trust_log.jsonl",
        "witness_json_path": tmp_path / "witness.json",
        "trusted_custody_key": _public(custody),
        "trusted_witness_key": _public(signer),
        "deployment_id": "d-1", "ledger_id": "l-1",
        "max_snapshot_age_seconds": 60, "max_clock_uncertainty_seconds": 5,
    }

    def seal(*, sequence=2):
        raw = b"".join((encrypt(json.dumps(row)) + "\n").encode() for row in rows)
        refs = _raw(entries)
        args["snapshot_path"].write_bytes(raw)
        args["witness_json_path"].write_bytes(refs)
        p = {
            "domain": DOMAIN, "deployment_id": "d-1", "ledger_id": "l-1",
            "sequence": sequence, "snapshot_sha256": sha256_hex(raw),
            "snapshot_bytes": len(raw), "row_count": len(rows),
            "references_sha256": sha256_hex(refs), "reference_count": len(entries),
            "observed_at": 100, "issued_at": 110, "expires_at": 200,
        }
        receipt = _raw({"payload": p, "signature": custody.sign(_raw(p)).hex()})
        first = observed.HeadObservation(receipt, sha256_hex(receipt), sequence, 120, 125)
        final = replace(first, earliest_utc=126, latest_utc=130)
        args["expected_head_sha256"] = first.head_sha256
        args["expected_sequence"] = sequence
        return first, final

    return args, rows, entries, seal


def _run(args, first, final):
    observations = iter((first, final))
    return c.verify_composed_observed_snapshot(**args, observe_head=lambda: next(observations))


def test_real_composition_single_scan_and_legacy_parity(case, monkeypatch):
    args, rows, entries, seal = case
    first, final = seal()
    original = pinned.decrypt
    calls = []

    def counted(token):
        calls.append(token)
        return original(token)

    monkeypatch.setattr(pinned, "decrypt", counted)
    monkeypatch.setattr("veritas_os.audit.artifact_linkage.LOG_DIR", args["snapshot_path"].parent)
    result = _run(args, first, final)
    assert len(calls) == len(rows)
    assert result["bounded_snapshot_checks_ok"]
    checks = result["observations"]["initial_verification"]
    assert checks["full_rows_checked"] == len(rows)
    full = legacy.verify_full_ledger(args["snapshot_path"])
    assert full["ok"] and checks["full_last_hash"] == full["last_hash"]
    witness = legacy.verify_witness_ledger(entries, c._witness_verifier(args["trusted_witness_key"]))
    assert witness["ok"] and checks["witness"] == witness
    assert not result["remote_s3_metadata_coverage"]
    for k in ("source_completeness_verified", "live_freshness_verified",
              "independent_clock_authenticated", "atomic_snapshot_verified",
              "mirror_content_verified", "execution_authority"):
        assert result[k] is False


@pytest.mark.parametrize("mutation", ["full_hash", "full_genesis", "full_middle"])
def test_signed_invalid_full_chain_refused(case, mutation):
    args, rows, _, seal = case
    if mutation == "full_hash":
        rows[-1]["value"] = "tampered"
    elif mutation == "full_genesis":
        rows[0]["sha256_prev"] = "a" * 64
        rows[0]["sha256"] = legacy._compute_full_entry_hash(rows[0], "a" * 64)
    else:
        rows[1]["sha256_prev"] = "a" * 64
        rows[1]["sha256"] = legacy._compute_full_entry_hash(rows[1], "a" * 64)
    with pytest.raises(c.ComposedSnapshotError, match="full_chain_invalid"):
        _run(args, *seal())


@pytest.mark.parametrize("mutation,flag", [
    ("signature", "witness_signatures_ok"),
    ("witness_chain", "witness_chain_ok"),
    ("artifact_hash", "linkage_ok"),
    ("missing_ref", "linkage_ok"),
    ("signer_backend", "witness_signatures_ok"),
    ("signer_key_id", "witness_signatures_ok"),
    ("mirror", "configured_mirror_checks_ok"),
])
def test_signed_negative_witness_checks_remain_negative(case, mutation, flag):
    args, _, entries, seal = case
    row = entries[-1]
    if mutation == "signature":
        row["signature"] = base64.urlsafe_b64encode(bytes(64)).decode()
    elif mutation == "witness_chain":
        row["previous_hash"] = None
    elif mutation == "artifact_hash":
        row["full_payload_hash"] = "a" * 64
    elif mutation == "missing_ref":
        row.pop("artifact_ref")
    elif mutation == "signer_backend":
        row["signer_type"] = "aws_kms"
    elif mutation == "signer_key_id":
        row["signer_key_id"] = "unknown"
    else:
        row["mirror_receipt"] = "invalid"
    result = _run(args, *seal())
    assert not result[flag]
    assert not result["bounded_snapshot_checks_ok"] and not result["execution_authority"]


def test_distinct_pins_required(case):
    args, _, _, seal = case
    first, final = seal()
    args["trusted_witness_key"] = args["trusted_custody_key"]
    with pytest.raises(c.ComposedSnapshotError, match="independent_pins_required"):
        _run(args, first, final)


def test_wrong_witness_key_refused(case):
    args, _, _, seal = case
    first, final = seal()
    args["trusted_witness_key"] = _public(Ed25519PrivateKey.generate())
    result = _run(args, first, final)
    assert not result["witness_signatures_ok"] and not result["bounded_snapshot_checks_ok"]


@pytest.mark.parametrize("at", ["initial", "final"])
def test_observer_cannot_replace_independent_head(case, at):
    args, _, _, seal = case
    first, final = seal()
    pin = args["expected_head_sha256"]
    original_snapshot = args["snapshot_path"].read_bytes()
    original_witness = args["witness_json_path"].read_bytes()
    old_first, old_final = seal(sequence=1)
    args["snapshot_path"].write_bytes(original_snapshot)
    args["witness_json_path"].write_bytes(original_witness)
    args["expected_head_sha256"], args["expected_sequence"] = pin, 2
    with pytest.raises(observed.SourceObservationError, match="head_observation_unavailable"):
        _run(args, old_first if at == "initial" else first, old_final if at == "final" else final)


def test_expiry_after_all_checks_refuses(case):
    args, _, _, seal = case
    first, final = seal()
    args["max_snapshot_age_seconds"] = 200
    with pytest.raises(SnapshotHeadError, match="head_not_current_at_observation"):
        _run(args, first, replace(final, earliest_utc=195, latest_utc=200))


def test_recheck_after_witness_checks_detects_source_drift(case, monkeypatch):
    args, _, _, seal = case
    first, final = seal()
    original = c._verify_witness_entries

    def mutate(*a, **kw):
        result = original(*a, **kw)
        path = args["witness_json_path"]
        path.write_bytes(path.read_bytes() + b" ")
        return result

    monkeypatch.setattr(c, "_verify_witness_entries", mutate)
    with pytest.raises(observed.SourceObservationError, match="references_changed"):
        _run(args, first, final)


@pytest.mark.parametrize("mode", ["explicit", "configured"])
def test_required_remote_coverage_cannot_pass_without_metadata(case, monkeypatch, mode):
    args, _, _, seal = case
    first, final = seal()
    if mode == "explicit":
        args["require_s3_metadata"] = True
    else:
        monkeypatch.setenv("VERITAS_TRUSTLOG_VERIFY_MIRROR_REMOTE", "1")
        args["s3_client"] = object()
    result = _run(args, first, final)
    assert not result["remote_s3_metadata_coverage"]
    assert not result["bounded_snapshot_checks_ok"]


def test_configured_remote_metadata_checked_for_every_row(case, monkeypatch):
    args, _, entries, seal = case
    prev = None
    for i, row in enumerate(entries):
        row["mirror_backend"] = "s3_object_lock"
        row["mirror_receipt"] = {"bucket": "fixture", "key": str(i), "version_id": "v1", "etag": "e1"}
        row["previous_hash"] = prev
        prev = sha256_of_canonical_json(row)

    class Client:
        def __init__(self):
            self.calls = []

        def head_object(self, **kwargs):
            self.calls.append(kwargs)
            return {"VersionId": "v1", "ETag": "e1"}

    client = Client()
    monkeypatch.setenv("VERITAS_TRUSTLOG_VERIFY_MIRROR_REMOTE", "1")
    args["require_s3_metadata"], args["s3_client"] = True, client
    result = _run(args, *seal())
    assert result["bounded_snapshot_checks_ok"] and result["remote_s3_metadata_coverage"]
    assert len(client.calls) == len(entries)
    assert not result["mirror_content_verified"] and not result["execution_authority"]
