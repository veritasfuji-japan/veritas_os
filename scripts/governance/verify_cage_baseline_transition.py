"""Offline transition integrity gate; formal activation is deliberately locked.

No network, credentials, or untrusted approval booleans are used. A later
reviewed policy revision must enroll independent trust roots before activation.
"""
from __future__ import annotations

import argparse
import io
import json
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from scripts.governance import verify_cage_phase5_rebaseline as rb

TRANSITION_FILE = "phase5e-baseline-transition-v1.json"
TRANSITION_BLOB = "2f209a4de0f33581aaa1cba7c16eef280bec14ea"
CANDIDATE_BLOB = "4e4851a65abcb43e02531579a411a1cab16c9cb2"
SOURCE = "2dbfd3600273dcbfa9c08f993805a547e01696bb"
REQUIRED = ("verification", "counterexamples", "supplemental_reproduction")
BLOCKED = "BLOCKED_PENDING_VERIFIED_DUAL_APPROVAL"


def load_transition(root=rb.CAGE):
    raw = (root / TRANSITION_FILE).read_bytes()
    rb.require(rb.git_blob(raw) == TRANSITION_BLOB, "transition record changed")
    rb.require(rb.git_blob((root / rb.CANDIDATE_FILE).read_bytes()) == CANDIDATE_BLOB,
               "candidate manifest changed")
    transition = json.loads(raw)
    candidate, old, observation = rb.load_inputs(root)
    validate_transition(transition)
    rb.validate_candidate(candidate, old, observation)
    return transition, candidate, old, observation


def validate_transition(t):
    rb.require(t["format_version"] == "veritas-cage-evidence-baseline-transition/v1"
               and t["status"] == "PROPOSED_BLOCKED_PENDING_TRUST_ROOTS_AND_DUAL_APPROVAL"
               and t["original_5a_missing"] is True
               and t["legacy_gate_satisfied"] is False
               and t["candidate_git_blob"] == CANDIDATE_BLOB
               and t["legacy_manifest_git_blob"] == rb.LEGACY_BLOB
               and t["legacy_custody_git_blob"] == rb.OBSERVATION_BLOB
               and t["validation_merge_sha"] == SOURCE, "transition identity or legacy state changed")
    rb.require(t["approval_policy"] == {
        "scope": "TECHNICAL_REVIEW_BASELINE_ONLY",
        "required_roles": ["VERITAS_MAINTAINER", "CAGE_TECHNICAL_REVIEWER"],
        "trust_roots_enrolled": False, "veritas_public_key": None, "cage_public_key": None,
        "approval_records": [], "approved": False,
    }, "unreviewed approval or trust-root change")
    rb.require(t["nonclaims"] == {
        "phase5e_review_ready": False, "execution_authority": False,
        "production_readiness": False, "endorsement": False,
        "current_live_metadata_verified": False, "immutable_storage": False,
    }, "claim boundary changed")
    rb.require(set(t["artifacts"]) == set(REQUIRED), "supporting evidence inventory changed")


def read_pinned_archive(directory, record, expected_names):
    path = directory / record["filename"]
    rb.require(path.is_file(), "supporting archive missing")
    rb.require(path.stat().st_size == record["size_in_bytes"]
               and path.stat().st_size <= rb.MAX_BYTES, "supporting archive size mismatch")
    data = path.read_bytes()
    rb.require("sha256:" + rb.sha256(data) == record["digest"], "supporting archive digest mismatch")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        entries = z.infolist()
        rb.require(len(entries) == len(expected_names) and set(z.namelist()) == expected_names,
                   "supporting archive inventory mismatch")
        rb.require(sum(e.file_size for e in entries) <= rb.MAX_BYTES, "supporting archive size limit")
        rb.require(z.testzip() is None, "supporting archive CRC mismatch")
        return {n: z.read(n) for n in expected_names}


