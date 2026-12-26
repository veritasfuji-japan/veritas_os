"""RCEC-06C3E1: isolated native current-input composition, always HOLD.

This rehearsal combines exact unapproved 06C3B/C/D candidate sources. It is
not a production entry point, historical reconstruction, live source loader,
trusted clock, replay store, capability re-verification or effect fence.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
import json
from typing import NoReturn

from scripts.validation.rcec_current_issuer import (
    RCECCurrentIssuerHold, RCECCurrentIssuerPins, rehearse_current_issuer_comparison,
)
from veritas_os.governance.authority_evidence import AuthorityRevocationVerificationResult
from veritas_os.policy.native_bind_authorization import NativeBindAuthorizationArtifact
from veritas_os.policy.native_issuer_trust_anchor import require_pinned_issuer_trust
from veritas_os.policy.native_issuer_trust_epoch import IssuerTrustEpoch
from veritas_os.policy.rcec_current_authority_status import (
    RCECCurrentAuthorityPin, verify_current_authority_status_statement,
)
from veritas_os.policy.rcec_current_approval_withdrawal import (
    RCECApprovalOperationPin, RCECApprovalSourcePin, rehearse_current_approval_withdrawal,
)
from veritas_os.policy.required_control_clock import (
    RCECClockSample, RCECValidityWindow, observe_rcec_clock_window,
)
from veritas_os.security.hash import canonical_json_dumps, sha256_hex


class RCECCurrentInputsError(ValueError):
    """Sanitized refusal; no authorization or retry grant."""


@dataclass(frozen=True)
class RCECCombinedObservation:
    authorization_hash: str
    issuer_head_sha256: str
    authority_response_sha256: str
    approval_response_sha256: str | None
    approval_requirement: str
    disposition: str = "HOLD"


class RCECCombinedHold(RCECCurrentInputsError):
    def __init__(self, observation: RCECCombinedObservation):
        self.observation = observation
        super().__init__("RCEC_CURRENT_INPUTS_COMPARISON_HOLD")


@dataclass(frozen=True)
class RCECIssuerInput:
    pins: RCECCurrentIssuerPins
    observed_epoch: IssuerTrustEpoch
    history_bytes: bytes
    head_record: bytes
    checkpoint_record: bytes


@dataclass(frozen=True)
class RCECAuthorityInput:
    pin: RCECCurrentAuthorityPin
    raw_status: bytes
    source_material: bytes
    signed_artifact_bytes: bytes


@dataclass(frozen=True)
class RCECApprovalInput:
    source_pin: RCECApprovalSourcePin | None
    raw_status: bytes | None
    source_material: bytes | None
    signed_receipt_bytes: bytes | None


def _canonical(value):
    return canonical_json_dumps(value).encode("utf-8")


class _OneUseCurrentChecker:
    """Internal, exact subject/time adapter; no historical fallback."""

    def __init__(self, subject, acquired, result):
        self._subject = subject
        self._acquired = acquired
        self._result = result
        self.attempts = 0
        self.matched = False

    def check(self, authority_evidence_id, *, now):
        self.attempts += 1
        if (self.attempts != 1 or authority_evidence_id != self._subject
                or type(now) is not datetime or now != self._acquired):
            raise RCECCurrentInputsError("RCEC_CURRENT_AUTHORITY_QUERY_REFUSED")
        self.matched = True
        return self._result


def rehearse_current_inputs(
    artifact: NativeBindAuthorizationArtifact, *,
    issuance_source_inputs, issuance_governance_inputs, trust_inputs,
    current_source_inputs, current_governance_inputs, current_runtime_risk_packet,
    operation_pin: RCECApprovalOperationPin,
    issuer: RCECIssuerInput, authority: RCECAuthorityInput, approval: RCECApprovalInput,
    started: RCECClockSample, acquired: RCECClockSample, finished: RCECClockSample,
    historical_consumed_at: datetime, operation_budget_us: int,
) -> NoReturn:
    """Compose raw supplied inputs, not earlier observations or PASS tokens.

    Issuer pin and historical/current operation anchors must be independently
    administered by a later owner. All samples share one original budget.
    This substage checks named native authorization, authority and risk
    intervals plus component status/head/receipt windows, not the complete
    RCEC timing roster. Canonical native artifact bytes are not wire capture.
    """
    try:
        if (
            type(artifact) is not NativeBindAuthorizationArtifact
            or type(operation_pin) is not RCECApprovalOperationPin
            or type(issuer) is not RCECIssuerInput
            or type(authority) is not RCECAuthorityInput
            or type(approval) is not RCECApprovalInput
        ):
            raise ValueError("input type")
        q = authority.pin.query
        p = issuer.pins
        now = acquired.wall_time
        native_bytes = _canonical(artifact.signed_authority_evidence_artifact)
        if (
            native_bytes != authority.signed_artifact_bytes
            or native_bytes != _canonical(issuance_governance_inputs.signed_authority_evidence_artifact)
            or native_bytes != _canonical(current_governance_inputs.signed_authority_evidence_artifact)
            or q.authority_artifact_sha256 != sha256_hex(native_bytes)
            or q.subject_id != artifact.signed_authority_evidence_artifact["claims"]["authority_evidence_id"]
            or (q.deployment_id, q.route_id, q.profile_id, q.policy_epoch,
                q.authorization_sha256, q.bind_context_hash)
            != (operation_pin.deployment_id, operation_pin.route_id, operation_pin.profile_id,
                operation_pin.policy_epoch, operation_pin.authorization_hash, operation_pin.bind_context_hash)
            or q.deployment_id != p.deployment_id
            or (q.authorization_id, q.authorization_sha256, q.execution_intent_id,
                q.execution_intent_hash, q.bind_context_hash, q.idempotency_key)
            != (artifact.authorization_id, artifact.authorization_hash, artifact.execution_intent_id,
                artifact.execution_intent_hash, artifact.bind_context_hash, artifact.idempotency_key)
            or p.issuer_signing_key_id != artifact.authorization_issuer_signer.key_id
            or q.as_of != now.isoformat()
            or current_governance_inputs.verification_now != now
            or issuance_governance_inputs.verification_now >= now
        ):
            raise ValueError("operation binding")
        # These fixture roles cannot share status/custody/rotation/issuer keys.
        fingerprints = [q.source_key_sha256, sha256_hex(p.custody_public_key),
                        sha256_hex(p.anchor.rotation_public_key)]
        if approval.source_pin is not None:
            a = approval.source_pin
            fingerprints.append(a.source_key_sha256)
            if (a.source_identity == q.source_identity or a.request_id == q.request_id
                    or a.challenge == q.challenge):
                raise ValueError("role overlap")
        if (len(set(fingerprints)) != len(fingerprints)
                or set(fingerprints).intersection(p.expected_current_epoch.issuer_key_fingerprints)):
            raise ValueError("key role overlap")
        snapshot = require_pinned_issuer_trust(
            trust_inputs, expected_digest=p.expected_current_epoch.trust_digest,
        )
        claims = artifact.signed_authority_evidence_artifact["claims"]
        # The native current recheck below authenticates these claims and risk.
        # At this stage they are only refusal bounds, never a grant.
        clock = observe_rcec_clock_window(
            started=started, acquired=acquired, finished=finished,
            historical_consumed_at=historical_consumed_at,
            operation_budget_us=operation_budget_us,
            validity_windows=(
                RCECValidityWindow("authorization", datetime.fromisoformat(artifact.valid_from),
                                   datetime.fromisoformat(artifact.valid_until), "current"),
                RCECValidityWindow("authority_claim", datetime.fromisoformat(claims["valid_from"]),
                                   datetime.fromisoformat(claims["valid_until"]), "current"),
            ),
        )
        risk_expiry = datetime.fromisoformat(current_runtime_risk_packet.risk_decision.valid_until)
        if risk_expiry.utcoffset() != timedelta(0) or clock.current_upper >= risk_expiry:
            raise ValueError("risk expiry")
    except Exception:
        raise RCECCurrentInputsError("RCEC_CURRENT_INPUTS_BINDING_OR_CLOCK_INVALID") from None

    try:
        rehearse_current_issuer_comparison(
            observed_epoch=issuer.observed_epoch, history_bytes=issuer.history_bytes,
            head_record=issuer.head_record, checkpoint_record=issuer.checkpoint_record,
            trust=snapshot, acquired_at=now, current_lower=clock.current_lower,
            current_upper=clock.current_upper, pins=p,
        )
    except RCECCurrentIssuerHold as matched:
        issuer_observation = matched.observation
    except Exception:
        raise RCECCurrentInputsError("RCEC_CURRENT_INPUTS_ISSUER_REFUSED") from None
    else:
        raise RCECCurrentInputsError("RCEC_CURRENT_INPUTS_ISSUER_UNEXPECTED_RETURN")

    try:
        observation = verify_current_authority_status_statement(
            authority.raw_status, material=authority.source_material,
            authority_artifact=authority.signed_artifact_bytes, pin=authority.pin,
            started=started, acquired=acquired, finished=finished,
            historical_consumed_at=historical_consumed_at, operation_budget_us=operation_budget_us,
        )
        if observation.disposition != "HOLD":
            raise ValueError("unexpected disposition")
        observed = datetime.fromisoformat(observation.observed_at)
        native_policy = current_governance_inputs.authority_revocation_policy
        if (q.source_identity not in native_policy.allowed_source_identities
                or type(native_policy.max_age_seconds) is not int
                or native_policy.max_age_seconds <= 0
                or clock.current_upper - observed > timedelta(seconds=native_policy.max_age_seconds)):
            raise ValueError("native status policy")
        # The exact raw bytes were signature and canonical-encoding checked.
        reason = json.loads(authority.raw_status)["payload"]["status"]["reason"]
        checker = _OneUseCurrentChecker(
            q.subject_id, now,
            AuthorityRevocationVerificationResult(
                checked=True, revoked=False, checked_at=observation.observed_at,
                source_identity=q.source_identity, source_version=q.source_version,
                source_hash=q.source_material_sha256, reason=reason,
            ),
        )
    except Exception:
        raise RCECCurrentInputsError("RCEC_CURRENT_INPUTS_AUTHORITY_REFUSED") from None

    try:
        # 06C3D reruns historical native signature/contract/risk verification
        # and current native source/approval checks. ONLY the authenticated
        # status adapter can answer the current authority query.
        result = rehearse_current_approval_withdrawal(
            artifact, issuance_source_inputs=issuance_source_inputs,
            issuance_governance_inputs=issuance_governance_inputs, trust_inputs=snapshot,
            current_source_inputs=current_source_inputs,
            current_governance_inputs=replace(current_governance_inputs, authority_revocation_checker=checker),
            current_runtime_risk_packet=current_runtime_risk_packet, operation_pin=operation_pin,
            source_pin=approval.source_pin, raw_status=approval.raw_status,
            source_material=approval.source_material, signed_receipt_bytes=approval.signed_receipt_bytes,
            started=started, acquired=acquired, finished=finished,
            historical_consumed_at=historical_consumed_at, operation_budget_us=operation_budget_us,
        )
        if (checker.attempts != 1 or checker.matched is not True
                or result.disposition != "HOLD" or result.authorization_hash != artifact.authorization_hash):
            raise ValueError("current query not consumed exactly once")
    except Exception:
        raise RCECCurrentInputsError("RCEC_CURRENT_INPUTS_NATIVE_OR_APPROVAL_REFUSED") from None
    raise RCECCombinedHold(RCECCombinedObservation(
        artifact.authorization_hash, issuer_observation.head_sha256,
        observation.response_sha256, result.response_sha256, result.requirement_status,
    ))
