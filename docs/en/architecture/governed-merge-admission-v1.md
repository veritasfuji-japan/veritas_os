# Governed merge admission — proposed recovery architecture v1

2026-12-21. DRAFT / NOT IMPLEMENTED / NOT APPROVED.
Reference main: f3cdd6d834fd59d5933d2eb22611d2e615e3f73a. GEAI-001 remains OPEN.
This is a design for review, not permission to merge any PR.

## 1. Problem and invariant

The historical CAGE live check is a statement about pinned historical
artifact availability and identity, not a general product quality test.
Repeated HTTP 404 failures observed in GEAI-001 must remain failures.
Neither offline integrity nor a reproduced archive changes that fact.
A routing decision, technical baseline adoption and merge admission
are distinct statements. None grants runtime execution authority.

The current scope router (blob 9302973d457e8202a596892149a1c1c62c3429fa)
uses path-based classification and selected frozen-input equality.
Its workflow (blob 4611b75fa46ce768cf0834d421fcd1077c90e2a1)
executes candidate-checkout policy. A successful scope job alone cannot
establish independence or semantic impact. Unknown paths are conservative,
but allowed prefixes are not proof of isolation. The legacy workflow
(blob de89ec3e14a6525b3059a1b6525b48d093cbc713) checks out the PR head
rather than the synthetic merge; results must not be conflated.
The current branch protection read returned HTTP 403; administrator-side
verification of actual rulesets, required checks, bypass and merge queue
is an outstanding prerequisite, not an assumed configuration.

## 2. Separate result dimensions

