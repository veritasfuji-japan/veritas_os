"""Measure actual encrypted lookup work on a bounded synthetic snapshot."""
from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import tempfile
import time
from pathlib import Path

from veritas_os.audit import artifact_linkage as legacy
from veritas_os.audit import pinned_ledger_linkage as pinned
from veritas_os.logging.encryption import encrypt, generate_key
from veritas_os.security.hash import sha256_hex, sha256_of_canonical_json


def measure(size: int, root: Path) -> dict:
    rows = [
        {"request_id": f"fixture-{i}", "sha256": sha256_hex(str(i)), "data": i}
        for i in range(size)
    ]
    raw = b"".join((encrypt(json.dumps(row)) + "\n").encode() for row in rows)
    (root / "trust_log.jsonl").write_bytes(raw)
    entries = [{
        "full_payload_hash": sha256_of_canonical_json(row),
        "artifact_ref": {
            "artifact_ref": f"fixture:{i}",
            "artifact_type": "trustlog_full",
            "artifact_storage_backend": "trustlog_full_ledger",
            "artifact_locator": f"sha256:{row['sha256']}",
            "artifact_hash_algorithm": "sha256_canonical_json",
        },
    } for i, row in enumerate(rows)]
    pin = sha256_hex(raw)
    old_root, old_decrypt, new_decrypt = legacy.LOG_DIR, legacy.decrypt, pinned.decrypt
    timings = {"legacy": [], "pinned": []}
    counts = {"legacy": [], "pinned": []}
    try:
        legacy.LOG_DIR = root
        for _ in range(3):
            count = 0

            def old_counted(token):
                nonlocal count
                count += 1
                return old_decrypt(token)

            legacy.decrypt = old_counted
            start = time.perf_counter()
            old_results = [legacy.verify_entry_artifact_linkage(e) for e in entries]
            timings["legacy"].append(time.perf_counter() - start)
            counts["legacy"].append(count)
            count = 0

            def new_counted(token):
                nonlocal count
                count += 1
                return new_decrypt(token)

            pinned.decrypt = new_counted
            start = time.perf_counter()
            new_report = pinned.verify_pinned_ledger_linkages(
                entries, encrypted_snapshot=raw, expected_snapshot_sha256=pin,
            )
            timings["pinned"].append(time.perf_counter() - start)
            counts["pinned"].append(count)
            assert new_report["results"] == [
                {"index": i, "linkage_ok": result.ok, "reason": result.reason}
                for i, result in enumerate(old_results)
            ]
            assert new_report["linkage_ok"]
            assert not new_report["execution_authority"]
    finally:
        legacy.LOG_DIR, legacy.decrypt, pinned.decrypt = old_root, old_decrypt, new_decrypt
    assert counts["legacy"] == [size * (size + 1) // 2] * 3
    assert counts["pinned"] == [size] * 3
    medians = {mode: statistics.median(values) for mode, values in timings.items()}
    return {
        "entries": size, "snapshot_sha256": pin, "snapshot_bytes": len(raw),
        "all_linkage_results_equal": True,
        "decrypt_calls": counts, "seconds": timings, "median_seconds": medians,
        "observed_speed_ratio": medians["legacy"] / medians["pinned"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    os.environ["VERITAS_ENCRYPTION_KEY_PROVIDER"] = "env"
    os.environ["VERITAS_ENCRYPTION_KEY"] = generate_key()
    with tempfile.TemporaryDirectory() as root:
        measurements = [measure(size, Path(root)) for size in (64, 128, 256)]
    args.output.write_text(json.dumps({
        "source_commit": args.source_commit,
        "python": platform.python_version(),
        "scope": "synthetic pinned encrypted linkage only, no live verification",
        "measurements": measurements,
        "execution_authority": False,
    }, indent=2) + "\n")


if __name__ == "__main__":
    main()
