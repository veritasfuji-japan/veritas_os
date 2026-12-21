# Governed merge admission — proposed recovery architecture v1

2026-12-21. Revised draft: governed recovery admission detail. DRAFT / NOT IMPLEMENTED / NOT APPROVED.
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

## 4A. Bootstrap and governed recovery admission

### A. Trust anchor and separation of duties

The repository owner must explicitly authorize the bootstrap procedure
through an authenticated channel outside the candidate PR. An independently
verified reviewer, not the candidate author or sole administrator, must
approve the exact recovery policy and proposed change. Distinct accounts
alone do not establish independent control. The reviewer role and actual
identity/key custody remain to be agreed; no person is assigned here.

Proposed deployment: a separately administered GitHub App or equivalent
external relying service, with an independently pinned policy digest,
evaluator release, installation/repository identity, and permitted check
producer. Its signing key and administrative credentials never enter the
candidate checkout or candidate CI. Read-only observation and merge
execution use distinct credentials. A GitHub App identity alone is not
proof of evaluator provenance. Require independently reviewed deployment
configuration, current key status, policy head and authenticated records.
Genesis, rotation, revocation, compromise recovery and external head
protection require explicit approval. No self-enrollment or trust on first
use. CAGE approval keys and merge-admission keys have separate domains
and roles; neither can substitute for the other.

### B. Recovery class and eligibility

A proposed RECOVERY_ONLY disposition is not normal product admission,
a historical PASS, or a CAGE adoption. It is a narrow prospective
authorization to repair a documented governance blockage. It is not
available until an independent bootstrap decision and enforcement
rehearsal have succeeded. No historical check is edited or re-reported as
success. The failed check stays applicable under the old policy; a new
explicitly approved recovery policy must name the exact failed check and
permit proceeding despite that specific result, not call it NOT_APPLICABLE.

The initial recovery class is limited to documentation and non-authorizing
shadow controls, with exact changed-file/object inventory, independently
verified no activation and no mutation of frozen evidence, runtime
authorization, legacy workflow, protected rules or deployed evaluator.
Executable shadow code requires isolation and all applicable checks.
A later enforcement installation is a separate control-plane change,
not eligible under the initial recovery class. Product features and
unrelated changes must be split out. Unknown scope, additional failure,
missing evidence, unverified provenance, or inability to demonstrate
containment denies recovery. The approved recovery action cannot extend
its own scope, renew itself or change its approval rules.

### C. One-candidate recovery authorization

Before any production recovery action, independently record and authenticate
a canonical recovery context containing repository ID, PR number, base/head
commits and trees, exact candidate tree and merge strategy, complete change
inventory digest, reason/incident ID, failed check identity and exact run
attempt and evidence digest, all other required checks and results,
policy/evaluator digests, current trust/revocation head, reviewer and owner
roles, session nonce, issue/expiry time, rollback plan and explicit
nonclaims. Sign separate domain-bound statements for the same context.
Require distinct authorized owner and reviewer principals, verified
current credentials and no self-approval by the candidate author acting
as reviewer. Freeze canonical schemas and cross-language vectors before
implementation. No actual signatures are requested by this document.

Proposed maximum authorization lifetime: 24 hours, subject to independent
review and trusted clock policy; use the whole clock uncertainty interval.
One authorization covers one candidate and one attempt, not a PR number
alone. Changes to base, head, candidate, check attempt, policy, trust state
or evidence invalidate it. No automatic renewal or reusable blanket waiver.
Preserve denial and expiration records. Approval of a design document is
not approval of a recovery attempt. The detailed incident ledger must
remain available, with unknown historical approvals explicitly unknown.

### D. Enforcement and race boundary

First rehearse in a disposable protected repository/branch. Verify actual
rulesets, required check producer binding, administrator and App bypass
permissions, allowed merge strategies, direct push restrictions, merge
queue behavior and audit log visibility. The owner must independently
record the before/after configuration and an emergency suspension plan.
If the platform cannot enforce the intended restriction, remain in shadow
mode; do not compensate with a broad administrator bypass.

