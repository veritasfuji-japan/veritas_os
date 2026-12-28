"""T4-1 local readiness only: no network, service launch, keys or authority.

Run with trusted local Python from a separate tooling checkout. The baseline
checkout and retained T3 archive are inputs, never modified. A successful
report is not an execution authorization or independent host attestation.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import platform
import re
import shutil
import sqlite3
import ssl
import stat
import subprocess
import sys
from zipfile import ZipFile, BadZipFile

BASELINE_HEAD = "34f5ce229c277f12d5260810dd6c6e08d7a3d8a8"
TESTED_COMMIT = "2610e545b3db00953fe7f5e3fd31b27bc1e1b937"
ARCHIVE_SHA256 = "b32712a78af1646be31b1e0aeee7ddd14f1f995789687f40ed50380c4fa9ed6f"
INDEX_SHA256 = "90422a61e1191c71f6e0564fa1380bbf1329231f06383de822f539659f394f07"
INDEX = "t3d6-fixed-scenario-index.json"
MAX_ARCHIVE = 2 * 1024 * 1024
MAX_MEMBER = 8 * 1024 * 1024
MAX_EXPANDED = 32 * 1024 * 1024
FIXED = {
    "active": "ACCEPT", "second_status_revoked": "REFUSE",
    "status_provider_unavailable": "REFUSE", "clock_provider_unavailable": "REFUSE",
    "replayed_status": "REFUSE", "wrong_server_pin": "REFUSE", "unlisted_client": "REFUSE",
    "custody_history_rollback": "REFUSE", "epoch_history_divergence": "REFUSE",
    "transport_interruption": "REFUSE", "slow_response": "REFUSE",
    "fresh_session_after_recovery": "ACCEPT",
}
ROLES = {"mac": ["verifier", "clock_provider"], "linux-vm": ["custody", "status_provider"]}
REPORTS = {"cross-host-preflight-tests.xml", "pytest.log", "installed-packages.json",
           "dependency-manifest.sha256", "source.commit", "source.sha256"} | {
    group + "-synthetic-transcripts.json" for group in
    ("t3a", "t3b", "t3c", "t3d1", "t3d2", "t3d3", "t3d4", "t3d5")}
HEX = re.compile(r"[0-9a-f]{64}")


class ReadinessError(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise ReadinessError(reason)


def digest(raw):
    return sha256(raw).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode("ascii")


def read_regular(path, limit):
    # Trusted operator controls ancestors; no claim against hostile admin.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1 and
                0 < before.st_size <= limit, "file_type_or_size")
        raw = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
        named = path.lstat()
        def identity(s):
            return (s.st_dev, s.st_ino, s.st_mode, s.st_size, s.st_mtime_ns,
                    s.st_ctime_ns, s.st_nlink)
        require(len(raw) == before.st_size and len(raw) <= limit and
                identity(before) == identity(after) == identity(named), "file_changed")
        return raw


def decode(raw):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, "duplicate_json_key")
            result[key] = value
        return result
    obj = json.loads(raw, object_pairs_hook=unique)
    require(canonical(obj) == raw, "noncanonical_index")
    return obj


def validate_index(index):
    require(index["format"] == "trustlog-t3d6-fixed-scenario-index/v1" and
            index["source_commit"] == TESTED_COMMIT, "index_source_mismatch")
    require(index["test_count"] == 817 and index["fixed_scenario_count"] == 12 and
            index["checkout_source_count"] == 63 and
            index["received_receipts"] == 82 and index["generated_unaccepted_receipts"] == 3 and
            index["synthetic_fixed_scenario_matrix_verified"] is True, "index_scope_mismatch")
    rows = index["fixed_scenarios"]
    require(set(rows) == set(FIXED) and all(
        rows[k]["expected"] == rows[k]["actual"] == v for k, v in FIXED.items()), "matrix_mismatch")
    for name in ("execution_authority", "merge_authorized", "t4_execution_authorized",
                 "cross_host_rehearsal_executed", "independent_administration_verified",
                 "independent_runtime_attestation", "external_immutable_storage_verified"):
        require(index[name] is False, "index_authority_escalation")
    sources = index["checkout_source_hashes"]
    require(len(sources) == 63 and all(
        type(k) is str and k and not Path(k).is_absolute() and ".." not in Path(k).parts and
        type(v) is str and HEX.fullmatch(v) for k, v in sources.items()), "source_inventory_invalid")
    return sources


def verify_archive(raw):
    require(len(raw) <= MAX_ARCHIVE and digest(raw) == ARCHIVE_SHA256, "archive_pin_mismatch")
    with ZipFile(BytesIO(raw)) as archive:
        infos = archive.infolist()
        require(len(infos) == 15 and {i.filename for i in infos} == REPORTS | {INDEX},
                "archive_inventory_mismatch")
        require(all(not i.is_dir() and 0 < i.file_size <= MAX_MEMBER for i in infos) and
                sum(i.file_size for i in infos) <= MAX_EXPANDED, "archive_member_limits")
        require(archive.testzip() is None, "archive_crc_mismatch")
        index_raw = archive.read(INDEX)
        require(digest(index_raw) == INDEX_SHA256, "index_pin_mismatch")
        index = decode(index_raw)
        sources = validate_index(index)
        require(set(index["reports"]) == REPORTS, "report_inventory_mismatch")
        for name, row in index["reports"].items():
            content = archive.read(name)
            require(len(content) == row["size"] and digest(content) == row["sha256"],
                    "report_pin_mismatch")
        require(archive.read("source.commit") == (TESTED_COMMIT + "\n").encode("ascii"),
                "archive_source_mismatch")
    return sources


def git(repo, *args):
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT") if k in os.environ}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL=os.devnull, LC_ALL="C", GIT_NO_REPLACE_OBJECTS="1")
    try:
        return subprocess.run(["git", "-c", "core.fsmonitor=false",
            "-c", "core.untrackedCache=false", "-C", str(repo), *args],
            env=env, check=True, timeout=15, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL).stdout
    except (OSError, subprocess.SubprocessError):
        raise ReadinessError("git_read_failed") from None


def clean(repo, expected):
    require(Path(os.fsdecode(git(repo, "rev-parse", "--show-toplevel").strip())).resolve()
            == repo.resolve(), "repository_root_mismatch")
    require(git(repo, "rev-parse", "HEAD").strip().decode("ascii") == expected, "checkout_mismatch")
    flags = git(repo, "ls-files", "-v", "-z")
    require(flags.endswith(b"\0") and all(x.startswith(b"H ") for x in flags[:-1].split(b"\0")),
            "checkout_index_flags")
    require(not git(repo, "status", "--porcelain=v1", "--untracked-files=all",
                    "--ignore-submodules=none"), "checkout_dirty")


def verify_checkout(repo, sources):
    # Head and tested merge are deliberately distinct. Only the tested
    # merge is the T4-1 source reference; no silent substitution.
    clean(repo, TESTED_COMMIT)
    for name, expected in sources.items():
        raw = read_regular(repo / name, MAX_MEMBER)
        require(digest(raw) == expected and raw == git(repo, "show", TESTED_COMMIT + ":" + name),
                "checkout_source_mismatch")
    clean(repo, TESTED_COMMIT)


def environment(slot, repo):
    # No host name, IP address, user name, environment dump or secrets.
    system = platform.system()
    python_ok = sys.version_info[:2] == (3, 12)
    os_ok = system == ("Darwin" if slot == "mac" else "Linux")
    posix_ok = all(hasattr(os, n) for n in ("O_NOFOLLOW", "O_NONBLOCK", "O_DIRECTORY"))
    tools = {name: shutil.which(name) is not None for name in ("git", "ssh", "openssl")}
    tools["sshd"] = (shutil.which("sshd") is not None or Path("/usr/sbin/sshd").is_file()
                     if slot == "linux-vm" else None)
    disk = shutil.disk_usage(repo)
    return {"declared_slot": slot, "proposed_roles": ROLES[slot],
            "system": system, "release": platform.release(), "machine": platform.machine(),
            "python": platform.python_version(), "python_3_12": python_ok,
            "openssl_runtime": ssl.OPENSSL_VERSION, "sqlite_runtime": sqlite3.sqlite_version,
            "os_matches_declared_slot": os_ok, "posix_primitives_present": posix_ok,
            "tools_present": tools, "free_disk_bytes": disk.free,
            "basic_prerequisites_present": bool(python_ok and os_ok and posix_ok and
                all(v for v in tools.values() if v is not None) and ssl.HAS_TLSv1_2)}


def report(archive, repo, slot):
    require(slot in ROLES, "unknown_slot")
    sources = verify_archive(read_regular(archive, MAX_ARCHIVE))
    verify_checkout(repo, sources)
    facts = environment(slot, repo)
    return {"format": "trustlog-t4-local-readiness/v1",
            "verdict": "LOCAL_PREFLIGHT_RECORDED_EXECUTION_NOT_PERFORMED",
            "baseline_candidate": BASELINE_HEAD, "tested_commit": TESTED_COMMIT,
            "archive_sha256": ARCHIVE_SHA256, "index_sha256": INDEX_SHA256,
            "archive_report_hashes_matched": 14, "checkout_source_hashes_matched": len(sources),
            "environment": facts, "host_identity_verified": False,
            "vm_identity_verified": False, "physical_host_separation_verified": False,
            "independent_administration_verified": False, "network_verified": False,
            "role_keys_provisioned": False, "dependencies_verified": False,
            "cross_host_rehearsal_executed": False, "t4_execution_authorized": False,
            "merge_authorized": False, "execution_authority": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--slot", choices=tuple(ROLES), required=True)
    args = parser.parse_args()
    try:
        value = report(args.archive, args.repo, args.slot)
    except (OSError, ValueError, BadZipFile, KeyError, TypeError, RuntimeError):
        print(json.dumps({"verdict": "LOCAL_PREFLIGHT_REFUSED",
                          "cross_host_rehearsal_executed": False,
                          "t4_execution_authorized": False, "merge_authorized": False,
                          "execution_authority": False}, sort_keys=True))
        return 2
    print(json.dumps(value, sort_keys=True))
    return 0 if value["environment"]["basic_prerequisites_present"] else 3


if __name__ == "__main__":
    sys.exit(main())
