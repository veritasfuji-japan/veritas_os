"""Real encrypted-file and signed-head re-observation counterexamples."""
from __future__ import annotations

from dataclasses import replace
import json
import os

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from veritas_os.audit import observed_ledger_linkage as observed
from veritas_os.audit import pinned_ledger_linkage as pinned
from veritas_os.audit.freshness_bound_snapshot import DOMAIN, SnapshotHeadError
from veritas_os.logging.encryption import encrypt, generate_key
from veritas_os.security.hash import canonical_json_dumps, sha256_hex, sha256_of_canonical_json


def _bytes(value):
    return canonical_json_dumps(value).encode()


@pytest.fixture
def case(tmp_path, monkeypatch):
    monkeypatch.setenv("VERITAS_ENCRYPTION_KEY_PROVIDER", "env")
    monkeypatch.setenv("VERITAS_ENCRYPTION_KEY", generate_key())
    row = {"request_id": "r-1", "value": 42}
    snapshot = tmp_path / "trust_log.jsonl"
    references = tmp_path / "references.json"
    snapshot.write_bytes((encrypt(json.dumps(row)) + "\n").encode())
    references.write_bytes(_bytes([{
        "full_payload_hash": sha256_of_canonical_json(row),
        "artifact_ref": {
            "artifact_ref": "fixture:r-1", "artifact_type": "trustlog_full",
            "artifact_storage_backend": "trustlog_full_ledger",
            "artifact_locator": "request_id:r-1",
            "artifact_hash_algorithm": "sha256_canonical_json",
        },
    }]))
    key = Ed25519PrivateKey.generate()
    public = key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw,
    )
    payload = {
        "domain": DOMAIN, "deployment_id": "d-1", "ledger_id": "l-1",
        "sequence": 2, "snapshot_sha256": sha256_hex(snapshot.read_bytes()),
        "snapshot_bytes": snapshot.stat().st_size, "row_count": 1,
        "references_sha256": sha256_hex(references.read_bytes()), "reference_count": 1,
        "observed_at": 100, "issued_at": 110, "expires_at": 200,
    }

    def sign(p, earliest=120, latest=125):
        receipt = _bytes({"payload": p, "signature": key.sign(_bytes(p)).hex()})
        return observed.HeadObservation(receipt, sha256_hex(receipt), p["sequence"], earliest, latest)

    first = sign(payload)
    final = replace(first, earliest_utc=126, latest_utc=130)
    args = {
        "snapshot_path": snapshot, "references_path": references,
        "trusted_public_key": public, "deployment_id": "d-1", "ledger_id": "l-1",
        "max_snapshot_age_seconds": 60, "max_clock_uncertainty_seconds": 5,
    }
    return args, first, final, sign, payload


def _run(args, *values):
    queue = iter(values)
    return observed.verify_observed_ledger_linkages(**args, observe_head=lambda: next(queue))


def test_real_files_single_decryption_and_two_observations(case, monkeypatch):
    args, first, final, _, _ = case
    original = pinned.decrypt
    calls = []

    def counted(token):
        calls.append(token)
        return original(token)

    monkeypatch.setattr(pinned, "decrypt", counted)
    before = [args[k].read_bytes() for k in ("snapshot_path", "references_path")]
    result = _run(args, first, final)
    assert len(calls) == 1
    assert result["linkage_ok"] and result["exact_head_matched_twice"]
    assert result["source_bytes_and_identity_matched_twice"]
    assert result["fresh_at_supplied_intervals"]
    assert result["final_interval"] == [126, 130]
    assert before == [args[k].read_bytes() for k in ("snapshot_path", "references_path")]
    for name in ("atomic_snapshot_verified", "live_freshness_verified",
                 "independent_clock_authenticated", "latest_head_discovered",
                 "history_continuity_verified", "ledger_chain_verified",
                 "witness_signature_verified", "mirror_verified", "execution_authority"):
        assert result[name] is False


