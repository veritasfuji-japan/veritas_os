#!/usr/bin/env python3
"""Prove a secure canonical decision-to-synthetic-external-Bind lineage."""

from __future__ import annotations

import argparse
import asyncio
import base64
from datetime import UTC, datetime, timedelta
import importlib
import json
import os
from pathlib import Path
import secrets
import shutil
import sys
import tempfile
from typing import Any
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from examples.external_bind_poc.poc import (  # noqa: E402
    FIXED_TIMESTAMP,
    LocalFixture,
    SNAPSHOT,
    _adapter,
)
from scripts.run_decide_pipeline_poc import (  # noqa: E402
    FIXTURE_PATH,
    _configure_environment,
    _observed_kernel_decide,
    _request_fixture,
)
from veritas_os.governance.action_contracts import (  # noqa: E402
    ActionClassContract,
)
from veritas_os.governance.authority_evidence import (  # noqa: E402
    ApprovedAuthorityEvidenceVerifier,
    AuthorityEvidence,
    AuthorityEvidenceSignerPolicy,
    AuthorityEvidenceVerifierPolicy,
    AuthorityRevocationPolicy,
    AuthorityRevocationVerificationResult,
    VerificationResult,
    authority_signature_payload,
    verify_authority_evidence_artifact_to_proof,
)
from veritas_os.governance.authority_evidence_signing import (  # noqa: E402
    TrustedEd25519AuthorityVerifier,
)
from veritas_os.governance.canonical_decision_artifact import (  # noqa: E402
    CanonicalDecisionArtifact,
    verify_canonical_decision_artifact,
)
from veritas_os.governance.runtime_authority import (  # noqa: E402
    RuntimeAuthorityValidator,
)
from veritas_os.policy.bind_artifacts import (  # noqa: E402
    FinalOutcome,
    hash_execution_intent,
)
from veritas_os.policy.bind_core import execute_bind_adjudication  # noqa: E402
from veritas_os.policy.bind_execution_capability import (  # noqa: E402
    _mint_consumed_authorization_lineage,
    _transport_consumed_authorization_lineage,
)
from veritas_os.policy.live_adapter_bind_authorization_consumption_store import (  # noqa: E402
    InMemoryAtomicAuthorizationConsumptionStore,
    build_authorization_consumption_record,
)
from veritas_os.policy.compiler import compile_policy_to_bundle  # noqa: E402
from veritas_os.policy.decision_candidate import (  # noqa: E402
    DecisionCandidate,
    try_promote_verified_canonical_decision_candidate_to_execution_intent,
)
from veritas_os.security.hash import sha256_of_canonical_json  # noqa: E402

DEFAULT_REPORT = REPO_ROOT / "artifacts/decision-to-external-bind-poc/report.json"
POLICY_SOURCE = REPO_ROOT / "policies/examples/low_risk_route_allow.yaml"
ACTOR = "test-actor:decision-bind-poc"
SCOPE = ["synthetic:review:create"]
NOW = datetime(2026, 8, 21, 12, tzinfo=UTC)


