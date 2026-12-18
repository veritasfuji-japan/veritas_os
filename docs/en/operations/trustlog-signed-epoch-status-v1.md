# TrustLog Phase 4C-2C-1 — signed current epoch status observation

Baseline `969be3b256038e2aaed0d715ce3bc11752df136b`. Add a bounded, non-executing observation verifier,
following the challenge-bound freshness principle of external UTC evidence
without modifying that boundary. The status provider is a separately
operator-pinned Ed25519 public key, provider identity and maximum elapsed
time (1–10000 ms); its policy identity is SHA-256 of canonical policy
configuration. The authenticated epoch history and exact external anchor
are supplied independently. Reject a revoked anchor and any status key
that equals the root or a current or historical custody, witness or
clock key. This is not a provider enrollment or root/key rotation contract.

Each attempt generates a fresh random 128-bit challenge identifier and
256-bit nonce (hex). The provider callback receives only those values,
not a requested epoch. Provider contract: independently read current
state after receipt of the challenge and before signing. Respond with
canonical UTF-8 JSON, exactly payload and lowercase hex Ed25519 signature
over canonical payload, at most 4096 bytes. Payload fields:
domain veritas.trustlog.signed-current-epoch-status/v1,
provider_id, policy_sha256, deployment_id, ledger_id, root_key_sha256,
genesis_sha256, epoch, epoch_sha256, status, challenge_id,
challenge_nonce_hash (SHA-256 of ASCII nonce). All bindings must match
the independently supplied policy and exact expected anchor.
Only ACTIVE is accepted. REVOKED, UNKNOWN, any different epoch or
digest, malformed artifact, signature failure, replay, unavailable
provider and negative/excessive monotonic elapsed time are rejected.
A newer valid status does not advance the expected pin.

Use at most two attempts per operation, failures included, with a lock
for budget allocation. No global challenge registry or cached success.
Return only an audit observation (policy/assertion digest, epoch identity,
elapsed bound and explicit non-claims); no reusable trust seal.
The caller must separately check UTC validity, epoch profile and
custody evidence; the status assertion does not prove any of them.
Monotonic elapsed bounds do not prove UTC or continuous validity.
Provider honesty/current-state sourcing and conservative monotonic clock
are assumptions. Distinct keys do not prove distinct administrators.
The callback can block; late results are refused but hard transport
deadlines are not implemented. No network endpoint, live provider,
production deployment, service enforcement or runtime integration is
introduced. No authority claim or primary TrustLog change.
Next: require fresh status observations at relying-party and service
boundaries, then bounded long-lived operation and independent rehearsal.

Dedicated CI: 36 new cases and 334 retained cases (370 total), with real
Ed25519 signatures, policy/scope/challenge substitution, invalid status,
key separation including retired keys, actual epoch-store change,
two-attempt concurrency, replay, provider failure and elapsed refusal.
CI pending at drafting.
