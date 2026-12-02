"""Proposal ingress accepts suggestions, never agent-selected execution authority."""

from dataclasses import asdict
import json
from uuid import uuid4

import pytest

from veritas_os.policy.keycloak_grant_proposal import (
    MAX_PROPOSAL_BYTES,
    PROPOSAL_ACTION,
    PROPOSAL_SCHEMA,
    KeycloakProposalRejected,
    parse_keycloak_grant_proposal,
)


def _payload() -> dict[str, str]:
    return {
        "schema": PROPOSAL_SCHEMA,
        "action": PROPOSAL_ACTION,
        "proposal_id": str(uuid4()),
    }


def _wire(payload: object) -> bytes:
    return json.dumps(payload).encode("utf-8")


def test_proposal_returns_only_untrusted_identifier() -> None:
    payload = _payload()
    proposal = parse_keycloak_grant_proposal(_wire(payload))
    assert asdict(proposal) == {"proposal_id": payload["proposal_id"]}
    assert parse_keycloak_grant_proposal(_wire(payload)) == proposal


@pytest.mark.parametrize("field", [
    "authorization", "authority_evidence", "human_approval", "approved",
    "permit", "credential", "endpoint", "target", "role_id", "event_id",
    "attempt_id", "policy_snapshot", "body", "callback", "risk_level",
    "actor_identity", "metadata",
])
def test_agent_cannot_supply_execution_fields(field: str) -> None:
    with pytest.raises(KeycloakProposalRejected, match="^KGP_FIELDS_INVALID$"):
        parse_keycloak_grant_proposal(_wire({**_payload(), field: "untrusted"}))


@pytest.mark.parametrize("field", ["schema", "action", "proposal_id"])
def test_missing_field(field: str) -> None:
    payload = _payload()
    del payload[field]
    with pytest.raises(KeycloakProposalRejected, match="^KGP_FIELDS_INVALID$"):
        parse_keycloak_grant_proposal(_wire(payload))


@pytest.mark.parametrize("field", ["schema", "action"])
@pytest.mark.parametrize("value", [None, True, 42, [], {}, "unknown"])
def test_wrong_schema_or_action(field: str, value: object) -> None:
    with pytest.raises(KeycloakProposalRejected, match="^KGP_SCOPE_INVALID$"):
        parse_keycloak_grant_proposal(_wire({**_payload(), field: value}))


@pytest.mark.parametrize("value", [
    None, True, 42, [], {}, "not-a-uuid", "00000000-0000-0000-0000-000000000000",
    "550E8400-E29B-41D4-A716-446655440000",
    "550e8400-e29b-41d4-0716-446655440000",
])
def test_noncanonical_or_non_v4_identifier(value: object) -> None:
    with pytest.raises(KeycloakProposalRejected, match="^KGP_ID_INVALID$"):
        parse_keycloak_grant_proposal(_wire({**_payload(), "proposal_id": value}))


@pytest.mark.parametrize("raw", [
    b"", b"x" * (MAX_PROPOSAL_BYTES + 1), "not bytes", bytearray(b"{}"),
])
def test_size_or_type_rejection(raw: object) -> None:
    with pytest.raises(KeycloakProposalRejected, match="^KGP_SIZE_OR_TYPE_INVALID$"):
        parse_keycloak_grant_proposal(raw)


@pytest.mark.parametrize("raw", [
    b"\xff", b"{", b"NaN", b"Infinity", b"-Infinity", b"{}{}",
])
def test_invalid_json(raw: bytes) -> None:
    with pytest.raises(KeycloakProposalRejected, match="^KGP_INVALID_JSON$"):
        parse_keycloak_grant_proposal(raw)


@pytest.mark.parametrize("raw", [b"[]", b"null", b"true", b"42", b'"text"', b"{}"])
def test_non_schema_objects(raw: bytes) -> None:
    with pytest.raises(KeycloakProposalRejected, match="^KGP_FIELDS_INVALID$"):
        parse_keycloak_grant_proposal(raw)


def test_duplicate_and_escaped_duplicate_fields() -> None:
    payload = _wire(_payload())
    for key in (b'"action"', b'"\\u0061ction"'):
        raw = payload[:-1] + b", " + key + b': "other"}'
        with pytest.raises(KeycloakProposalRejected, match="^KGP_DUPLICATE_FIELD$"):
            parse_keycloak_grant_proposal(raw)
