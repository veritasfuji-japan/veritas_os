"""Current issuer epoch checks for the opt-in Keycloak deployment profile.

A trusted deployment must supply the root identity, epoch and pin. This
read check is not an atomic fence against concurrent rotation; that requires
holding a shared root lock across the relevant operation.
"""
from veritas_os.policy.keycloak_role_grant_binding import KeycloakLabDeployment
from veritas_os.policy.native_issuer_trust_epoch import IssuerTrustEpochError
from veritas_os.policy.native_issuer_trust_epoch_store import PostgresIssuerTrustEpochStore


async def require_current_issuer_epoch(deployment: KeycloakLabDeployment) -> None:
    """Reject missing, stale, revoked or unavailable current state."""
    if type(deployment) is not KeycloakLabDeployment:
        raise IssuerTrustEpochError("ETR_DEPLOYMENT_INVALID")
    if deployment.issuer_trust_root_id is None:
        return
    current = await PostgresIssuerTrustEpochStore().get(deployment.issuer_trust_root_id)
    if current.revoked:
        raise IssuerTrustEpochError("ETR_ROOT_REVOKED")
    if (
        current.root_id != deployment.issuer_trust_root_id
        or current.epoch != deployment.issuer_trust_epoch
        or current.trust_digest != deployment.issuer_trust_pin
    ):
        raise IssuerTrustEpochError("ETR_CURRENT_EPOCH_MISMATCH")
