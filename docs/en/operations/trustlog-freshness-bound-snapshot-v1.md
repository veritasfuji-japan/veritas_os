# TrustLog freshness-bound snapshot verification — Phase 3 offline reference

Baseline: `6adedb09631928b6ca3c466ffb3a1defe5317cfe`. Builds on the Phase 2 bounded encrypted lookup.
Follows the independently provisioned key and exact head-pin pattern in
[issuer checkpoint-head](../../security/issuer-checkpoint-head.md) and
[audit signed custody](../validation/audit-checkpoint-signed-custody-v0-1.md).
It is not a replacement for either contract.

The relying operator independently supplies a raw 32-byte Ed25519 public
key, exact latest receipt SHA-256, exact sequence, deployment and ledger
identifiers, UTC observation interval, maximum snapshot age and maximum
clock uncertainty. No value is discovered from the database or accepted
from the receipt as a replacement for an independent pin. The caller is
responsible for authenticating these inputs. A valid older signature or a
different signed receipt at the same sequence cannot replace the exact
pinned head.

The canonical UTF-8 JSON receipt contains exactly payload and signature
(lowercase 128 hex characters). Sign the canonical payload bytes with
ordinary Ed25519. The payload domain is
`veritas.trustlog.pinned-snapshot-head/v1`. It binds deployment_id,
ledger_id, sequence, snapshot_sha256, snapshot_bytes, row_count,
references_sha256, reference_count, observed_at, issued_at, expires_at.
Times are integer UTC epoch seconds; sequences and times are bounded by
2^53-1. Identifiers use restricted ASCII. JSON uses the repository's
canonical serializer; duplicate members and alternate envelope formatting
are rejected. The exact encrypted snapshot and ordered reference JSON
bytes are hashed and bound, not reconstructed from untrusted live data.

The entire caller-provided interval must be inside [issued_at, expires_at)
and latest_utc - observed_at must be strictly below the independent
maximum snapshot age. observed_at <= issued_at < expires_at. The
interval width must not exceed the supplied maximum uncertainty.
These checks establish freshness only at the supplied observation
interval, not at return time, and do not authenticate the clock.

Head verification and byte-binding checks precede any decryption. The
existing bounded Phase 2 function then checks every encrypted row and
every reference. Its negative verdict cannot be promoted by a good
custody signature; a signed row count mismatch raises. The result
explicitly disclaims live freshness, clock authentication, latest-head
discovery, history continuity, ledger chain, witness signature, mirror
and execution authority. No private key is read or created by the
verifier. Tests use ephemeral keys only.

No runtime, API, persistence, automatic pin advancement, independent
clock, external signer enrollment or production authorization changes.
If both the source and independently retained pins are rolled back,
this verifier cannot detect that. It does not establish append-only
continuity or prevent a custodian from signing a stale snapshot with a
new timestamp. Independent acquisition, anti-rollback head publication,
signer revocation, actual clock uncertainty, source completeness and
live revalidation remain prerequisites to production integration.

The dedicated CI requires 26 new tests and 26 preserved Phase 2 tests,
including exact pin mismatch, same-sequence fork, scope and signer
substitution, observation interval boundaries, byte binding and
negative linkage. CI is pending; no result claimed at drafting.
