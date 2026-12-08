"""Trusted-side preparation record for one disposable Keycloak business event.

Only the trusted operator supplies the event and deployment. The proposal ID
is untrusted correlation data. A persisted association is not authorization,
and this module never issues, consumes or dispatches an authorization.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from uuid import UUID, uuid4

from veritas_os.policy.keycloak_proposal_ipc import ProposalIPCReceipt
from veritas_os.policy.keycloak_role_grant_binding import (
    KeycloakLabDeployment,
    build_keycloak_role_grant_binding,
    require_supported_revocation_order,
)
from veritas_os.security.hash import sha256_of_canonical_json
from veritas_os.storage import sandbox_restore


class KeycloakProposalAssociationError(ValueError):
    """Association rejected or storage outcome unknown."""


@dataclass(frozen=True)
class KeycloakProposalAssociation:
    """Preparation evidence only, not a grant or signed approval."""

    business_event_key: str
    proposal_id: str
    event_id: str
    deployment_policy_digest: str
    attempt_id: str
    request_reference: str
    association_digest: str


def _digest(record: KeycloakProposalAssociation) -> str:
    fields = asdict(record)
    del fields["association_digest"]
    return sha256_of_canonical_json({
        "schema": "veritas.keycloak.proposal-association/v1", **fields,
    })


def _validate_proposal_id(value: str) -> None:
    if type(value) is not str or len(value) != 36:
        raise KeycloakProposalAssociationError("KPA_PROPOSAL_INVALID")
    try:
        identifier = UUID(value)
    except ValueError:
        raise KeycloakProposalAssociationError("KPA_PROPOSAL_INVALID") from None
    if str(identifier) != value or identifier.version != 4:
        raise KeycloakProposalAssociationError("KPA_PROPOSAL_INVALID")


def _prepare(
    receipt: ProposalIPCReceipt, event_id: str, deployment: KeycloakLabDeployment,
) -> KeycloakProposalAssociation:
    if type(receipt) is not ProposalIPCReceipt or receipt.status != "PROPOSAL_ONLY":
        raise KeycloakProposalAssociationError("KPA_PROPOSAL_INVALID")
    proposal_id = receipt.proposal_id
    if proposal_id is None:
        raise KeycloakProposalAssociationError("KPA_PROPOSAL_INVALID")
    _validate_proposal_id(proposal_id)
    if type(deployment) is not KeycloakLabDeployment:
        raise KeycloakProposalAssociationError("KPA_DEPLOYMENT_INVALID")
    require_supported_revocation_order(deployment)
    attempt_id = str(uuid4())
    policy_digest = deployment.digest()
    binding = build_keycloak_role_grant_binding(
        target=deployment.target, event_id=event_id, attempt_id=attempt_id,
        deployment_policy_digest=policy_digest,
    )
    record = KeycloakProposalAssociation(
        binding.business_event_key, proposal_id, event_id, policy_digest,
        attempt_id, binding.reference, "",
    )
    return KeycloakProposalAssociation(
        **{**asdict(record), "association_digest": _digest(record)},
    )


def _verify(
    record: KeycloakProposalAssociation, deployment: KeycloakLabDeployment,
) -> None:
    _validate_proposal_id(record.proposal_id)
    if type(deployment) is not KeycloakLabDeployment:
        raise KeycloakProposalAssociationError("KPA_DEPLOYMENT_INVALID")
    binding = build_keycloak_role_grant_binding(
        target=deployment.target, event_id=record.event_id,
        attempt_id=record.attempt_id, deployment_policy_digest=deployment.digest(),
    )
    if (
        record.deployment_policy_digest != deployment.digest()
        or record.business_event_key != binding.business_event_key
        or record.request_reference != binding.reference
        or record.association_digest != _digest(record)
    ):
        raise KeycloakProposalAssociationError("KPA_ASSOCIATION_MISMATCH")


async def associate_keycloak_proposal(
    *, receipt: ProposalIPCReceipt, event_id: str, deployment: KeycloakLabDeployment,
) -> KeycloakProposalAssociation | None:
    """First trusted association wins; conflicts never return a new attempt.

    The caller is a trusted operator, not an agent-facing API. A lost commit
    acknowledgement is unknown, not permission to create a replacement event.
    """
    from veritas_os.storage.db import get_pool

    record = _prepare(receipt, event_id, deployment)
    try:
        pool = await get_pool()
        async with pool.connection() as conn:
            await conn.execute(sandbox_restore.LOCK_SHARED)
            recovery = await conn.execute(sandbox_restore.RECOVERY_PENDING)
            if await recovery.fetchone() != (False,):
                raise KeycloakProposalAssociationError("KPA_RESTORE_PENDING")
            cursor = await conn.execute(
                """INSERT INTO public.bind_keycloak_proposal_associations
                   (business_event_key, proposal_id, event_id, deployment_policy_digest,
                    attempt_id, request_reference, association_digest)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT DO NOTHING RETURNING business_event_key""",
                (record.business_event_key, record.proposal_id, record.event_id,
                 record.deployment_policy_digest, record.attempt_id,
                 record.request_reference, record.association_digest),
            )
            accepted = await cursor.fetchone() == (record.business_event_key,)
        return record if accepted else None
    except KeycloakProposalAssociationError:
        raise
    except Exception:
        raise KeycloakProposalAssociationError("KPA_STORE_FAILED_OR_UNKNOWN") from None


async def get_keycloak_proposal_association(
    business_event_key: str, *, deployment: KeycloakLabDeployment,
) -> KeycloakProposalAssociation | None:
    """Read and recompute the association, never resume execution."""
    from veritas_os.storage.db import get_pool

    try:
        pool = await get_pool()
        async with pool.connection() as conn:
            await conn.execute(sandbox_restore.LOCK_SHARED)
            recovery = await conn.execute(sandbox_restore.RECOVERY_PENDING)
            if await recovery.fetchone() != (False,):
                raise KeycloakProposalAssociationError("KPA_RESTORE_PENDING")
            cursor = await conn.execute(
                """SELECT business_event_key, proposal_id::text, event_id,
                          deployment_policy_digest, attempt_id::text,
                          request_reference, association_digest
                   FROM public.bind_keycloak_proposal_associations
                   WHERE business_event_key = %s""",
                (business_event_key,),
            )
            row = await cursor.fetchone()
        if row is None:
            return None
        record = KeycloakProposalAssociation(*row)
        _verify(record, deployment)
        if record.business_event_key != business_event_key:
            raise KeycloakProposalAssociationError("KPA_ASSOCIATION_MISMATCH")
        return record
    except KeycloakProposalAssociationError:
        raise
    except Exception:
        raise KeycloakProposalAssociationError("KPA_READ_FAILED") from None


async def require_keycloak_proposal_association(
    *, event_id: str, attempt_id: str, deployment: KeycloakLabDeployment,
    request_reference: str,
) -> KeycloakProposalAssociation:
    """Read durable association and require the exact deployment-bound request.

    This is a preparation/execution prerequisite, not a grant. A trusted
    caller must independently verify authority and approval. No caller-supplied
    association object or proposal receipt can substitute for the database row.
    """
    binding = build_keycloak_role_grant_binding(
        target=deployment.target, event_id=event_id, attempt_id=attempt_id,
        deployment_policy_digest=deployment.digest(),
    )
    record = await get_keycloak_proposal_association(
        binding.business_event_key, deployment=deployment,
    )
    if record is None:
        raise KeycloakProposalAssociationError("KPA_ASSOCIATION_REQUIRED")
    if (
        record.event_id != event_id
        or record.attempt_id != attempt_id
        or record.request_reference != request_reference
        or binding.reference != request_reference
    ):
        raise KeycloakProposalAssociationError("KPA_ASSOCIATION_REQUEST_MISMATCH")
    return record
