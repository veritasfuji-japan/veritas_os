"""Protect issuance lineage against ordinary SQL writers.

The migration/table owner remains trusted and can disable triggers for
explicit maintenance. This is not protection against a privileged restore.
"""
from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE FUNCTION public.guard_keycloak_issuance_transition()
        RETURNS trigger
        LANGUAGE plpgsql
        SET search_path = pg_catalog, pg_temp
        AS $function$
        BEGIN
            IF TG_OP = 'INSERT' THEN
                IF NEW.state = 'CLAIMED_UNKNOWN' AND NEW.signature_digest IS NULL THEN
                    RETURN NEW;
                END IF;
            ELSIF TG_OP = 'UPDATE' THEN
                IF OLD.state = 'CLAIMED_UNKNOWN'
                   AND NEW.state = 'ISSUED'
                   AND OLD.signature_digest IS NULL
                   AND NEW.signature_digest IS NOT NULL
                   AND NEW.business_event_key = OLD.business_event_key
                   AND NEW.association_digest = OLD.association_digest
                   AND NEW.authorization_id = OLD.authorization_id THEN
                    RETURN NEW;
                END IF;
            END IF;
            RAISE EXCEPTION 'Keycloak issuance transition forbidden'
                USING ERRCODE = '42501';
        END
        $function$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.guard_keycloak_issuance_transition() FROM PUBLIC")
    op.execute("""
        CREATE TRIGGER keycloak_issuance_transition_guard
        BEFORE INSERT OR UPDATE OR DELETE ON public.bind_keycloak_issuance_claims
        FOR EACH ROW EXECUTE FUNCTION public.guard_keycloak_issuance_transition()
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER keycloak_issuance_transition_guard ON public.bind_keycloak_issuance_claims")
    op.execute("DROP FUNCTION public.guard_keycloak_issuance_transition()")
