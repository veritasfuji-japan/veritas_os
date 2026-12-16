"""Candidate integrity tests; generated ZIPs are synthetic, not CAGE proof."""
from copy import deepcopy
import json
import zipfile

import pytest

from scripts.governance import verify_cage_phase5_rebaseline as rb


def test_frozen_candidate_metadata_and_legacy_inputs():
    rb.validate_candidate(*rb.load_inputs())


@pytest.mark.parametrize("fault", [
    "approved", "legacy_ready", "original_recovered", "replace_original_digest",
    "replace_reproduction_digest", "replace_reproduction_workflow",
    "replace_preserved_original", "change_invariant", "metadata_head", "metadata_expired",
])
def test_rebaseline_rejects_identity_and_authority_mutations(fault):
    candidate, old, obs = rb.load_inputs()
    candidate = deepcopy(candidate)
    a = candidate["phases"]["5A"]
    if fault == "approved":
        candidate["review"]["cage_reviewer_approval"] = True
    elif fault == "legacy_ready":
        candidate["legacy"]["legacy_live_gate_satisfied"] = True
    elif fault == "original_recovered":
        a["original_artifact_recovered"] = True
    elif fault == "replace_original_digest":
        a["original_artifact_digest"] = a["artifact_digest"]
    elif fault == "replace_reproduction_digest":
        a["artifact_digest"] = "sha256:" + "0" * 64
    elif fault == "replace_reproduction_workflow":
        a["workflow_execution_sha"] = "0" * 40
    elif fault == "replace_preserved_original":
        candidate["phases"]["5B"]["artifact_id"] = a["artifact_id"]
    elif fault == "change_invariant":
        candidate["invariants"]["admission_is_not_execution_authority"] = False
    elif fault == "metadata_head":
        a["github_metadata_observation"]["workflow_run"]["head_sha"] = a["pr_head_sha"]
    elif fault == "metadata_expired":
        a["github_metadata_observation"]["expired"] = True
    with pytest.raises(ValueError):
        rb.validate_candidate(candidate, old, obs)


@pytest.mark.parametrize("filename", [
    "phase5e-review-manifest.json", "phase5-custody-observation-2026-12-16.json",
])
def test_legacy_inputs_cannot_be_rewritten(tmp_path, filename):
    for name in ("phase5e-review-manifest.json",
                 "phase5-custody-observation-2026-12-16.json", rb.CANDIDATE_FILE):
        (tmp_path / name).write_bytes((rb.CAGE / name).read_bytes())
    target = tmp_path / filename
    target.write_bytes(target.read_bytes() + b" ")
    with pytest.raises(ValueError, match="changed"):
        rb.load_inputs(tmp_path)


