"""Audit restored private bytes without consulting or satisfying a live gate."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import stat
import tempfile
import zipfile
from pathlib import Path

from scripts.governance import verify_cage_baseline_transition as tr

VERIFIED = "PINNED_BYTES_VERIFIED"
INCOMPLETE = "INCOMPLETE_OR_INVALID"


def pinned_inventory(transition, candidate, observation):
    result = {}
    for phase, record in candidate["phases"].items():
        aid = record["artifact_id"]
        filename = (f"CAGE-Phase-5A-REPRODUCED-{aid}.zip" if phase == "5A"
                    else f"CAGE-Phase-{phase}-{aid}.zip")
        result[filename] = {
            "artifact_id": aid, "digest": record["artifact_digest"],
            "size": (record["archive_size_bytes"] if phase == "5A"
                     else observation["records"][phase]["size_in_bytes"]),
            "kind": record["evidence_kind"],
        }
    for role, record in transition["artifacts"].items():
        result[record["filename"]] = {
            "artifact_id": record["artifact_id"], "digest": record["digest"],
            "size": record["size_in_bytes"], "kind": role,
        }
    tr.rb.require(len(result) == 7 and len({r["artifact_id"] for r in result.values()}) == 7,
                  "invalid pinned inventory")
    return result


def read_and_stage(path, pin, staged):
    # Read the actual file once and verify the same bytes used by the semantic
    # verifier. Do not follow a symlink or read a FIFO/device as an archive.
    result = {"artifact_id": pin["artifact_id"], "kind": pin["kind"],
              "expected_sha256": pin["digest"], "expected_size": pin["size"]}
    try:
        if path.is_symlink():
            return {**result, "status": "UNSAFE_FILE_TYPE"}
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_NONBLOCK", 0))
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                return {**result, "status": "UNSAFE_FILE_TYPE"}
            if info.st_size > tr.rb.MAX_BYTES:
                return {**result, "status": "SIZE_LIMIT_EXCEEDED"}
            with os.fdopen(fd, "rb", closefd=False) as stream:
                data = stream.read(tr.rb.MAX_BYTES + 1)
        finally:
            os.close(fd)
    except FileNotFoundError:
        return {**result, "status": "MISSING_PRIVATE_COPY"}
    except OSError:
        return {**result, "status": "PRIVATE_READ_ERROR"}
    if len(data) > tr.rb.MAX_BYTES:
        return {**result, "status": "SIZE_LIMIT_EXCEEDED"}
    digest = "sha256:" + hashlib.sha256(data).hexdigest()
    result.update(actual_size=len(data), actual_sha256=digest)
    if len(data) != pin["size"]:
        return {**result, "status": "SIZE_MISMATCH"}
    if digest != pin["digest"]:
        return {**result, "status": "SHA256_MISMATCH"}
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if sum(entry.file_size for entry in archive.infolist()) > tr.rb.MAX_BYTES:
                return {**result, "status": "SIZE_LIMIT_EXCEEDED"}
            if archive.testzip() is not None:
                return {**result, "status": "ZIP_INVALID"}
    except (OSError, ValueError, RuntimeError, NotImplementedError, zipfile.BadZipFile):
        return {**result, "status": "ZIP_INVALID"}
    staged.write_bytes(data)
    return {**result, "status": VERIFIED}


def audit(directory):
    report = {
        "format_version": "veritas-cage-private-custody-audit/v1",
        "scope": "RESTORED_PRIVATE_BYTES_ONLY",
        "integrity_status": INCOMPLETE,
        "activation_status": tr.BLOCKED,
        "current_live_metadata_verified": False,
        "legacy_live_gate_satisfied": False,
        "original_5a_recovered": False,
        "dual_approval_verified": False,
        "phase5e_review_ready": False,
        "execution_authority": False,
        "archives": {},
        "semantic_verification": "NOT_RUN",
    }
    try:
        inputs = tr.load_transition()
        transition, candidate, _, observation = inputs
        pins = pinned_inventory(transition, candidate, observation)
        report["transition_id"] = transition["transition_id"]
        report["transition_git_blob"] = tr.TRANSITION_BLOB
        report["candidate_git_blob"] = tr.CANDIDATE_BLOB
        report["legacy_manifest_git_blob"] = tr.rb.LEGACY_BLOB
        with tempfile.TemporaryDirectory(prefix="cage-custody-") as tmp:
            staged = Path(tmp)
            for name, pin in pins.items():
                report["archives"][name] = read_and_stage(directory / name, pin, staged / name)
            if not all(x["status"] == VERIFIED for x in report["archives"].values()):
                return report
            full = tr.integrity(staged, *inputs)
            required_false = ("current_live_metadata_verified", "legacy_live_gate_satisfied",
                              "original_5a_recovered", "dual_approval_verified",
                              "phase5e_review_ready", "execution_authority")
            tr.rb.require(full["integrity_status"] == "VERIFIED_SEVEN_ARCHIVES"
                          and full["activation_status"] == tr.BLOCKED
                          and all(full.get(k) is False for k in required_false),
                          "semantic verification or claim boundary failed")
            report["semantic_verification"] = "PASSED"
            report["integrity_status"] = "VERIFIED_SEVEN_ARCHIVES"
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, AttributeError,
            zipfile.BadZipFile, tr.ET.ParseError) as exc:
        report["semantic_verification"] = "FAILED"
        report["error_type"] = type(exc).__name__
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive-dir", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    directory = args.archive_dir.resolve()
    output = args.report.resolve()
    if output == directory or directory in output.parents:
        parser.error("report must be outside the archive directory")
    result = audit(directory)
    output.parent.mkdir(parents=True, exist_ok=True)
    # Never overwrite an existing receipt or preserved file.
    with output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2, sort_keys=True)
        stream.write("\n")
    print(result["integrity_status"], result["activation_status"])
    return 0 if result["integrity_status"] == "VERIFIED_SEVEN_ARCHIVES" else 1


if __name__ == "__main__":
    raise SystemExit(main())
