"""Negative scope tests; never simulate a successful live artifact audit."""
import hashlib
import subprocess

import pytest

from scripts.governance import route_cage_historical_review as route


# Exact Git blob identities independently fetched from the frozen main anchor.
# Ordinary test shards must not require objects omitted by depth-one checkout.
# The dedicated routing job still checks the actual anchor commit and full
# Git graph in production; this helper only supplies unit-test inputs.
ANCHOR_BLOBS = {
    "artifacts/cage/phase5e-review-manifest.json": "f6e63a3d0ac48f2b054ba60e49240f2abb071ed5",
    "docs/en/validation/veritas-cage-phase5e-review-packet.md": "0227144197d1f6db438ad00598522d6095b043f4",
    "tests/governance/test_cage_phase5e_review_packet.py": "164f0fb6aacd4d6dc79d5fd1e6f6d938f89709ff",
    route.LEGACY: "d0f9d428c6773034253db6f00db62b1de3f1a701",
}


def frozen_test_inputs(root=route.ROOT):
    data = {p: (root / p).read_bytes() for p in ANCHOR_BLOBS}
    workflow = data[route.LEGACY]
    assert workflow.count(route.NEW_TRIGGER.encode()) == 1
    workflow = workflow.replace(route.NEW_TRIGGER.encode(), route.OLD_TRIGGER.encode())
    workflow = workflow.replace(route.ADDITIVE_CUSTODY_TEST.encode(), route.LEGACY_TEST.encode())
    data[route.LEGACY] = workflow
    for path, content in data.items():
        blob = b"blob " + str(len(content)).encode() + b"\x00" + content
        assert hashlib.sha1(blob).hexdigest() == ANCHOR_BLOBS[path], path
    return data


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
    anchor = frozen_test_inputs()
    route.check_frozen(
        lambda p: (route.ROOT / p).read_bytes(),
        anchor.__getitem__,
    )


@pytest.mark.parametrize("path", route.FROZEN + (route.LEGACY,))
def test_changed_frozen_input_rejected(path):
    anchor = frozen_test_inputs()
    current = dict(anchor)
    current[route.LEGACY] = route.normalized_legacy(anchor[route.LEGACY])
    current[path] += b"\n# unauthorized mutation\n"
    with pytest.raises(ValueError):
        route.check_frozen(current.__getitem__, anchor.__getitem__)


def test_additive_custody_test_is_allowed_without_changing_original_audit():
    anchor = frozen_test_inputs()
    current = dict(anchor)
    current[route.LEGACY] = route.normalized_legacy(anchor[route.LEGACY]).replace(
        route.LEGACY_TEST.encode(), route.ADDITIVE_CUSTODY_TEST.encode()
    )
    route.check_frozen(current.__getitem__, anchor.__getitem__)


def test_no_continue_on_error_or_api_gate_removal():
    anchor = frozen_test_inputs()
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
    originals = frozen_test_inputs()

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


def test_shallow_checkout_unit_inputs_and_runtime_refusal(source_bound_repo, tmp_path, monkeypatch):
    git, base = source_bound_repo
    shallow = tmp_path / "shallow"
    subprocess.check_call(["git", "clone", "--quiet", "--depth=1", tmp_path.as_uri(), str(shallow)])
    assert subprocess.check_output(
        ["git", "-C", str(shallow), "rev-parse", "--is-shallow-repository"],
        text=True,
    ).strip() == "true"
    anchor = frozen_test_inputs(shallow)
    route.check_frozen(lambda p: (shallow / p).read_bytes(), anchor.__getitem__)
    monkeypatch.setattr(route, "ROOT", shallow)
    # The real routing gate must still refuse to evaluate without the
    # pinned historical commit. A test fixture is never a runtime fallback.
    with pytest.raises(subprocess.CalledProcessError):
        route.evaluate({"before": route.ANCHOR, "after": base}, base)


def test_shallow_compatible_inputs_reject_mutated_frozen_bytes(tmp_path):
    for path in ANCHOR_BLOBS:
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((route.ROOT / path).read_bytes())
    assert frozen_test_inputs(tmp_path) == frozen_test_inputs()
    target = tmp_path / route.FROZEN[0]
    target.write_bytes(target.read_bytes() + b"\n")
    with pytest.raises(AssertionError):
        frozen_test_inputs(tmp_path)


