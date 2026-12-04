"""Enforce stored dispatch ordering even when the caller opts out.

The reconciliation verifier remains trusted for provider authenticity.
Reader/verifier grants must be provisioned separately; migration does not
infer the identity of deployment-specific roles.
"""
from alembic import op

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE OR REPLACE FUNCTION public.confirm_keycloak_effect(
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
              AND (NOT require_commitment AND NOT EXISTS (
                  SELECT 1 FROM public.bind_sandbox_dispatch_order d
                  WHERE d.authorization_id = e.authorization_id
              ) OR EXISTS (
                  SELECT 1 FROM public.bind_sandbox_dispatch_order d
                  WHERE d.authorization_id = e.authorization_id
                    AND d.resolution = 'KEYCLOAK_DISPATCH_ALREADY_COMMITTED'
              ))
            RETURNING e.operation_id
        $function$
    """)


def downgrade() -> None:
    op.execute("""
        CREATE OR REPLACE FUNCTION public.confirm_keycloak_effect(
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
