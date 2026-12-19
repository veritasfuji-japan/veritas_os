"""Local synthetic byte measurement; no network or service launch."""
from hashlib import sha256
import json
import os
import subprocess

import pytest

from scripts.validation import trustlog_cross_host_preflight_v1 as preflight
from scripts.validation import trustlog_cross_host_local_measurement_v1 as local
from veritas_os.tests.test_trustlog_cross_host_preflight import plan  # noqa: F401


@pytest.fixture
def fixture(tmp_path, plan):
    repo = tmp_path / "repo"
    repo.mkdir()
    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args],
                                       stderr=subprocess.DEVNULL).strip()
    git("init")
    (repo / "source.txt").write_text("synthetic\n")
    git("add", "source.txt")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
        "-c", "commit.gpgsign=false", "commit", "-m", "fixture")
    plan["source_commit"] = git("rev-parse", "HEAD").decode()
    folder = tmp_path / "material"
    folder.mkdir()
    for group, names, prefix in (
        ("input_sha256", preflight._INPUTS, "input-"),
        ("key_sha256", preflight._KEYS, "key-"),
        ("pins", preflight._PINS, "pin-"),
    ):
        for name in names:
            label = name.removeprefix("verifier_").removeprefix("custody_")
            if group == "input_sha256" and label.startswith("epoch_"):
                label = "epoch"
            if group == "pins" and name == "epoch_sha256":
                label = "genesis_sha256"
            raw = sha256(label.encode()).digest() if group == "key_sha256" else label.encode()
            (folder / (prefix + name)).write_bytes(raw)
            plan[group][name] = sha256(raw).hexdigest()
    return plan, repo, folder


def _run(fixture, role="verifier"):
    p, repo, folder = fixture
    raw = preflight.canonical_plan(p)
    return local.measure(raw, sha256(raw).hexdigest(), role, repo, folder)


@pytest.mark.parametrize("role", ["verifier", "custody"])
def test_measured_role_is_not_runtime_proof(fixture, role):
    report = _run(fixture, role)
    assert report["verdict"] == "LOCAL_BYTES_MATCH_EXECUTION_NOT_PERFORMED"
    assert set(report["measured"]["input_sha256"]) == set(local.ROLE_INPUTS[role])
    for field in ("input_files_verified", "host_identity_verified",
                  "trust_provenance_verified", "trust_material_semantics_verified",
                  "independent_administration_verified", "independent_clock_authenticated",
                  "live_revocation_verified", "cross_host_rehearsal_executed",
                  "execution_authority"):
        assert report[field] is False


@pytest.mark.parametrize("name", preflight._INPUTS)
def test_each_input_mutation_refused(fixture, name):
    (fixture[2] / ("input-" + name)).write_bytes(b"tampered")
    role = "custody" if name.startswith("custody_") else "verifier"
    with pytest.raises(preflight.PlanError, match="measurement_digest_mismatch"):
        _run(fixture, role)


@pytest.mark.parametrize("name", ["key-" + n for n in preflight._KEYS]
                         + ["pin-" + n for n in preflight._PINS])
def test_each_public_material_mutation_refused(fixture, name):
    (fixture[2] / name).write_bytes(b"x" * 32)
    with pytest.raises(preflight.PlanError, match="measurement_digest_mismatch"):
        _run(fixture)


@pytest.mark.parametrize("kind", ["missing", "symlink", "hardlink", "fifo", "empty", "oversize"])
def test_unsafe_inputs_refused(fixture, kind, monkeypatch):
    folder = fixture[2]
    path = folder / "input-snapshot"
    original = path.read_bytes()
    path.unlink()
    if kind in ("symlink", "hardlink"):
        other = folder / "other"
        other.write_bytes(original)
        if kind == "symlink":
            path.symlink_to(other)
        else:
            os.link(other, path)
    elif kind == "fifo":
        os.mkfifo(path)
    elif kind == "empty":
        path.write_bytes(b"")
    elif kind == "oversize":
        path.write_bytes(original)
        monkeypatch.setattr(local, "MAX_INPUT_BYTES", 1)
    with pytest.raises((OSError, preflight.PlanError)):
        _run(fixture)


