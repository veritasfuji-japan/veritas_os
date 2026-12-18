# TrustLog Phase 4C-2C-2 — authenticated status enforcement

Baseline `0d80af27f4dad9a00e92fef528a63551026b37a1`. Compose the existing signed status verifier with
the two separately retained epoch histories, without adding an execution
or primary ledger boundary. EpochStatusSource carries an independently
pinned policy and raw response callback. At each observation read both
exact histories, require one new challenge-bound ACTIVE assertion under
that policy, re-read both histories, then check the configured epoch and
role/profile bindings with the signed UTC interval extended over the
whole observation. No cached result, fallback, automatic pin adoption or
serialized proof accepted as authority.

The relying party explicitly selects status_source plus epoch_context;
this produces trustlog-operational-authenticated-status-v1. Missing
epoch context or invalid/colliding configured keys reject before
transport. Both existing start/end observations must succeed with
different assertion digests. Status success cannot promote failed
snapshot, witness, linkage or mirror checks. Existing legacy and
epoch-only profiles remain opt-in compatibility paths and do not
claim signed status checks. No automatic fallback after a failure.
Deployments requiring status must explicitly require the new profile.

The loopback Custody HTTPS service accepts all three parameters
epoch_context, status_source, trusted_witness_key or none. Partial
configuration and role-key collisions fail before listener creation.
Every eligible request in the configured status profile requires fresh
status, exact local histories, current epoch and exact receipt/key/clock/
history pin bindings. Any failure gives existing sanitized 503 and
consumes the existing request budget. No receipt is returned on failure.
Response bytes and HTTP path remain the same; a relying party cannot
infer remote enforcement from receipt bytes. It performs its own checks,
with remote_service_status_enforcement_verified=false.

Actual status provider implementation and transport, policy key lifecycle,
independent operators, physical isolation, continuous validity, atomic
cross-store observations, simultaneous rollback protection, hard network
deadlines and at-use freshness remain outside this reference. Provider
must read current state after challenge and before signing; clock and
monotonic assumptions remain. Intervals cover observation duration but
not all final checks or transmission. The service remains loopback-only
with the existing serial request budget and TLS rules. No public API,
primary TrustLog, runtime, issuer policy, external effect or deployment
changes. live_revocation_verified remains false.

Dedicated CI expects 21 new cases plus 370 retained cases (391 total).
Actual TLS service and relying-party composition with four different
challenges, second-request and second-observation outage/revocation/
unknown/replay/new epoch/local drift, partial configuration, initial
revocation, read-only bytes, and no mirror-failure promotion. CI pending.
