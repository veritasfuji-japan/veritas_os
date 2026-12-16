"""Tests for the offline transition gate; no approval credentials or real evidence fabricated."""
from copy import deepcopy
import json
import sys
import zipfile

import pytest

from scripts.governance import verify_cage_baseline_transition as tr


def test_frozen_transition_and_candidate():
    transition, candidate, old, observation = tr.load_transition()
    assert transition["original_5a_missing"] is True
    assert candidate["review"]["phase5e_review_ready"] is False
    assert old["phases"]["5A"]["artifact_id"] == 10478654845
    assert observation["ready_for_phase5e"] is False


@pytest.mark.parametrize("fault", ["approval", "trust_roots", "key", "record", "legacy", "recovered", "effect", "review"])
def test_transition_cannot_be_promoted(fault):
    t = deepcopy(tr.load_transition()[0])
    if fault == "approval":
        t["approval_policy"]["approved"] = True
    elif fault == "trust_roots":
        t["approval_policy"]["trust_roots_enrolled"] = True
    elif fault == "key":
        t["approval_policy"]["cage_public_key"] = "untrusted"
    elif fault == "record":
        t["approval_policy"]["approval_records"] = [{"role": "CAGE_TECHNICAL_REVIEWER"}]
    elif fault == "legacy":
        t["legacy_gate_satisfied"] = True
    elif fault == "recovered":
        t["original_5a_missing"] = False
    elif fault == "effect":
        t["nonclaims"]["execution_authority"] = True
    else:
        t["nonclaims"]["phase5e_review_ready"] = True
    with pytest.raises(ValueError):
        tr.validate_transition(t)


@pytest.mark.parametrize("name", [tr.TRANSITION_FILE, tr.rb.CANDIDATE_FILE])
def test_frozen_files_cannot_be_rewritten(tmp_path, name):
    for f in (tr.TRANSITION_FILE, tr.rb.CANDIDATE_FILE,
              "phase5e-review-manifest.json", "phase5-custody-observation-2026-12-16.json"):
        (tmp_path / f).write_bytes((tr.rb.CAGE / f).read_bytes())
    p = tmp_path / name
    p.write_bytes(p.read_bytes() + b" ")
    with pytest.raises(ValueError, match="changed"):
        tr.load_transition(tmp_path)


def test_missing_archive_rejected(tmp_path):
    with pytest.raises(ValueError, match="candidate evidence incomplete"):
        tr.integrity(tmp_path, *tr.load_transition())


@pytest.mark.parametrize("fault", ["digest", "inventory", "duplicate"])
def test_supporting_archive_rejects_fault(tmp_path, fault):
    p = tmp_path / "fixture.zip"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("report.json", "{}")
        if fault == "inventory":
            z.writestr("extra.json", "{}")
        elif fault == "duplicate":
            with pytest.warns(UserWarning, match="Duplicate"):
                z.writestr("report.json", "{}")
    record = {"filename": p.name, "size_in_bytes": p.stat().st_size,
              "digest": "sha256:" + ("0" * 64 if fault == "digest" else tr.rb.sha256(p.read_bytes()))}
    with pytest.raises(ValueError):
        tr.read_pinned_archive(tmp_path, record, {"report.json"})


def junit(fault=None):
    from xml.etree.ElementTree import Element, SubElement, tostring
    root = Element("testsuite")
    count = 35 if fault == "missing" else 36
    for i in range(count):
        c = SubElement(root, "testcase", {"classname": "fixture", "name": str(0 if fault == "duplicate" else i)})
        if fault in ("failure", "error", "skipped") and i == 0:
            SubElement(c, fault)
    return {"source.commit": (tr.SOURCE if fault != "source" else "other").encode(),
            "cage-rebaseline.xml": tostring(root)}


def test_junit_positive_fixture():
    tr.check_counterexamples(junit())


@pytest.mark.parametrize("fault", ["missing", "duplicate", "failure", "error", "skipped", "source"])
def test_junit_rejects_missing_or_failed_trials(fault):
    with pytest.raises(ValueError):
        tr.check_counterexamples(junit(fault))


def test_verified_archive_integrity_never_activates(monkeypatch, tmp_path):
    # Unit-only status propagation: never a real archive verification.
    t, candidate, old, obs = tr.load_transition()
    fresh = {"candidate_bytes_verified": True, "phase5e_review_ready": False}
    monkeypatch.setattr(tr.rb, "verify_candidate", lambda *_: fresh)
    monkeypatch.setattr(tr, "read_pinned_archive", lambda *_: {})
    monkeypatch.setattr(tr, "check_verification", lambda *_: None)
    monkeypatch.setattr(tr, "check_counterexamples", lambda *_: None)
    monkeypatch.setattr(tr, "check_supplemental", lambda *_: {"status": "REPRODUCED_BYTES_VERIFIED"})
    result = tr.integrity(tmp_path, t, candidate, old, obs)
    assert result["integrity_status"] == "VERIFIED_SEVEN_ARCHIVES"
    assert result["activation_status"] == tr.BLOCKED
    for field in ("original_5a_recovered", "legacy_live_gate_satisfied", "current_live_metadata_verified",
                  "dual_approval_verified", "phase5e_review_ready", "execution_authority"):
        assert result[field] is False
    monkeypatch.setattr(tr, "integrity", lambda *_: result)
    report = tmp_path / "report.json"
    args = ["verify", "--archive-dir", str(tmp_path), "--report", str(report)]
    monkeypatch.setattr(sys, "argv", args)
    assert tr.main() == 1
    assert json.loads(report.read_text())["activation_status"] == tr.BLOCKED
    monkeypatch.setattr(sys, "argv", args + ["--check-integrity-only"])
    assert tr.main() == 0
    assert json.loads(report.read_text())["phase5e_review_ready"] is False
