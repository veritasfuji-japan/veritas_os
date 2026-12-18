# TrustLog Phase 4C-2B-3A — independent pin adoption and reconciliation

Baseline `5282cee7e0e433b205729e2e945696934c091380`. Two separately retained SQLite epoch stores use
the existing signed history format and exact external anchors. Reuse
the prior atomic compare-and-append implementation without changing
its semantics. The operator independently approves both the previous
and candidate anchor plus exact candidate bytes. Neither database is
a trust discovery service. Both stores must be distinct regular files
under trusted directory ancestry. Physical and administrative
independence require separate deployment; distinct files alone do not
prove it.

Reconcile using read-only transactions: select exactly the approved
previous or immediate candidate epoch by row count, validate the
entire signed history under its exact external pin, compare the prior
prefix and validate the signed candidate even if not yet committed.
No fallback when candidate validation fails. Report only:
PREVIOUS_OBSERVED_BOTH (not proof that a commit never occurred),
SUCCESSOR_RETAINED_ADOPTION_REQUIRED (source candidate, retained previous),
or SUCCESSOR_OBSERVED_BOTH. Retained ahead of source, unexpected epoch,
fork, invalid history, missing or unsafe store: raise, no positive
result. All results are historical observations, not active profiles.

Adoption is an explicit separate call requiring the source candidate
and retained predecessor. Append only to the independent retained
store using the existing atomic predecessor comparison and admission
time checks. Reconcile again after successful commit. Never write
the source or retry automatically. If any error occurs, including a
lost commit response, do not assume failure to commit; reconcile
against the same independently approved anchors. Already adopted
and not-yet-committed states are refused by the write call. Signed
terminal revocations remain retainable after expiry and are not
active profiles. No previous-state fallback on missing evidence.

The two stores are not a distributed transaction. Changes between
observations, transient ABA and simultaneous rollback of both stores
and external pins are not ruled out. Operators must independently
protect pins, paths, clocks and administrative boundaries and serialize
deployment changes. No automatic latestness, authenticated UTC,
live revocation verification, production key activation, root migration,
or execution authority. No existing service or API callers changed.
Next step: fresh authenticated current-epoch observations bound to
both operational verification boundaries; deny if absent or changed.

Dedicated CI: 21 new cases and 292 preserved cases (313 total).
Actual separate SQLite files, explicit adoption, signed fork refusal,
path alias refusal, terminal revocation, lost commit response,
post-commit source restoration and unexpected later epoch. CI pending.
