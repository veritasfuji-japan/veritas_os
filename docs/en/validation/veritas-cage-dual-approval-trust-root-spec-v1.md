# CAGE dual approval and trust root — proposed specification v1

Originally drafted: 2026-12-17. Revised: 2026-12-21. Status: **DRAFT FOR BILATERAL TECHNICAL REVIEW; NOT AGREED; NOT IMPLEMENTED; ACTIVATION BLOCKED**.

## 1. Scope and dependency

This proposal specifies a possible successor to the locked transition in
[PR #2679](https://github.com/veritasfuji-japan/veritas_os/pull/2679), reviewed
at `6811606c0c911a33cf98000a98fe244a8357fa6f`, merged on 2026-12-17
as `36ead540118a92ac6705fa557474fd5d5b54c4cb`. Its frozen transition v1
is not amended by this document. Merge of the custody implementation
was not approval of the transition.

Reference transition ID: `CAGE-PHASE5E-TRANSITION-20261216-V1`.
Legacy manifest Git blob: `f6e63a3d0ac48f2b054ba60e49240f2abb071ed5`.
Historical custody blob: `94d5d4a6e6817aa016fe743352d2029f6fc4b2e0`.
Candidate blob: `4e4851a65abcb43e02531579a411a1cab16c9cb2`.
Transition blob: `2f209a4de0f33581aaa1cba7c16eef280bec14ea`.

The reference v1 remains `BLOCKED_PENDING_VERIFIED_DUAL_APPROVAL` even
after successful integrity verification. Nothing in this specification
registers a key, assigns an actual reviewer, requests a signature, changes
the old live gate or establishes agreement. A future reviewed successor
policy must have its own version, source identity and activation contract;
the frozen transition and legacy/candidate records remain historical inputs.
A review of this proposal or merge of documentation is not adoption.

Only a bounded mixed-provenance technical review baseline can be accepted.
The missing original 5A remains missing; the reproduced 5A is not an
original. Historical API observations do not prove current API access.
No live review readiness, external effect, Bind authority, Human Approval
for execution, endorsement, certification or production claim is granted.
The reviewer's participation is in a specifically verified technical role,
not assumed organizational or employer authorization.

### 1.1. GEAI-001: accumulated historical-audit failures

A bounded retrospective on 2026-12-21, referenced to main
`f3cdd6d834fd59d5933d2eb22611d2e615e3f73a`, inspected PRs #2679 through #2723:
45 PRs, 44 merged and one open (#2683). Of the 44 merged PRs, 35 had
a failed historical-review check on the final PR head and nine had
that check skipped. The 35 failure-job logs all showed HTTP 404 during
artifact metadata retrieval after the historical pytest checks passed.
This is a common observed failure mechanism, not proof of 35 separate
implementation defects or of a specific cause for every 404.
Final-head check state alone does not establish the state at merge time
or a recorded exception approval; those reconciliations and the full
change-impact assessment remain open.

PR #2679 also failed its separate live candidate retrieval job on
original 5B artifact 10536845406 after the recorded retention deadline.
The custody record documents private preservation of original 5B-D;
5A original remains unavailable. Earlier seven-archive verification
records exist, but fresh private archive readback is still required
for any future adoption. No restored or reproduced archive is an
original 5A substitute.

A bounded source comparison from the #2679 merge to the referenced main
found identical contents and Git blobs for five custody/transition/
availability verifier modules and three custody/candidate/transition
records. This is not complete dependency or execution assurance.
GEAI-001 remains OPEN. The current development recommendation is to
hold #2724 and #2725 pending governance review; this document does not
enforce a repository freeze or confer a merge exception.

Two decisions must remain separate:

- **CAGE successor adoption:** requires the bilateral trust, evidence,
  currentness and atomic adoption conditions below. It cannot retroactively
  approve historical PR merges or make the original live check succeed.
- **Product development resumption:** requires a separately reviewed
  change-impact policy, recorded exception reconciliation and appropriate
  required checks. It must not depend on assuming bilateral CAGE approval,
  nor use this proposal to waive a failed or unknown applicable check.

Retain the original manifest, original failed logs and missing-evidence
status. Any successor has a distinct identity and limited scope.
No change to CI routing or repository protection is proposed here.
The detailed retrospective ledger and formal exception records are not
yet complete; this subsection is a bounded investigation summary,
not an independent attestation or bilateral agreement.

## 2. Distinct boundaries

| Stage | Permitted result | Not permitted |
| --- | --- | --- |
| Restore and verify all seven pinned archives | VERIFIED_SEVEN_ARCHIVES | Approval or activation |
| Authenticate two signatures and trusted context | DUAL_APPROVAL_AUTHENTICATED_NOT_ADOPTED | State mutation or execution |
| Recheck current trust and atomically commit a successor transition | MIXED_BASELINE_TECHNICAL_REVIEW_ACCEPTED | Original recovery, legacy gate success, execution authority |
| Missing or untrusted prerequisite | BLOCKED_PENDING_VERIFIED_DUAL_APPROVAL | Fail-open or manual override |

The third stage is a proposed future service boundary, not a feature of
the existing offline verifier. Until that service and its trust/time/store
dependencies are independently reviewed, all adoption attempts must refuse.

## 3. Roles and bootstrap trust

Exactly two roles are required: VERITAS_MAINTAINER and
CAGE_TECHNICAL_REVIEWER. Each must have a distinct verified principal ID,
distinct independently administered Ed25519 public key and distinct
custody controller. Different labels or different keys alone do not prove
independent control. Each party independently confirms its own role,
the other role and the shared review scope using an authenticated
out-of-band channel. Key possession is demonstrated with a fresh
domain-separated enrollment challenge, not an approval signature.
Identity/role authorization and key-control evidence require human review.

The expected initial trust-record SHA-256 and policy version must be
provisioned by the relying verifier through an independently authenticated
channel, with bilateral confirmation. They are not read from candidate
ZIPs, approval envelopes, PR descriptions or chat messages. No trust on
first use, automatic enrollment, self-signed bootstrap, or arbitrary
caller-provided public key is allowed. Private keys must remain under each
party's control, never in shared repositories, CI artifacts, or approval
requests. No actual public key is enrolled here.

Proposed versioned trust record (normative fields for a future implementation):

| Field | Meaning |
| --- | --- |
| trust_domain | veritas.cage.baseline-transition.trust-root/v1 |
| repository | veritasfuji-japan/veritas_os |
| policy_id, policy_sha256 | Independently pinned successor policy identity |
| epoch | Positive monotonic integer |
| previous_record_sha256 | Zero digest at genesis; exact prior record digest otherwise |
| issued_at, expires_at | UTC integer seconds; current only on half-open interval |
| roles | Exactly two records, sorted by role; role, principal_id, controller_id, public_key_hex, key_sha256, enrollment_evidence_sha256 |
| revocation_head_sha256 | Expected authoritative revocation state commitment |

Public key encoding: exactly 32 raw Ed25519 bytes represented as 64
lowercase hex characters. Fingerprint: SHA-256 of those raw bytes,
represented as 64 lowercase hex characters. Reject duplicated key material,
fingerprints, principal IDs or controller IDs across roles. A self-declared
controller ID is not sufficient evidence of independence.
Trust-record signatures and the genesis registration ceremony remain
subject to bilateral agreement. Record digests are computed over the
canonical record bytes defined below, excluding detached signatures.

Rotation must bind the prior and new epoch, old and new key fingerprints,
policy and scope, and require authenticated bilateral authorization under
the current unrevoked record. Lost or compromised keys must not be bypassed
by a unilateral recovery key. Suspend and require a separately reviewed
bilateral re-enrollment ceremony with independent identity checks.
A trusted latest head/epoch must live outside the mutable approval archive.
An older valid trust record is not current merely because it verifies.

## 4. Proposed deterministic wire profile

For interoperability, use a deliberately restricted canonical JSON profile
rather than relying on platform-default JSON serialization. Every signed
or hashed structured record has a fixed, versioned schema with exact
allowed keys and types, no unknown or duplicate keys, no null unless
expressly specified, no floats, no NaN, no negative integers. Integers
are base-10 JSON numbers in [0, 9007199254740991], without leading zeroes.
Booleans are JSON true/false, never integers. All object keys and string
values are nonempty ASCII using only characters A-Z a-z 0-9 . _ : / -.
No control characters, escapes, whitespace within strings or Unicode
normalization is accepted. Arrays have the exact declared order. Objects
are serialized with keys sorted in ascending ASCII byte order, UTF-8,
no whitespace outside strings, no trailing newline. Parsers reject
duplicate keys before constructing objects, unknown fields, type
confusion, over-limit inputs, and raw signed bytes differing from
canonical reserialization. Maximum serialized context, trust record or
envelope: 64 KiB each; reject larger inputs before parsing. Fixed field
lengths and exact allowed values below are also required; other ID fields
are 1–128 permitted ASCII characters. No algorithm negotiation.
A future implementation must freeze full schemas and cross-language
golden byte/signature vectors before enrollment.

Define H(x) as lowercase hex SHA-256 of exact bytes x.
For raw evidence files and verifier sources, hash exact bytes, not
reformatted JSON or a Git SHA-1 blob label. For structured context and
trust state, hash the canonical bytes above. The trusted source snapshot
manifest is a sorted array of {path, sha256} records, fixed by the
reviewed successor policy; it includes every transitive verifier module,
the policy, and the frozen evidence manifests. Its hash binds the approved
verification semantics; a verifier cannot bless its own changed code by
recomputing an untrusted manifest.

## 5. Shared approval context

Both parties sign the same canonical context digest. Exactly these fields
are proposed:

| Field | Required value or constraint |
| --- | --- |
| domain | veritas.cage.baseline-transition.context/v1 |
| repository | veritasfuji-japan/veritas_os |
| transition_id | Exact separately versioned successor transition ID |
| reference_transition_id | CAGE-PHASE5E-TRANSITION-20261216-V1 |
| scope | TECHNICAL_REVIEW_BASELINE_ONLY |
| decision | ACCEPT_MIXED_PROVENANCE_TECHNICAL_REVIEW_BASELINE |
| policy_id, policy_sha256 | Expected successor policy |
| legacy_manifest_sha256, legacy_custody_sha256, candidate_sha256, transition_record_sha256 | Hash of each exact frozen reference file |
| verifier_source_manifest_sha256 | Independently reviewed source manifest hash |
| verifier_revision | Full 40-character lowercase Git commit SHA, independently expected |
| trust_root_epoch, trust_record_sha256 | Current expected trust snapshot |
| revocation_head_sha256 | Current independently expected revocation snapshot |
| expected_previous_adoption_head_sha256 | Independently pinned current head; zero only for authorized genesis |
| session_id | 32 random bytes, lowercase hex, registered once by relying verifier |
| archives | Exactly seven {artifact_id, sha256, evidence_kind} objects, sorted by numeric ID |
| original_5a_missing, mixed_provenance_acknowledged, historical_metadata_not_current_acknowledged | All true |
| legacy_gate_satisfied, phase5e_review_ready, execution_authority, endorsement, production_readiness | All false |

All SHA-256 fields are exactly 64 lowercase hex characters. Artifact
IDs and evidence kinds must match the frozen candidate/transition,
not simply an arbitrary list of seven IDs. Expected role inventory:

| ID | Evidence kind |
| --- | --- |
| 16966087139 | REPRODUCED_EVIDENCE |
| 10536845406 | PRESERVED_ORIGINAL_EVIDENCE |
| 10540642551 | PRESERVED_ORIGINAL_EVIDENCE |
| 10580168941 | PRESERVED_ORIGINAL_EVIDENCE |
| 16969290912 | CANDIDATE_VERIFICATION |
| 16969505342 | COUNTEREXAMPLE_EVIDENCE |
| 16969550159 | SUPPLEMENTAL_REPRODUCTION |

The candidate ID 16966087139 cannot be replaced by corroboration
16969550159. No original 5A archive is asserted. The context's hashes
must be recomputed from fresh, complete offline verification under the
independently pinned verifier and compared with trusted expected context.
No approval of a hash alone substitutes for this verification.

## 6. Signer-specific statement

Each signer creates exactly one statement for the registered session:

| Field | Required value |
| --- | --- |
| domain | veritas.cage.baseline-transition.approval/v1 |
| context_sha256 | H(canonical shared context) |
| approval_id | Unique 32 random bytes encoded as lowercase hex |
| role | One of the two required roles |
| principal_id | Exact verified role holder ID |
| key_sha256 | Current enrolled raw public-key fingerprint |
| issued_at, expires_at | Integer UTC seconds; issued_at <= now < expires_at |

Signature: raw 64-byte Ed25519 over the complete canonical statement
bytes, represented as exactly 128 lowercase hex characters in a detached
envelope with only statement and signature_hex keys. Use ordinary
Ed25519, not Ed25519ph or an undocumented prehash. The signed domain
and context hash provide separation and bind the decision. Verification
uses the independently enrolled key for the expected role, not a key
included in an envelope. Each statement's context hash must equal the
same independently recomputed value; the signatures are not interchangeable
between roles. Duplicate approval IDs are rejected even across roles.
A valid signature authenticates a statement, not its truth, signer
independence, current authorization or adoption.

## 7. Time, revocation and anti-replay

No approval is current without a trusted time source and explicit
freshness policy. Proposed defaults for discussion: maximum approval
lifetime 24 hours, maximum trusted-time uncertainty 30 seconds,
maximum revocation freshness 5 minutes. These values are not agreed.
Use the trusted UTC uncertainty interval: the entire interval must fall
within the intersection of both approval windows and trust validity,
and the revocation observation must remain fresh at its upper bound.
Reject future issuance, zero or negative duration, overflow, untrusted
clock, clock rollback, stale/unknown revocation, unavailable state and
revoked key/role/session/approval. Signed time is an assertion, not proof
of the signing instant. Both parties must approve the actual time source,
uncertainty bound and revocation publication/freshness model before
implementation.

The verifier must supply independently current expected trust epoch,
revocation head, registered session and adoption head; historical
snapshots cannot be substituted. Any trust/policy/source/context change
invalidates pending approvals and requires a new session and signatures.
Re-verifying a saved approval for audit is read-only and is not a new
acceptance.

Proposed durable commit model: one transaction locks the current
trust/revocation state pointer, registered session, expected adoption
head, and approval-ID records under a single consistency boundary.
Recheck trusted time, revocations, epoch, scope and source/evidence
identity at commit, then consume both approval IDs and session and
append exactly one acceptance record with predecessor digest. Unique
constraints enforce one acceptance per session, one use per approval ID,
and one successor per expected head. If any check, lock, write, commit
or current external-state freshness guarantee fails, refuse; no success
before durable commit. If commit outcome is unknown, reconcile the
same attempt by read-only lookup; no blind retry or new acceptance.
A local database alone cannot prove external trust-head freshness or
resist privileged rollback; an independently held head and recovery
policy are required. Revocation after acceptance preserves historical
acceptance evidence but invalidates reliance on current approval when
policy requires it; it cannot retroactively turn a reproduced archive
into an original. No distributed atomicity or external time guarantee
is claimed by this draft.

## 8. Acceptance receipt and audit boundary

A future receipt must bind context SHA-256, both exact canonical
statement digests and detached signature digests, trust epoch and
record/head, revocation head and time evidence, verifier source and
fresh integrity report digest, session, previous/current adoption
head and commit outcome. The receipt is distinct from both signed
approvals and from the original evidence. It must explicitly state
legacy original set incomplete, legacy live gate unsatisfied, no
execution authority, no endorsement and no production readiness.
A receipt cannot be used as an execution token or for /v1/bind.
Retention must preserve raw signed bytes and independent pins privately;
no secrets or personal identity records in public CI. An unsigned
local receipt is not independent attestation, WORM or trusted timestamp.

## 9. Mandatory implementation evidence before activation

Future tests must retain the existing offline integrity and historical
gate refusals. The following are minimum proposed counterexample groups,
not a claim that tests currently exist:

| Group | Positive/negative criterion |
| --- | --- |
| Canonical bytes | Identical cross-language golden bytes and Ed25519 signatures; reject unknown/duplicate fields, invalid types, noncanonical order, overflow, Unicode, oversized input |
| Independent trust | Valid distinct-role fixture; refuse missing trust pins, substituted keys, same key/principal/controller, unverified role and old valid trust head |
| Scope/context | Reject different evidence hash, omitted/duplicate ZIP, swapped 5A reproduction, wrong scope, decision, repository, verifier, epoch, policy or session |
| Signatures | Valid pair; refuse one signature, same role twice, swapped role, invalid signature, wrong key, duplicate IDs |
| Currentness | Boundary seconds, uncertainty window, expired/future approvals, expired roots, revoked key/role/session, stale or missing revocation, clock failure |
| Integrity | Actual seven archives verify; each missing/tampered copy refuses; saved PASS alone refuses; original 5A still unavailable |
| Atomic adoption | Concurrent attempts yield exactly one durable record; replay, stale head, failed transaction and unknown commit cannot double-accept |
| Recovery/rollback | Valid old snapshots, storage rollback, trust drift or revocation during commit refuse until independently reconciled |
| Non-amplification | Verification and acceptance do not call a provider, mutate Bind authority or mark legacy readiness; old live gates remain failed if source unavailable |

Synthetic keys and archives may test mechanics but cannot stand in for
real independent approvals. Separate source-bound CI reports, private
real-archive rehearsal, bilateral key-control evidence and explicit
review of the trusted time/revocation/atomicity design are required.
No change to a required check or historical gate is part of this proposal.

## 10. Bilateral decisions required before implementation/activation

1. Confirm mixed-provenance technical-review scope and whether the missing
   original is recoverable by CAGE. Agree that new evidence requires a
   distinct successor rather than overwriting the historical record.
2. Confirm each role holder, independent key custody and authenticated
   enrollment channel; agree genesis, rotation and compromise procedures.
3. Agree canonicalization/schema/signature format, context and receipt
   commitments and test vectors.
4. Agree time/freshness values, authoritative revocation publication,
   relying verifier, current head protection and transaction/recovery model.
5. Review successor implementation and real evidence, then separately
   sign a specific registered context. Review comments, silence, approval
   of this document or PR merge do not count as signatures or acceptance.

Relevant internal precedents on the drafting main
`e0de2eaf55fd3d3c174bb4073cc126458da99fa8`:
[recovery release approval](../../security/recovery-release-approval.md),
[signed recovery trust evidence](../../security/signed-recovery-trust-evidence.md),
and [signed checkpoint custody](audit-checkpoint-signed-custody-v0-1.md).
Those controls are reference patterns only, not reusable approval keys
or evidence that the CAGE successor is implemented.

**Default and only current operational outcome:
BLOCKED_PENDING_VERIFIED_DUAL_APPROVAL.**

## 11. Review handoff and current prerequisite record — 2026-12-22 JST

**REVIEW ONLY / NOT APPROVAL / NO KEY ENROLLMENT.** This dated supplement
updates observations in section 1.1 without amending the frozen transition,
candidate, original manifests or earlier investigation record. See GEAI-001
ledger [#2726](https://github.com/veritasfuji-japan/veritas_os/pull/2726)
at draft head `0ba3e82c75b9b653bb876c3abe3ff16cb4d216c4`; reference product main `f3cdd6d834fd59d5933d2eb22611d2e615e3f73a`.

### 11.1. Evidence available for bilateral review

The seven private archives were re-read from retained storage on 2026-12-22
and matched the frozen byte counts, SHA-256 digests and ZIP CRC checks.
Five internal runtime-report digests and both supporting source.commit
values matched. This is private custody evidence, not a new runtime
reproduction, independent attestation or current second-store readback.
Three original historical inputs and eight successor verifier/record
files matched their respective fixed source revisions. The historical
workflow differs only by the previously documented trigger and additive
custody-test changes.

The current GitHub run artifact listings were independently retrieved.
The four original run listings were empty, including missing original 5A.
The four reproduction/supporting artifact records remain listed with matching
names, SHA-256 digests, byte counts and expiry metadata; no new byte download
from those GitHub listings is claimed.

| Artifact ID | Evidence kind | Run ID | Current run listing |
| --- | --- | --- | --- |
| 10478654845 | Missing original 5A | 35179717567 | Not listed |
| 10536845406 | Preserved original 5B | 35319465545 | Not listed |
| 10540642551 | Preserved original 5C | 35330302873 | Not listed |
| 10580168941 | Preserved original 5D | 35431274973 | Not listed |
| 16966087139 | Reproduced 5A | 49726618492 | Listed, not expired |
| 16969290912 | Candidate verification | 49730867562 | Listed, not expired |
| 16969505342 | Counterexample evidence | 49730867562 | Listed, not expired |
| 16969550159 | Supplemental reproduction | 49730867473 | Listed, not expired |

The original-ID direct metadata endpoint was not available through the
current connector; an empty authorized run listing is not proof of deletion
or universal unavailability. Original 5A remains unrecovered. Preserve
all original failure records. If original 5A is later recovered, verify
its exact frozen digest and reassess the candidate in a separate version;
do not silently substitute an archive or alter the frozen record.

GEAI-001 now records 45/45 source-reference reconciliation, 35/35 historical
failure completions before merge, zero APPROVED review submissions and no
established authenticated exception record in the retrieved GitHub records.
The 35 change patches received bounded static classification, four directly
CAGE-related and 31 other product/shared/rehearsal changes. No exhaustive
semantic clearance, historical protection reconstruction or authenticated
exception approval is claimed. The adoption decision is not a retroactive
PR waiver. Product recovery admission remains a separate governance problem.

### 11.2. Review prerequisites and responsible parties (proposed)

| ID | Responsible party | Required decision/evidence | Current state |
| --- | --- | --- | --- |
| TR01 | Both | Confirm whether mixed-provenance technical review is acceptable; preserve missing-original status | Awaiting bilateral review |
| TR02 | CAGE-side contact | Check for an independently retained original 5A archive or verifiable recovery reference | Awaiting response; not recovered |
| TR03 | Both | Confirm willing and authorized individual role holders and independently administered custody controllers | Not established |
| TR04 | Both | Agree authenticated out-of-band verification channel, genesis/pin procedure, enrollment challenge and compromise recovery | Proposed only |
| TR05 | Both | Agree exact schema, canonical bytes, evidence inventory and source snapshot, domain-separated vectors | Proposed only |
| TR06 | Both | Agree relying verifier, independently current trust/adoption heads, revocation source and time policy | Proposed only |
| TR07 | Both | Review separate implementation and isolation/atomicity/negative-test evidence | Not implemented |
| TR08 | Both | Independently verify seven exact archives under reviewed verifier and record current integrity evidence | Prior local readback only; fresh bilateral verification pending |
| TR09 | Each signer independently | Enroll separately controlled public key, establish possession and authorized role; never exchange private keys | Not enrolled |
| TR10 | Both, then relying verifier | Sign the same exact registered context, verify currentness and atomically adopt within approved scope | Blocked |

TR01–TR06 are review decisions, not operational permission. No actual
reviewer assignment or organizational authorization is presumed. A contact
may decline, propose a different qualified reviewer, or request changes.
The maintainer cannot generate or control the other party's key or sign
on their behalf. Do not request operational signatures, collect private
keys or activate a successor on the basis of a favorable message or PR
review. Enrollment follows agreement and implementation review; test
keys never become production trust roots. If independent custody or role
authorization cannot be established, keep the baseline blocked.

### 11.3. Next handoff and limits

Request review of this proposal and original-5A recovery availability,
not immediate adoption, signatures or endorsement. A review-only response
may be recorded as feedback with source and date; silence is not consent.
No public attribution of an individual or employer authorization is inferred.
Keep this PR Draft pending external technical feedback; no merge exception
is requested. Existing branch protection, CI, evidence and runtime code
remain unchanged. This supplement is not a trust record, approval envelope
or acceptance receipt.

**Current result: BLOCKED_PENDING_VERIFIED_DUAL_APPROVAL.**
