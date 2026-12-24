"""RCEC-04A: versioned consumption record encoding, not a database writer.

The model carries a historical consumption claim, not proof of persistence,
authority, ownership or permission. Only a future controlled atomic writer
may establish accepted consumption. Never promote a prepared evidence object.
"""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints, model_validator

from veritas_os.policy.required_control_evidence_commitment import (
    Hash,
    Identifier,
    RCECValidationError,
    RequiredControlCommitmentBody,
    RequiredControlEvidenceCommitment,
    Timestamp,
    build_required_control_commitment,
)
from veritas_os.security.hash import sha256_of_canonical_json

_V2 = "live-adapter-bind-authorization-consumption/v2"
ConsumptionID = Annotated[
    str, StringConstraints(pattern=r"^labac:v2:sha256:[0-9a-f]{64}$", min_length=80, max_length=80)
]
# Explicit mapping to the existing indexed storage fields.
_LINKS = {
    "live_adapter_bind_authorization_id": "authorization_id",
    "live_adapter_bind_authorization_hash": "authorization_hash",
    "idempotency_key": "idempotency_key",
    "bind_context_hash": "bind_context_hash",
    "execution_intent_id": "execution_intent_id",
    "execution_intent_hash": "execution_intent_hash",
    "endpoint_identity_binding_digest": "endpoint_identity_binding_digest",
    "credential_reference_digest": "credential_reference_digest",
    "credential_scope_binding_digest": "credential_scope_binding_digest",
    "consumed_at": "consumed_at",
}


class RCECConsumptionRecordV2(BaseModel):
    """Strict historical encoding; deliberately not a subtype of the v1 record."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    format_version: Literal["live-adapter-bind-authorization-consumption/v2"]
    consumption_id: ConsumptionID
    consumption_hash: Hash
    live_adapter_bind_authorization_id: Identifier
    live_adapter_bind_authorization_hash: Hash
    idempotency_key: Identifier
    bind_context_hash: Hash
    execution_intent_id: Identifier
    execution_intent_hash: Hash
    endpoint_identity_binding_digest: Hash
    credential_reference_digest: Hash
    credential_scope_binding_digest: Hash
    consumed_at: Timestamp
    consumption_state: Literal["CONSUMED"]
    single_use_enforced: Literal[True]
    required_control_commitment: RequiredControlEvidenceCommitment

    @model_validator(mode="before")
    @classmethod
    def reject_non_boolean_single_use(cls, data):
        if isinstance(data, dict) and data.get("single_use_enforced") is not True:
            raise RCECValidationError("RCEC_CONSUMPTION_SINGLE_USE_INVALID")
        return data

    @model_validator(mode="after")
    def validate_lineage_and_digest(self):
        # Revalidate even nested instances produced with model_copy/construct.
        commitment = RequiredControlEvidenceCommitment.model_validate(
            self.required_control_commitment.model_dump(mode="python")
        )
        for record_field, commitment_field in _LINKS.items():
            if getattr(self, record_field) != getattr(commitment, commitment_field):
                raise RCECValidationError("RCEC_CONSUMPTION_LINEAGE_MISMATCH")
        body = self.model_dump(
            mode="json", exclude={"consumption_id", "consumption_hash"}
        )
        digest = sha256_of_canonical_json(body)
        if self.consumption_hash != digest or self.consumption_id != f"labac:v2:sha256:{digest}":
            raise RCECValidationError("RCEC_CONSUMPTION_HASH_MISMATCH")
        return self


def build_rcec_consumption_record_v2(
    historical_body: RequiredControlCommitmentBody,
) -> RCECConsumptionRecordV2:
    """Encode independently obtained historical fields; does not consume.

    The existing commitment builder requires an exact historical body type.
    Its validation is not provenance or proof of any database transaction.
    """
    commitment = build_required_control_commitment(historical_body)
    fields = {
        "format_version": _V2,
        **{name: getattr(commitment, source) for name, source in _LINKS.items()},
        "consumption_state": "CONSUMED",
        "single_use_enforced": True,
        "required_control_commitment": commitment.model_dump(mode="json"),
    }
    digest = sha256_of_canonical_json(fields)
    return RCECConsumptionRecordV2.model_validate(
        {**fields, "consumption_hash": digest, "consumption_id": f"labac:v2:sha256:{digest}"}
    )


def verify_rcec_consumption_record_v2(
    presented: RCECConsumptionRecordV2,
    *,
    expected_historical_body: RequiredControlCommitmentBody,
) -> RCECConsumptionRecordV2:
    """Compare the complete record to independently reconstructed history.

    Expected fields must not originate from the presented record. This
    comparison alone cannot attest persistence or current validity.
    """
    if type(presented) is not RCECConsumptionRecordV2:
        raise RCECValidationError("RCEC_CONSUMPTION_TYPE_INVALID")
    checked = RCECConsumptionRecordV2.model_validate(
        presented.model_dump(mode="python")
    )
    expected = build_rcec_consumption_record_v2(expected_historical_body)
    if checked != expected:
        raise RCECValidationError("RCEC_CONSUMPTION_EXPECTED_HISTORY_MISMATCH")
    return checked
