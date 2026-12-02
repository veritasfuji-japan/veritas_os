"""Persist one non-releasable issuance claim per associated business event."""
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE public.bind_keycloak_issuance_claims (
            business_event_key text PRIMARY KEY REFERENCES
                public.bind_keycloak_proposal_associations(business_event_key),
            association_digest text NOT NULL CHECK (association_digest ~ '^[0-9a-f]{64}$'),
            authorization_id text NOT NULL UNIQUE
                CHECK (authorization_id ~ '^laba:v2:sha256:[0-9a-f]{64}$'),
            state text NOT NULL CHECK (state IN ('CLAIMED_UNKNOWN', 'ISSUED')),
            signature_digest text,
            CHECK ((state = 'CLAIMED_UNKNOWN' AND signature_digest IS NULL)
                OR (state = 'ISSUED' AND signature_digest IS NOT NULL
                    AND signature_digest ~ '^[0-9a-f]{64}$'))
        )
    """)
    op.execute("REVOKE ALL ON public.bind_keycloak_issuance_claims FROM PUBLIC")


def downgrade() -> None:
    op.execute("LOCK TABLE public.bind_keycloak_issuance_claims IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM public.bind_keycloak_issuance_claims) THEN
                RAISE EXCEPTION 'Cannot remove persisted Keycloak issuance claims';
            END IF;
        END $$
    """)
    op.drop_table("bind_keycloak_issuance_claims", schema="public")
