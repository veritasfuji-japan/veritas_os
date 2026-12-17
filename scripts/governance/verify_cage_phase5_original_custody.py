"""Offline integrity check for original CAGE Phase 5 ZIPs.

The pinned Phase 5E manifest is the trust input. This verifier does not
replace the existing live GitHub artifact-record gate or authorize review.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import zipfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "artifacts/cage/phase5e-review-manifest.json"
PHASES = ("5A", "5B", "5C", "5D")
REPOSITORY = "veritasfuji-japan/veritas_os"
MAX_BYTES = 20 * 1024 * 1024


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def verify_zip(path, phase, expected):
    """Read, never extract or modify, original ZIP bytes."""
    require(path.is_file(), "original ZIP unavailable")
    require(path.stat().st_size <= MAX_BYTES, "ZIP exceeds verifier size limit")
    data = path.read_bytes()
    require("sha256:" + sha256(data) == expected["artifact_digest"],
            "original ZIP SHA-256 mismatch")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
        names = [entry.filename for entry in entries]
        require(len(names) == len(set(names)), "duplicate ZIP entry")
        require(sum(entry.file_size for entry in entries) <= MAX_BYTES,
                "uncompressed ZIP exceeds verifier size limit")
        require(all(not entry.is_dir() and not PurePosixPath(entry.filename).is_absolute()
                    and ".." not in PurePosixPath(entry.filename).parts
                    and "\\" not in entry.filename for entry in entries),
                "unsafe ZIP member name")
        require(archive.testzip() is None, "ZIP CRC mismatch")
        manifest = json.loads(archive.read("run-manifest.json"))
        require(manifest["veritas_source_sha"] == expected["pr_head_sha"],
                "VERITAS source pin mismatch")
        require(manifest["cage_source_sha"] == expected["cage_sha"],
                "CAGE source pin mismatch")
        require(manifest["github"]["repository"] == REPOSITORY
                and str(manifest["github"]["run_id"]) == str(expected["workflow_run_id"]),
                "workflow identity mismatch")
        hashes = manifest["artifact_sha256"]
        report_name = f"phase{phase.lower()}-runtime-report.json"
        require(report_name in hashes, "runtime report missing from manifest")
        require(set(names) == set(hashes) | {"run-manifest.json"},
                "unexpected or missing ZIP member")
        require("run-manifest.json" not in hashes, "manifest must not hash itself")
        for name, digest in hashes.items():
            require(isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest),
                    "invalid internal SHA-256")
            require(sha256(archive.read(name)) == digest, "internal file SHA-256 mismatch")
        report = json.loads(archive.read(report_name))
        require(report["veritas_source_sha"] == expected["pr_head_sha"]
                and report["cage_source_sha"] == expected["cage_sha"],
                "runtime report source pin mismatch")
        require(report["external_effects_executed"] is False
                and report["production_claim"] is False,
                "runtime report claim boundary mismatch")
    return {"status": "ORIGINAL_BYTES_VERIFIED", "artifact_id": expected["artifact_id"],
            "workflow_run_id": expected["workflow_run_id"], "sha256": sha256(data),
            "size_bytes": len(data), "internal_hashes": hashes}


def verify_set(directory, manifest):
    require(set(manifest["phases"]) == set(PHASES), "invalid frozen phase inventory")
    results = {}
    for phase in PHASES:
        expected = manifest["phases"][phase]
        path = directory / f"CAGE-Phase-{phase}-{expected['artifact_id']}.zip"
        try:
            results[phase] = verify_zip(path, phase, expected)
        except (ValueError, OSError, KeyError, TypeError, RuntimeError, zipfile.BadZipFile) as exc:
            results[phase] = {"status": "UNVERIFIED", "artifact_id": expected["artifact_id"],
                              "reason": str(exc)}
    complete = all(item["status"] == "ORIGINAL_BYTES_VERIFIED" for item in results.values())
    return {
        "format_version": "veritas-cage-phase5-offline-custody/v1",
        "status": "ORIGINAL_SET_INTEGRITY_VERIFIED" if complete else "INCOMPLETE_OR_INVALID",
        "original_bytes_complete": complete,
        "live_github_artifact_records_verified": False,
        "phase5e_review_ready": False,
        "scope": "offline original-byte integrity only; not a replacement for live metadata verification",
        "phases": results,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive-dir", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    result = verify_set(args.archive_dir, manifest)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(result["status"])
    return 0 if result["original_bytes_complete"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
