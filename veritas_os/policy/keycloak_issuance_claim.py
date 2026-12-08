"""Trusted, one-way issuance for an explicitly association-required lab.

A committed claim is never released, including on signing or acknowledgement
failure. Generic native issuance remains available outside this wrapper.
"""
from __future__ import annotations

from contextlib import nullcontext

import base64
from datetime import datetime
from typing import Any

from veritas_os.policy.keycloak_proposal_association import (
    require_keycloak_proposal_association,
)
from veritas_os.policy.keycloak_role_grant_binding import (
    ACTION, REFERENCE_PREFIX, KeycloakLabDeployment,
    build_keycloak_role_grant_binding,
)
from veritas_os.policy.keycloak_current_issuer_epoch import (
    current_issuer_epoch_fence, require_current_issuer_epoch, require_live_issuer_fence,
)
from veritas_os.policy.native_issuer_trust_anchor import require_pinned_issuer_trust
from veritas_os.policy.native_bind_authorization import (
    NativeAuthorizationSourceInputs, NativeBindAuthorizationArtifact,
    SignatureSignerDescriptor, _approved_issuer_binding, _unsigned,
    verify_native_bind_authorization,
)
from veritas_os.policy.live_adapter_bind_authorization_codec import (
    native_bind_authorization_signature_payload,
)
from veritas_os.policy.live_adapter_bind_authorization_contracts import (
    BindAuthorizationSigner, BindAuthorizationTrustInputs,
    RealBindAuthorizationGovernanceInputs,
)
from veritas_os.security.hash import sha256_hex
from veritas_os.storage import sandbox_restore


class KeycloakIssuanceClaimError(ValueError):
    """No grant may be returned on a rejected or uncertain claim."""


