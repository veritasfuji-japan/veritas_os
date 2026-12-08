"""Durable effect ledger for the isolated transactional reference provider."""
from alembic import op

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE public.provider_fence_reference_effects (
            authorization_id uuid PRIMARY KEY,
            provider_id text NOT NULL,
            root_id text NOT NULL REFERENCES public.issuer_trust_roots(root_id),
            epoch bigint NOT NULL CHECK (epoch > 0),
            trust_digest text NOT NULL CHECK (trust_digest ~ '^[0-9a-f]{64}$'),
            business_event_id uuid NOT NULL,
            resource_id uuid NOT NULL,
            request_digest text NOT NULL CHECK (request_digest ~ '^[0-9a-f]{64}$'),
            UNIQUE (provider_id, business_event_id)
        );
        CREATE FUNCTION public.reject_provider_fence_reference_mutation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'PFR_EFFECT_IMMUTABLE' USING ERRCODE = '42501';
        END;
        $$;
        CREATE TRIGGER provider_fence_reference_immutable
        BEFORE UPDATE OR DELETE OR TRUNCATE ON public.provider_fence_reference_effects
        FOR EACH STATEMENT EXECUTE FUNCTION public.reject_provider_fence_reference_mutation();
    """)


def downgrade() -> None:
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM public.provider_fence_reference_effects) THEN
                RAISE EXCEPTION 'PFR_HISTORY_DOWNGRADE_FORBIDDEN';
            END IF;
        END;
        $$;
        DROP TABLE public.provider_fence_reference_effects;
        DROP FUNCTION public.reject_provider_fence_reference_mutation();
    """)