@pytest.mark.parametrize("scenario,reason", [
    ("advanced", "head_changed"),
    ("fork", "head_changed"),
    ("rollback", "head_changed"),
    ("expired", "head_not_current_at_observation"),
    ("age_edge", "head_not_current_at_observation"),
    ("regressed", "observation_time_regressed"),
    ("uncertain", "observation_interval_invalid"),
    ("bad_pin", "head_pin_mismatch"),
    ("missing", "head_observation_invalid"),
    ("unavailable", "head_observation_unavailable"),
])
def test_final_head_or_time_drift_refuses(case, scenario, reason):
    args, first, final, sign, payload = case
    if scenario == "advanced":
        final = sign({**payload, "sequence": 3}, 126, 130)
    elif scenario == "fork":
        final = sign({**payload, "observed_at": 101}, 126, 130)
    elif scenario == "rollback":
        final = sign({**payload, "sequence": 1}, 126, 130)
    elif scenario == "expired":
        final = replace(final, earliest_utc=195, latest_utc=200)
        args["max_snapshot_age_seconds"] = 200
    elif scenario == "age_edge":
        final = replace(final, earliest_utc=155, latest_utc=160)
    elif scenario == "regressed":
        final = replace(final, earliest_utc=119, latest_utc=124)
    elif scenario == "uncertain":
        final = replace(final, latest_utc=133)
    elif scenario == "bad_pin":
        final = replace(final, head_sha256="a" * 64)
    elif scenario == "missing":
        final = None
    values = (first,) if scenario == "unavailable" else (first, final)
    with pytest.raises((observed.SourceObservationError, SnapshotHeadError), match=reason):
        _run(args, *values)


@pytest.mark.parametrize("source,change,reason", [
    ("snapshot_path", "append", "snapshot_changed"),
    ("references_path", "append", "references_changed"),
    ("snapshot_path", "replace", "snapshot_changed"),
    ("references_path", "replace", "references_changed"),
    ("snapshot_path", "delete", "source_unavailable"),
    ("references_path", "symlink", "source_unavailable"),
])
def test_file_change_during_verification_refuses(case, monkeypatch, source, change, reason):
    args, first, final, _, _ = case
    original = observed.verify_freshness_bound_linkages
    path = args[source]

    def change_after_verification(**kwargs):
        result = original(**kwargs)
        data = path.read_bytes()
        if change == "append":
            path.write_bytes(data + b" ")
        elif change == "replace":
            replacement = path.with_suffix(".replacement")
            replacement.write_bytes(data)
            replacement.replace(path)
        elif change == "delete":
            path.unlink()
        else:
            replacement = path.with_suffix(".target")
            replacement.write_bytes(data)
            path.unlink()
            path.symlink_to(replacement)
        return result

    monkeypatch.setattr(observed, "verify_freshness_bound_linkages", change_after_verification)
    with pytest.raises(observed.SourceObservationError, match=reason):
        _run(args, first, final)


@pytest.mark.parametrize("scenario,reason", [
    ("symlink", "source_unavailable"),
    ("hardlink", "source_not_single_regular_file"),
    ("fifo", "source_not_single_regular_file"),
    ("directory", "source_not_single_regular_file"),
    ("oversize", "source_size_limit"),
    ("empty", "source_size_limit"),
])
def test_initial_file_refusal(case, monkeypatch, scenario, reason):
    args, first, final, _, _ = case
    path = args["snapshot_path"]
    if scenario in {"symlink", "hardlink"}:
        target = path.with_suffix(".target")
        path.rename(target)
        if scenario == "symlink":
            path.symlink_to(target)
        else:
            os.link(target, path)
    elif scenario in {"fifo", "directory"}:
        path.unlink()
        if scenario == "fifo":
            os.mkfifo(path)
        else:
            path.mkdir()
    elif scenario == "oversize":
        monkeypatch.setattr(observed, "MAX_SNAPSHOT_BYTES", 1)
    else:
        path.write_bytes(b"")
    with pytest.raises(observed.SourceObservationError, match=reason):
        _run(args, first, final)


def test_initial_bad_head_stops_before_acquisition(case, monkeypatch):
    args, first, _, _, _ = case

    def forbidden(*_args):
        pytest.fail("acquisition before head preconditions")

    monkeypatch.setattr(observed, "_read_source", forbidden)
    with pytest.raises(SnapshotHeadError, match="head_pin_mismatch"):
        _run(args, replace(first, head_sha256="a" * 64))


def test_negative_linkage_cannot_be_promoted(case):
    args, _, _, sign, payload = case
    refs = args["references_path"]
    rows = json.loads(refs.read_bytes())
    rows[0]["full_payload_hash"] = "a" * 64
    refs.write_bytes(_bytes(rows))
    first = sign({**payload, "references_sha256": sha256_hex(refs.read_bytes())})
    final = replace(first, earliest_utc=126, latest_utc=130)
    result = _run(args, first, final)
    assert result["exact_head_matched_twice"]
    assert not result["linkage_ok"]
    assert not result["execution_authority"]