async def issue_associated_keycloak_authorization(
    runtime_risk_packet: Any,
    signed_authorization_decision_artifact: Any,
    valid_from: datetime | str,
    valid_until: datetime | str,
    *,
    event_id: str,
    attempt_id: str,
    deployment: KeycloakLabDeployment,
    source_inputs: NativeAuthorizationSourceInputs,
    governance_inputs: RealBindAuthorizationGovernanceInputs,
    trust_inputs: BindAuthorizationTrustInputs,
    authorization_issuer_signer: BindAuthorizationSigner,
) -> NativeBindAuthorizationArtifact:
    """Validate independent governance, commit claim, sign, finalize once."""
    from veritas_os.storage.db import get_pool

    if type(deployment) is not KeycloakLabDeployment or not deployment.require_proposal_association:
        raise KeycloakIssuanceClaimError("KIC_PROFILE_REQUIRED")
    if deployment.issuer_trust_pin is not None:
        trust_inputs = require_pinned_issuer_trust(
            trust_inputs, expected_digest=deployment.issuer_trust_pin,
        )
    await require_current_issuer_epoch(deployment, trust_inputs)
    binding = build_keycloak_role_grant_binding(
        target=deployment.target, event_id=event_id, attempt_id=attempt_id,
        deployment_policy_digest=deployment.digest(),
    )
    association = await require_keycloak_proposal_association(
        event_id=event_id, attempt_id=attempt_id, deployment=deployment,
        request_reference=binding.reference,
    )
    signer = authorization_issuer_signer
    issuer_binding = _approved_issuer_binding(
        signer, trust_inputs, governance_inputs.verification_now,
    )
    raw = _unsigned(
        runtime_risk_packet, signed_authorization_decision_artifact,
        valid_from, valid_until, source_inputs=source_inputs,
        governance_inputs=governance_inputs, trust_inputs=trust_inputs,
        issuer_signer=SignatureSignerDescriptor(
            key_id=signer.key_id, algorithm=signer.algorithm,
            identity=signer.identity, role=signer.role,
        ),
        issuer_binding=issuer_binding,
    )
    intent = raw["execution_intent"]
    references = [
        ref for ref in intent["evidence_refs"]
        if isinstance(ref, str) and ref.startswith(REFERENCE_PREFIX)
    ]
    if (
        references != [binding.reference]
        or intent["intended_action"] != ACTION
        or intent["target_resource"] != binding.endpoint_url
        or raw["human_approval_requirement_status"] != "VERIFIED"
    ):
        raise KeycloakIssuanceClaimError("KIC_SIGNED_REQUEST_MISMATCH")
    try:
        await require_current_issuer_epoch(deployment, trust_inputs)
        pool = await get_pool()
        async with pool.connection() as conn:
            await conn.execute(sandbox_restore.LOCK_SHARED)
            recovery = await conn.execute(sandbox_restore.RECOVERY_PENDING)
            if await recovery.fetchone() != (False,):
                raise KeycloakIssuanceClaimError("KIC_RESTORE_PENDING")
            cursor = await conn.execute(
                """INSERT INTO public.bind_keycloak_issuance_claims
                   (business_event_key, association_digest, authorization_id, state)
                   SELECT business_event_key, association_digest, %s, 'CLAIMED_UNKNOWN'
                   FROM public.bind_keycloak_proposal_associations
                   WHERE business_event_key = %s AND association_digest = %s
                     AND proposal_id = %s AND event_id = %s AND attempt_id = %s
                     AND deployment_policy_digest = %s AND request_reference = %s
                   ON CONFLICT DO NOTHING RETURNING authorization_id""",
                (raw["authorization_id"], association.business_event_key,
                 association.association_digest, association.proposal_id,
                 association.event_id, association.attempt_id,
                 association.deployment_policy_digest, association.request_reference),
            )
            claimed = await cursor.fetchone() == (raw["authorization_id"],)
        if not claimed:
            raise KeycloakIssuanceClaimError("KIC_CLAIM_REJECTED")
        # The committed claim precedes every invocation of the signer.
        if deployment.issuer_trust_pin is not None:
            trust_inputs = require_pinned_issuer_trust(
                trust_inputs, expected_digest=deployment.issuer_trust_pin,
            )
        async with current_issuer_epoch_fence(deployment, trust_inputs) as fence_conn:
            await require_live_issuer_fence(fence_conn)
            raw["authorization_signature"] = base64.urlsafe_b64encode(
                signer.sign(native_bind_authorization_signature_payload(raw).encode("utf-8"))
            ).decode("ascii")
            artifact = verify_native_bind_authorization(
                raw, source_inputs=source_inputs, governance_inputs=governance_inputs,
                trust_inputs=trust_inputs,
            )
            async with (pool.connection() if fence_conn is None else nullcontext(fence_conn)) as conn:
                await conn.execute(sandbox_restore.LOCK_SHARED)
                recovery = await conn.execute(sandbox_restore.RECOVERY_PENDING)
                if await recovery.fetchone() != (False,):
                    raise KeycloakIssuanceClaimError("KIC_RESTORE_PENDING")
                cursor = await conn.execute(
                    """UPDATE public.bind_keycloak_issuance_claims
                       SET state = 'ISSUED', signature_digest = %s
                       WHERE business_event_key = %s AND association_digest = %s
                         AND authorization_id = %s AND state = 'CLAIMED_UNKNOWN'
                       RETURNING authorization_id""",
                    (sha256_hex(artifact.authorization_signature.encode("ascii")),
                     association.business_event_key, association.association_digest,
                     artifact.authorization_id),
                )
                if await cursor.fetchone() != (artifact.authorization_id,):
                    raise KeycloakIssuanceClaimError("KIC_FINALIZATION_UNKNOWN")
        return artifact
    except KeycloakIssuanceClaimError:
        raise
    except Exception:
        raise KeycloakIssuanceClaimError("KIC_ISSUANCE_FAILED_OR_UNKNOWN") from None