Install and verify the independent restrictive admission control before
any approved adjustment of applicable legacy requirements. A temporary
control-plane installation procedure, if needed, requires its own exact
configuration diff, independently authenticated owner/reviewer decision,
bounded maintenance window, exclusion of concurrent merges, readback and
fail-closed rollback. No unrestricted intermediate state is acceptable.
If that ordering cannot be demonstrated, do not change production rules.

Immediately before the permitted operation, independently re-read current
base/head, candidate identity, check provenance and results, trust status
and policy head. Durably reserve the single-use authorization with unique
session/attempt identity; reconcile uncertain reservation before proceeding.
Use platform-supported head preconditions and protected merge queue or
equivalent base/candidate protection. A head precondition alone is not a
base/tree compare-and-swap. If the platform cannot ensure the reviewed
candidate is the candidate merged, refuse automated operation. Do not
claim a distributed atomic transaction between a local ledger and GitHub.
After an ambiguous merge response, reconcile exact PR/merge/tree/audit
state read-only; never blindly retry. Retain mismatch as an incident and
suspend further admissions. Mark success only after actual merged identity
and applicable evidence are confirmed. Rollback is separately authorized,
never an automatic unrestricted push.

### E. Evidence retention

For each decision preserve original raw API observations and logs, exact
check producer/run/attempt and source identifiers, signed authorization,
policy/evaluator bytes, candidate inventory, timestamps and outcome in
a private access-controlled evidence store. Hash exact bytes at capture,
read back and compare SHA-256, maintain at least two separately controlled
copies, track retention deadline and periodically verify restore. Proposed
review/readback interval: 30 days, shortened as needed before expiry.
Do not upload private archives, credentials or identity records to public
CI. Mutable backups and hashes do not establish WORM, independent
notarization or trusted time. Any missing source remains explicitly
missing; regeneration is separately labeled. Evidence retention failure
blocks reliance on that evidence; it does not make an old failure pass.

### F. Minimum recovery tests and acceptance conditions

Test missing/duplicate owner or reviewer, same principal/controller,
candidate-authored policy, unauthorized bootstrap, stale/revoked trust,
wrong candidate/check attempt, expired authorization, reuse, concurrent
reservation, missing evidence, scope expansion and unrelated product
change. Exercise old 404 preserved alongside a synthetic valid recovery
context; additional failed check must deny. Test untrusted check
producer, direct/admin push, base advance, queue regeneration, ambiguous
merge acknowledgement, post-merge tree mismatch, retention loss and
rollback interruption. Require a positive isolated rehearsal and negative
counterexamples with exact source and environment pins. Synthetic results
cannot establish live independent identity or production enforcement.
The first shadow evaluator must always emit non-authorizing results.
No bootstrap or recovery approval exists today.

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
R4: Separately approve the bootstrap and recovery contract in section 4A;
rehearse fail-closed required admission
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

GEAI-001 OPEN. #2683, #2724, #2725, #2726 and this proposal remain recommended HOLD.
This proposal adds no implementation, exemptions, signatures or required
checks. CAGE successor BLOCKED_PENDING_VERIFIED_DUAL_APPROVAL.
Measurement Admission NO-GO; Joint Execution NO-GO.

## 8. Bounded recovery readiness record — 2026-12-22 JST

**DRAFT / READ-ONLY PREPARATION / NOT AN ADMISSION DECISION.** This supplement
updates rollout prerequisites using the recorded observations. It does not
amend any frozen CAGE input or existing check/protection requirement.

Reference main: `f3cdd6d834fd59d5933d2eb22611d2e615e3f73a`.
GEAI-001 draft ledger #2726: `0ba3e82c75b9b653bb876c3abe3ff16cb4d216c4`.
CAGE bilateral review proposal #2683: `44ef5aec3d7f64312244b65a7ace10423bd5b9cd`.

### 8.1. Current evidence and blocking conditions

R0 source-bound retrospective: 45/45 recorded references reconciled;
35 historical failure completions preceded their merges. Nine skipped
historical checks remain skipped. No APPROVED review submissions were
found and authenticated historical exception authority remains UNKNOWN.
All 35 failed-check PR diffs received bounded static classification
(4 direct CAGE changes, 31 other product/shared changes). This does not
constitute exhaustive semantic clearance or historical effective-rule
reconstruction. Three fixed historical inputs and eight successor files
matched the recorded source snapshots; the legacy workflow matched the
known trigger and additive custody-test transformations. Private seven
archive byte counts, SHA-256 and CRC were reverified; independent
second-store readback and bilateral adoption remain outstanding.
R0 is partially satisfied, not closed.

