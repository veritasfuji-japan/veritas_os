"""Regression and work-bound counterexamples for witness error accounting."""

from __future__ import annotations

import base64
from copy import deepcopy

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from veritas_os.audit import trustlog_verify as verifier
from veritas_os.security.hash import sha256_of_canonical_json


@pytest.fixture(autouse=True)
def _offline_mirror(monkeypatch):
    for name in (
        "VERITAS_TRUSTLOG_VERIFY_MIRROR_REMOTE",
        "VERITAS_TRUSTLOG_VERIFY_MIRROR_S3_STRICT",
        "VERITAS_TRUSTLOG_VERIFY_MIRROR_S3_REQUIRE_LEGAL_HOLD",
    ):
        monkeypatch.setenv(name, "0")


def _entries(size, invalid_indices=(), multi_error=False):
    key = Ed25519PrivateKey.generate()
    public = key.public_key()
    previous = None
    entries = []
    for index in range(size):
        payload = {"request_id": f"fixture-{index}", "decision": "allow"}
        digest = sha256_of_canonical_json(payload)
        signature = base64.urlsafe_b64encode(key.sign(digest.encode())).decode()
        entry = {
            "decision_payload": payload,
            "payload_hash": digest,
            "signature": signature,
            "previous_hash": previous,
        }
        if index in invalid_indices:
            entry["decision_payload"]["decision"] = "altered"
            if multi_error:
                entry["signature"] = base64.urlsafe_b64encode(bytes(64)).decode()
                entry["mirror_receipt"] = "malformed"
        previous = sha256_of_canonical_json(entry)
        entries.append(entry)

    calls = []

    def verify(entry):
        calls.append(entry["decision_payload"]["request_id"])
        try:
            public.verify(
                base64.urlsafe_b64decode(entry["signature"]),
                entry["payload_hash"].encode(),
            )
        except InvalidSignature:
            return False
        return True

    return entries, verify, calls


@pytest.mark.parametrize(
    "size,invalid",
    [
        (0, ()), (1, ()), (1, (0,)), (8, ()),
        (8, (0,)), (8, (7,)), (8, (0, 2, 5)),
        (8, tuple(range(8))),
    ],
)
def test_exact_counts_and_order(size, invalid):
    entries, verify, calls = _entries(size, invalid)
    before = deepcopy(entries)
    report = verifier.verify_witness_ledger(entries, verify)
    assert entries == before
    assert calls == [f"fixture-{i}" for i in range(size)]
    assert report["total_entries"] == size
    assert report["valid_entries"] == size - len(invalid)
    assert report["invalid_entries"] == len(invalid)
    assert report["ok"] is (not invalid)
    assert report["chain_ok"] and report["signature_ok"]
    assert report["linkage_ok"] and report["mirror_ok"]
    assert report["last_hash"] == (sha256_of_canonical_json(entries[-1]) if entries else None)
    assert [(e["index"], e["reason"]) for e in report["detailed_errors"]] == [
        (i, "payload_hash_mismatch") for i in invalid
    ]
    assert len(report["verification_notes"]) == 3 * size


def test_multiple_errors_count_once_and_following_valid_rows_remain_valid():
    entries, verify, calls = _entries(5, (1, 3), multi_error=True)
    report = verifier.verify_witness_ledger(entries, verify)
    assert report["valid_entries"] == 3
    assert report["invalid_entries"] == 2
    assert not report["ok"] and not report["signature_ok"] and not report["mirror_ok"]
    assert report["chain_ok"]
    assert [(e["index"], e["reason"]) for e in report["detailed_errors"]] == [
        (i, reason)
        for i in (1, 3)
        for reason in ("payload_hash_mismatch", "signature_invalid", "mirror_receipt_malformed")
    ]
    assert len(calls) == 5


def test_chain_mismatch_keeps_existing_row_order():
    entries, verify, calls = _entries(3)
    entries[1]["previous_hash"] = "broken"
    report = verifier.verify_witness_ledger(entries, verify)
    assert not report["chain_ok"] and not report["ok"]
    assert report["valid_entries"] == 1
    assert [(e["index"], e["reason"]) for e in report["detailed_errors"]] == [
        (1, "previous_hash_mismatch"), (2, "previous_hash_mismatch"),
    ]
    assert len(calls) == 3


def test_missing_verifier_refuses_every_entry():
    entries, _, _ = _entries(4)
    report = verifier.verify_witness_ledger(entries, None)
    assert not report["signature_ok"] and not report["ok"]
    assert report["valid_entries"] == 0
    assert [e["reason"] for e in report["detailed_errors"]] == [
        "verify_signature_unavailable"
    ] * 4


@pytest.mark.parametrize("size", [64, 256])
def test_error_accounting_does_not_rescan_prior_rows(monkeypatch, size):
    entries, verify, calls = _entries(size, tuple(range(size)), multi_error=True)
    original = verifier._make_error
    index_reads = 0

    class CountedError:
        def __init__(self, error):
            self.error = error

        @property
        def index(self):
            nonlocal index_reads
            index_reads += 1
            return self.error.index

        def __getattr__(self, name):
            return getattr(self.error, name)

    def make_error(*args):
        return CountedError(original(*args))

    monkeypatch.setattr(verifier, "_make_error", make_error)
    report = verifier.verify_witness_ledger(entries, verify)
    assert report["invalid_entries"] == size and not report["ok"]
    assert len(report["detailed_errors"]) == 3 * size
    assert len(calls) == size
    # Each error's index is read exactly once by final report serialization.
    # The old all-errors scan performs quadratic extra reads on this corpus.
    assert index_reads == 3 * size
