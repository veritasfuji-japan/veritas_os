# Recovery Trust Root Revalidation (ETR-06E-2)

Status: proposed acceptance contract; implementation and runtime evidence pending. Baseline: ETR-06E-1, PR #2626, main df3ece34f4f115b16d065857e64c2650f90d8114.

## Purpose and invariants

Recovery verification is not recovery authorization or execution authority. A successful integrity observation must not enable execution, clear recovery state, issue authorization, replay an effect, or mutate trust history. Existing execution and reconciliation guards remain mandatory and unchanged. Independently supplied genesis, rotation public key and checkpoint are required; the database under review must not establish its own expected trust baseline. Verification must be read-only, scoped and fail closed on unavailable evidence. Revoked roots remain revoked even if their history is authentic.

## Acceptance matrix (proposed, not executed)

| ID | Condition | Required observation |
| --- | --- | --- |
| R01 | Authentic root | VERIFIED, no authority |
| R02 | Authentic signed history | VERIFIED, no authority |
| R03 | Matching independently pinned checkpoint | VERIFIED, no authority |
| R04 | Authentic revoked root | Integrity verified; revocation preserved |
| R05 | Root mismatch | BLOCK |
| R06 | Genesis mismatch | BLOCK |
| R07 | Invalid historical signature | BLOCK |
| R08 | Rotation key mismatch | BLOCK |
| R09 | History discontinuity | BLOCK |
| R10 | Checkpoint mismatch | BLOCK |
| R11 | State older than checkpoint | BLOCK |
| R12 | Missing anchor | Refuse verification |
| R13 | Missing checkpoint | Refuse verification |
| R14 | Storage unavailable | UNKNOWN |
| R15 | Indeterminate recovery state | UNKNOWN |
| R16 | Outside supported recovery state | Refuse verification |
| R17 | Read-only verification | No persistent writes |
| R18 | Verification success | Execution remains forbidden |
| R19 | Existing effect ledger | Unchanged |
| R20 | Recovery pending state | Unchanged |

VERIFIED means consistency with the independently supplied baseline only, not freshness, current execution eligibility or permission to resume. BLOCK and UNKNOWN cannot authorize recovery either. All outcomes preserve the existing recovery boundary.

## Evidence gate acceptance

Retain all 53 exact named cases from ETR-06E-1. The matrix proposes 20 additional conditions; the final test count must be derived from actual collected test identifiers, not this document. Require exact expected names, no duplicates, skips, failures or errors, and bind evidence to the evaluated commit. Do not change the existing gate until executable tests exist. Require independent review of read-only behavior and boundary preservation. No test result or CI success is claimed here.

## Scope limits

The existing checkpoint is a minimum authenticated prefix, not a freshness oracle. Independent checkpoint custody, monotonic publication, freshness, physical restoration, privileged database interference, post-checkpoint forks, effect-ledger rollback and remote provider effects remain unresolved. This document does not implement a recovery procedure, runtime API, schema migration, or authorization transition. See [ETR-06E-1](reference-recovery-boundary.md), [authenticated history](issuer-epoch-authenticated-history.md), and [checkpoint](issuer-history-checkpoint.md).
