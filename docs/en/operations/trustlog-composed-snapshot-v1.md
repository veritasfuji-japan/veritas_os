# TrustLog Phase 4B-1 — composed pinned snapshot verification

Baseline `0b06ebfe4d4d8669a32ddac0543dd6e3d8a0c6c0`. This opt-in read-only Python reference
composes the previous bounded local acquisition and signed-head checks
with full-ledger hash-chain validation, witness hash/chain/signature,
linkage, signer metadata, anchor and configured mirror checks. The
production API, CLI and ordinary verification callers remain unchanged.
The earlier public helpers delegate to private common implementations;
only the new trusted orchestration supplies the composed row/linkage
callbacks. No public caller can select a new linkage resolver.

The independently provisioned inputs include distinct raw custody and
witness Ed25519 keys, exact latest head digest and sequence, deployment
and ledger IDs, and a trusted observation provider plus time policy.
The provider may not substitute either pin. Distinct key bytes do not
prove organizational independence. The signed reference JSON in this
profile must contain the complete ordered witness objects. A signed
receipt binds their exact bytes and count, not completeness of source
history. Only a single pinned file-backed Ed25519 signer is supported;
no per-row selection of a key or KMS backend. Legacy rows without signer
metadata may be cryptographically verified with the explicit pin; if
metadata is present, key ID, algorithm and fingerprint must match.
The entire full ledger must start with explicit null sha256_prev; rotated
or partial-prefix ledgers are deliberately ineligible.

One strict decryption scan validates every full row using the existing
full-entry hash algorithm and builds the bounded locator digest index.
Existing witness checks use these ordered linkage results, never
falling back to live lookups. A full-chain failure raises, and a negative
witness, signature, linkage or configured mirror result cannot become
positive. If remote S3 metadata is required explicitly or by existing
mirror environment flags, full metadata coverage is necessary. This
means the existing configured checks, not independent mirror contents,
retention completeness, or WORM provenance. The test uses an injected
S3 client double; no real cloud contact is claimed. All checks precede
the final byte/identity and head/time re-observation. The result is
`bounded_snapshot_checks_ok`, never an execution or live-trust decision.

No automatic head advancement, trust-service deployment, authenticated
clock, signer enrollment or revocation, atomic snapshot acquisition,
global completeness or post-observation freshness is established.
Independent acquisition and publication, time authentication and
explicit production routing remain prerequisites. Do not expose the
reference as the existing live TrustLog API or silently fall back.

Dedicated CI requires 20 new tests plus 90 retained Phase 1–4A cases
(110 total), using real encrypted files and ephemeral Ed25519 keys,
single-decryption accounting, legacy report parity on eligible inputs,
mutations, explicit pins, final recheck and mirror policy. CI is pending;
no production speed or correctness result claimed at drafting.