def check_verification(files, result, candidate, t):
    rb.require(files["source.commit"].decode().strip() == SOURCE, "verification source mismatch")
    saved = json.loads(files["candidate-verification.json"])
    rb.require(saved == result, "saved report differs from fresh offline verification")
    live = json.loads(files["live-metadata-observation.json"])
    rb.require(live["format_version"] == "veritas-cage-candidate-live-observation/v1"
               and live["github_run_id"] == str(t["artifacts"]["verification"]["workflow_run"]["id"])
               and live["github_sha"] == SOURCE
               and live["phase5e_review_ready"] is False
               and live["historical_workflow_sha256"] == candidate["phases"]["5A"]["historical_workflow_sha256"]
               and live["reproduction_workflow_git_blob"] == "47d24c56dcf33290dfd3c021b7d1a64a20692f82",
               "historical live observation identity mismatch")
    rb.require(set(live["observed_metadata"]) == set(rb.PHASES), "live observation inventory mismatch")
    for phase in rb.PHASES:
        expected = candidate["phases"][phase]
        head = expected["workflow_head_sha"] if phase == "5A" else expected["pr_head_sha"]
        rb.verify_metadata(live["observed_metadata"][phase], expected, head)


def check_counterexamples(files):
    rb.require(files["source.commit"].decode().strip() == SOURCE, "counterexample source mismatch")
    root = ET.fromstring(files["cage-rebaseline.xml"])
    cases = list(root.iter("testcase"))
    identities = {(c.get("classname"), c.get("name")) for c in cases}
    rb.require(len(cases) == 36 and len(identities) == 36
               and all(c.get("classname") and c.get("name") for c in cases)
               and all(c.find(tag) is None for c in cases for tag in ("failure", "error", "skipped")),
               "counterexample inventory or result mismatch")


def check_supplemental(directory, record, candidate, t):
    # This new reproduction is corroborative only; never replace the candidate pin.
    a = dict(candidate["phases"]["5A"])
    a.update(artifact_id=record["artifact_id"], artifact_digest=record["digest"],
             archive_size_bytes=record["size_in_bytes"],
             workflow_run_id=record["workflow_run"]["id"],
             workflow_execution_sha=t["validation_merge_sha"], workflow_attempt="1")
    return rb.verify_reproduction(directory / record["filename"], a)


def integrity(directory, t, candidate, old, observation):
    validate_transition(t)
    fresh = rb.verify_candidate(directory, candidate, old, observation)
    rb.require(fresh["candidate_bytes_verified"] is True
               and fresh["phase5e_review_ready"] is False, "candidate evidence incomplete")
    records = t["artifacts"]
    files = read_pinned_archive(directory, records["verification"], {
        "source.commit", "candidate-verification.json", "live-metadata-observation.json",
    })
    check_verification(files, fresh, candidate, t)
    files = read_pinned_archive(directory, records["counterexamples"], {
        "source.commit", "cage-rebaseline.xml",
    })
    check_counterexamples(files)
    supplemental = check_supplemental(directory, records["supplemental_reproduction"], candidate, t)
    rb.require(supplemental["status"] == "REPRODUCED_BYTES_VERIFIED", "supplemental proof mismatch")
    return {
        "format_version": "veritas-cage-transition-gate-result/v1",
        "transition_id": t["transition_id"],
        "integrity_status": "VERIFIED_SEVEN_ARCHIVES",
        "activation_status": BLOCKED,
        "original_5a_recovered": False,
        "legacy_live_gate_satisfied": False,
        "historical_live_observation_verified": True,
        "current_live_metadata_verified": False,
        "dual_approval_verified": False,
        "phase5e_review_ready": False,
        "execution_authority": False,
        "candidate": fresh,
        "counterexample_count": 36,
        "supplemental_reproduction": supplemental,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive-dir", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--check-integrity-only", action="store_true",
                        help="allow exit 0 only for verified archive integrity, not adoption")
    args = parser.parse_args()
    try:
        result = integrity(args.archive_dir, *load_transition())
    except (ValueError, OSError, KeyError, TypeError, RuntimeError, AttributeError,
            zipfile.BadZipFile, ET.ParseError) as exc:
        result = {"integrity_status": "INCOMPLETE_OR_INVALID", "activation_status": BLOCKED,
                  "reason": str(exc), "phase5e_review_ready": False, "execution_authority": False}
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(result["integrity_status"], result["activation_status"])
    return 0 if args.check_integrity_only and result["integrity_status"] == "VERIFIED_SEVEN_ARCHIVES" else 1


if __name__ == "__main__":
    raise SystemExit(main())
