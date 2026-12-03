"""Restrict Keycloak reconciliation writes to scoped database functions.

The trusted reader still verifies provider evidence and constructs hashes.
These functions are not independent cryptographic verifiers.
"""
from alembic import op

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE FUNCTION public.archive_keycloak_observation(
            target_operation text, reservation_hash text, observation jsonb,
            expected_reference text, expected_attempt text
        )
        RETURNS TABLE (operation_id text)
        LANGUAGE sql
        SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $function$
            WITH pending AS (
                SELECT e.operation_id FROM public.bind_effect_states e
                WHERE e.operation_id = target_operation
                  AND e.state = 'EFFECT_UNKNOWN' AND e.record_hash = reservation_hash
                FOR SHARE
            )
            UPDATE public.bind_keycloak_dispatch_intents AS k
            SET reconciliation_observation = observation
            FROM pending WHERE pending.operation_id = k.operation_id
              AND k.intent->>'approved_reference' = expected_reference
              AND k.intent->>'attempt_id' = expected_attempt
              AND k.reconciliation_observation IS NULL
            RETURNING k.operation_id
        $function$
    """)
    op.execute("""
        CREATE FUNCTION public.confirm_keycloak_effect(
            target_operation text, expected_revision integer, expected_hash text,
            expected_record jsonb, observation jsonb,
            new_revision integer, new_updated_at timestamptz,
            new_hash text, new_record jsonb, require_commitment boolean
        )
        RETURNS TABLE (operation_id text)
        LANGUAGE sql
        SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $function$
            UPDATE public.bind_effect_states AS e
            SET state = 'CONFIRMED_EFFECT', revision = new_revision,
                updated_at = new_updated_at, record_hash = new_hash, record = new_record
            FROM public.bind_keycloak_dispatch_intents AS k
            WHERE k.operation_id = e.operation_id AND e.operation_id = target_operation
              AND e.state = 'EFFECT_UNKNOWN' AND e.revision = expected_revision
              AND e.record_hash = expected_hash AND e.record::jsonb = expected_record
              AND e.reconciliation_archive IS NULL
              AND k.reconciliation_observation::jsonb = observation
              AND new_revision = expected_revision + 1
              AND new_record->>'state' = 'CONFIRMED_EFFECT'
              AND new_record->>'revision' = new_revision::text
              AND new_record->>'record_hash' = new_hash
              AND new_record->>'reason_code' = 'KEYCLOAK_AUDIT_AND_DIRECT_MAPPING_REVERIFIED'
              AND (new_record - ARRAY['state','revision','updated_at','record_hash',
                    'reason_code','reconciliation_evidence_hash'])
                  = (expected_record - ARRAY['state','revision','updated_at','record_hash',
                    'reason_code','reconciliation_evidence_hash'])
              AND (NOT require_commitment OR EXISTS (
                  SELECT 1 FROM public.bind_sandbox_dispatch_order d
                  WHERE d.authorization_id = e.authorization_id
                    AND d.resolution = 'KEYCLOAK_DISPATCH_ALREADY_COMMITTED'
              ))
            RETURNING e.operation_id
        $function$
    """)
    op.execute("""
        CREATE FUNCTION public.archive_keycloak_receipt_bundle(
            target_operation text, expected_hash text, expected_record jsonb,
            bundle jsonb, expected_intent jsonb, expected_observation jsonb
        )
        RETURNS void
        LANGUAGE sql
        SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $function$
            WITH confirmed AS (
                SELECT e.operation_id FROM public.bind_effect_states e
                WHERE e.operation_id = target_operation
                  AND e.state = 'CONFIRMED_EFFECT'
                  AND e.record_hash = expected_hash AND e.record::jsonb = expected_record
                FOR SHARE
            )
            UPDATE public.bind_keycloak_dispatch_intents AS k
            SET receipt_bundle = bundle
            FROM confirmed WHERE k.operation_id = confirmed.operation_id
              AND k.intent::jsonb = expected_intent
              AND k.reconciliation_observation::jsonb = expected_observation
              AND k.receipt_bundle IS NULL
        $function$
    """)
    for signature in (
        "archive_keycloak_observation(text,text,jsonb,text,text)",
        "confirm_keycloak_effect(text,integer,text,jsonb,jsonb,integer,timestamptz,text,jsonb,boolean)",
        "archive_keycloak_receipt_bundle(text,text,jsonb,jsonb,jsonb,jsonb)",
    ):
        op.execute(f"REVOKE ALL ON FUNCTION public.{signature} FROM PUBLIC")


def downgrade() -> None:
    op.execute("DROP FUNCTION public.archive_keycloak_receipt_bundle(text,text,jsonb,jsonb,jsonb,jsonb)")
    op.execute("DROP FUNCTION public.confirm_keycloak_effect(text,integer,text,jsonb,jsonb,integer,timestamptz,text,jsonb,boolean)")
    op.execute("DROP FUNCTION public.archive_keycloak_observation(text,text,jsonb,text,text)")