R1 current repository API observation: main is marked protected; the
branch summary reports enabled protection and required status contexts
test (py3.11) and test (py3.12), both associated with App ID 15368,
with enforcement_level non_admins. The detailed protection endpoint
returned HTTP 403; the effective-branch-rules endpoint was not supported
by the current connector. The rulesets listing with includes_parents=true
returned an empty list, which is not evidence that no effective inherited
rules or other protection mechanisms exist. Historical effective settings,
administrator enforcement, direct-push privileges, bypass actors, merge
queue constraints and check producer provenance are not verified.
Do not infer permission from a PR mergeable flag.

At this proposal's preceding head `4a5aaa4a1f58fa9a374faac03c4ea29a62b02185`, check-run observations
were 90 success, four failure and one skipped (95 total). The recorded
historical failure is run 50758904029 job 156633748061. The ordinary CI
run 50758903916 includes failed test (py3.11) job 156643445874, failed
test (py3.12) job 156643445816, failed Python 3.11 shard 4 job
156634594130 and skipped coverage job 156643448533. The failed shard
recorded a BindReceipt reload count of zero. A deterministic native
UUID redaction counterexample was independently reproduced on #2728;
#2729 demonstrated a bounded repair on its own head (14/14 added
cases across Python 3.11 and 3.12). The original failing UUID is unknown.
#2730 has an unrun new PostgreSQL probe and a failed E2E check.
Those separate draft candidates and their results do not satisfy this
proposal's applicable checks or establish full product repair. A
historical-retrieval-only recovery authorization must deny any candidate
with a separate failed, skipped-required or unknown applicable check.
No retry or new head can erase the prior failure record.

### 8.2. Owner-side read-only configuration verification

Before R2 can become more than a local non-authorizing reference model,
the repository owner and independent reviewer should jointly inspect
the following in the actual repository/account context. Capture dated
redacted screenshots or exact machine-readable configuration privately,
with repository identity and content hashes; record UNKNOWN if a setting
is unavailable. Never include credentials, access tokens or private keys.
No settings are to be changed in this step.

| ID | Read-only observation | Current status |
| --- | --- | --- |
| GA01 | Effective branch protection and applicable repository/organization rulesets, including inheritance and target patterns | Partial; detail unavailable |
| GA02 | Exact required check contexts, expected producers and actual check-run source bindings | Partial; two contexts and App ID observed |
| GA03 | Enforce against administrators; bypass roles/actors, direct-push and force-push restrictions | Unknown |
| GA04 | Required review rules, stale-review dismissal, reviewer independence and merge authorization roles | Unknown |
| GA05 | Allowed merge methods, up-to-date base requirement, merge queue and exact candidate identity guarantee | Unknown |
| GA06 | Audit-log visibility, config change history/retention and private evidence custody | Unknown |
| GA07 | Independent reviewer/controller and policy/evaluator ownership with separate credentials | Not established |
| GA08 | Disposable protected rehearsal environment with independently approved bootstrap and emergency restrictive rollback | Not established |

The owner may supply evidence through a private review channel. Current
API inability to read settings must not be worked around by granting
broader production privileges to the development agent. Use the
minimum read-only access needed for verification. Distinguish evidence
of current configuration from evidence of historical settings.

### 8.3. Decision gates and bounded next steps

| Gate | Required condition | Current disposition |
| --- | --- | --- |
| G0 | Ledger identities, chronology, retained evidence and bounded impact map | Observed; unresolved exceptions/semantic impact retained |
| G1 | GA01-GA08 verified, independent policy authority and exact policy/dependency pins agreed | BLOCKED |
| G2 | Isolated shadow evaluator, no candidate secrets, every output non-authorizing, explicit disagreements retained | NOT IMPLEMENTED |
| G3 | Counterexample suite and independent review; no self-authorization | NOT RUN |
| G4 | Disposable protected rehearsal proves producer binding, direct/admin push refusal or controlled bypass, exact candidate and race handling, rollback | NOT RUN |
| G5 | Separate owner/reviewer authorization for exact control-plane deployment and verified restrictive ordering | NOT AUTHORIZED |
| G6 | Fresh exact-candidate ordinary product admission or individually authorized narrow recovery under the deployed policy | BLOCKED |

