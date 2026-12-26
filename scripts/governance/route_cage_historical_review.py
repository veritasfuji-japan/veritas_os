"""Route the immutable Phase 5E historical audit separately from product CI.

This policy does not grant review readiness or alter repository protection.
Unknown paths, invalid input and audit-related changes never receive a
product-only exemption. Phase 5A-D runtime workflows are independent.
"""
from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[2]
ANCHOR = "9b03feb46010220db5c7cbd2714ee83a332ab4e7"
LEGACY = ".github/workflows/veritas-cage-phase5e.yml"
FROZEN = (
    "artifacts/cage/phase5e-review-manifest.json",
    "docs/en/validation/veritas-cage-phase5e-review-packet.md",
    "tests/governance/test_cage_phase5e_review_packet.py",
)
OLD_TRIGGER = """on:
  push:
    branches: [main]
  pull_request:
    branches: [main]
  workflow_dispatch:
"""
NEW_TRIGGER = """on:
  workflow_dispatch:
  workflow_call:
  schedule:
    - cron: '17 3 * * 1'
"""
# Narrow product allowlist. Unknown paths remain audit-scoped; no blanket
# ignore of shared workflow/dependency/config or governance proof files.
PRODUCT_EXACT = frozenset({
    ".github/workflows/main.yml",
    ".github/workflows/production-validation.yml",
    "openapi.yaml",
    # Reviewed product architecture proposal only; not an architecture prefix.
    "docs/en/architecture/required-control-evidence-commitment-v1.md",
    # Reviewed bounded product-source inventory; not CAGE evidence or policy.
    "scripts/governance/audit_rcec_route_inventory.py",
    "artifacts/rcec/route-inventory-baseline-v1.json",
    "docs/en/validation/bind-coverage-evidence.latest.json",
    "docs/en/validation/bind-coverage-evidence.latest.md",
})
# One reviewed RCEC-06C3B offline rehearsal revision (#2755). Unlike
# PRODUCT_EXACT, this exception is content-bound and never path-only.
# The two ETR script dependencies must also remain at the reviewed blobs.
_RCEC_ISSUER_PATH = "scripts/validation/rcec_current_issuer.py"
_RCEC_ISSUER_REVIEWED_BLOBS = {
    _RCEC_ISSUER_PATH: "164cbcbef53063ed208536f0273a7a604575d778",
    "scripts/validation/issuer_checkpoint_custody.py": "1840bf6b6d6f68ed700c797173e53f9d56ff056c",
    "scripts/validation/issuer_checkpoint_head.py": "69d88ce75ea5f25127c3009212256e72ff6652a0",
}

PRODUCT_PREFIXES = (
    "veritas_os/api/", "veritas_os/core/", "veritas_os/policy/",
    "veritas_os/memory/", "veritas_os/tests/",
    "packages/types/", "frontend/",
    "docs/en/operations/", "docs/ja/operations/",
)
LEGACY_TEST = "python -m pytest tests/governance/test_cage_phase5e_review_packet.py -q"
ADDITIVE_CUSTODY_TEST = (
    "python -m pytest tests/governance/test_cage_phase5e_review_packet.py "
    "tests/governance/test_cage_phase5_original_custody.py -q"
)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def git(*args):
    return subprocess.check_output(["git", "-C", str(ROOT), *args])


def show(ref, path):
    return git("show", f"{ref}:{path}")


def normalized_legacy(original):
    require(original.count(OLD_TRIGGER.encode()) == 1, "unexpected legacy trigger")
    return original.replace(OLD_TRIGGER.encode(), NEW_TRIGGER.encode())


def check_frozen(read_current, read_anchor):
    for path in FROZEN:
        require(read_current(path) == read_anchor(path), f"frozen historical input changed: {path}")
    expected = normalized_legacy(read_anchor(LEGACY))
    # #2679 adds a custody test, without changing the original test or audit.
    alternative = expected.replace(LEGACY_TEST.encode(), ADDITIVE_CUSTODY_TEST.encode())
    require(read_current(LEGACY) in (expected, alternative),
            "historical verification workflow changed beyond reviewed routing/additive test")


