# TrustLog encrypted ledger lookup — Phase 2 offline proof

Baseline: `d21c1ac457826895160c2c9fe8b4a8d1ab512ddc`. Existing structured artifact linkage
reopens and scans the full ledger for each reference. In a stable single
source with N unique references in row order this entails N(N+1)/2 decrypt
operations. The new explicitly offline function
`verify_pinned_ledger_linkages` receives immutable encrypted bytes and a
separately supplied SHA-256 pin. It scans and decrypts every nonblank row
once, retaining only canonical hashes for requested identifiers. No
production verifier, API, CLI, chain, signature, mirror or key-provider
behavior is modified. No automatic fallback or cross-call cache.

The caller must independently authenticate the expected digest and obtain
a bounded snapshot; this function does not acquire files, establish
custody, authorize retrieval, or prove current live state. A matched pin
proves identity of the bytes, not their provenance, completeness or
freshness. A report is linkage-only and explicitly denies authority and
all other verification claims. Bounds: 16 MiB ciphertext, 1 MiB physical
row, 16,384 physical rows, 4,096 references. The input bytes are already
allocated by the caller. Invalid encrypted rows, key errors, plaintext,
malformed or duplicate JSON members, non-finite numbers and digest mismatch refuse the
snapshot. Only explicit structured full-ledger references by sha256 or
request_id are supported. Duplicate matching locators, missing artifacts,
mismatched hashes and legacy or other backend references refuse linkage.
This is deliberately stricter than legacy first-match/fallback behavior;
it is not a drop-in live replacement.

The dedicated CI runs 26 counterexamples and a same-fixture benchmark
using real encryption and the existing linkage verifier. 64, 128 and 256
unique structured references are measured three times each per method.
Exact ordered linkage results and expected decryption counts must match
their contracts. Wall time is reported without a timing threshold.
No performance result is claimed before CI runs. This measures linkage,
not full TrustLog verification, KMS, remote WORM or production throughput.

Future integration requires an independently reviewed snapshot acquisition,
freshness and rollback boundary, root precedence and duplicate handling,
full chain/signature checks and resource limits at the acquisition layer.
Existing live verification must remain unchanged until then.
