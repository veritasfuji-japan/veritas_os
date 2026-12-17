"""Counterexamples for offline original custody; fixtures are not real CAGE evidence."""
import hashlib
import json
import zipfile

import pytest

from scripts.governance.verify_cage_phase5_original_custody import (
    PHASES, REPOSITORY, verify_set, verify_zip,
)


def make_zip(tmp_path, phase="5A", *, fault=None):
    expected = {
        "artifact_id": 100 + PHASES.index(phase),
        "workflow_run_id": 123,
        "pr_head_sha": "a" * 40,
        "cage_sha": "b" * 40,
    }
    path = tmp_path / f"CAGE-Phase-{phase}-{expected['artifact_id']}.zip"
    name = f"phase{phase.lower()}-runtime-report.json"
    report = json.dumps({
        "veritas_source_sha": expected["pr_head_sha"],
        "cage_source_sha": expected["cage_sha"],
        "external_effects_executed": fault == "effect",
        "production_claim": False,
    }).encode()
    manifest = {
        "veritas_source_sha": "c" * 40 if fault == "source" else expected["pr_head_sha"],
        "cage_source_sha": expected["cage_sha"],
        "github": {"repository": REPOSITORY, "run_id": "999" if fault == "run" else "123"},
        "artifact_sha256": {name: "0" * 64 if fault == "inner" else hashlib.sha256(report).hexdigest()},
    }
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(name, report)
        archive.writestr("run-manifest.json", json.dumps(manifest))
        if fault == "extra":
            archive.writestr("unlisted.json", "{}")
    expected["artifact_digest"] = "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
    return path, expected


@pytest.mark.parametrize("fault,reason", [
    ("source", "source pin mismatch"),
    ("run", "workflow identity mismatch"),
    ("inner", "internal file SHA-256 mismatch"),
    ("extra", "unexpected or missing ZIP member"),
    ("effect", "claim boundary mismatch"),
])
def test_rejects_inconsistent_archive_even_with_matching_outer_digest(tmp_path, fault, reason):
    path, expected = make_zip(tmp_path, fault=fault)
    with pytest.raises(ValueError, match=reason):
        verify_zip(path, "5A", expected)


def test_rejects_changed_original_bytes(tmp_path):
    path, expected = make_zip(tmp_path)
    path.write_bytes(path.read_bytes() + b"changed")
    with pytest.raises(ValueError, match="original ZIP SHA-256 mismatch"):
        verify_zip(path, "5A", expected)


def test_missing_original_keeps_set_incomplete(tmp_path):
    manifest = {"phases": {phase: make_zip(tmp_path, phase)[1] for phase in PHASES}}
    (tmp_path / "CAGE-Phase-5A-100.zip").unlink()
    result = verify_set(tmp_path, manifest)
    assert result["status"] == "INCOMPLETE_OR_INVALID"
    assert result["original_bytes_complete"] is False
    assert result["phases"]["5A"]["status"] == "UNVERIFIED"
    assert all(result["phases"][phase]["status"] == "ORIGINAL_BYTES_VERIFIED" for phase in PHASES[1:])
    assert result["phase5e_review_ready"] is False


def test_complete_offline_set_does_not_claim_live_metadata_or_review_readiness(tmp_path):
    manifest = {"phases": {phase: make_zip(tmp_path, phase)[1] for phase in PHASES}}
    result = verify_set(tmp_path, manifest)
    assert result["original_bytes_complete"] is True
    assert result["live_github_artifact_records_verified"] is False
    assert result["phase5e_review_ready"] is False