RCEC_SPEC = "docs/en/architecture/required-control-evidence-commitment-v1.md"


def test_rcec_spec_only_routes_product_without_legacy_success():
    result = route.classify([RCEC_SPEC])
    assert result["scope"] == "PRODUCT_ONLY"
    assert result["historical_review_required"] is False
    assert result["non_product_paths"] == []
    assert result["legacy_live_gate_satisfied"] is None
    assert result["phase5e_review_ready"] is False
    assert result["execution_authority"] is False
    assert result["scope_is_not_legacy_verification"] is True


@pytest.mark.parametrize("path", [
    "docs/en/architecture/required-control-evidence-commitment-v2.md",
    "docs/en/architecture/unknown.md",
    "docs/en/architecture/cage-rcec.md",
    "docs/ja/architecture/required-control-evidence-commitment-v1.md",
    RCEC_SPEC + ".bak",
    "scripts/governance/route_cage_historical_review.py",
    "tests/governance/test_cage_historical_review_scope.py",
    "artifacts/cage/phase5e-review-manifest.json",
    route.LEGACY,
])
def test_rcec_spec_does_not_exempt_other_paths(path):
    result = route.classify([RCEC_SPEC, path])
    assert result["scope"] == "HISTORICAL_REVIEW_REQUIRED"
    assert result["historical_review_required"] is True
    assert result["non_product_paths"] == [path]
    assert result["legacy_live_gate_satisfied"] is None
    assert result["phase5e_review_ready"] is False
    assert result["execution_authority"] is False


RCEC_INVENTORY_PATHS = [
    "scripts/governance/audit_rcec_route_inventory.py",
    "artifacts/rcec/route-inventory-baseline-v1.json",
    "docs/en/operations/rcec-route-inventory-v1.md",
    "veritas_os/tests/test_rcec_route_inventory.py",
]


@pytest.mark.parametrize("paths", [[p] for p in RCEC_INVENTORY_PATHS] + [RCEC_INVENTORY_PATHS])
def test_rcec_inventory_routes_product_without_legacy_success(paths):
    result = route.classify(paths)
    assert result["scope"] == "PRODUCT_ONLY"
    assert result["historical_review_required"] is False
    assert result["non_product_paths"] == []
    assert result["legacy_live_gate_satisfied"] is None
    assert result["phase5e_review_ready"] is False
    assert result["execution_authority"] is False
    assert result["scope_is_not_legacy_verification"] is True


@pytest.mark.parametrize("path", [
    "scripts/governance/audit_rcec_route_inventory_v2.py",
    "scripts/governance/audit_rcec_route_inventory.py.bak",
    "scripts/governance/unknown.py",
    "artifacts/rcec/route-inventory-baseline-v2.json",
    "artifacts/rcec/route-inventory-baseline-v1.json.bak",
    "artifacts/rcec/unknown.json",
    "artifacts/cage/phase5e-review-manifest.json",
    "scripts/governance/route_cage_historical_review.py",
    "tests/governance/test_cage_historical_review_scope.py",
    route.LEGACY,
])
def test_rcec_inventory_never_exempts_mixed_or_unknown_paths(path):
    result = route.classify(RCEC_INVENTORY_PATHS + [path])
    assert result["scope"] == "HISTORICAL_REVIEW_REQUIRED"
    assert result["historical_review_required"] is True
    assert result["non_product_paths"] == [path]
    assert result["legacy_live_gate_satisfied"] is None
    assert result["phase5e_review_ready"] is False
    assert result["execution_authority"] is False


def test_rcec_issuer_requires_reviewed_content_not_path_alone():
    path = route._RCEC_ISSUER_PATH
    assert not route.is_product_path(path)
    assert route.classify([path])["historical_review_required"] is True
    assert route.classify([path], reviewed_rcec_issuer=1)["historical_review_required"] is True
    result = route.classify([path], reviewed_rcec_issuer=True)
    assert result["scope"] == "PRODUCT_ONLY"
    assert result["legacy_live_gate_satisfied"] is None
    assert result["phase5e_review_ready"] is False
    assert result["execution_authority"] is False
    assert result["scope_is_not_legacy_verification"] is True


