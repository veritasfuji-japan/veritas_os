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


def test_rcec_workflow_path_only_never_exempts():
    assert route.classify([route.RCEC_WORKFLOW])["historical_review_required"] is True


@pytest.mark.parametrize("event_kind", ["push", "pull_request"])
@pytest.mark.parametrize("case,required", [
    ("exact_addition", False),
    ("wrong_blob", True),
    ("executable", True),
    ("symlink", True),
    ("modify", True),
    ("delete", True),
    ("similar_path", True),
    ("mixed_cage", True),
    ("mixed_router", True),
    ("mixed_unknown", True),
])
def test_workflow_scope_requires_exact_new_regular_blob(
    source_bound_repo, tmp_path, monkeypatch, event_kind, case, required,
):
    git, base = source_bound_repo
    # Test-only pin for a local inert fixture; production constant is separate.
    content = "name: reviewed fixture\n"
    blob = hashlib.sha1(
        b"blob " + str(len(content.encode())).encode() + b"\x00" + content.encode()
    ).hexdigest()
    monkeypatch.setattr(route, "RCEC_WORKFLOW_BLOB", blob)
    target = tmp_path / route.RCEC_WORKFLOW
    target.parent.mkdir(parents=True, exist_ok=True)
    if case in {"modify", "delete"}:
        target.write_text("name: old fixture\n")
        git("add", ".")
        git("commit", "-qm", "existing workflow")
        base = git("rev-parse", "HEAD")
    if event_kind == "pull_request":
        git("checkout", "-qb", "candidate")
    if case == "delete":
        target.unlink()
    elif case == "similar_path":
        target.with_suffix(".yaml").write_text(content)
    elif case == "symlink":
        target.symlink_to("other.yml")
    else:
        target.write_text("name: substituted\n" if case == "wrong_blob" else content)
    if case in {"mixed_cage", "mixed_router", "mixed_unknown"}:
        path = {
            "mixed_cage": "artifacts/cage/extra.json",
            "mixed_router": "scripts/governance/route_cage_historical_review.py",
            "mixed_unknown": ".github/workflows/unknown.yml",
        }[case]
        other = tmp_path / path
        other.parent.mkdir(parents=True, exist_ok=True)
        other.write_text("fixture")
    git("add", "-A")
    if case == "executable":
        target.chmod(0o755)
        git("update-index", "--chmod=+x", route.RCEC_WORKFLOW)
    git("commit", "-qm", "candidate")
    head = git("rev-parse", "HEAD")
    if case == "executable":
        assert git("ls-tree", head, "--", route.RCEC_WORKFLOW) == (
            f"100755 blob {blob}\t{route.RCEC_WORKFLOW}"
        )
    assert git("status", "--porcelain") == ""
    if event_kind == "pull_request":
        git("checkout", "-q", "main")
        git("merge", "--no-ff", "-qm", "synthetic merge", "candidate")
        source = git("rev-parse", "HEAD")
        event = {"pull_request": {"head": {"sha": head}, "base": {"sha": base}}}
    else:
        source = head
        event = {"before": base, "after": head}
    result = route.evaluate(event, source)
    assert result["historical_review_required"] is required
    assert result["legacy_live_gate_satisfied"] is None
    assert result["phase5e_review_ready"] is False
    assert result["execution_authority"] is False


@pytest.mark.parametrize("paths,expected", [
    (["frontend/app/page.tsx"], {"PRODUCT_CI"}),
    (["veritas_os/policy/bind_artifacts.py"], {"PRODUCT_CI", "EVIDENCE_INTEGRITY"}),
    (["veritas_os/logging/redact.py"], {"PRODUCT_CI", "EVIDENCE_INTEGRITY",
                                      "CAGE_HISTORICAL", "ROUTING_REVIEW"}),
    (["artifacts/cage/phase5e-review-manifest.json"], {"PRODUCT_CI", "EVIDENCE_INTEGRITY",
                                                     "CAGE_HISTORICAL", "ROUTING_REVIEW"}),
    (["frontend/app/page.tsx", "artifacts/cage/extra.json"],
     {"PRODUCT_CI", "EVIDENCE_INTEGRITY", "CAGE_HISTORICAL", "ROUTING_REVIEW"}),
    (["scripts/governance/route_cage_historical_review.py"],
     {"PRODUCT_CI", "EVIDENCE_INTEGRITY", "CAGE_HISTORICAL", "ROUTING_REVIEW"}),
    (["unknown.txt"], {"PRODUCT_CI", "EVIDENCE_INTEGRITY",
                       "CAGE_HISTORICAL", "ROUTING_REVIEW"}),
    ([], {"PRODUCT_CI", "EVIDENCE_INTEGRITY", "CAGE_HISTORICAL", "ROUTING_REVIEW"}),
    ([".github/workflows/main.yml"], {"PRODUCT_CI", "ROUTING_REVIEW"}),
    (["veritas_os/api/../policy/file.py"], {"PRODUCT_CI", "EVIDENCE_INTEGRITY",
                                          "CAGE_HISTORICAL", "ROUTING_REVIEW"}),
])
def test_validation_domain_observation_never_authorizes(paths, expected):
    observation = route.classify(paths)["validation_observation"]
    assert set(observation["validation_domains"]) == expected
    assert observation["mode"] == "OBSERVATION_ONLY"
    assert observation["semantic_independence_verified"] is False
    assert observation["authorizes_merge"] is False
    assert observation["changes_historical_routing"] is False


