"""Frozen role inputs, real SQLite exports and actual path substitution."""
from hashlib import sha256
import sqlite3
import json
from pathlib import Path
from contextlib import closing, contextmanager

import pytest

from scripts.validation import trustlog_cross_host_preflight_v1 as preflight
from scripts.validation import trustlog_measured_role_inputs_v1 as binding
from veritas_os.tests.test_trustlog_cross_host_local_measurement import fixture  # noqa: F401
from veritas_os.tests.test_trustlog_cross_host_preflight import plan  # noqa: F401
from veritas_os.tests.test_authenticated_revocation_enforcement import status_case  # noqa: F401
from veritas_os.tests.test_epoch_bound_operational_snapshot import epoch_case  # noqa: F401
from veritas_os.tests.test_operational_snapshot_verification import profile  # noqa: F401
from veritas_os.tests.test_https_pinned_head_observer import case as https_case, tls_material  # noqa: F401
from veritas_os.tests.test_signed_clock_observation import sample  # noqa: F401


@pytest.fixture
def exports(fixture):
    plan, repo, directory = fixture
    for suffix in ("history", "epoch_source", "epoch_retained"):
        for role in ("verifier", "custody"):
            name = role + "_" + suffix
            path = directory / ("input-" + name)
            path.unlink()
            with closing(sqlite3.connect(path)) as conn:
                conn.execute("PRAGMA journal_mode=DELETE")
                conn.execute("CREATE TABLE sample (value INTEGER)")
                conn.execute("INSERT INTO sample VALUES (7)")
                conn.commit()
            plan["input_sha256"][name] = sha256(path.read_bytes()).hexdigest()
    raw = preflight.canonical_plan(plan)
    return raw, sha256(raw).hexdigest(), repo, directory


@pytest.mark.parametrize("role", ["verifier", "custody"])
def test_stage_exact_role_exports(exports, role):
    raw, pin, repo, folder = exports
    with binding.stage_role_inputs(raw, pin, role, repo, folder) as paths:
        assert set(paths) == set(binding.local.ROLE_INPUTS[role])
        for name, path in paths.items():
            assert path.read_bytes() == (folder / ("input-" + name)).read_bytes()
            assert path.stat().st_mode & 0o777 == 0o400
            assert path.parent != folder
            if name not in ("snapshot", "witness"):
                with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
                    assert conn.execute("SELECT value FROM sample").fetchone() == (7,)
    assert all(not path.exists() for path in paths.values())


@pytest.mark.parametrize("suffix", ["-wal", "-shm", "-journal"])
def test_sidecars_refused(exports, suffix):
    raw, pin, repo, folder = exports
    (folder / ("input-verifier_history" + suffix)).touch()
    with pytest.raises(preflight.PlanError, match="sidecar_present"):
        with binding.stage_role_inputs(raw, pin, "verifier", repo, folder):
            pytest.fail("staged unsafe database")


def test_mutation_after_measurement_refused(exports, monkeypatch):
    raw, pin, repo, folder = exports
    original = binding.local.measure
    def change(*args):
        result = original(*args)
        (folder / "input-snapshot").write_bytes(b"changed")
        return result
    monkeypatch.setattr(binding.local, "measure", change)
    with pytest.raises(preflight.PlanError, match="role_input_digest_mismatch"):
        with binding.stage_role_inputs(raw, pin, "verifier", repo, folder):
            pytest.fail("staged changed bytes")


def test_original_replacement_does_not_replace_staged_bytes(exports):
    raw, pin, repo, folder = exports
    with binding.stage_role_inputs(raw, pin, "verifier", repo, folder) as paths:
        expected = paths["snapshot"].read_bytes()
        (folder / "input-snapshot").write_bytes(b"changed")
        assert paths["snapshot"].read_bytes() == expected


def test_staged_mutation_refused_on_exit(exports):
    raw, pin, repo, folder = exports
    with pytest.raises(preflight.PlanError, match="staged_changed"):
        with binding.stage_role_inputs(raw, pin, "verifier", repo, folder) as paths:
            paths["snapshot"].chmod(0o600)
            paths["snapshot"].write_bytes(b"changed")


def test_non_sqlite_export_refused(fixture):
    plan, repo, folder = fixture
    raw = preflight.canonical_plan(plan)
    with pytest.raises(preflight.PlanError, match="sqlite_export_invalid"):
        with binding.stage_role_inputs(raw, sha256(raw).hexdigest(), "custody", repo, folder):
            pytest.fail("invalid export")


