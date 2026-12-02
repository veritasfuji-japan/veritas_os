"""Strict proposal-only ingress for the disposable Keycloak rehearsal.

This parser has no authority issuance, transport, credential, database or
callback interface. A proposal ID is not an upstream business event ID.
The trusted operator must separately establish event identity and approval.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from uuid import UUID


PROPOSAL_SCHEMA = "veritas.keycloak.proposal/v1"
PROPOSAL_ACTION = "keycloak.client-role.grant.v1"
MAX_PROPOSAL_BYTES = 512


class KeycloakProposalRejected(ValueError):
    """A malformed or out-of-scope proposal; never an execution result."""


@dataclass(frozen=True)
class KeycloakGrantProposal:
    """Untrusted suggestion for the one preconfigured lab action."""

    proposal_id: str


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise KeycloakProposalRejected("KGP_DUPLICATE_FIELD")
        result[key] = value
    return result


def _reject_constant(_value: str) -> None:
    raise KeycloakProposalRejected("KGP_INVALID_JSON")


def parse_keycloak_grant_proposal(raw: bytes) -> KeycloakGrantProposal:
    """Accept only a bounded UTF-8 object with the exact proposal schema.

    No target, event, attempt, approval, credential, policy, endpoint or
    execution authority is accepted from the untrusted caller.
    """
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_PROPOSAL_BYTES:
        raise KeycloakProposalRejected("KGP_SIZE_OR_TYPE_INVALID")
    try:
        payload = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except KeycloakProposalRejected:
        raise
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise KeycloakProposalRejected("KGP_INVALID_JSON") from None
    if type(payload) is not dict or set(payload) != {
        "schema", "action", "proposal_id",
    }:
        raise KeycloakProposalRejected("KGP_FIELDS_INVALID")
    if (
        type(payload["schema"]) is not str
        or payload["schema"] != PROPOSAL_SCHEMA
        or type(payload["action"]) is not str
        or payload["action"] != PROPOSAL_ACTION
    ):
        raise KeycloakProposalRejected("KGP_SCOPE_INVALID")
    identifier = payload["proposal_id"]
    if type(identifier) is not str or len(identifier) != 36:
        raise KeycloakProposalRejected("KGP_ID_INVALID")
    try:
        parsed = UUID(identifier)
    except ValueError:
        raise KeycloakProposalRejected("KGP_ID_INVALID") from None
    if str(parsed) != identifier or parsed.version != 4:
        raise KeycloakProposalRejected("KGP_ID_INVALID")
    return KeycloakGrantProposal(proposal_id=identifier)
