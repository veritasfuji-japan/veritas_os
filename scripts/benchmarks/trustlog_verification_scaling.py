"""Compare witness accounting on identical synthetic, real-signature inputs.

Run with PYTHONPATH set to the checkout under measurement, from its root.
The fixture uses an ephemeral Ed25519 key; no production material is used.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import platform
import statistics
import time
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from veritas_os.audit import trustlog_verify as verifier
from veritas_os.security.hash import sha256_hex, sha256_of_canonical_json

SIZES = (256, 1024, 4096)
REPEATS = 3


def generate_fixture(path: Path) -> None:
    key = Ed25519PrivateKey.generate()
    public = key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw,
    )
    cases = {}
    for scenario in ("valid", "invalid"):
        rows = []
        previous = None
        for index in range(max(SIZES)):
            payload = {"request_id": f"synthetic-{index}", "decision": "allow"}
            digest = sha256_of_canonical_json(payload)
            signature = base64.urlsafe_b64encode(key.sign(digest.encode())).decode()
            row = {
                "decision_payload": payload,
                "payload_hash": digest,
                "signature": signature,
                "previous_hash": previous,
            }
            if scenario == "invalid":
                payload["decision"] = "tampered"
                row["signature"] = base64.urlsafe_b64encode(bytes(64)).decode()
                row["mirror_receipt"] = "malformed"
            previous = sha256_of_canonical_json(row)
            rows.append(row)
        cases[scenario] = rows
    path.write_text(json.dumps({"public_key": public.hex(), "cases": cases}))


def run_fixture(path: Path, output: Path, source_commit: str) -> None:
    expected_path = Path.cwd() / "veritas_os/audit/trustlog_verify.py"
    actual_path = Path(verifier.__file__).resolve()
    if actual_path != expected_path.resolve():
        raise RuntimeError("verifier imported from wrong checkout")
    raw = path.read_bytes()
    fixture = json.loads(raw)
    public = Ed25519PublicKey.from_public_bytes(bytes.fromhex(fixture["public_key"]))
    for name in (
        "VERITAS_TRUSTLOG_VERIFY_MIRROR_REMOTE",
        "VERITAS_TRUSTLOG_VERIFY_MIRROR_S3_STRICT",
        "VERITAS_TRUSTLOG_VERIFY_MIRROR_S3_REQUIRE_LEGAL_HOLD",
    ):
        os.environ[name] = "0"
    measurements = []
    for scenario, rows in fixture["cases"].items():
        for size in SIZES:
            timings = []
            report_hashes = []
            for _ in range(REPEATS):
                calls = 0

                def verify(row):
                    nonlocal calls
                    calls += 1
                    try:
                        public.verify(
                            base64.urlsafe_b64decode(row["signature"]),
                            row["payload_hash"].encode(),
                        )
                    except InvalidSignature:
                        return False
                    return True

                started = time.perf_counter()
                result = verifier.verify_witness_ledger(rows[:size], verify)
                timings.append(time.perf_counter() - started)
                valid = size if scenario == "valid" else 0
                if (
                    calls != size
                    or result["total_entries"] != size
                    or result["valid_entries"] != valid
                    or result["invalid_entries"] != size - valid
                    or result["ok"] != (scenario == "valid")
                    or not result["chain_ok"]
                    or len(result["detailed_errors"]) != 3 * (size - valid)
                ):
                    raise RuntimeError("verification semantics diverged")
                report_hashes.append(sha256_of_canonical_json(result))
            if len(set(report_hashes)) != 1:
                raise RuntimeError("nondeterministic verification report")
            measurements.append({
                "scenario": scenario, "entries": size,
                "signature_calls_per_run": size,
                "report_sha256": report_hashes[0],
                "seconds": timings,
                "median_seconds": statistics.median(timings),
                "entries_per_second": size / statistics.median(timings),
            })
    output.write_text(json.dumps({
        "source_commit": source_commit,
        "verifier_sha256": sha256_hex(actual_path.read_bytes()),
        "fixture_sha256": sha256_hex(raw),
        "python": platform.python_version(),
        "scope": "synthetic legacy witness rows; real Ed25519; no artifact lookup or remote mirror",
        "measurements": measurements,
    }, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", type=Path, required=True)
    parser.add_argument("--generate", action="store_true")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--source-commit")
    args = parser.parse_args()
    if args.generate:
        generate_fixture(args.fixture)
    else:
        if args.output is None or args.source_commit is None:
            parser.error("--output and --source-commit are required")
        run_fixture(args.fixture, args.output, args.source_commit)


if __name__ == "__main__":
    main()