@pytest.mark.parametrize("role", ["verifier", "custody"])
def test_actual_entrypoint_arguments_use_staged_paths(exports, status_case, monkeypatch, role):
    raw, pin, repo, folder = exports
    context, source, _ = status_case
    configuration = {"epoch_context": context, "status_source": source()[0],
                     "client_identity": object()} if role == "verifier" else {
                         "epoch_context": context, "status_source": source()[0],
                         "client_access": object()}
    seen = []
    def inspect(**args):
        paths = [args["history_path"], args["epoch_context"].source_path,
                 args["epoch_context"].retained_path]
        if role == "verifier":
            paths.extend([args["snapshot_path"], args["witness_json_path"]])
        assert all(p.exists() and p.parent != folder for p in paths)
        seen.extend(paths)
        return {"execution_authority": False}
    if role == "verifier":
        monkeypatch.setattr(binding.verifier, "verify_operational_snapshot", inspect)
        assert binding.verify_measured_inputs(raw, pin, repo, folder, configuration) == {"execution_authority": False}
    else:
        @contextmanager
        def service(**args):
            yield inspect(**args)
        monkeypatch.setattr(binding.custody, "open_loopback_custody_service", service)
        with binding.open_measured_custody(raw, pin, repo, folder, configuration) as result:
            assert result["execution_authority"] is False
            assert all(p.exists() for p in seen)
    assert len(seen) == (5 if role == "verifier" else 3)
    assert all(not p.exists() for p in seen)


def test_missing_status_profile_refused(exports):
    raw, pin, repo, folder = exports
    with pytest.raises(preflight.PlanError, match="full_status_profile_required"):
        binding.verify_measured_inputs(raw, pin, repo, folder, {})


@pytest.mark.parametrize("fault", ["mode", "replacement", "exception"])
def test_staged_identity_changes_refused(exports, fault):
    raw, pin, repo, folder = exports
    with pytest.raises(preflight.PlanError, match="role_input_staged_changed"):
        with binding.stage_role_inputs(raw, pin, "verifier", repo, folder) as paths:
            path = paths["snapshot"]
            if fault == "mode":
                path.chmod(0o600)
            elif fault == "replacement":
                other = path.with_name("replacement")
                other.write_bytes(path.read_bytes())
                other.chmod(0o400)
                other.replace(path)
            else:
                path.chmod(0o600)
                path.write_bytes(b"changed")
                raise RuntimeError("operation failed")
    assert all(not path.exists() for path in paths.values())


@pytest.mark.parametrize("fault", ["wal", "corrupt"])
def test_pinned_unsafe_database_refused(exports, fault):
    raw, _, repo, folder = exports
    plan = json.loads(raw)
    path = folder / "input-verifier_history"
    if fault == "wal":
        with closing(sqlite3.connect(path)) as conn:
            assert conn.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        assert path.read_bytes()[18:20] == bytes((2, 2))
    else:
        data = bytearray(path.read_bytes())
        data[100] = 255
        path.write_bytes(data)
    digest = sha256(path.read_bytes()).hexdigest()
    for role in ("verifier", "custody"):
        plan["input_sha256"][role + "_history"] = digest
    raw = preflight.canonical_plan(plan)
    with pytest.raises(preflight.PlanError, match="sqlite_export_invalid"):
        with binding.stage_role_inputs(raw, sha256(raw).hexdigest(), "verifier", repo, folder):
            pytest.fail("unsafe database staged")


@pytest.mark.parametrize("role", ["verifier", "custody"])
def test_missing_mtls_refused(exports, status_case, role):
    raw, pin, repo, folder = exports
    context, source, _ = status_case
    configuration = {"epoch_context": context, "status_source": source()[0]}
    with pytest.raises(preflight.PlanError, match="role_input_mtls_required"):
        if role == "verifier":
            binding.verify_measured_inputs(raw, pin, repo, folder, configuration)
        else:
            with binding.open_measured_custody(raw, pin, repo, folder, configuration):
                pytest.fail("listener opened")


def test_cleanup_failure_prevents_success(exports, monkeypatch):
    raw, pin, repo, folder = exports
    temporary = binding.TemporaryDirectory
    retained = []
    class FailedCleanup(temporary):
        def __exit__(self, *exc):
            retained.append(self)
    monkeypatch.setattr(binding, "TemporaryDirectory", FailedCleanup)
    try:
        with pytest.raises(preflight.PlanError, match="role_input_cleanup_incomplete"):
            with binding.stage_role_inputs(raw, pin, "custody", repo, folder) as paths:
                assert all(p.exists() for p in paths.values())
        assert len(retained) == 1
        assert Path(retained[0].name).exists()
    finally:
        for directory in retained:
            directory.cleanup()