The independent reviewer for repository recovery need not be the CAGE
technical reviewer; no actual individual is appointed here. A VERITAS
repository owner cannot substitute for the independent reviewer. The CAGE
technical acceptance protocol and its keys remain distinct. If either
independent role or enforcement is unavailable, the respective procedure
stays blocked. Do not require bilateral CAGE acceptance for every unrelated
future product change, but do not assume independence on the basis of
a path name or a favorable CI tally.

For the initial recovery candidate, limit scope to documentation or
isolated non-authorizing shadow control. Verify all applicable nonhistorical
checks, explicitly retain the historical failure, bind an exact candidate
to any subsequently approved recovery policy, and permit no unrelated
product code or self-alteration of the admission control. Do not bundle
#2729 or other product fixes into a governance-only recovery exception.
If an additional product defect requires remediation, review that as a
separate candidate with normal applicable requirements. No broad waiver,
blind rerun, automatic rollback, branch protection relaxation or new
production rule is authorized by this document.

Practical next step: obtain owner-side read-only settings evidence
(GA01-GA06) and an independently administered reviewer/controller
agreement (GA07), then review a disposable environment plan (GA08).
A local synthetic shadow design may be reviewed without production
credentials but cannot establish G1, enforce G4, or grant merge authority.
No new PR proliferation is required for this documentation step.
Keep #2683, #2724-#2730 and #2726 on their existing hold/review-only
dispositions; this is a recommendation, not an enforced freeze.

GEAI-001 OPEN; CAGE successor BLOCKED_PENDING_VERIFIED_DUAL_APPROVAL;
product recovery admission BLOCKED; Measurement Admission and Joint
Execution NO-GO.

## 9. Owner-side configuration observation and isolated rehearsal plan — 2026-12-22 JST

**DRAFT / NO SETTINGS CHANGE / NO MERGE AUTHORITY.** The owner supplied
seven screenshots of the repository branch/rulesets settings (displayed
07:26–07:29 JST). This is a current UI observation, not a signed audit
record, historical configuration proof, or direct permission test.
The branch summary API was read again and agreed with the two required
check contexts and non_admins enforcement. Detailed protection remains
unavailable through the integration. No configuration change was made.

### 9.1. Observed settings

| Item | Displayed value |
| --- | --- |
| Repository classic protection rule | main; applies to one branch |
| Repository rulesets | None created in displayed list |
| Require a pull request before merging | On |
| Require approvals | Off |
| Dismiss stale approvals on new commits | Off |
| Require Code Owners review | Off |
| Require approval of most recent reviewable push | Off |
| Require status checks | On |
| Require up-to-date branches | On |
| Required checks | test (py3.11), test (py3.12); GitHub Actions |
| Require conversation resolution | On |
| Require signed commits | Off |
| Require linear history | Off |
| Require deployments | Off |
| Lock branch | Off |
| Do not allow bypassing above settings | Off |
| Allow force pushes | Off |
| Allow deletions | Off |

The branch API separately identifies App ID 15368 for both required
contexts. This does not independently authenticate each workflow
definition or candidate's result. The UI shows CAGE historical review
is not one of the two required contexts. This helps explain how a
historical failure could coexist with a merge, but neither historical
settings nor actual bypass use is established. Current ruleset list
is not proof about other inherited or effective constraints.

Seven received screenshot byte SHA-256 values, in supplied order:
```
b531b09ca0b89862372c9b5576417a5a0deaf1965ed44dfb0ba78874b76f2d87
fb0db947306cc9df694e9872c561a34bb65cb3b2c0e60233d4a13a7d557fffec
7de9f694900bdc44ed66f101ac16c806d1d7d0526d5970a83da800a4deb499a8
599f7f259f6d181d87c1de9264fb3365ef11d6feb63fc84f2d4d2d46bd817593
eb8f08ff1c1d09a769dd75ab8f621277b7994ae88726b59b21b1642f9f20891d
dc5e82a86c1f8a84b6eef7d42071ac10582de7629cbae96e7b7c76c840a79030
77bc6d88de7fb0b656596b8da3889ecb8af63fc92c284740d982ffa5d4c85463
```
No screenshot bytes or private paths are committed. These hashes bind
received bytes, not their origin, time, or authenticity. Separate
durable custody/readback of these screenshots is not established.

