"""Negative scope tests; never simulate a successful live artifact audit."""
from pathlib import Path
import subprocess

import pytest

from scripts.governance import route_cage_historical_review as route


HEALTH_PR_PATHS = [
    ".github/workflows/main.yml",
    ".github/workflows/production-validation.yml",
    "docs/en/operations/security-hardening.md",
    "docs/en/validation/bind-coverage-evidence.latest.json",
    "docs/en/validation/bind-coverage-evidence.latest.md",
    "docs/ja/operations/enterprise_slo_sli_runbook_ja.md",
    "docs/ja/operations/security-hardening.md",
    "openapi.yaml",
    "packages/types/src/index.test.ts",
    "packages/types/src/index.ts",
    "veritas_os/api/routes_system.py",
    "veritas_os/policy/bind_coverage.py",
    "veritas_os/tests/test_api_backend_improvements.py",
    "veritas_os/tests/test_api_extra.py",
    "veritas_os/tests/test_backend_improvements.py",
    "veritas_os/tests/test_health_disclosure_boundary.py",
    "veritas_os/tests/test_observability_metrics.py",
    "veritas_os/tests/test_pg_metrics.py",
    "veritas_os/tests/test_production_compose_governance.py",
    "veritas_os/tests/test_production_smoke.py",
    "veritas_os/tests/unit/test_coverage_consolidated_ext.py",
    "veritas_os/tests/unit/test_server_api.py",
]


def test_health_pr_is_product_only_without_claiming_legacy_success():
    result = route.classify(HEALTH_PR_PATHS)
    assert result["scope"] == "PRODUCT_ONLY"
    assert result["historical_review_required"] is False
    assert result["legacy_live_gate_satisfied"] is None
    assert result["phase5e_review_ready"] is False
    assert result["execution_authority"] is False


@pytest.mark.parametrize("path", [
    "artifacts/cage/phase5e-review-manifest.json",
    "artifacts/cage/phase5e-baseline-transition-v1.json",
    ".github/workflows/veritas-cage-phase5e.yml",
    ".github/workflows/veritas-cage-phase5e-rebaseline.yml",
    ".github/workflows/veritas-cage-baseline-transition.yml",
    ".github/workflows/veritas-cage-historical-scope.yml",
    "scripts/governance/verify_cage_baseline_transition.py",
    "scripts/governance/route_cage_historical_review.py",
    "tests/governance/test_cage_phase5e_review_packet.py",
    "docs/en/validation/veritas-cage-phase5e-review-packet.md",
    "veritas_os/api/cage_provider.py",
    "veritas_os/core/CAGE.py",
    "veritas_os/tests/test_Cage_runtime.py",
    "requirements.txt",
    "pyproject.toml",
    "Dockerfile",
    ".github/workflows/unknown.yml",
    "veritas_os/api/../policy/file.py",
    "veritas_os/api//file.py",
    "/veritas_os/api/file.py",
    "veritas_os/api/\\file.py",
    "unknown.txt",
])
def test_mixed_or_unknown_scope_never_exempt(path):
    result = route.classify(HEALTH_PR_PATHS + [path])
    assert result["historical_review_required"] is True
    assert result["legacy_live_gate_satisfied"] is None
    assert result["phase5e_review_ready"] is False


def test_empty_diff_not_exempt():
    assert route.classify([])["historical_review_required"] is True


def test_current_frozen_contract_is_exact():
    route.check_frozen(
        lambda p: (route.ROOT / p).read_bytes(),
        lambda p: route.show(route.ANCHOR, p),
    )


@pytest.mark.parametrize("path", route.FROZEN + (route.LEGACY,))
def test_changed_frozen_input_rejected(path):
    anchor = {p: route.show(route.ANCHOR, p) for p in route.FROZEN + (route.LEGACY,)}
    current = dict(anchor)
    current[route.LEGACY] = route.normalized_legacy(anchor[route.LEGACY])
    current[path] += b"\n# unauthorized mutation\n"
    with pytest.raises(ValueError):
        route.check_frozen(current.__getitem__, anchor.__getitem__)


def test_additive_custody_test_is_allowed_without_changing_original_audit():
    anchor = {p: route.show(route.ANCHOR, p) for p in route.FROZEN + (route.LEGACY,)}
    current = dict(anchor)
    current[route.LEGACY] = route.normalized_legacy(anchor[route.LEGACY]).replace(
        route.LEGACY_TEST.encode(), route.ADDITIVE_CUSTODY_TEST.encode()
    )
    route.check_frozen(current.__getitem__, anchor.__getitem__)


def test_no_continue_on_error_or_api_gate_removal():
    anchor = {p: route.show(route.ANCHOR, p) for p in route.FROZEN + (route.LEGACY,)}
    current = dict(anchor)
    current[route.LEGACY] = route.normalized_legacy(anchor[route.LEGACY]).replace(
        b"    timeout-minutes: 10", b"    timeout-minutes: 10\n    continue-on-error: true"
    )
    with pytest.raises(ValueError):
        route.check_frozen(current.__getitem__, anchor.__getitem__)


