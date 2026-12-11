"""Durable single use for reference recovery-release approvals."""
from alembic import op

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE public.reference_recovery_release_consumptions (
            deployment_id text NOT NULL,
            challenge_sha256 text NOT NULL CHECK (challenge_sha256 ~ '^[0-9a-f]{64}$'),
            root_id text NOT NULL REFERENCES public.issuer_trust_roots(root_id),
            approval_sha256 text NOT NULL CHECK (approval_sha256 ~ '^[0-9a-f]{64}$'),
            consumed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY (deployment_id, challenge_sha256)
        );
        CREATE FUNCTION public.reject_reference_recovery_release_consumption_mutation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'ETR_RECOVERY_RELEASE_CONSUMPTION_IMMUTABLE' USING ERRCODE = '42501';
        END;
        $$;
        CREATE TRIGGER reference_recovery_release_consumptions_immutable
        BEFORE UPDATE OR DELETE OR TRUNCATE ON public.reference_recovery_release_consumptions
        FOR EACH STATEMENT EXECUTE FUNCTION public.reject_reference_recovery_release_consumption_mutation();
    """)


def downgrade() -> None:
    op.execute("""
        LOCK TABLE public.reference_recovery_release_consumptions IN ACCESS EXCLUSIVE MODE;
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM public.reference_recovery_release_consumptions) THEN
                RAISE EXCEPTION 'ETR_RECOVERY_RELEASE_HISTORY_DOWNGRADE_FORBIDDEN';
            END IF;
        END;
        $$;
        DROP TABLE public.reference_recovery_release_consumptions;
        DROP FUNCTION public.reject_reference_recovery_release_consumption_mutation();
    """)
