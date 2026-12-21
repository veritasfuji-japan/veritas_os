"""RCEC-03E-1: bounded, read-only static source inventory and call discovery.

Only committed Git objects are examined; the working tree is not attested.
Name-based AST discovery is not a call graph, reachability proof, or runtime
gate. Non-Python files receive byte drift checks only. No enrollment or
execution permission is issued, even for a clean report.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import subprocess
from pathlib import Path, PurePosixPath
from typing import Any

BASELINE = "artifacts/rcec/route-inventory-baseline-v1.json"
AUDITOR = "scripts/governance/audit_rcec_route_inventory.py"
PREFIXES = (
    "scripts/", "veritas_os/api/", "veritas_os/core/",
    "veritas_os/policy/", "veritas_os/storage/",
)
SUFFIXES = (".py", ".sql", ".java", ".sh")
# This list deliberately describes candidate names, not resolved callees.
CANDIDATE_NAMES = frozenset({
    "consume_native_bind_authorization",
    "consume_live_adapter_bind_authorization_and_invoke_bind",
    "consume_once", "consume_bind_and_record_outcome_lineage",
    "consume_bind_record_lineage_and_effect_state",
    "prepare_sandbox_attempt", "create_sandbox_pre_dispatch_attempt",
    "consume_sandbox_ownership", "prepare_and_resolve_sandbox_credential",
    "resolve", "_resolve_writer", "_mint_bound_execution_permit",
    "consume_bound_execution_permit", "_mint_consumed_authorization_lineage",
    "execute_sandbox_bind", "send_once", "_post_once", "execute_bind_boundary",
    "apply", "revert", "execute", "dispatch", "recover_sandbox_attempt",
    "evaluate_sandbox_reentry_after_recovery",
    "prepare_required_control_evidence", "rehearse_required_control_preconsumption",
})
SHA = re.compile(r"[0-9a-f]{40}")


def _git(root: Path, *args: str) -> bytes:
    return subprocess.check_output(
        ["git", "-C", str(root), *args], stderr=subprocess.PIPE,
    )


def _scope(path: str) -> bool:
    return path != AUDITOR and path.startswith(PREFIXES) and path.endswith(SUFFIXES)


def _valid_path(path: str) -> bool:
    return (
        isinstance(path, str) and bool(path) and "\\" not in path
        and "\x00" not in path and not path.startswith("/")
        and all(p not in ("", ".", "..") for p in path.split("/"))
        and PurePosixPath(path).as_posix() == path
    )


def _blob_sha(data: bytes) -> str:
    # Git SHA-1 object identity (not a security signature).
    return hashlib.sha1(
        b"blob " + str(len(data)).encode("ascii") + b"\x00" + data,
        usedforsecurity=False,
    ).hexdigest()


def read_tree(root: Path, commit: str) -> dict[str, tuple[str, str]]:
    """List exact committed files; reject unsupported scoped object types."""
    if not SHA.fullmatch(commit):
        raise ValueError("RCEC_INVENTORY_COMMIT_INVALID")
    result = {}
    for item in _git(root, "ls-tree", "-r", "-z", commit).split(b"\x00"):
        if not item:
            continue
        meta, raw_path = item.split(b"\t", 1)
        mode, kind, sha = meta.decode("ascii").split()
        path = raw_path.decode("utf-8", errors="strict")
        if not _scope(path):
            continue
        if (
            not _valid_path(path) or kind != "blob"
            or mode not in {"100644", "100755"} or not SHA.fullmatch(sha)
            or path in result
        ):
            raise ValueError("RCEC_INVENTORY_UNSUPPORTED_TREE_ENTRY")
        result[path] = (mode, sha)
    return result


def read_baseline(data: bytes) -> tuple[str, str, dict[str, tuple[str, str]]]:
    """Strict baseline structure; duplicates and scope changes are refused."""
    def unique_pairs(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError("RCEC_INVENTORY_DUPLICATE_JSON_KEY")
            obj[key] = value
        return obj

    value = json.loads(data, object_pairs_hook=unique_pairs)
    if (
        type(value) is not dict
        or set(value) != {
            "format_version", "source_commit", "source_tree", "scope",
            "suffixes", "files", "review_status", "execution_authority",
        }
        or value["format_version"] != "rcec-route-inventory-baseline/v1"
        or value["review_status"] != "BASELINE_ONLY_NOT_ENROLLMENT"
        or value["execution_authority"] is not False
        or value["scope"] != list(PREFIXES)
        or value["suffixes"] != list(SUFFIXES)
        or not isinstance(value["source_commit"], str)
        or not SHA.fullmatch(value["source_commit"])
        or not isinstance(value["source_tree"], str)
        or not SHA.fullmatch(value["source_tree"])
        or type(value["files"]) is not list or not value["files"]
    ):
        raise ValueError("RCEC_INVENTORY_BASELINE_INVALID")
    files = {}
    for entry in value["files"]:
        if type(entry) is not dict or set(entry) != {"path", "mode", "blob_sha"}:
            raise ValueError("RCEC_INVENTORY_ENTRY_INVALID")
        path, mode, sha = entry["path"], entry["mode"], entry["blob_sha"]
        if (
            not _valid_path(path) or not _scope(path) or path in files
            or mode not in {"100644", "100755"}
            or not isinstance(sha, str) or not SHA.fullmatch(sha)
        ):
            raise ValueError("RCEC_INVENTORY_ENTRY_INVALID")
        files[path] = (mode, sha)
    return value["source_commit"], value["source_tree"], files


def discover_calls(path: str, source: bytes) -> list[dict[str, Any]]:
    """Find direct/attribute call names and straightforward imported aliases."""
    tree = ast.parse(source, filename=path)
    aliases: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for item in node.names:
                if item.name in CANDIDATE_NAMES:
                    aliases.setdefault(item.asname or item.name, set()).add(item.name)
    calls = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        callee = node.func
        if isinstance(callee, ast.Name):
            name = callee.id
            matched = set(aliases.get(name, ()))
            if name in CANDIDATE_NAMES:
                matched.add(name)
        elif isinstance(callee, ast.Attribute):
            name = callee.attr
            matched = {name} if name in CANDIDATE_NAMES else set()
        else:
            continue
        if matched:
            calls.append({
                "path": path, "line": node.lineno, "column": node.col_offset,
                "observed_name": name, "candidate_names": sorted(matched),
                "classification": "UNREVIEWED_CANDIDATE",
            })
    return sorted(calls, key=lambda row: (row["line"], row["column"], row["observed_name"]))


def audit(root: Path, commit: str, baseline_bytes: bytes) -> dict[str, Any]:
    baseline_commit, baseline_tree, expected = read_baseline(baseline_bytes)
    if _git(root, "rev-parse", baseline_commit + "^{tree}").decode().strip() != baseline_tree:
        raise ValueError("RCEC_INVENTORY_BASELINE_TREE_MISMATCH")
    if read_tree(root, baseline_commit) != expected:
        raise ValueError("RCEC_INVENTORY_BASELINE_CONTENT_MISMATCH")
    observed = read_tree(root, commit)
    added = sorted(observed.keys() - expected.keys())
    removed = sorted(expected.keys() - observed.keys())
    changed = sorted(
        path for path in observed.keys() & expected.keys()
        if observed[path] != expected[path]
    )
    calls = []
    errors = []
    parsed = 0
    non_python = 0
    for path, (_, sha) in sorted(observed.items()):
        try:
            source = _git(root, "cat-file", "blob", sha)
            if _blob_sha(source) != sha:
                raise ValueError("blob identity mismatch")
            if path.endswith(".py"):
                calls.extend(discover_calls(path, source))
                parsed += 1
            else:
                non_python += 1
        except (ValueError, SyntaxError, UnicodeError, subprocess.SubprocessError):
            errors.append(path)
    return {
        "format_version": "rcec-route-inventory-report/v1",
        "baseline_commit": baseline_commit,
        "observed_commit": commit,
        "baseline_file_count": len(expected),
        "observed_file_count": len(observed),
        "python_parsed": parsed,
        "non_python_byte_checked": non_python,
        "added": added, "removed": removed, "changed": changed,
        "read_or_parse_errors": errors,
        "candidate_call_count": len(calls),
        "candidate_calls": calls,
        "status": (
            "REVIEW_REQUIRED" if added or removed or changed or errors
            else "STATIC_BASELINE_MATCH"
        ),
        "scope_is_bounded": True,
        "working_tree_attested": False,
        "all_routes_proven": False,
        "enrollment_approved": False,
        "execution_authority": False,
        "measurement_admission": "NO-GO",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--commit", required=True)
    args = parser.parse_args()
    try:
        if not SHA.fullmatch(args.commit):
            raise ValueError("RCEC_INVENTORY_COMMIT_INVALID")
        # Baseline must come from the selected committed tree, not the worktree.
        baseline = _git(args.root, "show", args.commit + ":" + BASELINE)
        report = audit(args.root, args.commit, baseline)
    except (ValueError, TypeError, KeyError, OSError, subprocess.SubprocessError):
        print(json.dumps({
            "status": "INVENTORY_UNVERIFIED", "all_routes_proven": False,
            "enrollment_approved": False, "execution_authority": False,
            "measurement_admission": "NO-GO",
        }, sort_keys=True))
        return 2
    print(json.dumps(report, sort_keys=True, indent=2))
    return 0 if report["status"] == "STATIC_BASELINE_MATCH" else 1


if __name__ == "__main__":
    raise SystemExit(main())
