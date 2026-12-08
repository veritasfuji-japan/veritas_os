"""Isolated reference provider: the ledger row IS the synthetic effect.

No network, external callbacks, Keycloak integration or native authorization
conversion. A dedicated trusted fixture issuer signs a narrowly scoped command.
The provider and authoritative epoch store share a trusted PostgreSQL database.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import re
from uuid import UUID
from typing import Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from veritas_os.policy.native_issuer_trust_epoch_store import (
    IssuerHistoryAnchor, IssuerHistoryCheckpoint, PostgresIssuerTrustEpochStore,
)
from veritas_os.security.hash import canonical_json_dumps, sha256_hex


class ProviderFenceError(ValueError):
    """A reference effect was denied or its commit is unknown."""


def _uuid(value):
    try:
        return type(value) is str and str(UUID(value)) == value
    except (ValueError, TypeError):
        return False


@dataclass(frozen=True)
class ReferenceProviderCommand:
    provider_id: str
    root_id: str
    epoch: int
    trust_digest: str
    authorization_id: str
    business_event_id: str
    resource_id: str

    def __post_init__(self):
        if (
            any(type(v) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", v)
                for v in (self.provider_id, self.root_id))
            or type(self.epoch) is not int or not 1 <= self.epoch <= 2**63 - 1
            or type(self.trust_digest) is not str or not re.fullmatch(r"[0-9a-f]{64}", self.trust_digest)
            or not all(_uuid(v) for v in (self.authorization_id, self.business_event_id, self.resource_id))
        ):
            raise ProviderFenceError("PFR_COMMAND_INVALID")


def command_payload(command: ReferenceProviderCommand) -> bytes:
    if type(command) is not ReferenceProviderCommand:
        raise ProviderFenceError("PFR_COMMAND_INVALID")
    return canonical_json_dumps({
        "domain": "veritas.reference-provider.synthetic-effect/v1",
        "action": "record-synthetic-effect",
        **asdict(command),
    }).encode("utf-8")


@dataclass(frozen=True)
class ReferenceEffectReceipt:
    authorization_id: str
    request_digest: str
    provider_id: str


@dataclass(frozen=True)
class ReferenceEffectObservation:
    """Read-only evidence; not an authorization or permission to retry."""

    status: Literal["VERIFIED", "BLOCK", "UNKNOWN"]
    reason: str
    receipt: ReferenceEffectReceipt | None = None


@dataclass(frozen=True)
class PostgresReferenceProvider:
    """Trusted fixture deployment; no caller-controlled provider selection."""
    provider_id: str
    root_id: str
    issuer_public_key: bytes
    history_anchor: IssuerHistoryAnchor | None = None
    require_authenticated_history: bool = False
    history_checkpoint: IssuerHistoryCheckpoint | None = None
    require_history_checkpoint: bool = False

    def __post_init__(self):
        if (
            any(type(v) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", v)
                for v in (self.provider_id, self.root_id))
            or type(self.issuer_public_key) is not bytes or len(self.issuer_public_key) != 32
        ):
            raise ProviderFenceError("PFR_DEPLOYMENT_INVALID")
        if (
            type(self.require_authenticated_history) is not bool
            or (self.history_anchor is not None and (
                type(self.history_anchor) is not IssuerHistoryAnchor
                or self.history_anchor.genesis.root_id != self.root_id
            ))
            or (self.require_authenticated_history and self.history_anchor is None)
        ):
            raise ProviderFenceError("PFR_HISTORY_ANCHOR_INVALID")
        if (
            type(self.require_history_checkpoint) is not bool
            or (self.require_history_checkpoint and self.history_checkpoint is None)
            or (self.history_checkpoint is not None and (
                type(self.history_checkpoint) is not IssuerHistoryCheckpoint
                or self.history_anchor is None
                or self.history_checkpoint.root_id != self.root_id
            ))
        ):
            raise ProviderFenceError("PFR_HISTORY_CHECKPOINT_INVALID")

    def _verified_payload(self, command: ReferenceProviderCommand, signature: bytes) -> bytes:
        payload = command_payload(command)
        if command.provider_id != self.provider_id or command.root_id != self.root_id:
            raise ProviderFenceError("PFR_DEPLOYMENT_MISMATCH")
        if type(signature) is not bytes or len(signature) != 64:
            raise ProviderFenceError("PFR_SIGNATURE_INVALID")
        try:
            Ed25519PublicKey.from_public_bytes(self.issuer_public_key).verify(signature, payload)
        except (ValueError, InvalidSignature):
            raise ProviderFenceError("PFR_SIGNATURE_INVALID") from None
        return payload

    async def reconcile(self, command: ReferenceProviderCommand, signature: bytes) -> ReferenceEffectObservation:
        """Observe the exact synthetic effect without consuming or executing.

        A historical issuer can be valid for evidence after rotation/revocation.
        Absence is UNKNOWN, never a retry permission. A verified row depends
        on a trusted database/ledger writer; no external effect is asserted.
        """
        try:
            payload = self._verified_payload(command, signature)
        except ProviderFenceError as exc:
            return ReferenceEffectObservation("BLOCK", str(exc))
        if self.history_anchor is None:
            return ReferenceEffectObservation("UNKNOWN", "PFR_HISTORY_ANCHOR_REQUIRED")
        digest = sha256_hex(payload)
        try:
            store = PostgresIssuerTrustEpochStore(
                self.history_anchor, True, self.history_checkpoint, self.require_history_checkpoint,
            )
            async with store.fence(self.root_id, include_connection=True) as (root, conn):
                # The root lock serializes trusted history writers. The fence
                # already authenticated the complete chain on this connection.
                cursor = await conn.execute(
                    """SELECT trust_digest, operation, issuer_key_fingerprints
                       FROM public.issuer_trust_epoch_history
                       WHERE root_id=%s AND epoch=%s""",
                    (self.root_id, command.epoch),
                )
                historical = await cursor.fetchone()
                if (
                    command.epoch > root.epoch or historical is None
                    or historical[0] != command.trust_digest
                    or historical[1] not in ("GENESIS", "ROTATE")
                    or sha256_hex(self.issuer_public_key) not in historical[2]
                ):
                    observation = ReferenceEffectObservation("BLOCK", "PFR_HISTORICAL_AUTHORITY_MISMATCH")
                else:
                    # Check both unique identities, including collisions across
                    # roots/providers. Never treat a colliding row as success.
                    cursor = await conn.execute(
                        """SELECT authorization_id::text, provider_id, root_id, epoch, trust_digest,
                                  business_event_id::text, resource_id::text, request_digest
                           FROM public.provider_fence_reference_effects
                           WHERE authorization_id=%s OR (provider_id=%s AND business_event_id=%s)""",
                        (command.authorization_id, command.provider_id, command.business_event_id),
                    )
                    rows = await cursor.fetchall()
                    expected = (command.authorization_id, command.provider_id, command.root_id,
                                command.epoch, command.trust_digest, command.business_event_id,
                                command.resource_id, digest)
                    if not rows:
                        observation = ReferenceEffectObservation("UNKNOWN", "PFR_EFFECT_NOT_OBSERVED")
                    elif rows != [expected]:
                        observation = ReferenceEffectObservation("BLOCK", "PFR_EFFECT_EVIDENCE_MISMATCH")
                    else:
                        observation = ReferenceEffectObservation(
                            "VERIFIED", "PFR_EXACT_EFFECT_OBSERVED",
                            ReferenceEffectReceipt(command.authorization_id, digest, self.provider_id),
                        )
            return observation
        except Exception:
            return ReferenceEffectObservation("UNKNOWN", "PFR_RECONCILIATION_UNAVAILABLE")

    async def execute(self, command: ReferenceProviderCommand, signature: bytes) -> ReferenceEffectReceipt:
        digest = sha256_hex(self._verified_payload(command, signature))
        try:
            # Same connection, same transaction, same authoritative root lock.
            # No external effect is possible between the check and SQL commit.
            store = PostgresIssuerTrustEpochStore(
                self.history_anchor, self.require_authenticated_history,
                self.history_checkpoint, self.require_history_checkpoint,
            )
            async with store.fence(self.root_id, include_connection=True) as (root, conn):
                if root.revoked or root.epoch != command.epoch or root.trust_digest != command.trust_digest:
                    raise ProviderFenceError("PFR_EPOCH_NOT_CURRENT")
                if sha256_hex(self.issuer_public_key) not in root.issuer_key_fingerprints:
                    raise ProviderFenceError("PFR_ISSUER_NOT_CURRENT")
                cursor = await conn.execute(
                    """INSERT INTO public.provider_fence_reference_effects
                       (authorization_id, provider_id, root_id, epoch, trust_digest,
                        business_event_id, resource_id, request_digest)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                       ON CONFLICT DO NOTHING RETURNING authorization_id::text""",
                    (command.authorization_id, command.provider_id, command.root_id,
                     command.epoch, command.trust_digest, command.business_event_id,
                     command.resource_id, digest),
                )
                if await cursor.fetchone() != (command.authorization_id,):
                    raise ProviderFenceError("PFR_ALREADY_APPLIED")
            # Return only after acknowledged commit, never from inside the lock.
            return ReferenceEffectReceipt(command.authorization_id, digest, self.provider_id)
        except ProviderFenceError:
            raise
        except Exception:
            raise ProviderFenceError("PFR_STORAGE_OR_COMMIT_UNKNOWN") from None