| Dimension | Proposed values | Meaning |
| --- | --- | --- |
| Historical availability | VERIFIED / UNAVAILABLE / MISMATCH / UNKNOWN | Exact old online check, unchanged |
| Private custody | VERIFIED_SEVEN_ARCHIVES / INCOMPLETE_OR_INVALID / NOT_RUN | Fresh exact-byte and semantic integrity only |
| Successor adoption | BLOCKED / ACCEPTED / UNKNOWN | Separate bilateral protocol (#2683) |
| Change impact | VERIFIED_SCOPE / UNVERIFIED | Bound to exact source and independent policy |
| Applicable checks | SATISFIED / FAILED / UNKNOWN | Trusted source-bound check observations |
| Merge admission | DENIED / ELIGIBLE_NOT_MERGED | Separate current decision, not execution authority |

NOT_APPLICABLE is permitted only for an individual check under an independently
approved scope policy with an explicit reason and evidence; never represent
it as historical VERIFIED. A skipped job is not a passed job. Missing,
cancelled, stale, ambiguous or untrusted results are UNKNOWN and deny
where applicable. Neither a report nor a status label alone is authority.

## 3. Independent scope authority

Use a versioned, independently reviewed policy and evaluator outside
the candidate's control. Pin exact policy and evaluator bytes, dependency
lock, runner identity and provenance of all required check definitions.
Evaluate Git objects without executing candidate code in the privileged
decision context. Do not use pull_request_target to execute untrusted
candidate code or expose secrets. Isolate candidate test execution from
the relying decision service; no self-attested result can authorize itself.

Bind repository ID, base/head commit and tree, exact merge candidate,
event kind, merge-base, policy identity, evaluator identity, full
changed-object inventory, dependency graph/version and check definitions.
Inspect complete NUL-delimited diffs, including additions, deletions,
renames as delete/add, type/mode changes, symlinks, submodules and generated
files. Reject unexpected parent topology, missing objects, replacement
refs, ambiguous paths and incomplete reads. Recheck actual merge-queue
candidate; a head-only result does not establish synthetic merge coverage.

Start with conservative multi-label domains: PRODUCT, TRUST, CAGE_EVIDENCE,
SHARED_INFRASTRUCTURE, GOVERNANCE_CONTROL. Include build inputs, package
initializers, dynamic import/plugin paths, workflow actions, dependency
locks, test fixtures, configuration and externally consumed schemas.
Unknown dependency or impact adds UNVERIFIED, not an exemption.
No claim of complete semantic reachability from static analysis.
Shared infrastructure and governance-control changes require all affected
domains plus independent control-plane review. Policy changes cannot
authorize themselves in the same candidate.

## 4. Admission contract

The approved policy maps verified domain sets to independently identified
mandatory checks. Union all applicable checks; never choose the cheapest
domain. For CAGE evidence/activation changes, maintain the existing
historical requirement until a separately approved successor policy is
adopted. A historical record that remains unavailable must retain that
status even after successor adoption.

For unrelated product changes, a future independently approved impact
policy may declare the historical retrieval check NOT_APPLICABLE with
source-bound justification. This proposal does not grant that exemption.
For custody repair and governance documentation, propose a distinct
review-only recovery path with strict no-mutation/no-activation criteria,
independent review and explicit bounded authorization. It is not yet
available and must not silently bypass the currently applicable check.

An always-reporting admission check must fail on missing prerequisites,
scope failure, unexpected skip, failed applicable checks, provenance
mismatch, stale source, expired decision or ambiguous state. It must not
depend on the overall success of a conditional job that GitHub can skip.
Verify check producer identity, workflow/run attempt, exact checked
source, conclusion and relevant evidence digest; do not trust a matching
check name alone. A status is eligible only for the exact reviewed
candidate and current policy. Protect the admission control itself via
independent review, approved ruleset and fail-closed deployment.

Proposed receipt binds all inputs, required-check inventory and observed
results, historical state (including unavailability), disposition,
reviewer authorization, time bounds, and policy/evaluator digest. Record
nonclaims: no CAGE adoption, no execution authority, no production
readiness, no endorsement. A fresh merge decision must recheck current
base/head, policy, reviewer validity and required checks. Do not claim
atomic merge admission until platform enforcement and race boundaries
are demonstrated. Unknown merge outcome requires reconciliation, not
blind retry.

## 5. Recovery and rollout (no changes authorized here)

R0: Reconcile all 45 ledger rows against original API results, including
pagination, merge chronology, approval scope and retained raw logs.
Unknown approval stays UNKNOWN. Review actual change impacts; no blanket
revert or retrospective authorization.
R1: Freeze verified control/dependency inventory, obtain administrator
ruleset snapshot and agree independent policy ownership. Restore seven
private archives and preserve original 5A loss; continue #2683 separately.
R2: Implement read-only shadow evaluator and receipt schema with no
required-check or legacy workflow changes. Compare results to current
router and retain disagreements. All outputs non-authorizing.
R3: Run adversarial tests, independently review policy and actual
dependency scope, attest exact deployed control source and check producer.
R4: Separately approve and rehearse fail-closed required admission
enforcement on a disposable protected branch; confirm admin bypass,
merge queue, stale status, direct push and rollback behavior.
R5: Only after explicit owner approval and independent verification,
activate reviewed policy in production repository. Never remove the
old requirement before replacement enforcement is proven. Suspend on
uncertainty; rollback to restrictive controls, not unrestricted merges.
R6: Reevaluate #2724/#2725 individually at fresh heads. CAGE adoption
remains governed by #2683 and a separate implemented successor protocol.

## 6. Mandatory counterexamples before activation

- Modified candidate policy, evaluator, workflow or check name; untrusted
  producer, changed action dependency, tampered receipt and self-approval.
- Allowed-prefix file with CAGE dependency; mixed-domain changes, unknown
  imports, package initializer, shared lockfile, rename/delete, mode/type
  swap, symlink/submodule, malformed or incomplete diff.
- PR head versus merge tree mismatch, base advance, stale approval,
  merge queue regeneration, rerun attempt mismatch, skipped/neutral/
  cancelled/missing checks, scope job failure and duplicate status names.
- Legacy 404 retained; reproduced archive cannot promote original status;
  offline PASS cannot become online PASS; recovery document cannot activate
  trust, CAGE baseline or execution.
- Policy replacement without independent authorization, direct/admin push,
  bypass paths, concurrent updates, unavailable verifier, unknown outcome.
- Positive controls: genuinely independent product change with all
  applicable trusted checks and explicit scope; CAGE-scoped change
  requiring all applicable evidence and review; mixed change requiring union.

## 7. Current disposition

GEAI-001 OPEN. #2683, #2724, #2725, #2726 remain recommended HOLD.
This proposal adds no implementation, exemptions, signatures or required
checks. CAGE successor BLOCKED_PENDING_VERIFIED_DUAL_APPROVAL.
Measurement Admission NO-GO; Joint Execution NO-GO.
