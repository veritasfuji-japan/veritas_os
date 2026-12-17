"""Offline custody and live observation counterexamples; synthetic ZIPs are not proof."""
from copy import deepcopy
import hashlib
import json
import sys
import zipfile

import pytest

from scripts.governance import verify_cage_phase5_custody_audit as audit
from scripts.governance import observe_cage_phase5_live_availability as live


def test_exact_inventory():
    t, candidate, _, obs = audit.tr.load_transition()
    pins = audit.pinned_inventory(t, candidate, obs)
    assert {r["artifact_id"] for r in pins.values()} == {
        16966087139, 10536845406, 10540642551, 10580168941,
        16969290912, 16969505342, 16969550159,
    }
    assert 10478654845 not in {r["artifact_id"] for r in pins.values()}
    assert len(live.expected_records()) == 8


def fixture(tmp_path):
    path = tmp_path / "archive.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("fixture.json", "{}")
    data = path.read_bytes()
    return path, {"artifact_id": 1, "kind": "SYNTHETIC",
                  "digest": "sha256:" + hashlib.sha256(data).hexdigest(), "size": len(data)}


@pytest.mark.parametrize("fault,expected", [
    ("none", audit.VERIFIED), ("missing", "MISSING_PRIVATE_COPY"),
    ("size", "SIZE_MISMATCH"), ("tamper", "SHA256_MISMATCH"),
    ("symlink", "UNSAFE_FILE_TYPE"), ("directory", "UNSAFE_FILE_TYPE"),
    ("invalid_zip", "ZIP_INVALID"), ("limit", "SIZE_LIMIT_EXCEEDED"),
])
def test_restored_file_classification(tmp_path, fault, expected, monkeypatch):
    path, pin = fixture(tmp_path)
    if fault == "missing":
        path.unlink()
    elif fault == "size":
        path.write_bytes(path.read_bytes() + b"x")
    elif fault == "tamper":
        data = bytearray(path.read_bytes())
        data[0] ^= 1
        path.write_bytes(data)
    elif fault == "symlink":
        target = tmp_path / "other.zip"
        path.rename(target)
        path.symlink_to(target)
    elif fault == "directory":
        path.unlink()
        path.mkdir()
    elif fault == "invalid_zip":
        data = b"not a zip"
        path.write_bytes(data)
        pin.update(size=len(data), digest="sha256:" + hashlib.sha256(data).hexdigest())
    elif fault == "limit":
        monkeypatch.setattr(audit.tr.rb, "MAX_BYTES", 1)
    staged = tmp_path / "staged.zip"
    result = audit.read_and_stage(path, pin, staged)
    assert result["status"] == expected
    assert staged.exists() == (expected == audit.VERIFIED)
    if staged.exists():
        assert staged.read_bytes() == path.read_bytes()


def test_missing_set_has_no_live_or_authority_claim(tmp_path):
    result = audit.audit(tmp_path)
    assert result["integrity_status"] == audit.INCOMPLETE
    assert result["semantic_verification"] == "NOT_RUN"
    assert len(result["archives"]) == 7
    assert all(x["status"] == "MISSING_PRIVATE_COPY" for x in result["archives"].values())
    assert result["activation_status"] == audit.tr.BLOCKED
    assert all(result[key] is False for key in ("current_live_metadata_verified",
        "legacy_live_gate_satisfied", "original_5a_recovered", "dual_approval_verified",
        "phase5e_review_ready", "execution_authority"))


@pytest.mark.parametrize("fault", ["semantic", "approval", "live", "effect", "missing_field"])
def test_outer_success_cannot_promote_claims(tmp_path, monkeypatch, fault):
    monkeypatch.setattr(audit, "read_and_stage", lambda *_: {"status": audit.VERIFIED})
    full = {"integrity_status": "VERIFIED_SEVEN_ARCHIVES", "activation_status": audit.tr.BLOCKED,
            **dict.fromkeys(("current_live_metadata_verified", "legacy_live_gate_satisfied",
                "original_5a_recovered", "dual_approval_verified", "phase5e_review_ready",
                "execution_authority"), False)}
    if fault == "semantic":
        full["integrity_status"] = audit.INCOMPLETE
    elif fault == "approval":
        full["activation_status"] = "APPROVED"
    elif fault == "live":
        full["current_live_metadata_verified"] = True
    elif fault == "effect":
        full["execution_authority"] = True
    else:
        del full["dual_approval_verified"]
    monkeypatch.setattr(audit.tr, "integrity", lambda *_: full)
    result = audit.audit(tmp_path)
    assert result["integrity_status"] == audit.INCOMPLETE
    assert result["semantic_verification"] == "FAILED"
    assert result["activation_status"] == audit.tr.BLOCKED


