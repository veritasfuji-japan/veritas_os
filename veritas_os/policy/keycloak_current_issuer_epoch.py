"""Current issuer epoch checks for the opt-in Keycloak deployment profile.

A trusted deployment must supply the root identity, epoch and pin. This
read check is not an atomic fence against concurrent rotation; that requires
holding a shared root lock across the relevant operation.
"""
from contextlib import asynccontextmanager

from veritas_os.policy.keycloak_role_grant_binding import KeycloakLabDeployment, require_supported_revocation_order
from veritas_os.policy.live_adapter_bind_authorization_contracts import BindAuthorizationTrustInputs
from veritas_os.policy.native_issuer_trust_anchor import issuer_key_fingerprints, issuer_trust_digest
from veritas_os.policy.native_issuer_trust_epoch import IssuerTrustEpoch, IssuerTrustEpochError
from veritas_os.policy.native_issuer_trust_epoch_store import PostgresIssuerTrustEpochStore


async def require_current_issuer_epoch(
    deployment: KeycloakLabDeployment, trust_inputs: BindAuthorizationTrustInputs | None = None,
) -> None:
    """Reject missing, stale, revoked or unavailable current state."""
    if type(deployment) is not KeycloakLabDeployment:
        raise IssuerTrustEpochError("ETR_DEPLOYMENT_INVALID")
    require_supported_revocation_order(deployment)
    if deployment.issuer_trust_root_id is None:
        return
    current = await PostgresIssuerTrustEpochStore().get(deployment.issuer_trust_root_id)
    _validate_current(deployment, trust_inputs, current)


def _validate_current(
    deployment: KeycloakLabDeployment, trust_inputs: BindAuthorizationTrustInputs | None,
    current: IssuerTrustEpoch,
) -> None:
    if current.revoked:
        raise IssuerTrustEpochError("ETR_ROOT_REVOKED")
    if (
        current.root_id != deployment.issuer_trust_root_id
        or current.epoch != deployment.issuer_trust_epoch
        or current.trust_digest != deployment.issuer_trust_pin
    ):
        raise IssuerTrustEpochError("ETR_CURRENT_EPOCH_MISMATCH")
    if current.issuer_key_fingerprints and (
        trust_inputs is None
        or issuer_trust_digest(trust_inputs) != current.trust_digest
        or issuer_key_fingerprints(trust_inputs) != current.issuer_key_fingerprints
    ):
        raise IssuerTrustEpochError("ETR_ISSUER_KEY_SET_MISMATCH")


@asynccontextmanager
async def current_issuer_epoch_fence(
    deployment: KeycloakLabDeployment, trust_inputs: BindAuthorizationTrustInputs | None = None,
):
    """Validate while holding the root row lock until the operation exits."""
    if type(deployment) is not KeycloakLabDeployment:
        raise IssuerTrustEpochError("ETR_DEPLOYMENT_INVALID")
    require_supported_revocation_order(deployment)
    if deployment.issuer_trust_root_id is None:
        yield
        return
    async with PostgresIssuerTrustEpochStore().fence(
        deployment.issuer_trust_root_id, include_connection=True,
    ) as (current, conn):
        _validate_current(deployment, trust_inputs, current)
        yield conn


async def require_live_issuer_fence(conn) -> None:
    """Probe the original fenced session immediately before a non-DB action.

    A successful probe does not guarantee the session survives the following
    instruction or that a remote provider enforces the epoch. Never reconnect
    or substitute another session here.
    """
    if conn is None:
        return
    try:
        cursor = await conn.execute("SELECT 1")
        if await cursor.fetchone() != (1,):
            raise IssuerTrustEpochError("ETR_FENCE_SESSION_UNKNOWN")
    except Exception:
        raise IssuerTrustEpochError("ETR_FENCE_SESSION_UNKNOWN") from None
