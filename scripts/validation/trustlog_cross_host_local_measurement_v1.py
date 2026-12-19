#!/usr/bin/env python3
"""Role-local measured startup prerequisite for synthetic rehearsal only.

No service launch, network, private-key import, remote observation or authority.
A report describes a point-in-time local measurement, not a portable trust seal.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import subprocess
import sys

from scripts.validation import trustlog_cross_host_preflight_v1 as preflight

ROLE_INPUTS = {
    "verifier": ("snapshot", "witness", "verifier_history",
                 "verifier_epoch_source", "verifier_epoch_retained"),
    "custody": ("custody_history", "custody_epoch_source", "custody_epoch_retained"),
}
MAX_INPUT_BYTES = 64 * 1024 * 1024
MAX_PUBLIC_BYTES = 64 * 1024
_CHUNK = 65536


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns, info.st_nlink)


def _directory(path):
    # The operator owns and controls ancestors; the final directory must
    # itself not be a symlink. The opened descriptor anchors child reads.
    return os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)


def _read_at(directory, name, limit, *, keep=False):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                 dir_fd=directory)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            raise preflight.PlanError("measurement_file_not_regular_single_link")
        if not 0 < before.st_size <= limit:
            raise preflight.PlanError("measurement_file_size_invalid")
        digest = sha256()
        parts = []
        count = 0
        while True:
            chunk = stream.read(min(_CHUNK, limit - count + 1))
            if not chunk:
                break
            count += len(chunk)
            if count > limit:
                raise preflight.PlanError("measurement_file_size_invalid")
            digest.update(chunk)
            if keep:
                parts.append(chunk)
        after = os.fstat(stream.fileno())
        named = os.stat(name, dir_fd=directory, follow_symlinks=False)
        if count != before.st_size or _identity(before) != _identity(after) \
                or _identity(after) != _identity(named):
            raise preflight.PlanError("measurement_file_changed")
        return digest.hexdigest(), _identity(before), b"".join(parts)


def _git(repo, *args):
    # The local operator must trust the checkout, Git executable and config.
    # Do not inherit GIT_DIR, GIT_WORK_TREE or other caller Git overrides.
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT") if k in os.environ}
    env.update({"GIT_OPTIONAL_LOCKS": "0", "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull, "LC_ALL": "C"})
    try:
        return subprocess.run(
            ["git", "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false",
             "-C", str(repo), *args], env=env, check=True, timeout=15,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        raise preflight.PlanError("measurement_source_unavailable") from None


def _check_source(repo, expected):
    if Path(os.fsdecode(_git(repo, "rev-parse", "--show-toplevel").rstrip(b"\n"))).resolve() \
            != repo.resolve():
        raise preflight.PlanError("measurement_source_root_mismatch")
    if _git(repo, "rev-parse", "HEAD").strip() != expected.encode("ascii"):
        raise preflight.PlanError("measurement_source_commit_mismatch")
    # -v marks assume-unchanged with lowercase tags and skip-worktree with S.
    # Require ordinary tracked entries only; NUL framing handles unusual names.
    entries = _git(repo, "ls-files", "-v", "-z")
    if not entries or not entries.endswith(b"\0") or any(
        not entry.startswith(b"H ") for entry in entries[:-1].split(b"\0")
    ):
        raise preflight.PlanError("measurement_source_index_flags")
    if _git(repo, "status", "--porcelain=v1", "--untracked-files=all",
            "--ignore-submodules=none"):
        raise preflight.PlanError("measurement_source_dirty")


def measure(plan_raw, expected_sha256, role, repo, directory):
    preflight.validate_plan(plan_raw, expected_sha256)
    plan = json.loads(plan_raw)
    if type(role) is not str or role not in ROLE_INPUTS:
        raise preflight.PlanError("measurement_role_invalid")
    _check_source(repo, plan["source_commit"])
    fd = _directory(directory)
    try:
        # Two complete passes detect ordinary changes between measurements.
        # They do not provide an immutable snapshot or defeat a hostile admin.
        def collect():
            seen = set()
            identities = {}
            result = {"input_sha256": {}, "key_sha256": {}, "pins": {}}
            for group, names, prefix, limit in (
                ("input_sha256", ROLE_INPUTS[role], "input-", MAX_INPUT_BYTES),
                ("key_sha256", preflight._KEYS, "key-", 32),
                ("pins", preflight._PINS, "pin-", MAX_PUBLIC_BYTES),
            ):
                for name in names:
                    digest, identity, raw = _read_at(
                        fd, prefix + name, limit, keep=group == "key_sha256")
                    if group == "key_sha256" and len(raw) != 32:
                        raise preflight.PlanError("measurement_public_key_size_invalid")
                    if identity[:2] in seen:
                        raise preflight.PlanError("measurement_file_alias")
                    seen.add(identity[:2])
                    identities[(group, name)] = identity
                    if digest != plan[group][name]:
                        raise preflight.PlanError("measurement_digest_mismatch")
                    result[group][name] = digest
            return result, identities
        first = collect()
        _check_source(repo, plan["source_commit"])
        if collect() != first:
            raise preflight.PlanError("measurement_changed_between_passes")
        _check_source(repo, plan["source_commit"])
    finally:
        os.close(fd)
    return {
        "format": "trustlog-cross-host-local-measurement/v1",
        "plan_sha256": expected_sha256, "session_id": plan["session_id"],
        "source_commit": plan["source_commit"], "role": role,
        "declared_host_label": plan["roles"][role]["host_label"],
        "verdict": "LOCAL_BYTES_MATCH_EXECUTION_NOT_PERFORMED",
        "local_source_head_and_status_matched": True,
        "local_role_input_digests_matched": True,
        "local_public_material_digests_matched": True,
        "measured": first[0],
        "input_files_verified": False, "host_identity_verified": False,
        "trust_provenance_verified": False, "trust_material_semantics_verified": False,
        "independent_administration_verified": False,
        "independent_clock_authenticated": False, "live_revocation_verified": False,
        "cross_host_rehearsal_executed": False, "execution_authority": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--expected-sha256", required=True)
    parser.add_argument("--role", choices=tuple(ROLE_INPUTS), required=True)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--directory", type=Path, required=True)
    args = parser.parse_args()
    try:
        fd = _directory(args.plan.parent)
        try:
            _, _, raw = _read_at(fd, args.plan.name, preflight.MAX_PLAN_BYTES, keep=True)
        finally:
            os.close(fd)
        report = measure(raw, args.expected_sha256, args.role, args.repo, args.directory)
    except (OSError, preflight.PlanError):
        print(json.dumps({"verdict": "LOCAL_MEASUREMENT_REFUSED",
                          "cross_host_rehearsal_executed": False,
                          "execution_authority": False}, sort_keys=True))
        return 2
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
