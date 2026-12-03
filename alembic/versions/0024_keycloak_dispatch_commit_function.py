"""Commit the reserved Keycloak dispatch without direct effect UPDATE grants."""
from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE FUNCTION public.commit_keycloak_dispatch_order(
            expected_authorization_id text,
            expected_operation_id text,
            expected_record_hash text
        )
        RETURNS TABLE (authorization_id text)
        LANGUAGE sql
        SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $function$
            UPDATE public.bind_sandbox_dispatch_order AS ordering
            SET resolution = 'KEYCLOAK_DISPATCH_ALREADY_COMMITTED'
            WHERE ordering.authorization_id = expected_authorization_id
              AND ordering.resolution = 'KEYCLOAK_RESERVED'
              AND EXISTS (
                  SELECT 1 FROM public.bind_effect_states AS effect
                  JOIN public.bind_keycloak_dispatch_intents AS intent USING (operation_id)
                  WHERE effect.operation_id = expected_operation_id
                    AND effect.authorization_id = expected_authorization_id
                    AND effect.record_hash = expected_record_hash
                    AND effect.state = 'EFFECT_UNKNOWN'
                    AND effect.revision = 1
                  FOR UPDATE OF effect
              )
            RETURNING ordering.authorization_id
        $function$
    """)
    op.execute("""
        REVOKE ALL ON FUNCTION public.commit_keycloak_dispatch_order(text, text, text)
        FROM PUBLIC
    """)


def downgrade() -> None:
    op.execute("DROP FUNCTION public.commit_keycloak_dispatch_order(text, text, text)")
