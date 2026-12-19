"""Offline pinned lookup parity and fail-closed counterexamples."""
from __future__ import annotations

import json

import pytest

from veritas_os.audit import artifact_linkage as legacy
from veritas_os.audit import pinned_ledger_linkage as pinned
from veritas_os.logging.encryption import encrypt, generate_key
from veritas_os.security.hash import sha256_hex, sha256_of_canonical_json


@pytest.fixture(autouse=True)
def _test_key(monkeypatch):
    monkeypatch.setenv("VERITAS_ENCRYPTION_KEY_PROVIDER", "env")
    monkeypatch.setenv("VERITAS_ENCRYPTION_KEY", generate_key())


def _row(i):
    return {"request_id": f"r-{i}", "sha256": sha256_hex(str(i)), "payload": i}


def _ref(row, kind="request_id"):
    return {
        "full_payload_hash": sha256_of_canonical_json(row),
        "artifact_ref": {
            "artifact_ref": f"fixture:{row['request_id']}",
            "artifact_type": "trustlog_full",
            "artifact_storage_backend": "trustlog_full_ledger",
            "artifact_locator": f"{kind}:{row[kind]}",
            "artifact_hash_algorithm": "sha256_canonical_json",
        },
    }


def _snapshot(rows):
    return b"".join((encrypt(json.dumps(row)) + "\n").encode() for row in rows)


def _run(entries, raw):
    return pinned.verify_pinned_ledger_linkages(
        entries, encrypted_snapshot=raw, expected_snapshot_sha256=sha256_hex(raw),
    )


def test_real_encryption_single_scan_and_legacy_parity(tmp_path, monkeypatch):
    rows = [_row(i) for i in range(24)]
    raw = _snapshot(rows)
    refs = [_ref(row, kind) for row in rows for kind in ("request_id", "sha256")]
    (tmp_path / "trust_log.jsonl").write_bytes(raw)
    monkeypatch.setattr(legacy, "LOG_DIR", tmp_path)
    original = pinned.decrypt
    calls = []

    def counted(token):
        calls.append(token)
        return original(token)

    monkeypatch.setattr(pinned, "decrypt", counted)
    report = _run(refs, raw)
    assert report["linkage_ok"]
    assert report["rows_decrypted"] == len(calls) == 24
    assert report["references_checked"] == 48
    assert all(legacy.verify_entry_artifact_linkage(entry).ok for entry in refs)
    assert report["results"] == [
        {"index": i, "linkage_ok": True, "reason": None} for i in range(len(refs))
    ]
    for key in ("live_freshness_verified", "ledger_chain_verified",
                "witness_signature_verified", "mirror_verified", "execution_authority"):
        assert report[key] is False


@pytest.mark.parametrize("kind", ["sha256", "request_id"])
def test_duplicate_locator_refused_even_identical_rows(kind):
    row = _row(1)
    report = _run([_ref(row, kind)], _snapshot([row, row]))
    assert not report["linkage_ok"]
    assert report["results"][0]["reason"] == "snapshot_locator_ambiguous"


@pytest.mark.parametrize("case,reason", [
    ("missing", "artifact_missing"),
    ("mismatch", "linkage_hash_mismatch"),
    ("legacy", "unsupported_snapshot_reference"),
    ("other_backend", "unsupported_snapshot_reference"),
    ("invalid_hash", "full_payload_hash_invalid"),
    ("invalid_locator", "malformed_artifact_ref"),
    ("invalid_entry", "invalid_witness_entry"),
])
def test_reference_failures(case, reason):
    row = _row(1)
    entry = _ref(row)
    if case == "missing":
        entry = _ref(_row(2))
    elif case == "mismatch":
        entry["full_payload_hash"] = "a" * 64
    elif case == "legacy":
        entry.pop("artifact_ref")
    elif case == "other_backend":
        entry["artifact_ref"]["artifact_storage_backend"] = "local_json_file"
    elif case == "invalid_hash":
        entry["full_payload_hash"] = "bad"
    elif case == "invalid_locator":
        entry["artifact_ref"]["artifact_locator"] = "sha256:bad"
    elif case == "invalid_entry":
        entry = None
    report = _run([entry, _ref(row)], _snapshot([row]))
    assert not report["linkage_ok"]
    assert report["results"] == [
        {"index": 0, "linkage_ok": False, "reason": reason},
        {"index": 1, "linkage_ok": True, "reason": None},
    ]


@pytest.mark.parametrize("case", ["wrong_pin", "tampered", "wrong_key", "no_key",
                                  "plaintext", "invalid_utf8", "non_object",
                                  "duplicate_json", "nan", "overflow_float", "blank"])
def test_bad_snapshot_never_returns_verdict(case, monkeypatch):
    row = _row(1)
    raw = _snapshot([row])
    pin = sha256_hex(raw)
    if case == "wrong_pin":
        pin = "a" * 64
    elif case == "tampered":
        raw += b"x"
    elif case == "wrong_key":
        monkeypatch.setenv("VERITAS_ENCRYPTION_KEY", generate_key())
    elif case == "no_key":
        monkeypatch.delenv("VERITAS_ENCRYPTION_KEY")
    elif case == "plaintext":
        raw += b'{"request_id":"other"}\n'
    elif case == "invalid_utf8":
        raw += b"\xff\n"
    elif case == "non_object":
        raw += (encrypt("[]") + "\n").encode()
    elif case == "duplicate_json":
        raw += (encrypt('{"x":1,"x":2}') + "\n").encode()
    elif case == "nan":
        raw += (encrypt('{"x":NaN}') + "\n").encode()
    elif case == "overflow_float":
        raw += (encrypt('{"x":1e999}') + "\n").encode()
    elif case == "blank":
        raw = b"\n"
    if case not in {"wrong_pin", "tampered"}:
        pin = sha256_hex(raw)
    with pytest.raises(pinned.PinnedLedgerError):
        pinned.verify_pinned_ledger_linkages(
            [_ref(row)], encrypted_snapshot=raw, expected_snapshot_sha256=pin,
        )


@pytest.mark.parametrize("limit,reason", [
    ("MAX_SNAPSHOT_BYTES", "snapshot_size_limit"),
    ("MAX_ROW_BYTES", "snapshot_row_limit"),
    ("MAX_ROWS", "snapshot_row_limit"),
    ("MAX_REFERENCES", "reference_count_limit"),
])
def test_bounds(limit, reason, monkeypatch):
    rows = [_row(0), _row(1)]
    raw = _snapshot(rows)
    monkeypatch.setattr(pinned, limit, 1)
    with pytest.raises(pinned.PinnedLedgerError, match=reason):
        _run([_ref(row) for row in rows], raw)


def test_no_cross_call_key_or_snapshot_reuse(monkeypatch):
    row = _row(1)
    raw = _snapshot([row])
    assert _run([_ref(row)], raw)["linkage_ok"]
    monkeypatch.setenv("VERITAS_ENCRYPTION_KEY", generate_key())
    with pytest.raises(pinned.PinnedLedgerError, match="snapshot_row_invalid"):
        _run([_ref(row)], raw)
