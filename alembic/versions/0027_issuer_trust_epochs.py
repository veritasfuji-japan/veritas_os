"""Persist issuer trust epochs and append-only signed transitions."""
from alembic import op

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE public.issuer_trust_roots (
            root_id text PRIMARY KEY CHECK (root_id ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$'),
            epoch bigint NOT NULL CHECK (epoch >= 1),
            trust_digest text NOT NULL CHECK (trust_digest ~ '^[0-9a-f]{64}$'),
            rotation_key_digest text NOT NULL CHECK (rotation_key_digest ~ '^[0-9a-f]{64}$'),
            revoked boolean NOT NULL
        );
        CREATE TABLE public.issuer_trust_epoch_history (
            root_id text NOT NULL REFERENCES public.issuer_trust_roots(root_id),
            epoch bigint NOT NULL CHECK (epoch >= 1),
            previous_digest text CHECK (previous_digest ~ '^[0-9a-f]{64}$'),
            trust_digest text NOT NULL CHECK (trust_digest ~ '^[0-9a-f]{64}$'),
            operation text NOT NULL CHECK (operation IN ('GENESIS', 'ROTATE', 'REVOKE')),
            signature bytea,
            recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY (root_id, epoch),
            CHECK (
                (operation = 'GENESIS' AND epoch = 1 AND previous_digest IS NULL AND signature IS NULL)
                OR (operation IN ('ROTATE', 'REVOKE') AND epoch > 1
                    AND previous_digest IS NOT NULL AND signature IS NOT NULL
                    AND octet_length(signature) = 64
                    AND ((operation = 'ROTATE' AND previous_digest <> trust_digest)
                         OR (operation = 'REVOKE' AND previous_digest = trust_digest)))
            )
        );
        CREATE UNIQUE INDEX issuer_trust_no_retired_digest
            ON public.issuer_trust_epoch_history (root_id, trust_digest)
            WHERE operation IN ('GENESIS', 'ROTATE');
        CREATE FUNCTION public.reject_issuer_trust_history_mutation()
        RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
        BEGIN
            RAISE EXCEPTION 'ETR_HISTORY_IMMUTABLE' USING ERRCODE = '42501';
        END;
        $$;
        CREATE TRIGGER issuer_trust_history_immutable
            BEFORE UPDATE OR DELETE OR TRUNCATE ON public.issuer_trust_epoch_history
            FOR EACH STATEMENT EXECUTE FUNCTION public.reject_issuer_trust_history_mutation();
        REVOKE ALL ON public.issuer_trust_roots, public.issuer_trust_epoch_history FROM PUBLIC;
    """)


def downgrade() -> None:
    op.execute("""
        DROP TABLE public.issuer_trust_epoch_history;
        DROP TABLE public.issuer_trust_roots;
        DROP FUNCTION public.reject_issuer_trust_history_mutation();
    """)
