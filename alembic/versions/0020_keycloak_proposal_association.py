"""Persist a single trusted proposal association per Keycloak business event."""

from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE public.bind_keycloak_proposal_associations (
            business_event_key text PRIMARY KEY
                CHECK (business_event_key ~ '^[0-9a-f]{64}$'),
            proposal_id uuid NOT NULL UNIQUE,
            event_id text NOT NULL
                CHECK (event_id ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$'),
            deployment_policy_digest text NOT NULL
                CHECK (deployment_policy_digest ~ '^[0-9a-f]{64}$'),
            attempt_id uuid NOT NULL UNIQUE,
            approved_request_reference text NOT NULL
                CHECK (approved_request_reference ~ '^keycloak-client-role-grant:v1:sha256:[0-9a-f]{64}$'),
            association_digest text NOT NULL
                CHECK (association_digest ~ '^[0-9a-f]{64}$')
        )
    """)
    op.execute("REVOKE ALL ON public.bind_keycloak_proposal_associations FROM PUBLIC")


def downgrade() -> None:
    op.execute(
        "LOCK TABLE public.bind_keycloak_proposal_associations IN ACCESS EXCLUSIVE MODE"
    )
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM public.bind_keycloak_proposal_associations) THEN
                RAISE EXCEPTION 'Cannot remove persisted Keycloak proposal associations';
            END IF;
        END $$
    """)
    op.drop_table("bind_keycloak_proposal_associations", schema="public")
