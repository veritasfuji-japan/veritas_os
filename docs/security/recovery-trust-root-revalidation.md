# Recovery Trust Root Revalidation (ETR-06E-2)

Status: implemented in the PostgreSQL reference profile, pending independent review and CI evidence. Baseline: ETR-06E-1, PR #2626, main df3ece34f4f115b16d065857e64c2650f90d8114.

## Purpose and invariants

Recovery verification is not recovery authorization or execution authority. A successful integrity observation must not enable execution, clear recovery state, issue authorization, replay an effect, or mutate trust history. Existing execution and reconciliation guards remain mandatory and unchanged. Independently supplied genesis, rotation public key and checkpoint are required; the database under review must not establish its own expected trust baseline. Verification must be read-only, scoped and fail closed on unavailable evidence. Revoked roots remain revoked even if their history is authentic.

## Read-only verification

Trusted code may call `revalidate_recovery_trust_root` from
`veritas_os.policy.native_issuer_trust_epoch_store` with one root ID and
independently provisioned `IssuerHistoryAnchor` and `IssuerHistoryCheckpoint`.
The function checks the database catalog under the existing shared restore advisory
lock and runs only during `restoring` or `on`. It reads the root and ordered history
in one statement within a PostgreSQL read-only transaction. The reader releases the
lock with the transaction and returns only a `RecoveryTrustObservation`. This
observation contains a status, a reason code and, for `VERIFIED` only, the
authenticated revocation flag. The execution and reconciliation paths do not
consume the observation. The verifier does not issue an execution fence or make
any recovery-state transition.

`BLOCK` reports inconsistent evidence. `REFUSED` reports absent independent inputs
or a database outside the supported pending states. `UNKNOWN` reports unavailable
storage or an indeterminate catalog observation. Each outcome ends the read
without durable writes.

## Acceptance matrix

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

The issuer trust PostgreSQL gate retains the 53 named ETR-06E-1 cases and requires
the 20 collected cases mapped to R01–R20. It rejects missing, unexpected or
duplicate JUnit identifiers and any skip, failure or error. CI compares the checkout
to the workflow SHA and uploads the validated report alongside the evaluated commit
SHA. On pull requests that SHA identifies the tested merge checkout.

The new signature and discontinuity cases inject altered read results after a real
snapshot read. The unavailable-storage case injects a connection error and the
indeterminate-status case reads a simulated SQL NULL. The read-only and boundary
cases exercise real PostgreSQL transaction mode, advisory locking, execution
denial, effect-ledger preservation and catalog state. The recovery flag changes
only in disposable fixture setup and teardown. Independent review of the
read-only behavior and authority boundary remains required.

## Scope limits

The existing checkpoint is a minimum authenticated prefix, not a freshness oracle. Independent checkpoint custody, monotonic publication, freshness, physical restoration, privileged database interference, post-checkpoint forks, effect-ledger rollback and remote provider effects remain unresolved. This change does not implement a recovery procedure, public API, schema migration, or authorization transition. See [ETR-06E-1](reference-recovery-boundary.md), [authenticated history](issuer-epoch-authenticated-history.md), and [checkpoint](issuer-history-checkpoint.md).