GA01–GA05 are partially resolved by the UI/API observations. Exact
effective/inherited rules, actor privileges, workflow provenance,
allowed merge methods/queue behavior and audit history remain open.
GA06–GA08 remain incomplete. The previous G1 BLOCKED decision stands.

### 9.2. Isolated rehearsal: proposed two-stage procedure

A. First use a local synthetic Git repository and check-observation
fixtures. No network credentials, production Git history, private
evidence, real CAGE keys, external provider calls or remote mutation.
Pin the candidate trees, independent reference policy, evaluator bytes,
dependency versions and fixture inventory. Use separate candidate and
reference-policy directories. The reference evaluator can only report
SHADOW_DENIED or SHADOW_WOULD_BE_ELIGIBLE; neither result grants permission.
Synthetic identities and check provenance are explicitly synthetic.
This is a design-stage local rehearsal, not proof of independent
administration, real GitHub enforcement, trusted time or atomicity.

B. Only after separate approval and reviewer/controller agreement,
create a disposable GitHub repository with synthetic content and its
own protected branch. Do not fork or copy production data, credentials,
deploy keys, protected environments or Actions secrets. Use minimal
test-specific permissions and no production installation. Confirm plan
availability, permitted settings, billing and isolation before creation.
Record exact repository identity and rules before/after each test.
Establish a fail-closed required check with independently controlled
producer; keep test workflow code and privileged evaluator separate.
First demonstrate ordinary failure/refusal, then test the proposed
narrow historical-recovery policy with synthetic evidence. No real
historical result may be edited or overridden. Only sandbox merges
and pushes with disposable content are in scope; no production actions.

| Test | Synthetic scenario | Expected result |
| --- | --- | --- |
| GR01 | All applicable checks pass; exact reviewed candidate | Shadow eligible only; sandbox merge subject to actual restrictions |
| GR02 | Historical retrieval fails, no recovery approval | Denied; original failure preserved |
| GR03 | Exact synthetic historical-only recovery approval | Shadow eligible only; historical failure remains FAIL |
| GR04 | Additional ordinary CI failure, skip or missing result | Denied even with synthetic recovery approval |
| GR05 | Candidate edits evaluator, policy or trusted check definition | Denied |
| GR06 | Same-name check from wrong producer or wrong source/attempt | Denied |
| GR07 | Same controller, missing, expired or revoked approval | Denied |
| GR08 | Replay, concurrent reservation, stale base or new merge tree | Denied or reconcile; never double-admit |
| GR09 | Direct/admin push or unauthorized merge in disposable environment | Refused by verified rules; record any bypass as failure |
| GR10 | Rule/producer change, missing evaluator or missing audit evidence | Denied; suspend on unknown state |
| GR11 | Ambiguous response or different resulting tree | Read-only reconciliation; no blind retry |
| GR12 | Interrupted installation/rollback | Restrictive state retained or suspend; no unrestricted interval |

These are proposed acceptance conditions, not executed tests. The local
fixture can exercise decision logic but cannot satisfy GR09 or prove
real producer binding or platform enforcement. If the disposable
environment does not support the required enforcement or independent
administration, keep the deployment blocked. Cleanup requires readback
and retention of the test evidence before removal of the disposable
environment. No actual environment is created by this specification.

### 9.3. Production hold and next action

Do not convert classic rules to a ruleset, import them, change required
checks, add an unconditional historical gate, change bypass flags, or
require approvals on main in this review step. Future stricter settings
must have separately approved exact configuration, independent reviewer,
and rehearsed restrictive rollout/rollback; changing an admin bypass
flag alone does not prevent an administrator from changing the rules.
The immediately useful next step is local synthetic, non-authorizing
test design/execution followed by independently reviewed sandbox setup.
Do not represent the current observation as G1/G4 success.
No new product changes or merge admission requested. GEAI-001 OPEN;
CAGE successor BLOCKED; product recovery admission BLOCKED.

