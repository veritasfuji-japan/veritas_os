"""Bounded route inventory regression and refusal tests."""
import json
import subprocess

import pytest

from scripts.governance import audit_rcec_route_inventory as audit


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args]).decode().strip()


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.name", "RCEC test")
    git(tmp_path, "config", "user.email", "rcec@example.invalid")
    path = tmp_path / "veritas_os/policy/example.py"
    path.parent.mkdir(parents=True)
    path.write_text("from example import consume_once as claim\nclaim(None)\n", encoding="utf-8")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "baseline")
    commit = git(tmp_path, "rev-parse", "HEAD")
    files = audit.read_tree(tmp_path, commit)
    baseline = {
        "format_version": "rcec-route-inventory-baseline/v1",
        "source_commit": commit,
        "source_tree": git(tmp_path, "rev-parse", "HEAD^{tree}"),
        "scope": list(audit.PREFIXES), "suffixes": list(audit.SUFFIXES),
        "files": [
            {"path": name, "mode": mode, "blob_sha": sha}
            for name, (mode, sha) in sorted(files.items())
        ],
        "review_status": "BASELINE_ONLY_NOT_ENROLLMENT",
        "execution_authority": False,
    }
    return tmp_path, commit, baseline


def run(repo, commit=None):
    root, original, baseline = repo
    return audit.audit(root, commit or original, json.dumps(baseline).encode())


def test_baseline_match_never_authorizes(repo):
    report = run(repo)
    assert report["status"] == "STATIC_BASELINE_MATCH"
    assert report["candidate_call_count"] == 1
    assert report["candidate_calls"][0]["candidate_names"] == ["consume_once"]
    assert report["candidate_calls"][0]["classification"] == "UNREVIEWED_CANDIDATE"
    assert report["all_routes_proven"] is False
    assert report["execution_authority"] is False
    assert report["enrollment_approved"] is False
    assert report["measurement_admission"] == "NO-GO"


@pytest.mark.parametrize("mode", ["added", "removed", "changed", "syntax"])
def test_source_drift_and_parse_error(repo, mode):
    root, _, _ = repo
    path = root / "veritas_os/policy/example.py"
    if mode == "added":
        path.with_name("new.py").write_text("obj.send_once()\n", encoding="utf-8")
    elif mode == "removed":
        path.unlink()
    elif mode == "syntax":
        path.write_text("def invalid(\n", encoding="utf-8")
    else:
        path.write_text("obj.apply()\n", encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "drift")
    report = run(repo, git(root, "rev-parse", "HEAD"))
    assert report["status"] == "REVIEW_REQUIRED"
    assert report["read_or_parse_errors" if mode == "syntax" else mode]
    assert report["execution_authority"] is False


def test_worktree_is_not_attested(repo):
    root, _, _ = repo
    (root / "veritas_os/policy/example.py").write_text("obj.apply()\n", encoding="utf-8")
    report = run(repo)
    assert report["status"] == "STATIC_BASELINE_MATCH"
    assert report["working_tree_attested"] is False


def test_attribute_and_alias_candidates():
    calls = audit.discover_calls("example.py", b"from a import send_once as send\nsend()\nobj.consume_once()\n")
    assert [row["candidate_names"] for row in calls] == [["send_once"], ["consume_once"]]


@pytest.mark.parametrize("field,value", [
    ("execution_authority", True), ("scope", []), ("files", []),
])
def test_malformed_baseline_refused(repo, field, value):
    _, _, baseline = repo
    baseline[field] = value
    with pytest.raises(ValueError):
        run(repo)


def test_baseline_replacement_not_consistent_with_fixed_commit(repo):
    _, _, baseline = repo
    baseline["files"][0]["blob_sha"] = "0" * 40
    with pytest.raises(ValueError, match="BASELINE_CONTENT_MISMATCH"):
        run(repo)


def test_duplicate_json_key_refused():
    with pytest.raises(ValueError, match="DUPLICATE_JSON_KEY"):
        audit.read_baseline(b'{"files": [], "files": []}')


def test_non_python_changes_are_tracked(repo):
    root, _, _ = repo
    (root / "veritas_os/policy/query.sql").write_text("SELECT 1;\n", encoding="utf-8")
    git(root, "add", ".")
    git(root, "commit", "-qm", "sql")
    report = run(repo, git(root, "rev-parse", "HEAD"))
    assert report["added"] == ["veritas_os/policy/query.sql"]
    assert report["non_python_byte_checked"] == 1
    assert report["status"] == "REVIEW_REQUIRED"