def test_bind_uuid_repair_scope_stays_historical_pending_review():
    paths = [
        "veritas_os/logging/redact.py",
        "veritas_os/policy/bind_artifacts.py",
        "veritas_os/tests/test_bind_artifacts.py",
        "veritas_os/tests/test_bind_target_catalog_consistency.py",
    ]
    result = route.classify(paths)
    assert result["historical_review_required"] is True
    assert result["legacy_live_gate_satisfied"] is None
    assert result["validation_observation"]["unresolved_paths"] == [
        "veritas_os/logging/redact.py",
    ]
    assert "EVIDENCE_INTEGRITY" in result["validation_observation"]["validation_domains"]


def test_observation_does_not_override_exact_reviewed_addition():
    result = route._classify([route.RCEC_WORKFLOW], reviewed_workflow_addition=True)
    assert result["historical_review_required"] is False
    assert result["validation_observation"]["unresolved_paths"] == [route.RCEC_WORKFLOW]
    assert result["validation_observation"]["authorizes_merge"] is False
    assert result["legacy_live_gate_satisfied"] is None

@pytest.mark.parametrize("paths,direct,unverified", [
    (["frontend/app/page.tsx"], {"PRODUCT_CI"},
     {"EVIDENCE_INTEGRITY", "CAGE_HISTORICAL", "ROUTING_REVIEW"}),
    (["veritas_os/audit/trustlog_verify.py"], {"PRODUCT_CI", "EVIDENCE_INTEGRITY"},
     {"CAGE_HISTORICAL", "ROUTING_REVIEW"}),
    (["veritas_os/logging/redact.py"], {"PRODUCT_CI", "EVIDENCE_INTEGRITY"},
     {"CAGE_HISTORICAL", "ROUTING_REVIEW"}),
    (["artifacts/cage/phase5e-review-manifest.json"],
     {"PRODUCT_CI", "EVIDENCE_INTEGRITY", "CAGE_HISTORICAL"}, {"ROUTING_REVIEW"}),
    ([".github/workflows/trustlog-cross-host-preflight.yml"],
     {"PRODUCT_CI", "ROUTING_REVIEW"}, {"EVIDENCE_INTEGRITY", "CAGE_HISTORICAL"}),
    (["veritas_os/audit/trustlog_verify.py", "artifacts/cage/extra.json"],
     {"PRODUCT_CI", "EVIDENCE_INTEGRITY", "CAGE_HISTORICAL"}, {"ROUTING_REVIEW"}),
    (["scripts/governance/route_cage_historical_review.py"],
     {"PRODUCT_CI", "CAGE_HISTORICAL", "ROUTING_REVIEW"}, {"EVIDENCE_INTEGRITY"}),
    (["unknown.txt"], {"PRODUCT_CI"},
     {"EVIDENCE_INTEGRITY", "CAGE_HISTORICAL", "ROUTING_REVIEW"}),
    ([], {"PRODUCT_CI"}, {"EVIDENCE_INTEGRITY", "CAGE_HISTORICAL", "ROUTING_REVIEW"}),
    (["veritas_os/api/../cage/file.py"], {"PRODUCT_CI"},
     {"EVIDENCE_INTEGRITY", "CAGE_HISTORICAL", "ROUTING_REVIEW"}),
])
def test_impact_hints_distinguish_direct_from_unverified(paths, direct, unverified):
    result = route.classify(paths)
    hints = result["validation_observation"]["impact_hints"]
    assert set(hints["direct_domain_hints"]) == direct
    assert set(hints["unverified_domain_impact"]) == unverified
    assert hints["semantic_independence_verified"] is False
    assert hints["authorizes_merge"] is False
    # Advisory distinctions never weaken the existing conservative gate.
    assert result["historical_review_required"] is (not paths or any(
        not route.is_product_path(path) for path in paths
    ))
    assert result["legacy_live_gate_satisfied"] is None
    assert result["phase5e_review_ready"] is False
    assert result["execution_authority"] is False


