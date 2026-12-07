"""Persist optional signed issuer key fingerprints without rewriting v1 history."""
from alembic import op

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE public.issuer_trust_roots
            ADD COLUMN issuer_key_fingerprints text[] NOT NULL DEFAULT '{}';
        ALTER TABLE public.issuer_trust_epoch_history
            ADD COLUMN issuer_key_fingerprints text[] NOT NULL DEFAULT '{}';
    """)


def downgrade() -> None:
    # Refuse to silently erase a keyed root's anti-rollback history.
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM public.issuer_trust_epoch_history
                WHERE cardinality(issuer_key_fingerprints) > 0
            ) THEN
                RAISE EXCEPTION 'ETR_KEY_HISTORY_DOWNGRADE_FORBIDDEN';
            END IF;
        END;
        $$;
        ALTER TABLE public.issuer_trust_epoch_history DROP COLUMN issuer_key_fingerprints;
        ALTER TABLE public.issuer_trust_roots DROP COLUMN issuer_key_fingerprints;
    """)