def test_full_git_diff_detects_renamed_evidence_and_more_than_300_paths(tmp_path, monkeypatch):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(tmp_path), *args])
    git("init", "-q")
    git("config", "user.email", "scope-fixture@example.invalid")
    git("config", "user.name", "scope-fixture")
    old = tmp_path / "artifacts/cage/old.json"
    old.parent.mkdir(parents=True)
    old.write_text("{}")
    git("add", ".")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD").decode().strip()
    product = tmp_path / "veritas_os/api"
    product.mkdir(parents=True)
    old.rename(product / "renamed.json")
    for i in range(305):
        (product / f"file_{i:03d}.py").write_text("# fixture")
    git("add", "-A")
    git("commit", "-qm", "change")
    head = git("rev-parse", "HEAD").decode().strip()
    monkeypatch.setattr(route, "ROOT", tmp_path)
    paths = route.changed_paths(base, head)
    assert len(paths) == 307
    assert "artifacts/cage/old.json" in paths
    assert route.classify(paths)["historical_review_required"] is True


@pytest.fixture
def source_bound_repo(tmp_path, monkeypatch):
    # Build a real local Git graph. Fixture commits are not historical proof.
    originals = {p: route.show(route.ANCHOR, p) for p in route.FROZEN + (route.LEGACY,)}

    def git(*args):
        return subprocess.check_output(["git", "-C", str(tmp_path), *args]).decode().strip()

    git("init", "-q", "-b", "main")
    git("config", "user.email", "scope-fixture@example.invalid")
    git("config", "user.name", "scope-fixture")
    for name, content in originals.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    git("add", ".")
    git("commit", "-qm", "historical fixture")
    anchor = git("rev-parse", "HEAD")
    (tmp_path / route.LEGACY).write_bytes(route.normalized_legacy(originals[route.LEGACY]))
    git("add", ".")
    git("commit", "-qm", "routing fixture")
    base = git("rev-parse", "HEAD")
    monkeypatch.setattr(route, "ROOT", tmp_path)
    monkeypatch.setattr(route, "ANCHOR", anchor)
    return git, base


@pytest.mark.parametrize("changed_path,required", [
    ("veritas_os/api/routes_system.py", False),
    ("artifacts/cage/phase5e-baseline-transition-v1.json", True),
    ("requirements.txt", True),
])
def test_real_merge_graph_routes_product_and_review_changes(source_bound_repo, tmp_path, changed_path, required):
    git, base = source_bound_repo
    git("checkout", "-qb", "candidate")
    path = tmp_path / changed_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("fixture")
    git("add", ".")
    git("commit", "-qm", "candidate")
    head = git("rev-parse", "HEAD")
    git("checkout", "-q", "main")
    git("merge", "--no-ff", "-qm", "synthetic merge", "candidate")
    source = git("rev-parse", "HEAD")
    result = route.evaluate({"pull_request": {"head": {"sha": head}, "base": {"sha": base}}}, source)
    assert result["historical_review_required"] is required
    assert result["source_sha"] == source
    assert result["phase5e_review_ready"] is False
    assert result["legacy_live_gate_satisfied"] is None
    with pytest.raises(ValueError, match="parents"):
        route.evaluate({"pull_request": {"head": {"sha": base}, "base": {"sha": base}}}, source)


def test_missing_push_history_cannot_earn_exemption(source_bound_repo):
    git, base = source_bound_repo
    with pytest.raises(ValueError, match="prior commit unavailable"):
        route.evaluate({"before": "0" * 40, "after": base}, base)


def test_real_pr_2679_paths_remain_review_scoped():
    paths = [
        ".github/workflows/veritas-cage-baseline-transition.yml",
        ".github/workflows/veritas-cage-phase5a-reproduction.yml",
        ".github/workflows/veritas-cage-phase5e-rebaseline.yml",
        ".github/workflows/veritas-cage-phase5e.yml",
        "artifacts/cage/phase5-custody-observation-2026-12-16.json",
        "artifacts/cage/phase5e-baseline-transition-v1.json",
        "artifacts/cage/phase5e-rebaseline-candidate-v1.json",
        "docs/en/validation/veritas-cage-evidence-baseline-transition-v1.md",
        "docs/en/validation/veritas-cage-phase5-original-evidence-custody.md",
        "scripts/governance/verify_cage_baseline_transition.py",
        "scripts/governance/verify_cage_phase5_original_custody.py",
        "scripts/governance/verify_cage_phase5_rebaseline.py",
        "tests/governance/test_cage_baseline_transition.py",
        "tests/governance/test_cage_phase5_original_custody.py",
        "tests/governance/test_cage_phase5_rebaseline.py",
    ]
    assert route.classify(paths)["historical_review_required"] is True
    assert route.classify(paths + HEALTH_PR_PATHS)["historical_review_required"] is True