class _DeterministicKmsClient:
    """Test-only KMS client boundary exercising the production AWS signer."""

    def __init__(self, key_id: str) -> None:
        self.key_id = key_id
        self.private_key = Ed25519PrivateKey.generate()
        self.sign_calls = 0

    def sign(
        self,
        *,
        KeyId: str,
        Message: bytes,
        MessageType: str,
        SigningAlgorithm: str,
    ) -> dict[str, bytes]:
        if KeyId != self.key_id or MessageType != "RAW" or SigningAlgorithm != "EDDSA":
            raise ValueError("unexpected synthetic KMS signing request")
        self.sign_calls += 1
        return {"Signature": self.private_key.sign(Message)}

    def get_public_key(self, *, KeyId: str) -> dict[str, bytes]:
        if KeyId != self.key_id:
            raise ValueError("unexpected synthetic KMS key request")
        public_der = self.private_key.public_key().public_bytes(
            encoding=serialization.Encoding.DER,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        return {"PublicKey": public_der}


class _DeterministicObjectLockClient:
    """Test-only S3 boundary that enforces retention metadata on every put."""

    def __init__(self) -> None:
        self.put_calls: list[dict[str, Any]] = []

    def put_object(self, **kwargs: Any) -> dict[str, str]:
        if "ObjectLockMode" not in kwargs or "ObjectLockRetainUntilDate" not in kwargs:
            raise ValueError("synthetic Object Lock retention metadata missing")
        self.put_calls.append(dict(kwargs))
        return {"VersionId": f"poc-v{len(self.put_calls)}", "ETag": '"poc-etag"'}


class _DeterministicAwsClients:
    """Minimal boto3-shaped facade restricted to the PoC patch context."""

    def __init__(
        self,
        kms_client: _DeterministicKmsClient,
        s3_client: _DeterministicObjectLockClient,
    ) -> None:
        self.kms_client = kms_client
        self.s3_client = s3_client

    def client(self, service_name: str, **kwargs: Any) -> Any:
        del kwargs
        if service_name == "kms":
            return self.kms_client
        if service_name == "s3":
            return self.s3_client
        raise ValueError("unsupported synthetic AWS service")


class _NotRevoked:
    """Return deterministic, current revocation evidence for the local PoC."""

    def check(
        self,
        authority_evidence_id: str,
        *,
        now: datetime,
    ) -> AuthorityRevocationVerificationResult:
        del authority_evidence_id
        return AuthorityRevocationVerificationResult(
            checked=True,
            revoked=False,
            checked_at=now.isoformat(),
            source_identity="controlled-revocation-fixture",
            source_version="1",
            source_hash="a" * 64,
            reason="not_revoked",
        )


def _action_contract() -> ActionClassContract:
    """Return a test-safe contract that does not require human approval."""
    return ActionClassContract(
        id="synthetic_external_webhook",
        version="1.0.0",
        domain="synthetic",
        action_class="post_synthetic_review",
        description="Post a harmless synthetic review to the local fixture.",
        declared_intent="Exercise the existing external Bind path.",
        allowed_scope=list(SCOPE),
        prohibited_scope=[],
        authority_sources=["controlled-authority-fixture"],
        required_evidence=[],
        evidence_freshness={},
        irreversibility={"boundary": "local_fixture_post"},
        human_approval_rules={},
        refusal_conditions=[],
        escalation_conditions=[],
        default_failure_mode="fail_closed",
        metadata={"synthetic_only": True},
    )


def _candidate() -> DecisionCandidate:
    """Return the explicit typed candidate submitted to the real decision route."""
    return DecisionCandidate(
        candidate_id="selected-decision-bind-candidate",
        source_model="CONTROLLED_STRUCTURED_SYNTHETIC_CANDIDATE",
        source_trace_ref="decision-bind-poc-request-option",
        action_type="synthetic_external_webhook",
        actor_identity=ACTOR,
        target_system="local-synthetic-fixture",
        target_resource="external-bind-poc.example.test/action",
        intended_action="post_synthetic_review",
        required_authority=list(SCOPE),
        required_human_approval=False,
        risk_level="low",
        metadata={"synthetic_only": True},
    )


def _decision_request_fixture(policy_bundle_dir: Path) -> dict[str, Any]:
    """Bind the structured execution candidate and verified policy into /v1/decide."""
    payload = _request_fixture()
    context = dict(payload.get("context") or {})
    context.update(
        {
            "domain": "governance",
            "route": "/api/decide",
            "actor": "kernel",
            "risk": {"level": "low"},
            "runtime": {"auto_execute": True},
            "evidence": {"available": ["risk_assessment"]},
            "approvals": {"approved_by": ["governance_officer"]},
        }
    )
    payload["context"] = context
    selected = _candidate().to_dict()
    selected.update(
        {
            "id": "synthetic-external-webhook",
            "title": "Post one synthetic review",
            "description": (
                "Structured test-only action candidate for the local external Bind fixture."
            ),
            "score": 1.0,
        }
    )
    payload["options"] = [selected]
    return payload


def _configure_secure_test_infrastructure(
    runtime_root: Path,
    api_secret: str,
) -> str:
    """Configure secure posture while isolating external network clients."""
    kms_key_id = "arn:aws:kms:us-east-1:000000000000:key/decision-bind-poc"
    os.environ.update(
        {
            "VERITAS_POSTURE": "secure",
            "VERITAS_API_SECRET": api_secret,
            "VERITAS_SECRET_PROVIDER": "vault",
            "VERITAS_API_SECRET_REF": "synthetic/decision-bind-poc/api-secret",
            "VERITAS_TRUSTLOG_BACKEND": "postgresql",
            "VERITAS_DATABASE_URL": (
                "postgresql://synthetic:synthetic@127.0.0.1:1/decision_bind_poc"
            ),
            "VERITAS_TRUSTLOG_SIGNER_BACKEND": "aws_kms",
            "VERITAS_TRUSTLOG_KMS_KEY_ID": kms_key_id,
            "VERITAS_TRUSTLOG_MIRROR_BACKEND": "s3_object_lock",
            "VERITAS_TRUSTLOG_S3_BUCKET": "decision-bind-poc-object-lock",
            "VERITAS_TRUSTLOG_S3_PREFIX": "trustlog/poc",
            "VERITAS_TRUSTLOG_S3_REGION": "us-east-1",
            "VERITAS_TRUSTLOG_S3_OBJECT_LOCK_MODE": "GOVERNANCE",
            "VERITAS_TRUSTLOG_S3_RETENTION_DAYS": "1",
            "VERITAS_TRUSTLOG_ANCHOR_BACKEND": "local",
            "VERITAS_TRUSTLOG_TRANSPARENCY_REQUIRED": "1",
            "VERITAS_TRUSTLOG_TRANSPARENCY_LOG_PATH": str(
                runtime_root / "transparency" / "anchors.jsonl"
            ),
        }
    )
    return kms_key_id


def _configure_verified_policy_bundle(runtime_root: Path) -> Path:
    """Create and configure an Ed25519-verified policy bundle for the real pipeline."""
    private_key = Ed25519PrivateKey.generate()
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    verify_key_path = runtime_root / "policy-verify-key.pem"
    verify_key_path.write_bytes(public_pem)
    compiled = compile_policy_to_bundle(
        POLICY_SOURCE,
        runtime_root / "policy-bundle-build",
        compiled_at=NOW.isoformat().replace("+00:00", "Z"),
        signing_key=private_pem,
    )
    bundle_id = "decision-bind-poc"
    trusted_root = runtime_root / "runtime" / "policy_bundles"
    trusted_bundle = trusted_root / bundle_id
    trusted_root.mkdir(parents=True, exist_ok=True)
    shutil.copytree(compiled.bundle_dir, trusted_bundle)
    os.environ.update(
        {
            "VERITAS_POLICY_VERIFY_KEY": str(verify_key_path),
            "VERITAS_POLICY_REQUIRE_ED25519": "1",
            "VERITAS_POLICY_RUNTIME_ENFORCE": "1",
            "VERITAS_POLICY_RUNTIME_BUNDLE_ID": bundle_id,
        }
    )
    return trusted_bundle


def _verified_authority(
    policy_snapshot_id: str,
) -> tuple[Any, AuthorityEvidenceVerifierPolicy, AuthorityRevocationPolicy]:
    """Create AuthorityEvidence bound to the verified CDA policy snapshot."""
    contract = _action_contract()
    private_key = Ed25519PrivateKey.generate()
    public_key = private_key.public_key().public_bytes_raw()
    issued_at = (NOW - timedelta(minutes=5)).isoformat()
    valid_until = (NOW + timedelta(minutes=30)).isoformat()
    evidence = AuthorityEvidence(
        authority_evidence_id="authority-decision-bind-poc",
        action_contract_id=contract.id,
        action_contract_version=contract.version,
        action_contract_hash=contract.deterministic_digest(),
        actor_identity=ACTOR,
        actor_role="synthetic-test-actor",
        authority_source_refs=["controlled-authority-fixture"],
        role_or_policy_basis=["synthetic-test-policy"],
        scope_grants=list(SCOPE),
        scope_limitations=[],
        validity_window={
            "issued_at": issued_at,
            "valid_from": issued_at,
            "valid_until": valid_until,
        },
        issued_at=issued_at,
        valid_from=issued_at,
        valid_until=valid_until,
        revalidated_at=NOW.isoformat(),
        policy_snapshot_id=policy_snapshot_id,
        evidence_hash="",
        verification_result=VerificationResult.INDETERMINATE,
        failure_reasons=[],
        metadata={"synthetic_only": True},
    )
    claims = evidence.claims_dict()
    artifact: dict[str, Any] = {
        "artifact_type": "authority_evidence",
        "artifact_version": "v1",
        "claims": claims,
        "claims_hash": sha256_of_canonical_json(claims),
        "signer": {"key_id": "ephemeral-poc-key", "algorithm": "Ed25519"},
        "issuer_identity": "controlled-authority-fixture",
        "signed_at": NOW.isoformat(),
    }
    artifact["signature"] = base64.urlsafe_b64encode(
        private_key.sign(authority_signature_payload(artifact).encode("utf-8"))
    ).decode("ascii")
    verifier = TrustedEd25519AuthorityVerifier(
        trusted_public_keys={"ephemeral-poc-key": public_key},
        trusted_issuers={"ephemeral-poc-key": "controlled-authority-fixture"},
        verifier_id="decision-bind-poc-verifier",
    )
    signer_policy = AuthorityEvidenceSignerPolicy(
        policy_id="decision-bind-poc-signer-policy",
        allowed_key_ids=["ephemeral-poc-key"],
        allowed_algorithms=["Ed25519"],
        allowed_issuer_identities=["controlled-authority-fixture"],
    )
    verifier_policy = AuthorityEvidenceVerifierPolicy(
        approved_verifiers=[
            ApprovedAuthorityEvidenceVerifier(
                verifier_id=verifier.verifier_id,
                trust_level="production",
                verifier_key_id="ephemeral-poc-key",
                verifier_policy_id=verifier.verifier_policy_id,
                verifier_policy_hash=verifier.policy_hash(),
                signer_policy_id=signer_policy.policy_id,
                signer_policy_hash=signer_policy.deterministic_hash(),
            )
        ]
    )
    revocation_policy = AuthorityRevocationPolicy(
        max_age_seconds=60,
        allowed_source_identities=["controlled-revocation-fixture"],
    )
    proof = verify_authority_evidence_artifact_to_proof(
        artifact,
        action_contract=contract,
        actor_identity=ACTOR,
        requested_scope=list(SCOPE),
        policy_snapshot_id=policy_snapshot_id,
        signature_verifier=verifier,
        signer_policy=signer_policy,
        verifier_policy=verifier_policy,
        revocation_checker=_NotRevoked(),
        revocation_policy=revocation_policy,
        now=NOW,
    )
    return proof, verifier_policy, revocation_policy


def _resume_for_proof(client: TestClient, executor_key: str, reviewer_key: str) -> None:
    """Approve only the startup halt through the real management endpoints."""
    executor = {"X-API-Key": executor_key}
    reviewer = {"X-API-Key": reviewer_key}
    url = "/v1/system/resume"
    prepared = client.post(url + "/prepare", headers=executor)
    prepared.raise_for_status()
    pending = prepared.json()
    review_url = f"{url}/requests/{pending['request_id']}"
    review = client.get(review_url, headers=reviewer)
    review.raise_for_status()
    expected_hash = sha256_of_canonical_json(pending)
    if review.json()["preparation"] != pending or review.json()["context_hash"] != expected_hash:
        raise RuntimeError("Controlled proof startup review differs from preparation")
    approval = client.post(review_url + "/approve", headers=reviewer,
                           json={"decision": "approve", "context_hash": expected_hash})
    approval.raise_for_status()
    resumed = client.post(url, headers=executor, json={
        "operator": "synthetic-startup-operator", "comment": "controlled proof startup",
        "request_id": pending["request_id"], "approval_artifact": approval.json(),
    })
    resumed.raise_for_status()
    if resumed.json().get("bind_outcome") != "COMMITTED":
        raise RuntimeError("Controlled proof startup resume did not commit")


def _decide(
    *,
    aws_clients: _DeterministicAwsClients,
    policy_bundle_dir: Path,
) -> tuple[dict[str, Any], bool, dict[str, int]]:
    """Cross the authenticated real HTTP route with controlled provider output."""
    from veritas_os.api import auth, server
    from veritas_os.security.signing import store_keypair
    from veritas_os.core import kernel as decision_kernel
    from veritas_os.core import llm_client
    from veritas_os.storage import db

    transcript = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    calls = 0
    counters = {"calls": 0, "successful_calls": 0}

    def controlled_chat(*args: Any, **kwargs: Any) -> dict[str, Any]:
        del args, kwargs
        nonlocal calls
        calls += 1
        return dict(transcript["response"])

    observed = _observed_kernel_decide(decision_kernel.decide, counters)
    real_import_module = importlib.import_module
    startup_api_key = "poc-startup-" + secrets.token_urlsafe(24)
    reviewer_key = "poc-reviewer-" + secrets.token_urlsafe(24)
    api_keys = json.loads(os.environ["VERITAS_API_KEYS"])
    api_keys.extend({"key": key, "role": "admin"} for key in (startup_api_key, reviewer_key))

    def controlled_import_module(
        name: str,
        package: str | None = None,
    ) -> Any:
        if name == "boto3":
            return aws_clients
        return real_import_module(name, package)

    with tempfile.TemporaryDirectory(prefix="poc-resume-") as key_dir:
        private, public = store_keypair(Path(key_dir) / "resume.key", Path(key_dir) / "resume.pub")
        startup_env = {
            "VERITAS_API_KEYS": json.dumps(api_keys),
            "VERITAS_SYSTEM_RESUME_APPROVER_ID": auth._derive_api_user_id(reviewer_key),
            "VERITAS_SYSTEM_RESUME_SIGNING_KEY_FILE": str(private),
            "VERITAS_SYSTEM_RESUME_PUBLIC_KEY": public.read_text().strip(),
            "VERITAS_DEPLOYMENT_ID": "isolated-decision-proof",
        }
        with (
            patch.dict(os.environ, startup_env),
            patch.object(llm_client, "chat", controlled_chat),
            patch.object(decision_kernel, "decide", observed),
            patch("importlib.import_module", side_effect=controlled_import_module),
        ):
            with TestClient(server.app) as client:
                _resume_for_proof(client, startup_api_key, reviewer_key)
                # This synthetic proof deliberately has no PostgreSQL service.
                # Exercise admission and its real probe orchestration while
                # substituting only the low-level network check for this request.
                with patch.object(db, "_run_postgresql_probe", return_value=None) as probe:
                    response = client.post(
                        "/v1/decide",
                        headers={"X-API-Key": os.environ["VERITAS_API_KEY"]},
                        json=_decision_request_fixture(policy_bundle_dir),
                    )
                    probe.assert_awaited_once()
    response.raise_for_status()
    return (
        response.json(),
        bool(calls and counters["calls"] and counters["successful_calls"]),
        {
            "kms_sign_calls": aws_clients.kms_client.sign_calls,
            "object_lock_put_calls": len(aws_clients.s3_client.put_calls),
        },
    )


def run_proof(report_path: Path, *, invalid_authority: bool = False) -> int:
    """Run the integrated chain, gating Bind on strict runtime governance."""
    api_key = "poc-" + secrets.token_urlsafe(24)
    api_secret = "poc-secret-" + secrets.token_urlsafe(32)
    encryption_key = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
    with tempfile.TemporaryDirectory(
        prefix="decision-bind-poc-", dir=REPO_ROOT / "runtime"
    ) as temporary:
        runtime_root = Path(temporary)
        _configure_environment(runtime_root, api_key, encryption_key)
        kms_key_id = _configure_secure_test_infrastructure(runtime_root, api_secret)
        if os.environ.get("VERITAS_POSTURE") != "secure":
            raise RuntimeError("integrated proof requires secure posture")
        policy_bundle_dir = _configure_verified_policy_bundle(runtime_root)

        kms_client = _DeterministicKmsClient(kms_key_id)
        s3_client = _DeterministicObjectLockClient()
        response, pipeline_ok, infrastructure_calls = _decide(
            aws_clients=_DeterministicAwsClients(kms_client, s3_client),
            policy_bundle_dir=policy_bundle_dir,
        )
        raw_cda = response.get("canonical_decision_artifact")
        cda_verification = verify_canonical_decision_artifact(raw_cda)
        if not cda_verification.is_valid or cda_verification.artifact is None:
            raise RuntimeError("HTTP response canonical decision failed verification")
        cda: CanonicalDecisionArtifact = cda_verification.artifact
        policy_evidence = cda.decision.policy_snapshot_evidence
        action_evidence = cda.decision.selected_action_evidence
        if policy_evidence is None:
            raise RuntimeError("verified canonical decision has no policy snapshot evidence")
        if action_evidence is None:
            raise RuntimeError("verified canonical decision has no selected-action evidence")
        selected_candidate = response.get("chosen")
        if not isinstance(selected_candidate, dict):
            raise RuntimeError("HTTP response chosen value is not a structured candidate")
        policy_snapshot_id = policy_evidence.snapshot_id
        promotion = try_promote_verified_canonical_decision_candidate_to_execution_intent(
            selected_candidate,
            canonical_decision_artifact=cda,
            policy_snapshot_id=policy_snapshot_id,
            expected_state_fingerprint=sha256_of_canonical_json(SNAPSHOT),
            approval_context={"external_webhook_action_approved": True},
        )
        if not promotion.promoted or promotion.execution_intent is None:
            reasons = ",".join(promotion.refusal_reason_codes)
            raise RuntimeError(f"verified canonical decision was not promoted: {reasons}")
        intent = promotion.execution_intent
        lineage_ok = (
            intent.decision_id == cda.decision_id
            and intent.decision_hash == cda.decision_hash
            and intent.decision_ts == cda.decision_ts
            and intent.request_id == cda.request_id
            and intent.policy_snapshot_id == policy_snapshot_id
            and intent.actor_identity == ACTOR
        )
        proof, verifier_policy, revocation_policy = _verified_authority(
            policy_snapshot_id
        )
        runtime_result = RuntimeAuthorityValidator().validate(
            action_contract=_action_contract(),
            authority_evidence=None,
            verified_authority_evidence=None if invalid_authority else proof,
            authority_verifier_policy=verifier_policy,
            authority_revocation_policy=revocation_policy,
            requested_scope=list(SCOPE),
            required_evidence_metadata={},
            policy_snapshot_id=policy_snapshot_id,
            actor_identity=intent.actor_identity,
            human_approval_state={"approved": False},
            execution_intent_id=intent.execution_intent_id,
            bind_context_metadata={"proof": "decision-to-external-bind-poc"},
            now=NOW,
        )
        governance_commit = (
            runtime_result.status == "pass"
            and runtime_result.recommended_outcome == "commit"
        )
        bind_invoked = False
        authorization_consumed = False
        receipt = None
        with LocalFixture() as fixture:
            if governance_commit:
                authorization_hash = sha256_of_canonical_json(
                    {
                        "execution_intent_hash": hash_execution_intent(intent),
                        "authority_evidence_id": (
                            proof.authority_evidence.authority_evidence_id
                        ),
                    }
                )
                consumption = build_authorization_consumption_record(
                    live_adapter_bind_authorization_id=(
                        "decision-bind-poc:" + authorization_hash
                    ),
                    live_adapter_bind_authorization_hash=authorization_hash,
                    idempotency_key="decision-bind-poc:" + intent.execution_intent_id,
                    bind_context_hash=sha256_of_canonical_json(
                        {"proof": "decision-to-external-bind-poc"}
                    ),
                    execution_intent_id=intent.execution_intent_id,
                    execution_intent_hash=hash_execution_intent(intent),
                    endpoint_identity_binding_digest=sha256_of_canonical_json(
                        {"endpoint": "https://external-bind-poc.example.test/action"}
                    ),
                    credential_reference_digest=sha256_of_canonical_json(
                        {"credential": "synthetic-webhook-hmac"}
                    ),
                    credential_scope_binding_digest=sha256_of_canonical_json(
                        {"scope": "synthetic-webhook-action"}
                    ),
                    consumed_at=NOW.isoformat(),
                )
                consumption_store = InMemoryAtomicAuthorizationConsumptionStore()
                authorization_consumed = asyncio.run(
                    consumption_store.consume_once(consumption)
                )
                if not authorization_consumed:
                    raise RuntimeError("synthetic Bind authorization was not consumed")
                lineage = _mint_consumed_authorization_lineage(
                    authorization_id=consumption.live_adapter_bind_authorization_id,
                    authorization_hash=consumption.live_adapter_bind_authorization_hash,
                    consumption_id=consumption.consumption_id,
                    execution_intent_hash=consumption.execution_intent_hash,
                    operation_id=consumption.consumption_id,
                    action_class=intent.intended_action,
                    target_identity=intent.target_resource,
                    credential_reference_digest=(
                        consumption.credential_reference_digest
                    ),
                    credential_scope_digest=(
                        consumption.credential_scope_binding_digest
                    ),
                )
                bind_invoked = True
                with _transport_consumed_authorization_lineage(lineage):
                    receipt = execute_bind_adjudication(
                        execution_intent=intent,
                        adapter=_adapter(fixture),
                        bind_ts=FIXED_TIMESTAMP,
                        append_trustlog=False,
                    )
            action_posts = sum(
                item["method"] == "POST" and item["path"] == "/action"
                for item in fixture.state.requests
            )

        receipt_lineage = bool(
            receipt
            and receipt.decision_id == cda.decision_id
            and receipt.decision_hash == cda.decision_hash
            and receipt.execution_intent_id == intent.execution_intent_id
            and receipt.execution_intent_hash == hash_execution_intent(intent)
            and receipt.policy_snapshot_id == intent.policy_snapshot_id
        )
        expected = (
            not governance_commit
            and runtime_result.status == "fail"
            and runtime_result.recommended_outcome == "block"
            and not bind_invoked
            and action_posts == 0
            and receipt is None
            if invalid_authority
            else governance_commit
            and bind_invoked
            and action_posts == 1
            and receipt is not None
            and receipt.final_outcome is FinalOutcome.COMMITTED
            and receipt_lineage
        )
        infrastructure_exercised = (
            infrastructure_calls["kms_sign_calls"] > 0
            and infrastructure_calls["object_lock_put_calls"] > 0
        )
        report = {
            "format_version": 1,
            "proof_name": "VERITAS integrated Decision-to-Bind evidence PoC",
            "proof_scope": "network-real, effect-synthetic governance chain",
            "runtime_posture": "secure",
            "secure_posture_startup_passed": True,
            "posture_validation_bypassed": False,
            "external_infrastructure_mode": "deterministic_test_doubles",
            "secret_provider_mode": "synthetic_runtime_secret_injection",
            "trustlog_signer_backend": "aws_kms",
            "trustlog_mirror_backend": "s3_object_lock",
            "trustlog_anchor_backend": "local",
            "kms_sign_call_count": infrastructure_calls["kms_sign_calls"],
            "object_lock_put_call_count": infrastructure_calls["object_lock_put_calls"],
            "secure_test_infrastructure_exercised": infrastructure_exercised,
            "real_runtime_components": [
                "FastAPI POST /v1/decide",
                "decision pipeline and kernel",
                "compiled policy runtime Ed25519 verification",
                "CanonicalDecisionArtifact verification",
                "DecisionCandidate promotion",
                "AuthorityEvidence Ed25519 verification",
                "RuntimeAuthorityValidator",
                "execute_bind_adjudication",
                "WebhookBindAdapter",
                "local HTTP fixture",
                "BindReceipt lineage verification",
            ],
            "controlled_components": [
                "model provider output",
                "PostgreSQL admission network check (synthetic success)",
                "ephemeral policy signing key",
                "runtime-injected API secret",
                "AWS KMS network client",
                "S3 Object Lock network client",
                "local transparency endpoint",
                "synthetic external action endpoint",
            ],
            "http_decide_status": "pass",
            "pipeline_kernel_status": "pass" if pipeline_ok else "fail",
            "canonical_decision_present": raw_cda is not None,
            "canonical_decision_verified": cda_verification.is_valid,
            "decision_id": cda.decision_id,
            "decision_hash": cda.decision_hash,
            "decision_ts": cda.decision_ts,
            "request_id": cda.request_id,
            "decision_candidate_source": selected_candidate.get("source_model"),
            "selected_action_lineage_verified": action_evidence is not None,
            "policy_snapshot_id": policy_snapshot_id,
            "policy_snapshot_version": policy_evidence.version,
            "policy_snapshot_signer_id": policy_evidence.signer_id,
            "policy_snapshot_signature_verified": policy_evidence.signature_verified,
            "policy_snapshot_source": "VERIFIED_CDA_GOVERNANCE_IDENTITY",
            "execution_intent_created": True,
            "execution_intent_id": intent.execution_intent_id,
            "execution_intent_hash": hash_execution_intent(intent),
            "execution_intent_lineage_verified": lineage_ok,
            "authority_evidence_verified": not invalid_authority,
            "authority_verifier_policy_verified": not invalid_authority,
            "authority_revocation_verified": not invalid_authority,
            "human_approval_state": "NOT_REQUIRED",
            "runtime_authority_status": runtime_result.status,
            "runtime_authority_recommended_outcome": runtime_result.recommended_outcome,
            "bind_adjudication_invoked": bind_invoked,
            "bind_adjudication_call_count": int(bind_invoked),
            "webhook_bind_adapter_invoked": bind_invoked,
            "webhook_bind_adapter_call_count": int(bind_invoked),
            "external_post_occurred": action_posts > 0,
            "external_post_count": action_posts,
            "bind_receipt_created": receipt is not None,
            "bind_receipt_id": receipt.bind_receipt_id if receipt else None,
            "bind_final_outcome": (
                receipt.final_outcome.value if receipt else "NOT_INVOKED"
            ),
            "bind_reason_code": receipt.bind_reason_code if receipt else None,
            "decision_to_bind_receipt_lineage_verified": receipt_lineage,
            "real_bind_authorization_artifact_created": False,
            "authorization_consumption_exercised": authorization_consumed,
            "real_customer_endpoint_used": False,
            "production_credentials_used": False,
            "production_deployment_claimed": False,
            "production_worm_configured": False,
            "proof_non_claims": [
                "live LLM provider reliability",
                "production customer integration",
                "production credential handling",
                "real cloud KMS availability",
                "real S3 Object Lock durability",
                "production TrustLog infrastructure",
                "Real Bind Authorization",
                "production authorization consumption storage",
                "production deployment",
                "regulatory approval or certification",
            ],
            "result": (
                "pass"
                if expected and pipeline_ok and lineage_ok and infrastructure_exercised
                else "fail"
            ),
        }
        serialized = json.dumps(report, sort_keys=True, separators=(",", ":"))
        if any(secret in serialized for secret in (api_key, api_secret, encryption_key)):
            raise RuntimeError("ephemeral secret leaked into proof report")
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(serialized + "\n", encoding="utf-8")

    labels = {
        "HTTP_DECIDE": "PASS",
        "CANONICAL_DECISION": "VERIFIED",
        "DECISION_LINEAGE": "VERIFIED" if lineage_ok else "FAIL",
        "EXECUTION_INTENT": "CREATED",
        "EXECUTION_INTENT_LINEAGE": "VERIFIED" if lineage_ok else "FAIL",
        "RUNTIME_POSTURE": "secure",
        "AUTHORITY": "INVALID" if invalid_authority else "VERIFIED",
        "HUMAN_APPROVAL": "NOT_REQUIRED",
        "RUNTIME_AUTHORITY": (
            runtime_result.recommended_outcome.upper()
            if invalid_authority
            else runtime_result.status.upper()
        ),
        "BIND_ADJUDICATION": (
            "NOT_INVOKED" if not bind_invoked else receipt.final_outcome.value
        ),
        "WEBHOOK_BIND_ADAPTER": "INVOKED" if bind_invoked else "NOT_INVOKED",
        "EXTERNAL_POST_OCCURRED": str(action_posts > 0).upper(),
        "EXTERNAL_POST_COUNT": str(action_posts),
        "BIND_RECEIPT": "CREATED" if receipt else "NOT_CREATED",
        "DECISION_TO_RECEIPT_LINK": "VERIFIED" if receipt_lineage else "NOT_CREATED",
        "RESULT": "PASS" if report["result"] == "pass" else "FAIL",
    }
    for label, value in labels.items():
        print(f"{label:<30} {value}")
    return 0 if report["result"] == "pass" else 1


def main() -> int:
    """Parse proof mode and output location."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT)
    parser.add_argument("--negative-authority", action="store_true")
    args = parser.parse_args()
    return run_proof(args.report, invalid_authority=args.negative_authority)


if __name__ == "__main__":
    raise SystemExit(main())