def test_semantic_success_still_blocked(tmp_path, monkeypatch):
    # Status propagation only; actual pinned archives are not fabricated.
    monkeypatch.setattr(audit, "read_and_stage", lambda *_: {"status": audit.VERIFIED})
    full = {"integrity_status": "VERIFIED_SEVEN_ARCHIVES", "activation_status": audit.tr.BLOCKED,
            **dict.fromkeys(("current_live_metadata_verified", "legacy_live_gate_satisfied",
                "original_5a_recovered", "dual_approval_verified", "phase5e_review_ready",
                "execution_authority"), False)}
    monkeypatch.setattr(audit.tr, "integrity", lambda *_: full)
    result = audit.audit(tmp_path)
    assert result["integrity_status"] == "VERIFIED_SEVEN_ARCHIVES"
    assert result["semantic_verification"] == "PASSED"
    assert result["activation_status"] == audit.tr.BLOCKED


def test_receipt_cannot_overwrite_private_archive(tmp_path, monkeypatch):
    path, _ = fixture(tmp_path)
    data = path.read_bytes()
    monkeypatch.setattr(sys, "argv", ["audit", "--archive-dir", str(tmp_path), "--report", str(path)])
    with pytest.raises(SystemExit):
        audit.main()
    assert path.read_bytes() == data


def test_existing_receipt_cannot_be_overwritten(tmp_path, monkeypatch):
    directory = tmp_path / "archives"
    directory.mkdir()
    receipt = tmp_path / "existing.json"
    receipt.write_text("old")
    monkeypatch.setattr(sys, "argv", ["audit", "--archive-dir", str(directory), "--report", str(receipt)])
    with pytest.raises(FileExistsError):
        audit.main()
    assert receipt.read_text() == "old"


@pytest.mark.parametrize("status,fault,expected", [
    (200, None, live.AVAILABLE), (404, None, "HTTP_404_UNAVAILABLE"),
    (410, None, "HTTP_410_GONE"), (403, None, "HTTP_ERROR"),
    (503, None, "HTTP_ERROR"), (None, None, "TRANSPORT_ERROR"),
    (200, "expired", "EXPIRED_METADATA"), (200, "digest", "METADATA_MISMATCH"),
    (200, "head", "METADATA_MISMATCH"), (200, "size", "METADATA_MISMATCH"),
    (200, "missing_expiry", "INVALID_METADATA"), (200, "bad_json", "INVALID_METADATA"),
])
def test_live_metadata_classification(status, fault, expected):
    pin = live.expected_records()["5B"]
    actual = {**deepcopy(pin), "expired": False}
    if fault == "expired":
        actual["expired"] = True
    elif fault == "digest":
        actual["digest"] = "wrong"
    elif fault == "head":
        actual["workflow_run"]["head_sha"] = "wrong"
    elif fault == "size":
        actual["size_in_bytes"] += 1
    elif fault == "missing_expiry":
        del actual["expired"]
    elif fault == "bad_json":
        actual = None
    assert live.classify(status, actual, pin) == expected


def test_live_observation_continues_after_missing_and_never_claims_custody():
    records = live.expected_records()
    by_id = {v["id"]: v for v in records.values()}
    seen = []
    def fetch(aid):
        seen.append(aid)
        if aid in (10478654845, 10536845406):
            return 404, None
        return 200, {**by_id[aid], "expired": False}
    result = live.observe(records, fetch)
    assert len(seen) == 8
    assert result["artifacts"]["5B"]["status"] == "HTTP_404_UNAVAILABLE"
    assert result["artifacts"]["5C"]["status"] == live.AVAILABLE
    assert result["candidate_metadata_available"] is False
    assert result["private_custody_verified"] is False
    assert result["legacy_live_gate_satisfied"] is False
    assert result["phase5e_review_ready"] is False
    assert result["execution_authority"] is False
    assert result["activation_status"] == audit.tr.BLOCKED
