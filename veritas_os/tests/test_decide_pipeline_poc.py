"""Reviewer-boundary tests for the Decision Pipeline PoC runner."""

from __future__ import annotations

import json
import inspect
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
RUNNER = REPO_ROOT / "scripts/run_decide_pipeline_poc.py"


def _run(tmp_path: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    """Run the proof in a fresh interpreter so import-time paths are isolated."""
    report = tmp_path / "report.json"
    environment = dict(os.environ)
    for name in (
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GOOGLE_API_KEY",
        "OPENROUTER_API_KEY",
    ):
        environment.pop(name, None)
    return subprocess.run(
        [sys.executable, str(RUNNER), "--report", str(report), *arguments],
        cwd=REPO_ROOT,
        env=environment,
        capture_output=True,
        check=False,
        text=True,
        timeout=120,
    )


@pytest.mark.integration
def test_real_decide_route_generates_strict_evidence(tmp_path: Path) -> None:
    """The authenticated real route must produce linked encrypted evidence."""
    result = _run(tmp_path)

    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert report["route"] == "POST /v1/decide"
    assert report["authenticated_http_route_exercised"]
    assert report["permission_decide_exercised"]
    assert report["request_validation_exercised"]
    assert report["controlled_provider_calls"] > 0
    assert report["kernel_decide_calls"] > 0
    assert report["kernel_decide_successful_calls"] > 0
    assert report["outbound_provider_network_calls"] == 0
    assert report["gate_decision"] == "proceed"
    assert report["trustlog_append_verified"]
    assert report["trustlog_chain_verified"]
    assert report["replay_artifact_verified"]
    assert report["execution_intent_created"] is False
    assert report["bind_invoked"] is False
    assert report["webhook_bind_adapter_invoked"] is False
    assert report["external_effect_occurred"] is False
    assert report["human_approval_fabricated"] is False
    assert report["authority_evidence_fabricated"] is False


@pytest.mark.integration
def test_proof_fails_after_http_200_when_ledger_verification_fails(
    tmp_path: Path,
) -> None:
    """TrustLog verification is stricter than ordinary route success."""
    result = _run(tmp_path, "--force-verify-failure")

    assert result.returncode != 0
    assert "HTTP_ROUTE               PASS" in result.stdout
    assert "TRUSTLOG                 FAIL" in result.stdout
    assert "RESULT                   FAIL" in result.stdout
    assert not (tmp_path / "report.json").exists()


@pytest.mark.integration
def test_proof_fails_without_encryption_material(tmp_path: Path) -> None:
    """Missing encryption material must stop before HTTP admission."""
    result = _run(tmp_path, "--omit-encryption-key")

    assert result.returncode == 1, result.stdout + result.stderr
    assert f"{'API_STARTUP':<24} REFUSED" in result.stdout
    assert f"{'STARTUP_REFUSAL_VERIFIED':<24} PASS" in result.stdout
    for label in ("HTTP_ROUTE", "PIPELINE_KERNEL", "CONTROLLED_PROVIDER", "TRUSTLOG"):
        assert f"{label:<24} NOT RUN" in result.stdout
    assert f"{'RESULT':<24} FAIL" in result.stdout
    assert not (tmp_path / "report.json").exists()
    refusal = json.loads((tmp_path / "report.startup-refusal.json").read_text(encoding="utf-8"))
    assert refusal["result"] == "FAIL"
    assert refusal["failure_stage"] == "api_startup"
    assert refusal["failure_category"] == "trustlog_encryption_key_unavailable"
    assert refusal["startup_refusal_verified"] is True
    for name in (
        "security_startup_complete", "security_startup_pid_present",
        "lifespan_entered", "authenticated_http_route_exercised",
        "trustlog_record_written", "trustlog_append_verified", "positive_proof_generated",
    ):
        assert refusal[name] is False
    for name in ("http_requests_attempted", "kernel_decide_calls",
                 "kernel_decide_successful_calls", "controlled_provider_calls"):
        assert refusal[name] == 0


@pytest.mark.integration
def test_kernel_exception_and_pipeline_fallback_cannot_pass(tmp_path: Path) -> None:
    """HTTP fallback must fail proof when the real kernel does not return."""
    result = _run(tmp_path, "--force-kernel-failure")

    assert result.returncode != 0
    assert "HTTP_ROUTE               PASS" in result.stdout
    assert "PIPELINE_KERNEL          FAIL" in result.stdout
    assert "RESULT                   FAIL" in result.stdout
    assert not (tmp_path / "report.json").exists()


@pytest.mark.asyncio
async def test_kernel_observer_preserves_signature_and_counts_success() -> None:
    """The observer must be transparent to signature-based core dispatch."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("decide_poc_runner", RUNNER)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    async def kernel_decide(
        context: dict[str, object],
        query: str,
        alternatives: list[dict[str, object]],
        min_evidence: int = 1,
    ) -> dict[str, object]:
        return {"query": query, "min_evidence": min_evidence}

    counters = {"calls": 0, "successful_calls": 0}
    observer = module._observed_kernel_decide(kernel_decide, counters)

    assert inspect.signature(observer) == inspect.signature(kernel_decide)
    result = await observer({}, "query", [], 2)
    assert result == {"query": "query", "min_evidence": 2}
    assert counters == {"calls": 1, "successful_calls": 1}


def test_runner_controls_only_central_llm_seam_and_keeps_bind_separate() -> None:
    """Static boundary guard prevents broad runtime mocks and bind imports."""
    source = RUNNER.read_text(encoding="utf-8")

    assert 'patch.object(llm_client, "chat", controlled_chat)' in source
    assert "decision_kernel, \"decide\", observed_kernel_decide" in source
    assert "result = await original_kernel_decide(*args, **kwargs)" in source
    assert "patch.object(server, \"get_decision_pipeline\"" not in source
    assert "WebhookBindAdapter" not in source
    assert "ExecutionIntent" not in source
    assert "external_bind_poc" not in source


def test_normalized_projection_is_stable_and_contains_no_fixture_secret() -> None:
    """Stable inputs hash identically and no credential is committed."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("decide_poc_runner", RUNNER)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    fixture = module._request_fixture()
    transcript = json.loads(module.FIXTURE_PATH.read_text(encoding="utf-8"))

    assert module._digest(fixture) == module._digest(module._request_fixture())
    assert module._digest(transcript) == module._digest(transcript)
    serialized = RUNNER.read_text(encoding="utf-8") + json.dumps(transcript)
    assert "OPENAI_API_KEY=" not in serialized
    assert "VERITAS_ENCRYPTION_KEY=" not in serialized
