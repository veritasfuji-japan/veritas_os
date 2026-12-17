# CAGE Phase 5 original evidence custody

Status as of 2026-12-16: **INCOMPLETE_ORIGINAL_SET / NOT READY FOR PHASE 5E**.

The frozen trust input is `artifacts/cage/phase5e-review-manifest.json` at
VERITAS main `9b03feb46010220db5c7cbd2714ee83a332ab4e7`. Do not edit the
original manifest to fit a replacement artifact. A re-run is new evidence with
a new artifact ID and digest, never recovery of the original.

## Observed custody

- Phase 5A: artifact 10478654845 / run 35179717567; unavailable (HTTP 404,
  run artifact listing empty; historical job log HTTP 410). Exact original
  ZIP still required. No conclusion about deletion cause.
- Phases 5B-5D: downloaded before expiry; archive SHA-256 matches the frozen
  manifest and observed live GitHub metadata; ZIP CRC and embedded report
  hash and source pins verified. Original bytes retained in the owner's
  private file Library, and readback confirmed byte-identical. The repository
  records metadata only, not a public re-upload of the collaboration ZIPs.
- `artifacts/cage/phase5-custody-observation-2026-12-16.json` records the
  historical live metadata. This is a maintainer observation, not a signed
  attestation from GitHub or independent timestamp authority.

## Repeatable verification

Place the untouched original archives in a private directory using the
names `CAGE-Phase-5A-10478654845.zip`, `CAGE-Phase-5B-10536845406.zip`,
`CAGE-Phase-5C-10540642551.zip`, `CAGE-Phase-5D-10580168941.zip`.

From a trusted checkout of this verifier and the frozen manifest:

```bash
python -m scripts.governance.verify_cage_phase5_original_custody \
  --archive-dir /path/to/private/originals --report /path/to/custody-report.json
```

The verifier checks the original ZIP digest before decompression, safe member
names, CRC, exact inventory, embedded file digests, repository/run identity,
VERITAS/CAGE source pins and no-production/no-external-effect claims. Missing
or invalid evidence produces a nonzero exit and an explicit incomplete report.
Even a complete offline set is not live GitHub metadata verification and cannot
mark the Phase 5E packet ready. The existing Phase 5E live gate remains unchanged
and fail-closed.

## Retention procedure

1. At evidence creation, capture the exact ZIP and API metadata (artifact ID,
   name, digest, run ID, head SHA, expiry). Independently hash the downloaded
   ZIP before retention; verify embedded manifest and source pins.
2. Keep at least two access-controlled copies, one outside GitHub Actions.
   Do not repack the original. Verify the retained copies by readback and
   record custody location privately. Keep frozen expected hashes in reviewed
   version control.
3. Set a review deadline at least 30 days before the earliest artifact expiry.
   Recheck all copies and document missing or changed evidence; do not claim
   WORM/immutability without separately tested storage controls.
4. Prefer a separately administered immutable/versioned store with a retention
   policy, protected deletion and tested restore. No such store is provisioned
   by this change. Keep the private Library and an independently held local
   copy until that store is available.
5. For 5A recovery, search the original recipient's local backup and verify
   exactly the frozen SHA-256. A new run may supplement the historical record
   only with distinct ID, digest and review. Any change to the live verification
   requirement must be explicitly reviewed with equivalent provenance checks;
   no silent fallback or acceptance of missing evidence.

No external business effect, certification, production deployment, commercial
integration or endorsement is asserted by this custody procedure.

## Separate historical-source reproduction

If the original 5A ZIP cannot be located, the dedicated
`.github/workflows/veritas-cage-phase5a-reproduction.yml` workflow checks out
VERITAS `d40cca76dc4b146dc3bc36d3a9ca89cc17c5d3df` and CAGE
`5f54d5e3403d67101e028ed14fa8dade853fb221`. It retains the historical focused
tests, real Provider03 loopback HTTP proof and negative runtime checks.
The artifact name includes the new run ID and attempt, and a separate
reproduction-provenance manifest records original identity, new run
identity, source pins, historical workflow digest, actual dependencies
and per-file hashes. No claim is made that the historical execution
environment is identical. Archive the new ZIP and independently check
its new GitHub digest before using it as supplemental evidence.
The original frozen manifest and Phase 5E live verification are unchanged.
A successful reproduction cannot restore the lost original or mark Phase
5E review ready. A new review baseline requires explicit approval.

## Re-baseline candidate v1 (proposed, not approved)

The separately versioned `artifacts/cage/phase5e-rebaseline-candidate-v1.json`
pins a mixed evidence set: reproduced 5A artifact 16966087139, and preserved
original 5B/5C/5D. Original 5A artifact 10478654845 remains unavailable. The
original manifest and custody observation are frozen; both are checked against
their Git blob identities before candidate verification. The candidate does not
replace the old manifest, satisfy the old live gate, or alter any claim boundary.

On 2026-12-16, the four ZIPs were independently hashed, CRC-checked, and checked
against embedded file hashes and source pins. The reproduced archive was saved
in the maintainer's private Library and private Drive; Library readback bytes
and Drive's SHA-256 metadata match the downloaded bytes. These are mutable
access-controlled stores, not WORM or independent notarization. The repository
does not contain raw private ZIPs or storage account identifiers.

To verify from private retained copies, place all four archives in one directory
using the existing original filenames for 5B-5D and
`CAGE-Phase-5A-REPRODUCED-16966087139.zip` for 5A. Run:

```bash
python -m scripts.governance.verify_cage_phase5_rebaseline \
  --archive-dir /path/to/private/evidence --report /path/to/candidate-verification.json
```

The verifier checks the independently pinned ZIP digests before decompression,
exact ZIP member sets, inner digests, historical and reproduction run identities,
both source pins, reproduction provenance, the three 5A negative runtime checks,
verdict boundary, and the historical malformed-JSON gap. 5B-5D remain tied to
their original metadata and ZIP digests. Missing or invalid evidence fails the
command. Success means `CANDIDATE_BYTES_VERIFIED_NOT_APPROVED`, not historical
original recovery, current API availability, or Phase 5E review readiness.

The separate candidate workflow runs counterexample tests and a point-in-time
live retrieval job that checks GitHub metadata, historical workflow digest,
and reproduction workflow Git blob before downloading and checking exact ZIPs.
Live metadata observations and the candidate verification report are distinct
evidence. The live job must fail if artifacts expire or cannot be obtained;
the offline verifier remains available for preserved copies. A future
archive-based policy must explicitly document the replacement of live
availability with historical metadata plus retained bytes. Do not mark that
policy equivalent to continuous live metadata access or independently attested
custody. No silent fallback is allowed.

Formal adoption remains pending explicit VERITAS maintainer and CAGE-side
technical-review acceptance of the mixed evidence baseline and its limitations.
The existing Phase 5E workflow still fails when original 5A cannot be retrieved.
No approval, endorsement, production readiness, external effect, or new execution
authority is implied by the candidate or its verification.