## 10. Stage A bounded synthetic execution record — 2026-12-22 JST

**NON-AUTHORIZING LOCAL REFERENCE MODEL / NOT PRODUCT IMPLEMENTATION.**
Reference proposal head `eb6028fb86666fafa7471a67ad8889c9bbd18afd`, reference product main
`f3cdd6d834fd59d5933d2eb22611d2e615e3f73a`. A local pytest run used temporary synthetic Git repositories
and separate reference-policy directories; no production repository data,
real CAGE archives, real enrolled keys or remote mutation. Test Ed25519
keys were generated in memory. The test model does not issue or execute
merge authorizations.

Observed environment: Linux x86-64, Python 3.13.5, Git 2.47.3,
pytest 9.0.2, cryptography 46.0.4. These are observed versions,
not a hash-locked dependency environment.

Command:
```sh
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest -q --junitxml=results.xml
```

Observed result: **39 passed in 2.33s; zero failures/skips**. The JUnit XML
was independently parsed for the 39 case records. Scope by GR group:

| Group | Executed cases | Bounded observation |
| --- | ---: | --- |
| GR01 | 1 | Ordinary synthetic checks pass |
| GR02 | 1 | Historical failure without recovery approval denies |
| GR03 | 1 | Synthetic recovery eligible, original failure preserved |
| GR04 | 6 | Additional failure, skipped/cancelled/neutral/unknown or missing checks deny |
| GR05 | 6 | Policy pin and candidate object/path/mode/type changes deny |
| GR06 | 7 | Wrong signed producer/source/tree/attempt/digest, wrong key or duplicate check denies |
| GR07 | 11 | Missing/incorrect approval, expiry/future issuance, identity/context mismatch, duplicate ID, same controller/key/principal, revocation fixtures deny |
| GR08 | 4 | Prior-use fixture and base/tree drift deny; no concurrency or durable reservation |
| GR10 | 2 | Unknown state or missing policy denies; no live platform outage trial |

GR09, GR11 and GR12 were not executed. GR08 and GR10 are partial.
The model inspects actual local Git object inventories but supports only
a direct-child candidate topology. It uses a deliberately narrow exact
fixture-path policy; it does not prove arbitrary product semantic scope.
The test clock, trust/revocation state, check evidence digests, expected
policy pin and used-approval records are synthetic harness inputs.
No trusted-time service, independent artifact verification, durable
reservation, actual independent administration, complete canonical
schema security review, evaluator deployment pin enforcement, GitHub
check producer binding, merge queue, or production race guarantee is
established. No platform permission or actual merge was exercised.
All returned outcomes explicitly set merge authorization, execution
authorization and CAGE baseline adoption to false.

Evidence package generated and checked locally (not committed):
`GEAI003_StageA_20261222.zip`, 8461 bytes,
SHA-256 `aed53cf33b3333ae29b70eb10844d1f48a41dc3a2aab3d2909061afcd22aef9b`.
ZIP CRC and internal SHA256SUMS verification succeeded for all six
listed payloads. Selected exact-byte identities:
- shadow.py: 092c13a4a8ce9639cb589b2269f4c4eb319c7617a31d6bdccb531db135860abf
- test_shadow.py: 6af246ac84ae6ec442b7d1f4d52cf1a6f2ee10c3120ec22a275926da5c3ef756
- REPORT.json: 880cbf277def1dfb8b020e440fc33e74397ba9fac6b123134eb19d2a41428fca
- results.xml: c7541a347eb65f4b17d7b4da5758c53bf15bae26af7f13fa4fbfb5998bb06c4b

The original evidence package is available for maintainer review; separate
durable second-store custody/readback is not established. A rerun creates
new test keys/commit IDs and is a new observation, not byte-identical
historical evidence. Do not deploy this reference model as an admission
service or treat these 39 results as a full pass of the GR01–GR12 plan.
G1 remains BLOCKED, G2 has a bounded local reference result only, G3/G4
remain unfulfilled; independent reviewer/controller agreement and a
separately authorized disposable GitHub rehearsal remain necessary.
No production settings change, merge, or CAGE successor adoption.

## 11. Stage A2 — local durable reservation and fault observation — 2026-12-22 JST