def is_product_path(path):
    if not isinstance(path, str) or not path or "\\" in path or "\x00" in path:
        return False
    p = PurePosixPath(path)
    if p.is_absolute() or str(p) != path or ".." in p.parts or "." in p.parts:
        return False
    if "cage" in path.casefold():
        return False
    return path in PRODUCT_EXACT or any(path.startswith(prefix) for prefix in PRODUCT_PREFIXES)


def classify(paths, *, reviewed_rcec_issuer=False):
    paths = sorted(set(paths))
    outside = [
        path for path in paths
        if not is_product_path(path)
        and not (path == _RCEC_ISSUER_PATH and reviewed_rcec_issuer is True)
    ]
    required = not paths or bool(outside)
    return {
        "scope": "HISTORICAL_REVIEW_REQUIRED" if required else "PRODUCT_ONLY",
        "historical_review_required": required,
        "changed_paths": paths,
        "non_product_paths": outside,
        "legacy_live_gate_satisfied": None,
        "phase5e_review_ready": False,
        "execution_authority": False,
        "scope_is_not_legacy_verification": True,
    }


def changed_paths(base, head):
    # NUL delimiters, no rename detection: both old and new paths are checked.
    # No API pagination or GitHub paths filter (300-file truncation).
    raw = git("diff", "--name-only", "--no-renames", "-z", base, head, "--")
    return [item.decode("utf-8", errors="strict") for item in raw.split(b"\0") if item]


def _reviewed_rcec_issuer_at(ref):
    """Exact regular-file Git blob identities, never working-tree contents."""
    for path, blob in _RCEC_ISSUER_REVIEWED_BLOBS.items():
        expected = f"100644 blob {blob}\t{path}".encode("ascii") + b"\x00"
        if git("ls-tree", "-z", ref, "--", path) != expected:
            return False
    return True


def evaluate(event, source):
    require(git("rev-parse", "HEAD").decode().strip() == source, "checkout source mismatch")
    require(len(source) == 40 and all(c in "0123456789abcdef" for c in source), "invalid source")
    # The synthetic merge/current source and PR head both preserve the audit.
    check_frozen(lambda p: show(source, p), lambda p: show(ANCHOR, p))
    if "pull_request" in event:
        pr = event["pull_request"]
        head = pr["head"]["sha"]
        base = pr["base"]["sha"]
        require(git("rev-parse", f"{source}^1").decode().strip() == base
                and git("rev-parse", f"{source}^2").decode().strip() == head,
                "PR synthetic merge parents do not match event")
        check_frozen(lambda p: show(head, p), lambda p: show(ANCHOR, p))
        ancestor = git("merge-base", base, head).decode().strip()
        paths = changed_paths(ancestor, head) + changed_paths(base, source)
    else:
        head, base = event["after"], event["before"]
        require(head == source and base != "0" * 40, "push source or prior commit unavailable")
        paths = changed_paths(base, head)
    reviewed_rcec_issuer = (
        _RCEC_ISSUER_PATH in paths
        and _reviewed_rcec_issuer_at(head)
        and _reviewed_rcec_issuer_at(source)
    )
    return {**classify(paths, reviewed_rcec_issuer=reviewed_rcec_issuer),
            "source_sha": source, "base_sha": base, "head_sha": head,
            "rcec_issuer_reviewed_blob_match": reviewed_rcec_issuer,
            "format_version": "veritas-cage-historical-review-scope/v1"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--event", type=Path, required=True)
    parser.add_argument("--source", required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--github-output", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = evaluate(json.loads(args.event.read_text()), args.source)
    except (ValueError, KeyError, TypeError, OSError, subprocess.CalledProcessError) as exc:
        result = {"scope": "SCOPE_UNVERIFIED", "historical_review_required": True,
                  "legacy_live_gate_satisfied": None, "phase5e_review_ready": False,
                  "execution_authority": False, "reason": str(exc)}
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(result, sort_keys=True, indent=2) + "\n")
    if result["scope"] == "SCOPE_UNVERIFIED":
        print("SCOPE_UNVERIFIED: product-only routing denied")
        return 1
    with args.github_output.open("a") as output:
        output.write("historical_review_required=" + str(result["historical_review_required"]).lower() + "\n")
    print(result["scope"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
