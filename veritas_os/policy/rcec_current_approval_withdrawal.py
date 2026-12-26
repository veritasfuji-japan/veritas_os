"""RCEC-06C3D: disconnected current human-approval withdrawal rehearsal.

Synthetic source contract only. Native verification is repeated, not replaced
by a signed withdrawal response. No external acquisition, authenticated clock,
source enrollment, replay store, writer, permit, dispatch or remote fence.
Successful observations are diagnostic HOLD, never execution authority.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import hmac
import json
import re
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from veritas_os.policy.live_adapter_bind_authorization_contracts import (
    BindAuthorizationTrustInputs, RealBindAuthorizationGovernanceInputs,
)
from veritas_os.policy.native_bind_authorization import (
    NativeAuthorizationSourceInputs, verify_native_bind_authorization,
)
from veritas_os.policy.native_bind_authorization_consumption import (
    _recheck_native_consumption_inputs,
)
from veritas_os.policy.required_control_clock import (
    RCECClockSample, RCECValidityWindow, observe_rcec_clock_window,
)
from veritas_os.security.hash import canonical_json_dumps, sha256_hex

_FORMAT = "veritas.rcec-current-approval-withdrawal/v1"
_DOMAIN = b"veritas.rcec-current-approval-withdrawal/v1\x00"
_MAX_RESPONSE = 32 * 1024
_MAX_MATERIAL = 2 * 1024 * 1024
_MAX_AGE_SECONDS = 300  # Fixture ceiling, not a production SLA.


class RCECApprovalWithdrawalError(ValueError):
    """Sanitized refusal, not a grant."""


@dataclass(frozen=True)
class RCECApprovalOperationPin:
    deployment_id: str
    route_id: str
    profile_id: str
    policy_epoch: int
    authorization_hash: str
    bind_context_hash: str


@dataclass(frozen=True)
class RCECApprovalSourcePin:
    source_identity: str
    source_version: str
    source_policy_sha256: str
    source_epoch: int
    source_key_sha256: str
    source_public_key: bytes
    source_material_sha256: str
    request_id: str
    challenge: str
    max_age_seconds: int


@dataclass(frozen=True)
class RCECApprovalWithdrawalObservation:
    """No native proof or execution permission is emitted."""

    requirement_status: str
    authorization_hash: str
    receipt_id: str | None
    response_sha256: str | None
    disposition: str = "HOLD"


def _hex(value, length=64):
    return type(value) is str and re.fullmatch(rf"[0-9a-f]{{{length}}}", value) is not None


def _id(value):
    return type(value) is str and re.fullmatch(r"[!-~]{1,512}", value) is not None


def _epoch(value):
    return type(value) is int and 1 <= value <= 2**63 - 1


def _canonical(value):
    return canonical_json_dumps(value).encode("utf-8")


def _utc(value):
    if type(value) is not str:
        raise ValueError("time type")
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() != timedelta(0) or parsed.isoformat() != value:
        raise ValueError("UTC encoding")
    return parsed


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _number(_):
    raise ValueError("non-integer number")


def _validate_operation(pin):
    if (
        type(pin) is not RCECApprovalOperationPin
        or not all(_id(v) for v in (pin.deployment_id, pin.route_id, pin.profile_id))
        or not _epoch(pin.policy_epoch)
        or not _hex(pin.authorization_hash)
        or not _hex(pin.bind_context_hash)
    ):
        raise RCECApprovalWithdrawalError("RCEC_APPROVAL_OPERATION_PIN_INVALID")


def _source_query(pin, material):
    if (
        type(pin) is not RCECApprovalSourcePin
        or not all(_id(v) for v in (pin.source_identity, pin.source_version, pin.request_id))
        or not _epoch(pin.source_epoch)
        or not all(_hex(v) for v in (
            pin.source_policy_sha256, pin.source_key_sha256,
            pin.source_material_sha256, pin.challenge,
        ))
        or type(pin.source_public_key) is not bytes
        or len(pin.source_public_key) != 32
        or not hmac.compare_digest(sha256_hex(pin.source_public_key), pin.source_key_sha256)
        or type(pin.max_age_seconds) is not int
        or not 1 <= pin.max_age_seconds <= _MAX_AGE_SECONDS
    ):
        raise RCECApprovalWithdrawalError("RCEC_APPROVAL_SOURCE_PIN_INVALID")
    if (
        type(material) is not bytes or not 0 < len(material) <= _MAX_MATERIAL
        or not hmac.compare_digest(sha256_hex(material), pin.source_material_sha256)
    ):
        raise RCECApprovalWithdrawalError("RCEC_APPROVAL_MATERIAL_MISMATCH")
    return {
        "source_identity": pin.source_identity,
        "source_version": pin.source_version,
        "source_policy_sha256": pin.source_policy_sha256,
        "source_epoch": pin.source_epoch,
        "source_key_sha256": pin.source_key_sha256,
        "source_material_sha256": pin.source_material_sha256,
        "request_id": pin.request_id,
        "challenge": pin.challenge,
    }


def _verify_statement(raw, *, pin, expected_query):
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= _MAX_RESPONSE:
            raise ValueError("response")
        envelope = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs,
                              parse_float=_number, parse_constant=_number)
        if (
            type(envelope) is not dict
            or set(envelope) != {"payload", "signature_ed25519"}
            or not _hex(envelope["signature_ed25519"], 128)
            or _canonical(envelope) != raw
        ):
            raise ValueError("envelope")
        payload = envelope["payload"]
        if (
            type(payload) is not dict
            or set(payload) != {"format_version", "phase", "key_purpose", "query", "status"}
            or payload["format_version"] != _FORMAT
            or payload["phase"] != "CURRENT_PRE_EFFECT"
            or payload["key_purpose"] != "CURRENT_APPROVAL_WITHDRAWAL"
            or type(payload["query"]) is not dict
            or _canonical(payload["query"]) != _canonical(expected_query)
        ):
            raise RCECApprovalWithdrawalError("RCEC_APPROVAL_BINDING_MISMATCH")
    except RCECApprovalWithdrawalError:
        raise
    except Exception:
        raise RCECApprovalWithdrawalError("RCEC_APPROVAL_ENCODING_INVALID") from None
    try:
        Ed25519PublicKey.from_public_bytes(pin.source_public_key).verify(
            bytes.fromhex(envelope["signature_ed25519"]), _DOMAIN + _canonical(payload),
        )
    except Exception:
        raise RCECApprovalWithdrawalError("RCEC_APPROVAL_SIGNATURE_INVALID") from None
    try:
        status = payload["status"]
        if (
            type(status) is not dict
            or set(status) != {"state", "observed_at", "valid_from", "valid_until", "reason"}
            or status["state"] != "NOT_WITHDRAWN"
            or type(status["reason"]) is not str
            or not 0 < len(status["reason"]) <= 512
            or not status["reason"].strip()
        ):
            raise ValueError("status")
        observed = _utc(status["observed_at"])
        start = _utc(status["valid_from"])
        end = _utc(status["valid_until"])
        if not start <= observed < end:
            raise ValueError("status window")
        return observed, RCECValidityWindow("approval_status", start, end, "current")
    except Exception:
        raise RCECApprovalWithdrawalError("RCEC_APPROVAL_STATUS_UNESTABLISHED") from None


def rehearse_current_approval_withdrawal(
    artifact: Any, *,
    issuance_source_inputs: NativeAuthorizationSourceInputs,
    issuance_governance_inputs: RealBindAuthorizationGovernanceInputs,
    trust_inputs: BindAuthorizationTrustInputs,
    current_source_inputs: NativeAuthorizationSourceInputs,
    current_governance_inputs: RealBindAuthorizationGovernanceInputs,
    current_runtime_risk_packet: Any,
    operation_pin: RCECApprovalOperationPin,
    source_pin: RCECApprovalSourcePin | None,
    raw_status: bytes | None,
    source_material: bytes | None,
    signed_receipt_bytes: bytes | None,
    started: RCECClockSample,
    acquired: RCECClockSample,
    finished: RCECClockSample,
    historical_consumed_at: datetime,
    operation_budget_us: int,
) -> RCECApprovalWithdrawalObservation:
    """Reverify native issuance and current context before status comparison.

    Separate historical/current governance arguments do not attest independent
    acquisition. Supplied clocks and pins are fixture prerequisites. Receipt
    bytes are the canonical native signed-artifact encoding, not proof of
    original wire capture. The later integration must establish complete timing
    roster, challenge uniqueness, live source trust and a post-check sample.
    """
    _validate_operation(operation_pin)
    try:
        if type(acquired) is not RCECClockSample:
            raise ValueError("clock")
        current = _utc(acquired.wall_time.isoformat())
        if (
            type(issuance_governance_inputs) is not RealBindAuthorizationGovernanceInputs
            or type(current_governance_inputs) is not RealBindAuthorizationGovernanceInputs
            or current_governance_inputs.verification_now != current
            or issuance_governance_inputs.verification_now >= current
        ):
            raise ValueError("governance clock")
        authorization = verify_native_bind_authorization(
            artifact, source_inputs=issuance_source_inputs,
            governance_inputs=issuance_governance_inputs, trust_inputs=trust_inputs,
        )
        if (
            authorization.authorization_hash != operation_pin.authorization_hash
            or authorization.bind_context_hash != operation_pin.bind_context_hash
        ):
            raise ValueError("operation pin")
        risk, _, governance = _recheck_native_consumption_inputs(
            authorization, governance_inputs=current_governance_inputs,
            current_source_inputs=current_source_inputs,
            current_runtime_risk_packet=current_runtime_risk_packet, current=current,
        )
        requirement = governance.human_approval_status
        if (
            requirement not in ("VERIFIED", "NOT_REQUIRED")
            or requirement != authorization.human_approval_requirement_status
            or type(risk.required_human_approval) is not bool
            or risk.required_human_approval != (requirement == "VERIFIED")
        ):
            raise ValueError("approval requirement")
        windows = [RCECValidityWindow(
            "authorization", _utc(authorization.valid_from),
            _utc(authorization.valid_until), "current",
        )]
    except Exception:
        raise RCECApprovalWithdrawalError("RCEC_APPROVAL_NATIVE_CHECK_FAILED") from None

    proof = governance.human_approval_proof
    receipt_id = None
    response_digest = None
    observed = None
    if requirement == "NOT_REQUIRED":
        if any(v is not None for v in (
            proof, authorization.signed_human_approval_artifact,
            issuance_governance_inputs.signed_human_approval_artifact,
            current_governance_inputs.signed_human_approval_artifact,
            source_pin, raw_status, source_material, signed_receipt_bytes,
        )):
            raise RCECApprovalWithdrawalError("RCEC_APPROVAL_UNEXPECTED_EVIDENCE")
    else:
        try:
            if proof is None or type(signed_receipt_bytes) is not bytes:
                raise ValueError("receipt required")
            if not 0 < len(signed_receipt_bytes) <= _MAX_MATERIAL:
                raise ValueError("receipt size")
            current_receipt = current_governance_inputs.signed_human_approval_artifact
            if (
                type(current_receipt) is not dict
                or type(authorization.signed_human_approval_artifact) is not dict
                or _canonical(current_receipt) != signed_receipt_bytes
                or _canonical(authorization.signed_human_approval_artifact) != signed_receipt_bytes
                or _canonical(issuance_governance_inputs.signed_human_approval_artifact)
                != signed_receipt_bytes
            ):
                raise ValueError("receipt substitution")
            receipt_id = proof.receipt.approval_receipt_id
            windows.append(RCECValidityWindow(
                "approval_receipt", _utc(proof.receipt.approved_at),
                _utc(proof.receipt.expires_at), "current",
            ))
            expected_query = {
                "deployment_id": operation_pin.deployment_id,
                "route_id": operation_pin.route_id,
                "profile_id": operation_pin.profile_id,
                "policy_epoch": operation_pin.policy_epoch,
                "authorization_id": authorization.authorization_id,
                "authorization_hash": authorization.authorization_hash,
                "execution_intent_id": authorization.execution_intent_id,
                "execution_intent_hash": authorization.execution_intent_hash,
                "bind_context_hash": authorization.bind_context_hash,
                "idempotency_key": authorization.idempotency_key,
                "action_contract_digest": authorization.action_contract_digest,
                "runtime_risk_hash": risk.packet_hash,
                "subject_id": receipt_id,
                "receipt_hash": proof.receipt_hash,
                "signed_receipt_sha256": sha256_hex(signed_receipt_bytes),
                "approval_signer_policy_hash": proof.signer_policy_hash,
                "approval_verifier_policy_hash": proof.verifier_policy_hash,
                "as_of": current.isoformat(),
            }
        except Exception:
            raise RCECApprovalWithdrawalError("RCEC_APPROVAL_RECEIPT_MISMATCH") from None
        expected_query.update(_source_query(source_pin, source_material))
        observed, status_window = _verify_statement(
            raw_status, pin=source_pin, expected_query=expected_query,
        )
        windows.append(status_window)
        response_digest = sha256_hex(raw_status)

    try:
        clock = observe_rcec_clock_window(
            started=started, acquired=acquired, finished=finished,
            historical_consumed_at=historical_consumed_at,
            validity_windows=tuple(windows), operation_budget_us=operation_budget_us,
        )
        if observed is not None and (
            observed > current
            or clock.current_upper - observed > timedelta(seconds=source_pin.max_age_seconds)
        ):
            raise ValueError("status age")
    except Exception:
        raise RCECApprovalWithdrawalError("RCEC_APPROVAL_CLOCK_UNESTABLISHED") from None
    return RCECApprovalWithdrawalObservation(
        requirement_status=requirement, authorization_hash=authorization.authorization_hash,
        receipt_id=receipt_id, response_sha256=response_digest,
    )