@pytest.mark.parametrize("kind", ["commit", "tracked", "untracked", "nested"])
def test_source_mismatch_refused(fixture, kind):
    p, repo, folder = fixture
    if kind == "commit":
        p["source_commit"] = "a" * 40
    elif kind == "tracked":
        (repo / "source.txt").write_text("changed")
    elif kind == "untracked":
        (repo / "extra").write_text("changed")
    else:
        repo = repo / "nested"
        repo.mkdir()
    with pytest.raises(preflight.PlanError, match="measurement_source_"):
        _run((p, repo, folder))


def test_external_plan_pin_not_replaced(fixture):
    p, repo, folder = fixture
    with pytest.raises(preflight.PlanError, match="plan_pin_mismatch"):
        local.measure(preflight.canonical_plan(p), "a" * 64, "verifier", repo, folder)


def test_second_pass_detects_mutation(fixture, monkeypatch):
    read = local._read_at
    calls = 0
    def mutate(*args, **kwargs):
        nonlocal calls
        result = read(*args, **kwargs)
        calls += 1
        if calls == len(local.ROLE_INPUTS["verifier"]) + len(preflight._KEYS) + len(preflight._PINS):
            (fixture[2] / "input-snapshot").write_bytes(b"changed")
        return result
    monkeypatch.setattr(local, "_read_at", mutate)
    with pytest.raises(preflight.PlanError, match="measurement_digest_mismatch"):
        _run(fixture)


@pytest.mark.parametrize("valid", [True, False])
def test_cli_measurement(fixture, tmp_path, monkeypatch, capsys, valid):
    p, repo, folder = fixture
    raw = preflight.canonical_plan(p)
    path = tmp_path / "plan.json"
    path.write_bytes(raw)
    if not valid:
        (folder / "input-snapshot").unlink()
    monkeypatch.setattr("sys.argv", ["measure", "--plan", str(path),
                        "--expected-sha256", sha256(raw).hexdigest(),
                        "--role", "verifier", "--repo", str(repo),
                        "--directory", str(folder)])
    assert local.main() == (0 if valid else 2)
    report = json.loads(capsys.readouterr().out)
    assert report["execution_authority"] is False
    assert report["cross_host_rehearsal_executed"] is False
    assert path.read_bytes() == raw


@pytest.mark.parametrize("flag", ["--assume-unchanged", "--skip-worktree"])
@pytest.mark.parametrize("changed", [False, True])
def test_hidden_index_flags_refused(fixture, flag, changed):
    _, repo, _ = fixture
    subprocess.run(["git", "-C", str(repo), "update-index", flag, "source.txt"],
                   check=True)
    if changed:
        (repo / "source.txt").write_text("hidden modification")
    with pytest.raises(preflight.PlanError, match="measurement_source_index_flags"):
        _run(fixture)


def test_sparse_checkout_refused(fixture):
    _, repo, _ = fixture
    subprocess.run(["git", "-C", str(repo), "sparse-checkout", "set",
                    "--no-cone", "/not-present/"], check=True)
    assert not (repo / "source.txt").exists()
    with pytest.raises(preflight.PlanError, match="measurement_source_index_flags"):
        _run(fixture)


@pytest.mark.parametrize("kind", ["replace", "mode", "mtime", "swap"])
def test_between_pass_identity_change_refused(fixture, monkeypatch, kind):
    read = local._read_at
    calls = 0
    folder = fixture[2]
    path = folder / "input-snapshot"

    def mutate(*args, **kwargs):
        nonlocal calls
        result = read(*args, **kwargs)
        calls += 1
        if calls == len(local.ROLE_INPUTS["verifier"]) + len(preflight._KEYS) + len(preflight._PINS):
            if kind == "replace":
                replacement = folder / "replacement"
                replacement.write_bytes(path.read_bytes())
                replacement.replace(path)
            elif kind == "mode":
                path.chmod(path.stat().st_mode ^ 0o100)
            elif kind == "mtime":
                info = path.stat()
                os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns + 2000000000))
            else:
                a = folder / "input-verifier_epoch_source"
                b = folder / "input-verifier_epoch_retained"
                temporary = folder / "swap"
                a.rename(temporary)
                b.rename(a)
                temporary.rename(b)
        return result

    monkeypatch.setattr(local, "_read_at", mutate)
    with pytest.raises(preflight.PlanError, match="measurement_changed_between_passes"):
        _run(fixture)
