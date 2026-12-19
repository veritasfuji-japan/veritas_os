# TrustLog witness verification scaling — stage 1

## Scope

Baseline: `d5ce385de6cdae367d0ed669796d9caa475937fd`. The existing witness verifier appended
all errors in each row, then scanned all prior errors to count that row as
valid or invalid. For error-heavy inputs this accounting can be quadratic.
Each iteration appends errors only for its current witness row, so compare
the error-list length before and after the iteration instead. The ordered
error list, notes, all per-entry checks, counts, and last hash are preserved.

This change removes quadratic **error accounting** only. It does not skip
signature verification, chain verification, artifact linkage, mirror
verification, signer metadata, or timestamp/anchor checks. It does not cache
keys, decryption, artifacts, or verification outcomes. Public interfaces and
the full-ledger verifier are unchanged. No change to retention, permissions,
execution authority, or CAGE evidence scope.

## Evidence

The dedicated workflow runs 13 strict counterexample cases, including real
ephemeral Ed25519 signatures, mixed valid/invalid rows, multiple errors in
one row, chain mismatch, missing verifier, and instrumentation proving no
prior-error index rescans. It benchmarks the exact baseline and candidate
verifiers on one shared synthetic fixture, in separate checkouts with the
same Python and dependencies: 256, 1024 and 4096 entries each for all-valid
and all-invalid legacy witness rows, three repetitions per case. Full
verification result hashes and signature-call counts must match. Raw timings
and ratios are evidence, not noisy CI performance thresholds.

No performance result is claimed before the workflow executes. This fixture
does not exercise encrypted artifact lookup, actual KMS, WORM remote
checks, production latency or concurrent verification. A valid clean
ledger does not necessarily benefit from this accounting change.

## Next boundary

Structured artifact linkage currently searches the encrypted full ledger
for each witness reference (and legacy fallback can scan decision files).
Repeated decryption and lookup can dominate clean-ledger cost. A future
indexed verifier needs a separately reviewed snapshot/freshness contract:
preserve first-match/root precedence, detect changed or missing sources,
reject stale/ambiguous evidence, retain exact hash checks, and bound memory.
Do not add a cross-request cache of evidence, keys or verdicts. Measure the
actual linked-ledger workload before claiming an improvement against the
external 272 entries/s observation.