@pytest.mark.parametrize("path", [
    "scripts/validation/unknown.py",
    "scripts/validation/rcec_current_issuer.py.bak",
    "scripts/validation/rcec_current_issuer_v2.py",
    "scripts/validation/issuer_checkpoint_custody.py",
    "scripts/validation/issuer_checkpoint_head.py",
    "scripts/governance/route_cage_historical_review.py",
    "tests/governance/test_cage_historical_review_scope.py",
    "artifacts/cage/phase5e-review-manifest.json",
    route.LEGACY,
    "requirements.txt",
])
def test_reviewed_issuer_does_not_exempt_mixed_paths(path):
    result = route.classify([route._RCEC_ISSUER_PATH, path], reviewed_rcec_issuer=True)
    assert result["scope"] == "HISTORICAL_REVIEW_REQUIRED"
    assert result["non_product_paths"] == [path]
    assert result["legacy_live_gate_satisfied"] is None
    assert result["phase5e_review_ready"] is False
    assert result["execution_authority"] is False


@pytest.mark.parametrize("event_kind", ["pr", "push"])
@pytest.mark.parametrize("fault", [
    "none", "changed_issuer", "changed_dependency", "missing_dependency",
    "symlink", "deleted_issuer", "mixed_policy", "mixed_unknown",
])
def test_rcec_issuer_real_git_content_bound_scope(
    source_bound_repo, tmp_path, monkeypatch, event_kind, fault,
):
    # Synthetic fixture blobs test the real Git comparison. The hard-coded
    # reviewed production blob identities remain unchanged in production.
    git, _ = source_bound_repo
    issuer = route._RCEC_ISSUER_PATH
    dependencies = [p for p in route._RCEC_ISSUER_REVIEWED_BLOBS if p != issuer]
    reviewed = {}
    for name in [issuer, *dependencies]:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("reviewed fixture: " + name)
        reviewed[name] = git("hash-object", name)
    monkeypatch.setattr(route, "_RCEC_ISSUER_REVIEWED_BLOBS", reviewed)
    # Pre-existing ETR dependencies; issuer new except deletion control.
    if fault != "deleted_issuer":
        (tmp_path / issuer).unlink()
    git("add", ".")
    git("commit", "-qm", "ETR dependency baseline")
    base = git("rev-parse", "HEAD")
    if event_kind == "pr":
        git("checkout", "-qb", "candidate")
    path = tmp_path / issuer
    if fault == "deleted_issuer":
        path.unlink()
    elif fault == "symlink":
        path.symlink_to("issuer_checkpoint_head.py")
    else:
        path.write_text("reviewed fixture: " + issuer)
    if fault == "changed_issuer":
        path.write_text("unreviewed")
    elif fault == "changed_dependency":
        (tmp_path / dependencies[0]).write_text("unreviewed")
    elif fault == "missing_dependency":
        (tmp_path / dependencies[0]).unlink()
    elif fault in ("mixed_policy", "mixed_unknown"):
        other = tmp_path / (
            "scripts/governance/route_cage_historical_review.py"
            if fault == "mixed_policy" else "scripts/validation/unknown.py"
        )
        other.parent.mkdir(parents=True, exist_ok=True)
        other.write_text("unreviewed")
    git("add", ".")
    git("commit", "-qm", "issuer candidate")
    head = git("rev-parse", "HEAD")
    if event_kind == "pr":
        git("checkout", "-q", "main")
        git("merge", "--no-ff", "-qm", "synthetic merge", "candidate")
        event = {"pull_request": {"head": {"sha": head}, "base": {"sha": base}}}
    else:
        event = {"before": base, "after": head}
    source = git("rev-parse", "HEAD")
    result = route.evaluate(event, source)
    assert result["historical_review_required"] is (fault != "none")
    assert result["rcec_issuer_reviewed_blob_match"] is (
        fault in ("none", "mixed_policy", "mixed_unknown")
    )
    assert result["legacy_live_gate_satisfied"] is None
    assert result["phase5e_review_ready"] is False
    assert result["execution_authority"] is False


def test_rcec_issuer_reviewed_blob_roster_exact():
    assert route._RCEC_ISSUER_REVIEWED_BLOBS == {
        "scripts/validation/rcec_current_issuer.py": "164cbcbef53063ed208536f0273a7a604575d778",
        "scripts/validation/issuer_checkpoint_custody.py": "1840bf6b6d6f68ed700c797173e53f9d56ff056c",
        "scripts/validation/issuer_checkpoint_head.py": "69d88ce75ea5f25127c3009212256e72ff6652a0",
    }
