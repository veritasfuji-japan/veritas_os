# TrustLog Phase 4C-2B-1 — independently pinned trust epochs

Baseline `3fcb61ad44b884269d1cc7884d5e8359e643ad61`. This offline reference applies the existing
issuer trust epoch and ETR-06G predecessor/pin design principles in a
distinct TrustLog evidence domain. It does not use an execution issuer
root or change the existing issuer, runtime, custody history or HTTPS
service. No existing caller is changed.

An operator retains a separate raw Ed25519 root public key, deployment
and ledger scope, exact genesis record SHA-256, and exact current epoch
and record SHA-256. Supply the complete ordered tuple of canonical signed
records (1–128, each at most 4096 bytes), independently configured
CustodyScope, HistoryPin, witness public key and SignedClockPolicy.
Each record is canonical UTF-8 JSON containing exactly payload and
lowercase 128-hex Ed25519 signature over canonical payload. Payload fields:
domain veritas.trustlog.trust-epoch/v1, deployment_id, ledger_id, epoch,
previous_sha256, operation, custody_key_sha256, witness_key_sha256,
clock_key_sha256, clock_policy_sha256, history_pin, issued_at, expires_at.
history_pin contains sequence, receipt_sha256, transition_sha256.
Key digests are SHA-256 of raw public key bytes; clock policy identity
uses the existing SignedClockPolicy.identity. The four root/custody/
witness/clock key identities must differ.

GENESIS is epoch 1 with null predecessor. Every subsequent record binds
the exact prior record digest, increments epoch by one, and increases
issuance time. RENEW retains keys and clock policy, may advance history
pin. ROTATE changes at least one witness or clock key, never introduces
any previously seen key in a changed role, and cannot change custody
key. Clock key rotation requires changed policy identity. Witness key
rotation requires strictly advanced history sequence; this alone does
not establish compatibility of the new witness with old ledger entries.
REVOKE preserves keys, policy and history pin, is terminal and is never
accepted as current, even after expiry. No reactivation or root rotation.
History pin sequence cannot regress or fork at the same sequence. This
checks signed statements, not actual history extension. Historical records
are checked for signature and continuity rather than current expiry.
Current record must match the independent exact epoch/digest, all
configured role and clock policy identities and history pin. The whole
supplied UTC interval must be within the half-open validity/age limits.

No private key storage, signed-record publication, automatic advancement,
atomic pin persistence, live revocation lookup, authenticated time,
independent administration, history migration or activation is introduced.
If the external genesis/current pins themselves are stale or rolled
back, this verifier does not discover that. Distinct keys do not prove
independent organizations. An old key may still be used to verify
historical evidence; never as a current profile after retirement.
Custody rotation requires a separate migration proof because the
existing SQLite history fixes the signing key. Mixed-key witness history
also needs its own verification contract. The returned summary is not
a runtime seal or authority. Before service integration, implement
independent durable pin updates, fresh revocation observation and
verification at both operational boundaries. Keep legacy reference
callers unchanged until that explicit integration.

Dedicated CI expects 29 new cases and 240 preserved cases (269 total),
with real ephemeral signatures, key rotation/retirement, terminal
revocation, exact predecessor and pin checks, scope/profile matching
and half-open time refusal. CI pending at drafting.