def test_impact_hints_keep_shared_and_unknown_paths_visible():
    paths = [
        ".github/workflows/trustlog-cross-host-preflight.yml",
        "veritas_os/audit/trustlog_verify.py",
        "unknown.txt",
    ]
    result = route.classify(paths)
    hints = result["validation_observation"]["impact_hints"]
    assert hints["shared_control_path_hints"] == [paths[0]]
    assert hints["unclassified_path_hints"] == [paths[2]]
    assert set(hints["direct_domain_hints"]) == {
        "PRODUCT_CI", "EVIDENCE_INTEGRITY", "ROUTING_REVIEW",
    }
    assert hints["unverified_domain_impact"] == ["CAGE_HISTORICAL"]
    assert result["historical_review_required"] is True
    assert set(result["validation_observation"]["validation_domains"]) == {
        "PRODUCT_CI", "EVIDENCE_INTEGRITY", "ROUTING_REVIEW", "CAGE_HISTORICAL",
    }


def test_impact_hints_do_not_change_reviewed_rcec_transition():
    result = route._classify([route.RCEC_WORKFLOW], reviewed_workflow_addition=True)
    hints = result["validation_observation"]["impact_hints"]
    assert result["historical_review_required"] is False
    assert hints["shared_control_path_hints"] == [route.RCEC_WORKFLOW]
    assert "CAGE_HISTORICAL" in hints["unverified_domain_impact"]
    assert hints["semantic_independence_verified"] is False


def _scope_workflow_text():
    return (route.ROOT / ".github/workflows/veritas-cage-historical-scope.yml").read_text()


def test_scope_workflow_requires_prior_and_candidate_agreement():
    workflow = _scope_workflow_text()
    assert workflow.index("id: base-route") < workflow.index("Exercise scope counterexamples")
    assert workflow.index("id: base-route") < workflow.index("id: route")
    assert "base_historical_review_required: ${{ steps.base-route.outputs.historical_review_required }}" in workflow
    assert "historical_review_required: ${{ steps.route.outputs.historical_review_required }}" in workflow
    assert "always() && (needs.scope-policy.result != 'success' || needs.scope-policy.outputs.base_historical_review_required != 'false' || needs.scope-policy.outputs.historical_review_required != 'false')" in workflow
    assert "uses: ./.github/workflows/veritas-cage-phase5e.yml" in workflow
    assert "continue-on-error:" not in workflow


@pytest.mark.parametrize("kind", ["pull_request", "push", "invalid_base", "missing_blob"])
def test_prior_policy_loader_uses_git_blob_not_candidate_checkout(tmp_path, kind):
    """Exercise the workflow's actual inline loader with synthetic Git inputs."""
    import json
    import os
    import sys
    import textwrap
    from pathlib import Path

    workflow = _scope_workflow_text()
    script = workflow.split("python -I -S - <<'PY'\n", 1)[1].split("\n          PY\n", 1)[0]
    script = textwrap.dedent(script)
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args]).decode().strip()

    git("init", "-q")
    git("config", "user.email", "scope-fixture@example.invalid")
    git("config", "user.name", "scope-fixture")
    policy = repo / "scripts/governance/route_cage_historical_review.py"
    policy.parent.mkdir(parents=True)
    (repo / "README").write_text("base fixture")
    if kind != "missing_blob":
        policy.write_text(
            "import sys\nfrom pathlib import Path\n"
            "assert sys.flags.isolated and sys.flags.no_site\n"
            "assert Path(__file__).resolve().parents[2] == Path.cwd()\n"
            "Path(sys.argv[sys.argv.index('--github-output') + 1]).write_text("
            "'historical_review_required=true\\n')\n"
        )
    git("add", ".")
    git("commit", "-qm", "prior policy fixture")
    base = git("rev-parse", "HEAD")
    policy.write_text("raise RuntimeError('candidate policy must not execute')\n")
    git("add", ".")
    git("commit", "-qm", "candidate policy fixture")
    source = git("rev-parse", "HEAD")
    if kind == "pull_request":
        event = {"pull_request": {"base": {"sha": base}}}
    else:
        event = {"before": "0" * 40 if kind == "invalid_base" else base}
    event_path = tmp_path / "event.json"
    event_path.write_text(json.dumps(event))
    output = tmp_path / "output"
    env = dict(os.environ, GITHUB_WORKSPACE=str(repo),
               GITHUB_EVENT_PATH=str(event_path), GITHUB_SHA=source,
               GITHUB_OUTPUT=str(output))
    result = subprocess.run([sys.executable, "-I", "-S", "-"], input=script,
                            text=True, capture_output=True, env=env, timeout=15)
    if kind in ("invalid_base", "missing_blob"):
        assert result.returncode != 0
        assert not output.exists()
    else:
        assert result.returncode == 0, result.stderr
        assert output.read_text() == "historical_review_required=true\n"
