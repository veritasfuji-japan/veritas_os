"""Synthetic frozen role-input staging, not a live database snapshot.

Only quiescent rollback-journal-mode SQLite exports are supported. No
writers, WAL recovery, automatic pin adoption or execution authority.
"""
from contextlib import contextmanager, closing
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import stat
from tempfile import TemporaryDirectory

from scripts.validation import trustlog_cross_host_preflight_v1 as preflight
from scripts.validation import trustlog_cross_host_local_measurement_v1 as local
from scripts.validation import trustlog_measured_tls_identity_v1 as private
from veritas_os.audit import operational_snapshot_verification as verifier
from veritas_os.audit import custody_head_https_service as custody
from veritas_os.audit.operational_epoch_observation import OperationalEpochContext


def _no_sidecars(fd, name):
    for suffix in ("-wal", "-shm", "-journal"):
        try:
            os.stat(name + suffix, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            continue
        raise preflight.PlanError("role_input_sqlite_sidecar_present")


def _sqlite_export(path, raw):
    if len(raw) < 100 or raw[:16] != b"SQLite format 3\x00" or raw[18:20] != b"\x01\x01":
        raise preflight.PlanError("role_input_sqlite_export_invalid")
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1",
                                     uri=True, timeout=1)) as conn:
            conn.execute("PRAGMA trusted_schema=OFF")
            conn.execute("PRAGMA query_only=ON")
            if conn.execute("PRAGMA quick_check(1)").fetchone() != ("ok",):
                raise preflight.PlanError("role_input_sqlite_export_invalid")
    except sqlite3.Error:
        raise preflight.PlanError("role_input_sqlite_export_invalid") from None


@contextmanager
def stage_role_inputs(plan_raw, expected_sha256, role, repo, directory):
    """Use the same pinned bytes in private staged files.

    Trusted operator must keep the source exports quiescent throughout.
    Existing measurement is a prerequisite, not a portable authorization.
    Staging deliberately does not refresh mutable live history.
    """
    local.measure(plan_raw, expected_sha256, role, repo, directory)
    plan = json.loads(plan_raw)
    names = local.ROLE_INPUTS[role]
    with TemporaryDirectory(prefix="veritas-rehearsal-input-") as temporary:
        base = Path(temporary)
        private._require_private(base, directory=True)
        paths = {}
        identities = {}
        fd = local._directory(directory)
        try:
            seen = set()
            for name in names:
                source = "input-" + name
                database = name not in ("snapshot", "witness")
                if database:
                    _no_sidecars(fd, source)
                digest, identity, raw = local._read_at(
                    fd, source, local.MAX_INPUT_BYTES, keep=True)
                if identity[:2] in seen:
                    raise preflight.PlanError("role_input_alias")
                seen.add(identity[:2])
                if digest != plan["input_sha256"][name] or sha256(raw).hexdigest() != digest:
                    raise preflight.PlanError("role_input_digest_mismatch")
                if database:
                    _no_sidecars(fd, source)
                target = base / source
                private._write_private(target, raw)
                private._require_private(target)
                if database:
                    _sqlite_export(target, raw)
                target.chmod(0o400)
                paths[name] = target
                identities[name] = local._identity(target.lstat())
            local._check_source(repo, plan["source_commit"])
            for name in names:
                if name not in ("snapshot", "witness"):
                    _no_sidecars(fd, "input-" + name)
        finally:
            os.close(fd)
        def recheck():
            private._require_private(base, directory=True)
            handle = local._directory(base)
            try:
                for name, path in paths.items():
                    if name not in ("snapshot", "witness"):
                        _no_sidecars(handle, path.name)
                    digest, identity, _ = local._read_at(handle, path.name, local.MAX_INPUT_BYTES)
                    info = path.lstat()
                    if (digest != plan["input_sha256"][name]
                            or identity != identities[name]
                            or local._identity(info) != identity
                            or info.st_uid != os.geteuid()
                            or stat.S_IMODE(info.st_mode) != 0o400):
                        raise preflight.PlanError("role_input_staged_changed")
            finally:
                os.close(handle)
        recheck()
        try:
            yield dict(paths)
        finally:
            recheck()
    if base.exists() or base.is_symlink():
        raise preflight.PlanError("role_input_cleanup_incomplete")


def _bound_arguments(role, paths, configuration):
    args = dict(configuration)
    epoch = args.get("epoch_context")
    if type(epoch) is not OperationalEpochContext or args.get("status_source") is None:
        raise preflight.PlanError("role_input_full_status_profile_required")
    args["epoch_context"] = replace(
        epoch, source_path=paths[role + "_epoch_source"],
        retained_path=paths[role + "_epoch_retained"])
    args["history_path"] = paths[role + "_history"]
    if role == "verifier":
        args["snapshot_path"] = paths["snapshot"]
        args["witness_json_path"] = paths["witness"]
        if args.get("client_identity") is None:
            raise preflight.PlanError("role_input_mtls_required")
    elif args.get("client_access") is None:
        raise preflight.PlanError("role_input_mtls_required")
    return args


def verify_measured_inputs(plan_raw, expected_sha256, repo, directory, configuration):
    """Invoke existing full verifier against staged inputs, not caller paths."""
    with stage_role_inputs(plan_raw, expected_sha256, "verifier", repo, directory) as paths:
        result = verifier.verify_operational_snapshot(
            **_bound_arguments("verifier", paths, configuration))
    return result


@contextmanager
def open_measured_custody(plan_raw, expected_sha256, repo, directory, configuration):
    """Hold staged inputs for the entire existing custody listener lifetime."""
    with stage_role_inputs(plan_raw, expected_sha256, "custody", repo, directory) as paths:
        with custody.open_loopback_custody_service(
            **_bound_arguments("custody", paths, configuration)) as server:
            yield server
