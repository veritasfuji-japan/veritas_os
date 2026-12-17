"""Verify a proposed mixed CAGE evidence baseline, never approve it."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import zipfile
from pathlib import Path

from scripts.governance.verify_cage_phase5_original_custody import (
    MAX_BYTES, PHASES, REPOSITORY, require, sha256, verify_zip,
)

ROOT = Path(__file__).resolve().parents[2]
CAGE = ROOT / "artifacts/cage"
LEGACY_BLOB = "f6e63a3d0ac48f2b054ba60e49240f2abb071ed5"
OBSERVATION_BLOB = "94d5d4a6e6817aa016fe743352d2029f6fc4b2e0"
CANDIDATE_FILE = "phase5e-rebaseline-candidate-v1.json"
REPORT = "phase5a-runtime-report.json"
RUN = "run-manifest.json"
PROVENANCE = "reproduction-provenance.json"


def git_blob(data):
    return hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()


def load_inputs(root=CAGE):
    old_bytes = (root / "phase5e-review-manifest.json").read_bytes()
    obs_bytes = (root / "phase5-custody-observation-2026-12-16.json").read_bytes()
    require(git_blob(old_bytes) == LEGACY_BLOB, "legacy manifest changed")
    require(git_blob(obs_bytes) == OBSERVATION_BLOB, "custody observation changed")
    return (json.loads((root / CANDIDATE_FILE).read_bytes()),
            json.loads(old_bytes), json.loads(obs_bytes))


def verify_metadata(record, expected, head):
    require(record["artifact_id"] == expected["artifact_id"]
            and record["name"] == expected["artifact_name"]
            and record["digest"] == expected["artifact_digest"]
            and record["expired"] is False
            and record["workflow_run"]["id"] == expected["workflow_run_id"]
            and record["workflow_run"]["head_sha"] == head
            and record["workflow_run"]["repository_id"] == 1097218297
            and record["workflow_run"]["head_repository_id"] == 1097218297,
            "artifact metadata mismatch")


def validate_candidate(candidate, old, obs):
    require(candidate["format_version"] == "veritas-cage-phase5e-rebaseline-candidate/v1"
            and candidate["status"] == "PROPOSED_NOT_APPROVED"
            and candidate["repository"] == REPOSITORY, "invalid candidate identity")
    require(candidate["review"] == {"veritas_maintainer_approval": False,
                                   "cage_reviewer_approval": False,
                                   "phase5e_review_ready": False}, "approval promotion")
    legacy = candidate["legacy"]
    require(legacy["manifest_git_blob"] == LEGACY_BLOB
            and legacy["custody_observation_git_blob"] == OBSERVATION_BLOB
            and legacy["original_set_status"] == "INCOMPLETE_ORIGINAL_SET"
            and legacy["phase5a_original_status"] == "ORIGINAL_UNAVAILABLE"
            and legacy["legacy_live_gate_satisfied"] is False, "legacy state changed")
    require(candidate["invariants"] == old["invariants"]
            and candidate["nonclaims"] == old["nonclaims"], "claim boundary changed")
    require(set(candidate["phases"]) == set(PHASES), "phase inventory changed")
    require(obs["repository"] == REPOSITORY
            and obs["reference_manifest_blob"] == LEGACY_BLOB
            and obs["overall_status"] == "INCOMPLETE_ORIGINAL_SET"
            and obs["ready_for_phase5e"] is False, "invalid custody observation")
    a = candidate["phases"]["5A"]
    original = old["phases"]["5A"]
    missing = obs["records"]["5A"]
    require(missing["status"] == "ORIGINAL_UNAVAILABLE"
            and missing["artifact_id"] == original["artifact_id"]
            and missing["workflow_run_id"] == original["workflow_run_id"]
            and missing["expected_digest"] == original["artifact_digest"],
            "original 5A loss record mismatch")
    require(a["evidence_kind"] == "REPRODUCED_EVIDENCE"
            and a["original_artifact_recovered"] is False
            and a["original_artifact_id"] == original["artifact_id"]
            and a["original_workflow_run_id"] == original["workflow_run_id"]
            and a["original_artifact_digest"] == original["artifact_digest"]
            and a["artifact_id"] != original["artifact_id"]
            and a["workflow_run_id"] != original["workflow_run_id"]
            and a["artifact_digest"] != original["artifact_digest"]
            and a["pr_head_sha"] == original["pr_head_sha"]
            and a["cage_sha"] == original["cage_sha"], "reproduction/original identity mismatch")
    require(a["artifact_id"] == 16966087139
            and a["workflow_run_id"] == 49726618492
            and a["artifact_digest"] == "sha256:89b88ac1c3a453882fa41b18ee309f645d795f8b5c9f7b4d6c72cf8f02643170"
            and a["workflow_head_sha"] == "c05d660637516408609bd981f3a105dd1802d6ff"
            and a["workflow_execution_sha"] == "8044e8d836fdd96df721084f8d4a885d33eb010f"
            and a["workflow_attempt"] == "1"
            and a["archive_size_bytes"] == 3385
            and a["historical_workflow_sha256"] == "c14bf109742af8fb4b1dfbd0f8da8388ae711c0cedf2ea903002e61a3b9ae6f6",
            "reproduction frozen identity changed")
    verify_metadata(a["github_metadata_observation"], a, a["workflow_head_sha"])
    for phase in PHASES[1:]:
        expected = old["phases"][phase]
        require(candidate["phases"][phase] == {
            **expected, "evidence_kind": "PRESERVED_ORIGINAL_EVIDENCE",
        }, "preserved original identity changed")
        record = obs["records"][phase]
        require(record["status"] == "ORIGINAL_BYTES_VERIFIED_AND_PRIVATELY_PRESERVED",
                "original custody missing")
        verify_metadata(record, expected, expected["pr_head_sha"])


def verify_reproduction(path, a):
    require(path.is_file(), "reproduction ZIP unavailable")
    require(path.stat().st_size == a["archive_size_bytes"]
            and path.stat().st_size <= MAX_BYTES, "reproduction ZIP size mismatch")
    data = path.read_bytes()
    require("sha256:" + sha256(data) == a["artifact_digest"], "reproduction ZIP SHA-256 mismatch")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
        require(len(entries) == 3 and set(archive.namelist()) == {REPORT, RUN, PROVENANCE},
                "reproduction ZIP inventory mismatch")
        require(sum(e.file_size for e in entries) <= MAX_BYTES, "ZIP size limit")
        require(archive.testzip() is None, "ZIP CRC mismatch")
        report = json.loads(archive.read(REPORT))
        run = json.loads(archive.read(RUN))
        prov = json.loads(archive.read(PROVENANCE))
        require(run["artifact_sha256"] == {REPORT: sha256(archive.read(REPORT))},
                "runtime report hash mismatch")
        require(prov["reproduction_file_sha256"] == {
            n: sha256(archive.read(n)) for n in (REPORT, RUN)
        }, "reproduction inner hash mismatch")
        for item in (run, report, prov):
            require(item["veritas_source_sha"] == a["pr_head_sha"]
                    and item["cage_source_sha"] == a["cage_sha"], "historical source pin mismatch")
        require(run["github"]["repository"] == REPOSITORY
                and run["github"]["run_id"] == str(a["workflow_run_id"])
                and run["github"]["run_attempt"] == a["workflow_attempt"]
                and run["github"]["workflow"] == "CAGE Phase 5A Historical Source Reproduction"
                and prov["new_workflow_run_id"] == str(a["workflow_run_id"])
                and prov["new_run_attempt"] == a["workflow_attempt"]
                and prov["new_workflow_sha"] == a["workflow_execution_sha"]
                and prov["historical_workflow_sha256"] == a["historical_workflow_sha256"],
                "reproduction workflow identity mismatch")
        require(prov["evidence_kind"] == "REPRODUCED_EVIDENCE"
                and prov["original_artifact_id"] == a["original_artifact_id"]
                and prov["original_workflow_run_id"] == a["original_workflow_run_id"]
                and "sha256:" + prov["original_expected_zip_sha256"] == a["original_artifact_digest"],
                "original provenance mismatch")
        for key in ("original_artifact_recovered", "original_artifact_identity_claim",
                    "same_historical_environment_claim", "phase5e_review_ready",
                    "external_business_effect", "production_readiness"):
            require(prov[key] is False, "reproduction claim promotion")
        require(report["real_cage_provider03_client"] is True
                and report["loopback_http"] is True
                and report["mocked_cage_http_client"] is False
                and report["external_effects_executed"] is False
                and report["production_claim"] is False
                and report["google_endorsement_claim"] is False,
                "runtime claim boundary mismatch")
        require(run["known_external_gap"]["cage_validate_malformed_json_fail_closed_proven"] is False,
                "historical gap concealed")
        require(report["negative_runtime_checks"] == {
            "invalid_bearer_fail_closed": True,
            "endpoint_unavailable_fail_closed": True,
            "timeout_fail_closed": True,
        }, "negative runtime check mismatch")
        require([(v["expected_provider03_verdict"], v["cage_validation_result"]["admitted"])
                 for v in report["validations"]] == [
                     ("APPROVED", True), ("ESCALATE", False), ("REJECTED", False),
                 ], "verdict boundary mismatch")
    return {"status": "REPRODUCED_BYTES_VERIFIED", "sha256": sha256(data),
            "artifact_id": a["artifact_id"]}


def verify_candidate(directory, candidate, old, obs):
    validate_candidate(candidate, old, obs)
    results = {}
    for phase in PHASES:
        expected = candidate["phases"][phase]
        try:
            if phase == "5A":
                path = directory / f"CAGE-Phase-5A-REPRODUCED-{expected['artifact_id']}.zip"
                results[phase] = verify_reproduction(path, expected)
            else:
                path = directory / f"CAGE-Phase-{phase}-{expected['artifact_id']}.zip"
                results[phase] = verify_zip(path, phase, expected)
        except (ValueError, OSError, KeyError, TypeError, RuntimeError, zipfile.BadZipFile) as exc:
            results[phase] = {"status": "UNVERIFIED", "reason": str(exc)}
    complete = all(results[p]["status"] == (
        "REPRODUCED_BYTES_VERIFIED" if p == "5A" else "ORIGINAL_BYTES_VERIFIED"
    ) for p in PHASES)
    return {"format_version": "veritas-cage-rebaseline-verification/v1",
            "status": "CANDIDATE_BYTES_VERIFIED_NOT_APPROVED" if complete else "INCOMPLETE_OR_INVALID",
            "candidate_bytes_verified": complete,
            "legacy_original_set_complete": False,
            "legacy_live_gate_satisfied": False,
            "current_live_metadata_verified": False,
            "phase5e_review_ready": False,
            "phases": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive-dir", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    result = verify_candidate(args.archive_dir, *load_inputs())
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(result["status"])
    return 0 if result["candidate_bytes_verified"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