def make_reproduction(tmp_path, fault=None):
    a = deepcopy(rb.load_inputs()[0]["phases"]["5A"])
    pins = {"veritas_source_sha": a["pr_head_sha"], "cage_source_sha": a["cage_sha"]}
    report = {**pins, "real_cage_provider03_client": True, "loopback_http": True,
              "mocked_cage_http_client": False, "external_effects_executed": False,
              "production_claim": False, "google_endorsement_claim": False,
              "negative_runtime_checks": {"invalid_bearer_fail_closed": True,
                                          "endpoint_unavailable_fail_closed": True,
                                          "timeout_fail_closed": fault != "timeout"},
              "validations": [
                  {"expected_provider03_verdict": v, "cage_validation_result": {"admitted": admit}}
                  for v, admit in (("APPROVED", True), ("ESCALATE", fault == "escalate"), ("REJECTED", False))
              ]}
    report_bytes = json.dumps(report).encode()
    run = {**pins, "artifact_sha256": {rb.REPORT: rb.sha256(report_bytes)},
           "github": {"repository": rb.REPOSITORY, "run_id": str(a["workflow_run_id"]),
                      "run_attempt": a["workflow_attempt"],
                      "workflow": "CAGE Phase 5A Historical Source Reproduction"},
           "known_external_gap": {"cage_validate_malformed_json_fail_closed_proven": fault == "gap"}}
    run_bytes = json.dumps(run).encode()
    prov = {**pins, "evidence_kind": "REPRODUCED_EVIDENCE",
            "new_workflow_run_id": str(a["workflow_run_id"]),
            "new_run_attempt": a["workflow_attempt"],
            "new_workflow_sha": a["workflow_execution_sha"],
            "historical_workflow_sha256": a["historical_workflow_sha256"],
            "original_artifact_id": a["original_artifact_id"],
            "original_workflow_run_id": a["original_workflow_run_id"],
            "original_expected_zip_sha256": a["original_artifact_digest"].split(":")[1],
            "original_artifact_recovered": fault == "recovered",
            "original_artifact_identity_claim": False, "same_historical_environment_claim": False,
            "phase5e_review_ready": False, "external_business_effect": False,
            "production_readiness": False,
            "reproduction_file_sha256": {rb.REPORT: rb.sha256(report_bytes),
                                         rb.RUN: rb.sha256(run_bytes)}}
    if fault == "inner":
        prov["reproduction_file_sha256"][rb.RUN] = "0" * 64
    if fault == "run":
        prov["new_workflow_run_id"] = "1"
    path = tmp_path / "reproduced-fixture.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(rb.REPORT, report_bytes)
        archive.writestr(rb.RUN, run_bytes)
        archive.writestr(rb.PROVENANCE, json.dumps(prov))
        if fault == "extra":
            archive.writestr("extra.json", "{}")
    # Intentionally adjust outer fixture digest to exercise deeper checks.
    # This fixture cannot pass validate_candidate's frozen real digest.
    a["archive_size_bytes"] = path.stat().st_size
    a["artifact_digest"] = "sha256:" + rb.sha256(path.read_bytes())
    return path, a


def test_reproduction_structure_fixture(tmp_path):
    path, a = make_reproduction(tmp_path)
    assert rb.verify_reproduction(path, a)["status"] == "REPRODUCED_BYTES_VERIFIED"


@pytest.mark.parametrize("fault,reason", [
    ("inner", "inner hash mismatch"), ("run", "workflow identity mismatch"),
    ("extra", "inventory mismatch"), ("recovered", "claim promotion"),
    ("timeout", "negative runtime check mismatch"), ("escalate", "verdict boundary mismatch"),
    ("gap", "historical gap concealed"),
])
def test_reproduction_rejects_deeper_faults(tmp_path, fault, reason):
    path, a = make_reproduction(tmp_path, fault)
    with pytest.raises(ValueError, match=reason):
        rb.verify_reproduction(path, a)


def test_reproduction_rejects_tampered_bytes(tmp_path):
    path, a = make_reproduction(tmp_path)
    data = bytearray(path.read_bytes())
    data[10] ^= 1
    path.write_bytes(data)
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        rb.verify_reproduction(path, a)


def test_missing_private_archives_never_pass(tmp_path):
    result = rb.verify_candidate(tmp_path, *rb.load_inputs())
    assert result["status"] == "INCOMPLETE_OR_INVALID"
    assert result["candidate_bytes_verified"] is False
    assert result["phase5e_review_ready"] is False
    assert all(v["status"] == "UNVERIFIED" for v in result["phases"].values())


def test_verified_candidate_never_promotes_legacy_or_approval(tmp_path, monkeypatch):
    # Unit-only status propagation. Real ZIP validation is a separate proof.
    monkeypatch.setattr(rb, "verify_reproduction", lambda *_: {"status": "REPRODUCED_BYTES_VERIFIED"})
    monkeypatch.setattr(rb, "verify_zip", lambda *_: {"status": "ORIGINAL_BYTES_VERIFIED"})
    result = rb.verify_candidate(tmp_path, *rb.load_inputs())
    assert result["status"] == "CANDIDATE_BYTES_VERIFIED_NOT_APPROVED"
    assert result["candidate_bytes_verified"] is True
    assert result["legacy_original_set_complete"] is False
    assert result["legacy_live_gate_satisfied"] is False
    assert result["current_live_metadata_verified"] is False
    assert result["phase5e_review_ready"] is False
