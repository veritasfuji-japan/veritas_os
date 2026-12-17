# CAGE Evidence Baseline Transition — proposed specification v1

Date: 2026-12-16. Transition ID: CAGE-PHASE5E-TRANSITION-20261216-V1.
Status: **PROPOSED / ACTIVATION BLOCKED**. This is technical evidence review
only. It is not an approval, execution authorization, endorsement or production claim.

## 1. Frozen historical record

Original Phase 5E manifest Git blob
`f6e63a3d0ac48f2b054ba60e49240f2abb071ed5` is unchanged.
Its 5A artifact 10478654845 remains unavailable, with HTTP 404 recorded;
historical job logs were unavailable (410). The previous live gate still
fails. Neither a new archive nor an approval can change that historical fact.
5B–5D original ZIPs are retained byte-for-byte. The first reproduced 5A
archive 16966087139 is the *only* 5A pin in the proposed mixed baseline.
Additional reproduction 16969550159 is corroboration only.

Candidate manifest Git blob:
`4e4851a65abcb43e02531579a411a1cab16c9cb2`.
The proposed transition record is `artifacts/cage/phase5e-baseline-transition-v1.json`.
Supporting validation source: PR head
`e44277984da602a09630d12dd3ef2b47a3d0d2f9`, synthetic merge
`2dbfd3600273dcbfa9c08f993805a547e01696bb`.

## 2. Seven-archive custody set

| Role | Artifact ID | Required status |
|---|---:|---|
| 5A reproduction pin | 16966087139 | reproduced, never original |
| 5B original | 10536845406 | original bytes preserved |
| 5C original | 10540642551 | original bytes preserved |
| 5D original | 10580168941 | original bytes preserved |
| Candidate verification + historical API observation | 16969290912 | exact CI proof |
| 36-case JUnit evidence | 16969505342 | exact CI proof |
| Supplemental reproduction | 16969550159 | distinct corroboration |

On 2026-12-16 the three supporting ZIPs were independently hashed and CRC
checked; private Library readback matched byte-for-byte and Drive SHA-256
metadata matched. All seven ZIPs are retained privately in both services;
no archive bytes or private storage identifiers are committed. Neither
service is claimed to provide WORM or independent notarization.

## 3. Durable offline gate and distinct outcomes

Restore the seven named ZIPs into a private directory. The names for the
four candidate archives are defined in the original custody runbook; the
three supporting names are pinned in the transition record.
Run from a trusted checkout:

```bash
python -m scripts.governance.verify_cage_baseline_transition \
  --archive-dir /private/cage-evidence \
  --report /private/transition-integrity.json --check-integrity-only
```

The offline gate revalidates frozen record identities, all seven ZIPs,
inner hashes, source and run identity, the fresh candidate result against
the saved CI report, historical GitHub metadata, the exact pinned JUnit
archive (36 distinct successful cases), and the additional reproduction.
It never needs GitHub availability, a token or an external service to
validate restored local bytes. Missing/corrupt evidence is nonzero and
`INCOMPLETE_OR_INVALID`. Integrity success is
`VERIFIED_SEVEN_ARCHIVES`, exit 0 **only** in explicitly named integrity mode.

Without `--check-integrity-only`, the activation gate returns nonzero even
on valid evidence and reports `BLOCKED_PENDING_VERIFIED_DUAL_APPROVAL`.
No flags, supplied approval JSON, ad hoc public keys or boolean edits can
activate this version. Evidence integrity never implies approval.

The offline policy CI tests the gate and proves missing archives refuse
both modes; it does not claim to restore the private archive set. A separate
point-in-time rehearsal in the existing candidate workflow downloads the
seven exact archives while available, clears the token, runs the offline
gate and proves activation refusal. Only reports are uploaded, not the
private ZIPs. After original Actions retention ends, the existing live
workflows may fail. They are unchanged as historical live checks. Use the
offline gate on restored private copies; no automatic fallback or
equivalence to live access is claimed. Automated private-store restoration
and protected CI execution require separately provisioned access.

## 4. Approval boundary (required for a future successor policy)

This v1 intentionally has no enrolled trusted keys and no approval records.
It cannot be activated. A future version must be explicitly reviewed by
both parties before replacing any review policy:

1. Obtain the VERITAS maintainer and CAGE technical reviewer identities
   and roles via an independently authenticated channel. Record the CAGE
   reviewer's authority for this specific technical review, not Google
   organizational endorsement. Enroll two distinct Ed25519 public keys
   and fingerprints in a separately reviewed, versioned trust-root record.
   No keys from the evidence ZIP or untrusted request may establish trust.
2. Freeze a deterministic signed payload with domain
   `veritas.cage.baseline-transition.approval/v1`, transition ID, candidate
   SHA-256, legacy manifest SHA-256, transition record SHA-256, all seven
   archive SHA-256 values, verifier version, trust-root epoch, unique
   approval ID, decision, role, scope, issuance and expiry. Canonicalization
   and signature bytes must be specified and tested before enrollment.
3. Each independently controlled signer explicitly accepts the mixed
   provenance, original 5A loss, and the fact that retained historical
   metadata is not live availability. Both signatures must bind exactly
   the same payload except signer-specific fields. Reject missing,
   malformed, duplicate-role, wrong-key, wrong-scope, stale, revoked,
   replayed or mismatched approvals. Revocation and time sources must be
   explicitly defined; unavailable trust data fails closed.
4. Require a fresh complete offline archive verification under the
   reviewed verifier, and independent confirmation of both approvals.
   A successor policy may produce a distinct
   `MIXED_BASELINE_TECHNICAL_REVIEW_ACCEPTED` status only. Legacy original
   set completeness and legacy live gate satisfaction remain false.
   No execution authority, external effect or production claim is enabled.
5. Any change to the candidate, evidence pins, trust roots, verifier
   semantics or scope requires a new transition version and new approvals.
   PR merge, CI success, chat messages without authenticated evidence, or
   approval of this specification are not baseline adoption.

The signature verifier and key enrollment for that successor policy are
not implemented or activated in v1. No actual reviewer approval is asserted.

## 5. Operational retention and failure policy

Keep two access-controlled copies; check both by restore/readback every
30 days and at least 30 days before any known upstream expiry. Pin new
validation receipts separately with their original ZIP digests, source
identity and time. Preserve failures and discrepancies; no overwrite of
old evidence. If any required archive is unavailable or altered, stop the
integrity gate and investigate; do not substitute reruns. A private
immutable, separately administered archive with protected deletion,
retention policy and tested restoration is a future improvement.
A reviewed offline report is not a signature or a substitute for custody
bytes. All invariants and nonclaims from the legacy and candidate
manifests remain in force.