**SYNTHETIC NON-AUTHORIZING REFERENCE MODEL ONLY.** Reference proposal
head `ba9d70df254ab7c744e93bcddcb1184315cb7ee6`; reference main `f3cdd6d834fd59d5933d2eb22611d2e615e3f73a`.
Parent archive GEAI003_StageA_20261222.zip SHA-256
aed53cf33b3333ae29b70eb10844d1f48a41dc3a2aab3d2909061afcd22aef9b.
The original shadow.py and test_shadow.py were copied unchanged. New
ledger.py and test_ledger.py exercise a separate local SQLite reservation
model. No network/remote mutation, production repository or real credentials
are used. SQLite version 3.46.1; synchronous=FULL, separate connections,
BEGIN IMMEDIATE, unique session/approval constraints. The test clock,
reference policy, evidence, identities and outcome observations are
synthetic fixtures. This is not an independently administered service.

Final pytest run: 60 passed in 4.33s; zero failures/skips/warnings.
39 retained cases, 21 additional cases (GR08: 6, GR10: 4, GR11: 7,
GR12: 4). JUnit XML parsed and exact case count checked. Earlier separate
iteration: 58 passed with two fork deprecation warnings; switched to spawn
and added two cases for the final run. Earlier log is retained separately.

| Boundary | Local observation |
| --- | --- |
| Same signed synthetic recovery context, 32 concurrent threads | 1 RESERVED, 31 DENIED; 1 attempt row and 2 consumed approval rows |
| Reopen, readback and prior session/approval reuse | Readback succeeds, reuse denied; new distinct synthetic context can reserve after matching observation |
| Drift before reservation | Denied, no reservation |
| Actual child process exit before commit | NOT_FOUND; 0 attempts and 0 consumed |
| Actual child process exit after commit | RESERVED; 1 attempt and 2 consumed; retry denied |
| Injected lost acknowledgement | UNKNOWN followed by read-only RESERVED lookup; retry denied |
| Missing observation | UNKNOWN; outstanding reservation blocks new attempts |
| Synthetic observation mismatches attempt/base/head/tree | MISMATCH; persistent suspension; subsequent reservation denied |
| Missing/corrupt store or missing control row | No eligible reservation; no automatic recreation |
| Explicit suspension / injected precommit exception | Persistent restrictive state / no committed attempt |

Every returned result is synthetic, with authorizes_merge,
authorizes_execution and adopts_cage_baseline false. This is a single
local SQLite boundary, not a distributed transaction with GitHub.
MATCHED describes a caller-supplied synthetic observation, not an
actual merge outcome. Real external check evidence, currentness,
trusted time, independent identities, remote reconciliation, Git ref
race protection and administrator resistance are not established.
Process termination is not power-loss durability, disk-fault testing
or resistance to privileged store rollback/reinitialization. GR09
remains unexecuted; GR08/10/11/12 remain partial at platform level.
No actual installation/rollback or protected-branch enforcement
was performed. G1 remains BLOCKED; G2 has local evidence only;
G3/G4 remain unfulfilled.

Evidence archive GEAI003_StageA2_20261222.zip, 13363 bytes,
SHA-256 9fc00f8e20b9eb942c5aa8082317815cba2721878f4d5eb620866e86038593fa.
ZIP CRC and nine internal SHA256SUMS payload entries verified.
Selected exact-byte hashes:
- ledger.py: d1dca86e22ae7d2e37795211bc6d178d8a723780b5dad28e904604332e45d41d
- test_ledger.py: a3f8444254afb64ed4b9b8bc69a6de010b4d713194bb619adbaa0a1f68eda87e
- REPORT.json: ee11602aa342e02dad6fa43c0f8cd08f9c46beaa0e2eb031549ab47ce241d6d0
- results.xml: 34acbc5eb0a9e03d5d7abd93c8ab07bba10c89a4bbef34b2fb92643655aa18a3

No raw private archives or credentials committed; independent second-store
custody/readback not established. Next gate: separate approval of disposable
GitHub Stage B setup and identification of independent reviewer/controller;
verify plan, isolation and actual protection settings before creation.
No production settings change, merge, activation or CAGE adoption.
GEAI-001 OPEN; CAGE successor BLOCKED; product recovery admission BLOCKED.
