"""Add a restricted, transaction-scoped read-and-lock function."""
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE FUNCTION public.lock_keycloak_issuance_lineage(event_key text)
        RETURNS TABLE (
            business_event_key text, proposal_id text, event_id text,
            deployment_policy_digest text, attempt_id text,
            request_reference text, association_digest text,
            state text, authorization_id text, claim_association_digest text,
            signature_digest text
        )
        LANGUAGE sql
        SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $function$
            SELECT a.business_event_key, a.proposal_id::text, a.event_id,
                   a.deployment_policy_digest, a.attempt_id::text,
                   a.request_reference, a.association_digest,
                   c.state, c.authorization_id, c.association_digest,
                   c.signature_digest
            FROM public.bind_keycloak_proposal_associations a
            JOIN public.bind_keycloak_issuance_claims c USING (business_event_key)
            WHERE a.business_event_key = event_key
            FOR UPDATE OF a, c
        $function$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.lock_keycloak_issuance_lineage(text) FROM PUBLIC")


def downgrade() -> None:
    op.execute("DROP FUNCTION public.lock_keycloak_issuance_lineage(text)")