async def require_keycloak_issued_authorization(
    *, event_id: str, attempt_id: str, deployment: KeycloakLabDeployment,
    verified: NativeBindAuthorizationArtifact,
) -> None:
    """Require the exact independently verified artifact and persisted claim.

    This check grants no permission; the executor must still perform all
    current governance, consumption, reservation and transport checks.
    """
    from veritas_os.storage.db import get_pool

    if (
        type(deployment) is not KeycloakLabDeployment
        or not deployment.require_issuance_claim
        or type(verified) is not NativeBindAuthorizationArtifact
    ):
        raise KeycloakIssuanceClaimError("KIC_EXECUTION_PROFILE_REQUIRED")
    binding = build_keycloak_role_grant_binding(
        target=deployment.target, event_id=event_id, attempt_id=attempt_id,
        deployment_policy_digest=deployment.digest(),
    )
    association = await require_keycloak_proposal_association(
        event_id=event_id, attempt_id=attempt_id, deployment=deployment,
        request_reference=binding.reference,
    )
    expected = (
        "ISSUED", verified.authorization_id, association.association_digest,
        sha256_hex(verified.authorization_signature.encode("ascii")),
    )
    try:
        pool = await get_pool()
        async with pool.connection() as conn:
            await conn.execute(sandbox_restore.LOCK_SHARED)
            recovery = await conn.execute(sandbox_restore.RECOVERY_PENDING)
            if await recovery.fetchone() != (False,):
                raise KeycloakIssuanceClaimError("KIC_RESTORE_PENDING")
            cursor = await conn.execute(
                """SELECT c.state, c.authorization_id, c.association_digest,
                          c.signature_digest
                   FROM public.bind_keycloak_issuance_claims c
                   JOIN public.bind_keycloak_proposal_associations a
                     USING (business_event_key)
                   WHERE c.business_event_key = %s
                     AND a.association_digest = %s
                     AND a.proposal_id = %s AND a.event_id = %s
                     AND a.attempt_id = %s AND a.deployment_policy_digest = %s
                     AND a.request_reference = %s""",
                (association.business_event_key, association.association_digest,
                 association.proposal_id, association.event_id, association.attempt_id,
                 association.deployment_policy_digest, association.request_reference),
            )
            if await cursor.fetchone() != expected:
                raise KeycloakIssuanceClaimError("KIC_ISSUED_RECORD_REQUIRED")
    except KeycloakIssuanceClaimError:
        raise
    except Exception:
        raise KeycloakIssuanceClaimError("KIC_ISSUED_RECORD_READ_FAILED") from None


async def _lock_keycloak_issued_authorization(
    conn: Any, *, event_id: str, attempt_id: str,
    deployment: KeycloakLabDeployment, verified: NativeBindAuthorizationArtifact,
) -> None:
    """Require and lock both durable rows in the caller's transaction.

    Caller owns the restore lock and transaction. Locks survive until the
    reservation or dispatch-order commit. No separate pool acquisition.
    """
    from veritas_os.policy.keycloak_proposal_association import (
        KeycloakProposalAssociation, _verify,
    )

    if (
        type(deployment) is not KeycloakLabDeployment
        or not deployment.require_issuance_claim
        or type(verified) is not NativeBindAuthorizationArtifact
    ):
        raise KeycloakIssuanceClaimError("KIC_EXECUTION_PROFILE_REQUIRED")
    binding = build_keycloak_role_grant_binding(
        target=deployment.target, event_id=event_id, attempt_id=attempt_id,
        deployment_policy_digest=deployment.digest(),
    )
    cursor = await conn.execute(
        "SELECT * FROM public.lock_keycloak_issuance_lineage(%s)",
        (binding.business_event_key,),
    )
    row = await cursor.fetchone()
    if row is None:
        raise KeycloakIssuanceClaimError("KIC_ISSUED_RECORD_REQUIRED")
    association = KeycloakProposalAssociation(*row[:7])
    _verify(association, deployment)
    if (
        association.event_id != event_id
        or association.attempt_id != attempt_id
        or association.request_reference != binding.reference
        or row[7:] != (
            "ISSUED", verified.authorization_id, association.association_digest,
            sha256_hex(verified.authorization_signature.encode("ascii")),
        )
    ):
        raise KeycloakIssuanceClaimError("KIC_ISSUED_RECORD_REQUIRED")
