# TrustLog Phase 4C-2B-2 — durable independent epoch retention

Baseline `c158c148d49c04a769c191c15edbf80901ff3bd7`. Add a separate SQLite store for signed trust
epoch records. Share the existing authenticated-history verifier with
the current-profile verifier, without relaxing its revocation,
profile or time checks. The history-only helper is not an active
profile verdict. The primary TrustLog, custody history, service,
issuer policy and execution routes remain unchanged.

Initialize exclusively using an independently supplied exact genesis
anchor and signed record. Trusted local POSIX paths and ownership
assumptions follow durable_head_history. Use a distinct file from the
custody or primary ledger store. Store scope, root public key and
genesis digest; no private keys. Use synchronous FULL writes and
BEGIN IMMEDIATE for compare-and-append. Verify every retained record
and the exact independently supplied predecessor before validating
one successor against a separately supplied candidate anchor.
A successful write cannot update any external pin. A lost response or
external pin adoption failure requires explicit reconciliation with
the independently approved candidate; no auto retry or fallback.
Current reads require the exact external epoch/digest and scope,
and validate complete signed history in a read transaction. There
is no latest discovery endpoint. A newer external pin detects a
restored older store, but restoring both store and external pin
is not detectable by this component.

Active genesis and successor admission require the entire supplied
UTC interval within the signed half-open validity and maximum age
window. Revocation is different: an authenticated terminal revocation
may be retained after expiry or age limit, but not before its signed
issuance time. Historical revoked/expired records remain available
for audit, never an active-profile verdict. The existing current
profile verifier rejects terminal revocation. No future successor is
accepted after revocation. Caller-provided UTC is not authenticated
by the store. Admission time is not a commit-time guarantee.

Append-only/immutable-config triggers reject ordinary update/delete
and replacement, including INSERT OR REPLACE. Privileged SQL or
filesystem tampering is outside the prevention claim; signature
and exact pin checks detect mismatched retained data. A failed
initialization may leave a file requiring explicit operator recovery.
No WORM, hardware power-loss proof, separate administrators, atomic
cross-store pin adoption, real-time revocation, key migration, runtime
activation or execution authority claim. Retention of a signed
configuration is not proof of actual custody-history extension or
mixed-key witness compatibility. No service caller changes.

Dedicated CI expects 23 new cases and 269 retained cases (292 total):
actual SQLite reopen, concurrent competing updates, signed invalid
successors, restore refusal, terminal revocation retention, SQL
mutation, failed insert rollback, tamper and unsafe path refusal.
CI pending at drafting. Next: independently protected external pin
adoption/reconciliation and fresh revocation observation at both
operational boundaries.
