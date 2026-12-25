# Required-Control Evidence Commitment (RCEC) v1 — proposed architecture contract

Status: **DRAFT / SPECIFICATION ONLY / NO NEW RUNTIME GUARANTEE**

Date: 2026-12-20. Review baseline: [f4a24ea9ff7769c91f49d60e070d71fc54c129d4](https://github.com/veritasfuji-japan/veritas_os/commit/f4a24ea9ff7769c91f49d60e070d71fc54c129d4).

## 1. Scope and compatibility

RCEC extends the existing policy-selected reconciliation-capable execution profile with durable evidence continuity and mandatory enforcement for explicitly enrolled execution routes. It does not introduce a new authority source, a new risk taxonomy, or a universal reconciliation requirement. The first control type is authoritative reconciliation capability; other control types require separate reviewed contracts. RCEC is distinct from the external RCC source-import work.

Normative words MUST, MUST NOT and SHOULD below describe proposed acceptance requirements, not implemented behavior. The frozen Controlled Execution Proof v1 and existing artifacts remain unchanged. This proposal does not modify code, schemas, migrations, CI or deployment configuration.

Read together with [eligibility decision](reconciliation-capability-execution-eligibility-decision-v1.md), [execution profile](reconciliation-capable-execution-profile-v1.md), and [consumption contract](live-adapter-bind-authorization-consumption-v1.md).

## 2. Source-grounded gap

At the review baseline:

- [Native consumption:293–336](https://github.com/veritasfuji-japan/veritas_os/blob/f4a24ea9ff7769c91f49d60e070d71fc54c129d4/veritas_os/policy/native_bind_authorization_consumption.py#L293-L336) accepts an optional deployment policy; the gate is already correctly positioned before the atomic write. This is not evidence that a request can reach or bypass a particular deployment.
- [Native consumption:365–424](https://github.com/veritasfuji-japan/veritas_os/blob/f4a24ea9ff7769c91f49d60e070d71fc54c129d4/veritas_os/policy/native_bind_authorization_consumption.py#L365-L424) retains the successful capability policy ID, evidence digest and proof hash in the return object, not the persisted record.
- [Consumption record:24–87](https://github.com/veritasfuji-japan/veritas_os/blob/f4a24ea9ff7769c91f49d60e070d71fc54c129d4/veritas_os/policy/live_adapter_bind_authorization_consumption_store.py#L24-L87) hashes authorization, intent, context, endpoint, credential references, time and single-use state, not capability evidence.
- [Sandbox pre-effect:274–296](https://github.com/veritasfuji-japan/veritas_os/blob/f4a24ea9ff7769c91f49d60e070d71fc54c129d4/veritas_os/policy/sandbox_pre_effect.py#L274-L296) reconstructs the consumption record and compares it against durable readback; it cannot infer which capability proof was accepted from the record alone.
- [Keycloak lab executor:262–271](https://github.com/veritasfuji-japan/veritas_os/blob/f4a24ea9ff7769c91f49d60e070d71fc54c129d4/veritas_os/policy/keycloak_lab_executor.py#L262-L271) uses the native consumption API without a capability argument. This is not a claim that the Keycloak lab is required to enable this policy or that an unauthorized effect was demonstrated.
- [Existing database:19–46](https://github.com/veritasfuji-japan/veritas_os/blob/f4a24ea9ff7769c91f49d60e070d71fc54c129d4/alembic/versions/0004_bind_authorization_consumptions.py#L19-L46) has unique authorization and idempotency keys and a record JSON column. [Store:126–184](https://github.com/veritasfuji-japan/veritas_os/blob/f4a24ea9ff7769c91f49d60e070d71fc54c129d4/veritas_os/policy/live_adapter_bind_authorization_consumption_store.py#L126-L184) writes the complete record in one transaction and reads the JSON back.

The evidence gap is not a hash collision, nor an established exploitable bypass. A durable v1 consumption record alone cannot distinguish required-control satisfaction from legacy consumption. No all-route reachability proof is claimed.

## 3. Trust boundary and threat model

Trusted components for an enrolled route: deployment policy loader and independently pinned profile, verifier/trust configuration, native authorization verifier, trusted clock, controlled consumption writer, durable database and pre-effect/permit enforcement service. Their identities, custody, role permissions and operational assumptions MUST be documented per deployment.

Untrusted inputs include request fields, candidate/AI output, caller-supplied policy selection, raw evidence, serialized proof, untrusted configuration, stale/replayed records and target response. Consider policy omission/downgrade, coordinated anchor substitution, valid evidence for another operation/target, rehashed tampering, stale evidence, parallel attempts, crashes, lost acknowledgements, incompatible schema downgrade and alternate entrypoints. A digest alone is not a signature or trusted provenance. A Python seal or class name is not an isolation boundary against arbitrary code execution in the trusted process.

Compromise of the trusted writer, database administrator, deployment trust root or arbitrary privileged runtime code is outside the initial bounded proof. Broader assurances require independent key custody, service isolation, least privilege and target-side enforcement. Do not grant unrestricted writers or callers a path to fabricate a valid RCEC record or mint a permit.

## 4. Deployment enrollment and mandatory selection

The trusted deployment determines the route, operation, risk/effect scope, target and required-control set before consumption. An enrolled required route MUST fail closed if the independently loaded profile, current policy epoch, pinned policy digest or required anchors are unavailable, ambiguous, invalid, expired or inconsistent. Absence of policy is not equivalent to an explicitly authorized optional profile.

Selection MUST NOT be derived from the request, candidate, evidence or a caller-supplied optional flag. Bind the independently identified operation to verified ExecutionIntent and Bind Context, endpoint/configuration, credential scope, and the approved effect boundary. Runtime registry matching is supplemental, not proof of trust or reachability.

Every reachable entrypoint for an enrolled route MUST enforce the same selection and checks before consuming or acquiring effect ownership. A legacy low-level call may remain for explicitly non-enrolled routes but MUST NOT enable an enrolled target effect. Inventory actual call sites, dispatch routes, credentials, store permissions, alternate adapters and worker/CLI entrypoints; prove route separation by negative tests. A wrapper-only proof is insufficient. Initial enrollment may be restricted to a dedicated controlled sandbox route; do not imply coverage of other routes.

## 5. Canonical commitment proposal

Versioned domain: required-control-evidence-commitment/v1. Construct only after native signature/governance/current-risk verification and successful existing required-capability gate. No request is permitted to supply a ready-made trusted commitment. Reuse repository canonical JSON SHA-256 helper, with explicit domain/version and strict schema. Canonical field representation, timestamp normalization and unknown-field rejection MUST be fixed before implementation. No private keys, credential material, headers or raw sensitive payloads in the commitment.

Proposed minimum fields (all required in this first enrolled profile):

| Group | Fields |
| --- | --- |
| Domain | format_version, control_type (authoritative_reconciliation) |
| Deployment | profile_id, profile_digest, policy_epoch, route/effect_boundary_id |
| Policy | required_policy_id, required_policy_digest, required=true |
| Authority linkage | authorization_id, authorization_hash, execution_intent_id, execution_intent_hash, bind_context_hash, idempotency_key |
| Target linkage | endpoint_identity_binding_digest, target_configuration_digest, credential_reference_digest, credential_scope_binding_digest |
| Verification | capability_class, evidence_digest, verification_proof_hash, verifier_id, verifier_policy_id/hash, verifier_trust_policy_id/hash |
| Time | verification_time, evidence_valid_until, consumed_at |
| Current governance | current_runtime_risk_hash, current_authority_proof_digest, current_human_approval_proof_digest (explicit null if not required), current_runtime_authority_digest |

The full canonical body MUST be reconstructible from independently trusted inputs and the accepted verification result. Required-policy digest covers all policy anchors and required flag; profile digest binds the approved policy selection, route and trust configuration. Evidence digest is independently supplied as required by the existing capability profile. Proof hash identifies the historical verified proof; a later re-verification is separate evidence and MUST NOT rewrite history.

Compute commitment_hash over the canonical body excluding commitment_hash itself; use a domain-separated identifier if one is needed. A change to any committed field MUST change its digest (subject to standard cryptographic assumptions). Tamper resistance relies on trusted creation and atomic persistence plus independent revalidation; an adversary able to replace the body and hash is not defeated by hashing alone.

## 6. Atomic consumption and storage

Prefer extending the existing atomic PostgreSQL consumption record with a versioned, typed commitment rather than creating an independent best-effort side write. Review record/ID versioning, JSON schema, column/index contracts, serializers, all readers and migrations before implementation. A new version must have an unambiguous domain and identifier namespace; do not silently alter v1 canonical bytes or reinterpret historical v1 IDs. Exact version and schema choice are implementation-review gates. Existing JSON storage may permit an additive design, but no migration-free guarantee is made.

The accepted commitment and consumption state MUST commit in the same database transaction or fail together. Preserve authorization_id and idempotency_key uniqueness across record versions. Different capability proof hashes or record IDs MUST NOT create a second opportunity to consume the same authorization or business operation. Check column/JSON agreement, strict parsing, version, full canonical reconstruction and expected authorization/context at readback. Never synthesize a commitment to upgrade a legacy consumed record.

Definitive rejection before the write leaves authorization unconsumed. After an attempted write with ambiguous acknowledgement, classify consumed/unknown and do not create or reconstruct execution ownership or retry permission. A known consumed record is evidence, not an executable token. Database outage or partial failure MUST block effects.

## 7. Pre-effect and restart continuity

Before any credential resolution, ownership acquisition for an enrolled effect, or transport, retrieve trusted durable consumption lineage and require a matching RCEC record. Legacy/missing, unknown-version, corrupted, swapped, or policy-downgraded records MUST fail closed. Recheck current independently selected policy/profile epoch, target, revocation and authorization/risk/authority/human-approval constraints at the appropriate native boundaries.

The existing VerifiedReconciliationCapabilityEvidence runtime seal is process-local. Do not deserialize it as authority. Retain or securely retrieve the raw non-secret/redacted evidence and verifier inputs needed to re-establish a valid proof through the trusted verifier after restart; lack of reproducible admissible evidence blocks. Revalidate capability against current time/configuration/trust anchors. A fresh proof is a distinct verification event bound to the historical commitment; it need not have an identical proof hash if the proof format binds verification time. Require identity and policy continuity, not equality of different-time proof hashes. Policy/epoch changes or evidence replacement are fail-closed in the first profile; no silent upgrade or reissue to circumvent a consumed authorization.

Use existing one-use ownership/permit mechanisms. Bind the permit and outcome lineage to consumption ID/hash, commitment hash, exact target/operation, and current revalidation evidence. At the last controlled pre-dispatch boundary, reject drift, revocation, expiry or unavailable required evidence. Do not claim instantaneous atomicity across independent systems or create retry permission from a receipt. Post-dispatch ambiguity remains EFFECT_UNKNOWN; independent authoritative reconciliation is read-only and never authorizes redispatch. A later outage does not rewrite historical evidence.

## 8. Acceptance matrix (all proposed; none executed by this PR)

| ID | Case | Required observation |
| --- | --- | --- |
| P01 | Valid enrolled AUTHORITATIVE_QUERY | one atomic write with commitment; verified readback |
| P02 | Valid enrolled AUTHORITATIVE_EVIDENCE | same guarantees in an independent fixture |
| P03 | Explicitly non-enrolled legacy route | unchanged v1 serialization/hash and semantics |
| N01 | Missing policy/profile, optional downgrade, untyped policy | reject before store write |
| N02 | Wrong profile/epoch/route or policy hash, coordinated anchor substitution | reject before store write |
| N03 | Missing/unsealed/raw-only/heuristic/unverified proof, wrong verifier or trust policy | reject before store write |
| N04 | Expired/future proof, endpoint/configuration/credential drift | reject before store write |
| N05 | Valid A evidence/authorization used for B, different intent/context or target | reject before store write or effect boundary as applicable |
| N06 | Rehash altered commitment, swap proof/record, forged writer input | reject before ownership/credential/dispatch |
| N07 | Legacy record or unknown version on enrolled path | reject before ownership/credential/dispatch |
| N08 | Direct low-level/alternate route attempt, missing registry entry or multiple matches | enrolled effect unreachable or rejected; no unauthorized effect |
| N09 | Concurrent consumption of same authorization with same or different commitments | one success; all others rejected; one durable record |
| N10 | DB rollback, disconnect or commit ACK lost | no partial committed record; unknown never grants retry/ownership |
| N11 | Restart with valid durable record and trusted evidence; restart with only serialized seal | genuine re-verification required; missing evidence rejected |
| N12 | Policy epoch, authority/revocation, risk or time changes after consumption | no effect/permit; consumed state retained |
| N13 | Forged/replayed/downgraded permit or ownership | no unauthorized effect |
| N14 | Lost response after controlled effect | EFFECT_UNKNOWN; no blind retry; verified reconciliation only |
| N15 | Mixed v1/v2 records, migration and rollback compatibility | no reinterpretation, no uniqueness bypass, documented safe rollout |

Run focused unit, integration, PostgreSQL contention/restart/lost-ACK, controlled effect, and existing frozen-proof regression tests on pinned commits. Capture immutable inputs, code identity, exact test commands, counts, failure codes, write/ownership/credential/dispatch counters and artifact hashes. Tests MUST distinguish process-local fixtures, durable tests, and actual external operational proofs. A passing spec review is not a passing test.

## 9. Staged delivery and release gates

1. RCEC-01: this specification and peer review; no runtime change.
2. RCEC-02: strict canonical model, validator and cross-field tests.
3. RCEC-03: trusted profile selection and route inventory/mandatory enforcement.
4. RCEC-04: atomic versioned persistence and compatibility.
5. RCEC-05: real PostgreSQL contention, recovery and restart tests.
6. RCEC-06: pre-effect current revalidation and failure containment.
7. RCEC-07: permit/outcome lineage and controlled mock-effect validation.
8. RCEC-08: negative matrix, existing regression suites, route coverage and evidence review.
9. RCEC-09: separately pinned evaluation baseline and review-only evidence.
10. RCEC-10: any joint evaluation requires separately agreed admission and execution approval.

Do not enroll a live route until the entire applicable enforcement chain is implemented and reviewed. No production default switch, deployment, external invocation or partner evidence publication is authorized by this specification.

## 10. Explicit non-claims

Measurement is not authorization; authorization is not execution; verified capability is not authority, human approval, effect or retry permission. RCEC does not prove external truth, global bypass resistance, independently operated trust roots, exact-once external delivery, availability, or production readiness. No implementation, test result, independent partner approval or execution admission is claimed. The initial guarantee is confined to a declared, verified execution profile under its stated trust assumptions.


## 11. RCEC-06A — proposed pre-effect revalidation contract

Review baseline: [8f432f2bbe020e0d66e7b7dfd87904a0e9d7e628](https://github.com/veritasfuji-japan/veritas_os/commit/8f432f2bbe020e0d66e7b7dfd87904a0e9d7e628), following #2740. **DESIGN ONLY / HOLD / NO ENROLLMENT.** This section refines sections 7–9; it does not supersede their trust assumptions or promote the historical implementation to an active runtime guarantee.

### 11.1 Existing seams and remaining gaps

At the pinned baseline:

- [Required-control preparation](https://github.com/veritasfuji-japan/veritas_os/blob/8f432f2bbe020e0d66e7b7dfd87904a0e9d7e628/veritas_os/policy/required_control_preconsumption.py) selects a pinned required profile and runs native current checks plus the capability gate. It accepts an already verified capability proof and produces non-authorizing prepared evidence. The rehearsal entrypoint still unconditionally raises RCEC_ATOMIC_PERSISTENCE_NOT_AVAILABLE.
- [Native authorization verification](https://github.com/veritasfuji-japan/veritas_os/blob/8f432f2bbe020e0d66e7b7dfd87904a0e9d7e628/veritas_os/policy/native_bind_authorization.py) reconstructs signed issuance at the issuance verification clock. [Native current checks](https://github.com/veritasfuji-japan/veritas_os/blob/8f432f2bbe020e0d66e7b7dfd87904a0e9d7e628/veritas_os/policy/native_bind_authorization_consumption.py) separately check the authorization interval, fresh risk timestamps, exact native binding and approval status; the helper derives current governance by replacing the clock in supplied governance inputs. This is not a deployment-owned current-input loader.
- [Native governance verification](https://github.com/veritasfuji-japan/veritas_os/blob/8f432f2bbe020e0d66e7b7dfd87904a0e9d7e628/veritas_os/policy/live_adapter_bind_authorization_governance.py) calls the authority signature/revocation and human receipt signature/context validators. The visible governance input contract does not expose a separate current human-approval revocation checker; do not infer an independent withdrawal service from signature or expiry validation. Current withdrawal/status policy and its source are a review prerequisite where required.
- [Capability verification](https://github.com/veritasfuji-japan/veritas_os/blob/8f432f2bbe020e0d66e7b7dfd87904a0e9d7e628/veritas_os/governance/reconciliation_capability_evidence.py) separates raw evidence verification and process-local proof sealing from current seal validation. Merely validating a previously sealed proof does not invoke the verifier again. Its proof hash binds verified_at; equality with the consumption-time proof hash is not the freshness criterion.
- [RCEC writer](https://github.com/veritasfuji-japan/veritas_os/blob/8f432f2bbe020e0d66e7b7dfd87904a0e9d7e628/veritas_os/policy/rcec_postgres_writer.py) and [reader](https://github.com/veritasfuji-japan/veritas_os/blob/8f432f2bbe020e0d66e7b7dfd87904a0e9d7e628/veritas_os/policy/rcec_postgres_reader.py) remain disconnected storage primitives. The reader compares a row against an independently expected historical body, not a current authorization or native proof. #2738–#2740 exercise bounded storage behavior with synthetic history; they do not establish native custody, a current-input loader, or a runtime no-retry guarantee.
- [Existing Sandbox pre-effect path](https://github.com/veritasfuji-japan/veritas_os/blob/8f432f2bbe020e0d66e7b7dfd87904a0e9d7e628/veritas_os/policy/sandbox_pre_effect.py) reconstructs v1 consumption, creates an ownership claim, and then rechecks current governance using trusted clock samples, a current-input loader, and a conservative time horizon. This is a useful reference for clock discipline, not a v2 enforcement path. Do not change its ordering or claim it has enrolled RCEC.

### 11.2 Required inputs, separate time domains and trust

An enrolled route is prohibited until deployment-owned custody and loaders are implemented and independently reviewed. Expected historical body MUST originate outside the presented DB row and request; reconstruct it from independently retained, verified issuance and consumption-time inputs with their original verification clocks and authenticated custody. If history is not reconstructible, refuse. A signed issuance artifact alone does not contain all consumption-time RCEC fields. Neither a copied record nor a hash supplied together with that record is independent history.

The current-input boundary MUST independently load: route/operation identity; profile and independently held current digest/epoch pins; current policy/trust roots and authority revocation state; current human approval artifacts/status and withdrawal source where applicable; fresh native risk and source inputs; exact target and credential-scope identifiers (not credential material); raw admissible capability evidence and deployment-owned verifier; trusted clock with uncertainty and monotonic readings. Missing, ambiguous, stale, failed or unknown source status is refusal. No request-selected verifier, policy, clock, credential, boolean success flag or optional fallback. Separate historical reconstruction inputs from present-day trust and governance inputs; do not replace the historical timestamp with the current one or reuse stale status as current.

Maintain three distinct time domains: issuance verification time, historical evidence verification/consumption times, and fresh pre-effect verification time. Check canonical aware UTC, ordered history, authorization/profile/evidence validity and trusted clock monotonicity. For initial implementation, define an explicitly bounded clock uncertainty and recheck horizon with independent samples; prove the window remains valid across the check, including I/O and verifier delay. Reuse existing sandbox time discipline only after reviewing its applicability; a sampled clock does not eliminate cross-system races.

### 11.3 Non-authorizing validation sequence

1. Confirm deployment enrollment, independently selected policy/profile pins and trusted historical reconstruction prerequisites. Verify signed native issuance at its historical clock. Read strict v2 durable history using the existing reader; reject missing, legacy, altered, swapped, ambiguous or unavailable record. Never repair, upgrade, consume or reconstruct ownership from readback.
2. Load current context from the trusted boundary, not the historical row. Verify native authorization window and issuer trust under the separately established current policy, then fresh source/context, authority signature and current revocation, current human approval/required withdrawal status, and risk through existing native validators. Require both fresh risk timestamps at the current sample, consistent approval requirement, and the exact signed action/intent/bind context. Do not assume the old issuance governance object is a current snapshot.
3. Select the current required profile with independent epoch and pin; compare its canonical identity, route, effect boundary, policy digest, required flag, endpoint, configuration, credential reference/scope, authorization/intent/idempotency and capability identities with verified history. No coordinated profile/pin substitution or silent epoch/target/evidence upgrade. Current revocation/denial is never waived by history.
4. Reacquire the same admissible raw capability artifact, validate its canonical shape, call the configured verifier again to generate a new process-local proof at the fresh clock, and apply the required-capability validator under current trust policy and exact target/configuration. Require identity, digest, class, verifier/policy/trust anchors and validity continuity. Reject old sealed proof as sole input and serialized proof as authority. Require fresh proof time to match the check sample. Historical proof hash remains unchanged; a new proof hash may differ, and must not replace the historical value. Verifier rejection, absence or exception fails closed.
5. Distinguish stable lineage from time-dependent observations. Stable policy, authorization, action, target, context and capability anchors MUST match. Current runtime risk, authority/human verification proof and runtime result digests are separate observations and may change with time. A changed digest alone is neither proof of unsafe semantic drift nor permission to continue. Require current native checks and independently defined risk/approval semantics to pass, and reject semantic drift affecting the approved action, scope, policy, required controls or approval. Until the semantic comparison contract is reviewed, ambiguous differences fail closed; never implement unconditional acceptance of changed digests or blanket equality of timestamp-bearing hashes as the final solution.
6. Capture a non-authorizing observation that binds historical consumption ID/hash and commitment hash to fresh verification time, current proof and governance/risk digests, current stable context, clock bounds and source/policy identities. Exact observation schema is a subsequent review gate. No secret material, executable permit, reusable seal, ownership, credential access, write, dispatch or retry grant. Successful rehearsal MUST terminate at an explicit hold. Current checks must be repeated at the actual effect boundary in later stages; do not use the observation as a cached pass.

Contain all failures without exposing provider/driver exceptions or raw sensitive artifacts. Preserve consumed state; no automatic retry or compensating deletion. An unknown write acknowledgement never grants ownership even when historical readback succeeds. Do not add a live runtime caller in 06A or 06B.

### 11.4 Delivery split and acceptance

| Stage | Scope | Acceptance boundary |
| --- | --- | --- |
| 06A | This source-grounded design, input/trust separation and negative matrix | Specification only; no new behavior |
| 06B | Isolated comparison/rehearsal over verified historical and current inputs | Strict model/lineage comparison, genuine verifier invocation and explicit unconditional hold; tests must separate genuine seams from fixtures |
| 06C | Reviewed custody/current-loader and bounded time-window rehearsal | Independent provenance of inputs, actual native validators, refusal on unavailable/rollback/changed status, fresh observations; no ownership/credential/dispatch |
| 06D | Integration readiness review and source-bound route inventory | Resolve applicable 03E reachability, direct SQL/legacy reader and all-effect entrypoint coverage; no live enrollment; final effect checks and permit/outcome integration remain 07–08 |

Minimum matrix (proposed, not executed by 06A):

| ID | Stimulus | Required observation |
| --- | --- | --- |
| 06-P01/P02 | Both authoritative capability classes, same verified history, new valid verification | New time-bound observation only; historical hash unchanged; explicit hold |
| 06-N01 | Missing/legacy/malformed/swapped v2 row or non-independent expected history | Refuse, no write/ownership |
| 06-N02 | Missing profile, optional downgrade, independently pinned epoch/profile/policy drift | Refuse |
| 06-N03 | Intent/route/effect boundary/target/configuration/credential scope mismatch | Refuse |
| 06-N04 | Expired/not-yet-valid authorization, evidence, profile or approval; clock rollback or overrun | Refuse |
| 06-N05 | Revoked authority, unavailable revocation status or current trust mismatch | Refuse |
| 06-N06 | Required human approval missing, invalid, context mismatch, withdrawn or current withdrawal status unavailable where required | Refuse |
| 06-N07 | Risk stale, denied, altered approval requirement or unclassified semantic drift | Refuse |
| 06-N08 | Only historical seal, serialized proof, absent raw evidence, verifier rejected/failed/unavailable | Refuse |
| 06-N09 | Replaced raw evidence, different capability, verifier or verifier policy/trust anchors | Refuse |
| 06-N10 | DB/loader/clock/verifier exception, timeout or cancellation | Stop; no ownership, credential or effect; no retry |
| 06-N11 | Known consumed or unknown acknowledgement replay; fabricated observation as permit | No new authority or retry |
| 06-N12 | Change after successful rehearsal, before the eventual last controlled boundary | Future effect-boundary check must refuse; not established by rehearsal |
| 06-N13 | Legacy/direct alternate route or SQL path bypass attempt | Future route proof; no enrollment until addressed |

Require exact-source unit/integration evidence, negative controls, native and BCBR regression, and measured zero write/ownership/credential/dispatch counters where applicable; do not replace independent operational validation with mock results. The 06A proposal makes no new safety or availability claim. RCEC-03E, 07–10, dependency audit failures, historical CAGE evidence and independent review remain open.


## 12. RCEC-06C — proposed custody, current-input and clock implementation gates

Review baseline: [5d7c75ef457c03896846bca7bbf0796905ecfb2d](https://github.com/veritasfuji-japan/veritas_os/commit/5d7c75ef457c03896846bca7bbf0796905ecfb2d), following #2742. **DESIGN ONLY / HOLD / NO ENROLLMENT.** This refinement neither authorizes operation nor changes the 06B refusal boundary.

### 12.1 Source findings and reuse limits

- [06B rehearsal](https://github.com/veritasfuji-japan/veritas_os/blob/5d7c75ef457c03896846bca7bbf0796905ecfb2d/veritas_os/policy/required_control_pre_effect.py) checks independently supplied historical fields, calls a fresh capability verifier and invokes native preparation. It accepts caller-supplied clock and historical/current inputs, does not read PostgreSQL, and always raises. Its changed governance hashes are diagnostic; no semantic continuity is established.
- [RCEC reader](https://github.com/veritasfuji-japan/veritas_os/blob/5d7c75ef457c03896846bca7bbf0796905ecfb2d/veritas_os/policy/rcec_postgres_reader.py) requires an independently expected body before reading the row. The database cannot be the sole source of both expectation and observation.
- [Native issuance](https://github.com/veritasfuji-japan/veritas_os/blob/5d7c75ef457c03896846bca7bbf0796905ecfb2d/veritas_os/policy/native_bind_authorization.py) reconstructs the signed artifact including issuance risk and governance proof digests. This does not recover consumption-time proof inputs or the historical result of a mutable revocation service. [Current native checks](https://github.com/veritasfuji-japan/veritas_os/blob/5d7c75ef457c03896846bca7bbf0796905ecfb2d/veritas_os/policy/native_bind_authorization_consumption.py) reuse the supplied governance object with a new clock; they do not independently acquire current policy, signer trust or receipt status.
- [Issuer anchor](https://github.com/veritasfuji-japan/veritas_os/blob/5d7c75ef457c03896846bca7bbf0796905ecfb2d/veritas_os/policy/native_issuer_trust_anchor.py) commits the supported concrete Ed25519 authorization-issuer verifier and signer policies and derives key fingerprints. Its pin is not self-authenticating and does not cover the authorizer or other governance trust roots. [Epoch store](https://github.com/veritasfuji-japan/veritas_os/blob/5d7c75ef457c03896846bca7bbf0796905ecfb2d/veritas_os/policy/native_issuer_trust_epoch_store.py) implements history checks and shared fencing; [Keycloak current epoch](https://github.com/veritasfuji-japan/veritas_os/blob/5d7c75ef457c03896846bca7bbf0796905ecfb2d/veritas_os/policy/keycloak_current_issuer_epoch.py) has an explicit no-root optional branch. Do not inherit that branch or equate policy_epoch with issuer epoch. A read-only observation is not an atomic provider-side revocation fence.
- [Governance inputs](https://github.com/veritasfuji-japan/veritas_os/blob/5d7c75ef457c03896846bca7bbf0796905ecfb2d/veritas_os/policy/live_adapter_bind_authorization_contracts.py) provide an authority revocation checker and human approval signature/policy fields, not an independently authenticated human withdrawal status source. The [IAM withdrawal-named test](https://github.com/veritasfuji-japan/veritas_os/blob/5d7c75ef457c03896846bca7bbf0796905ecfb2d/veritas_os/tests/test_iam_native_approved_target_e2e_v1.py) removes the approval artifact; it is not evidence of a live withdrawal registry. Do not treat receipt validity or signer status alone as receipt-level non-withdrawal.
- [Sandbox clock discipline](https://github.com/veritasfuji-japan/veritas_os/blob/5d7c75ef457c03896846bca7bbf0796905ecfb2d/veritas_os/policy/sandbox_pre_effect.py) uses wall/monotonic samples, health age, uncertainty and a conservative completion horizon. Its thresholds are a reference, not proof of UTC truth or suitability for RCEC database/loader latency.
- [Risk packet](https://github.com/veritasfuji-japan/veritas_os/blob/5d7c75ef457c03896846bca7bbf0796905ecfb2d/veritas_os/policy/promotion_requirement_runtime_risk.py) reconstructs against independent expected review/source and enforces PASS. [Risk evaluator](https://github.com/veritasfuji-japan/veritas_os/blob/5d7c75ef457c03896846bca7bbf0796905ecfb2d/veritas_os/policy/canonical_promotion_live_adapter_dry_run_runtime_risk_review.py) explicitly does not authenticate external evidence. PASS and a matching fingerprint alone cannot establish independent source custody or cross-time semantic equivalence.

### 12.2 Historical custody versus current observation

Use two logically independent inputs, plus durable readback; never construct the expected body from the read row. A historical custodian must retain the original signed native artifact, independently expected source/contract and verifier policy snapshots, authenticated historical authority/approval/revocation observations, consumption-time risk/source and capability verification inputs/results, exact verification and consumption timestamps, and canonical body/record identities. A manifest may bind the canonical artifacts to source identities, custody version, authorization identity and hashes; authentication, trust-root management, storage access and rollback resistance are review gates, not properties of a hash. A mutable live status endpoint asked to report an old timestamp is not automatically an authenticated historical observation. Missing historical material, unverifiable provenance or disagreement with independently expected history blocks. Do not serialize a process-local proof seal as authority. No new writer or native-consumption integration is authorized in this stage.

The current loader must be deployment-configured and receive the verified operation identity and trusted sample, not a request-selected policy or record. Its independently sourced route/profile pins, signed governance artifacts, current trust and status, risk review and raw capability evidence must be attributable and bound to the same operation. Keep issuance governance/trust inputs and current governance/trust inputs distinct. Reconstruct issuance at the historical clock; use separately current inputs for the native current verification seam and exact signed-artifact identity. Independently validate current authorization issuer trust (concrete verifier and independently pinned active keyed epoch/root plus authenticated history/checkpoint where required); also check current authorizer and governance policy/trust rather than implying the issuer anchor covers them. Any root/pin/epoch/key set absence, revocation, mismatch, unavailable history or unreviewed rotation blocks the initial profile. Existing epoch store usage needs explicit custody, read/fence and privilege review before connection. The current sample is not a permission to enroll.

For mandatory human approval, require a receipt-specific authenticated current status from an independently configured source, bound to receipt identity, signed-artifact digest, authorization/intent/context, status policy/source identity and freshness interval. Reject withdrawal, missing/unknown/stale status, inconsistent binding, unavailable source and failure. No bare boolean or omission defaults to non-withdrawn. For NOT_REQUIRED, independently verify the current action contract and risk requirement, match historical status, and reject unexpected approval artifacts. Define the signed status or authenticated registry contract before implementing the adapter; an independent status service is not demonstrated by fixtures. Preserve all earlier native signature, scope, role, expiry and context checks.

### 12.3 Bounded clock and semantic drift

Proposed isolated timing primitive: trusted clock sample consists of aware UTC wall time, monotonic elapsed-time coordinate, health observation time and bounded uncertainty. Reject non-finite, negative, boolean, naive or malformed values; reject future/stale health, rollback, unbounded uncertainty, and disagreement between elapsed wall and monotonic time beyond a reviewed tolerance. For initial synthetic tests use explicit conservative limits (health age at most 30 s, uncertainty at most 1 s, one bounded current-check segment at most 1 s, elapsed disagreement at most 1 s); these are proposal values borrowed/adapted from Sandbox, not a calibrated deployment SLA. The full operation must have its own bounded budget covering custody, DB reads and current checks; never restart the clock budget after a slow stage. Sample before any I/O, at current-input acquisition and after the last verification. Require ordered samples, valid health and conservative lower/upper bounds covering historical consumption ordering and all authorization/profile/approval/capability/status expiry windows. Fresh risk reviewed_at and recorded_at equal the acquisition sample; do not backdate risk to the lower uncertainty bound. Require native validation through the conservative upper horizon where its semantics permit it; do not widen signed validity or weaken native freshness rules to make the check pass. Reject if the necessary horizon proof is unavailable. A timeout or cancellation stops the rehearsal; it does not prove a synchronous verifier was interrupted or establish atomic remote freshness. No runtime authorization is returned.

For risk, reconstruct both historical and fresh packets with their independent inputs. Compare an explicit versioned semantic projection of exact intent/context, final recheck and contract bindings, expected/observed state fingerprints, signal, approval requirement, reviewer/source policy and result/reason fields. Review and classify every field, including evidence references, review identity, validity and TTL: only authenticated, semantically equivalent temporal changes may be classified as such; new evidence identity/reviewer or changed validity requires its own reviewed rule. Never omit arbitrary fields or simply accept any fresh PASS. Preserve exact original hashes and record the fresh hashes separately. Authority/human proof digest changes require independently verified identity/scope/status/policy continuity; no equality bypass for a changed proof. Until the full projection and negative tests are reviewed, the existing 06B unresolved-drift HOLD is retained.

### 12.4 Implementation sequence and minimum evidence

| Gate | Bounded work | Required limit |
| --- | --- | --- |
| 06C1 | Isolated clock/sample and interval validation with boundary and elapsed-disagreement tests | No loader, store, native execution or claim of clock authenticity |
| 06C2 | Historical custody contract and read-only RCEC reader rehearsal with independently supplied history | Authenticated provenance design first; fixtures and actual DB reads distinguished; no write/retry/ownership |
| 06C3 | Separate historical/current native inputs, mandatory issuer epoch and authority/approval status contracts | No optional trust downgrade; refuse unresolved withdrawal or independent status; test fixtures not independent production sources |
| 06C4 | Explicit risk/governance semantic projection and full bounded revalidation rehearsal | Current verifier invocation, full time budget, explicit HOLD even on complete match; no live enrollment |

These gates are proposed sequencing, not a claim that all can be completed without external trust-source decisions. At each gate capture source identity, precise execution command, expected/observed result and refusal reason; distinguish test-owned providers from independently operated providers. Test valid both capability classes, missing history/forged or swapped custody, self-derived pin/history, database absence/outage, historical status substitution, fresh issuer revocation or rotation, key-set mismatch, human withdrawal/missing/unknown status, stale or denied risk, semantic drift despite new valid hash, exact expiry and uncertainty edges, wall/monotonic rollback and divergence, elapsed budget exhaustion (including I/O), loader/verifier exception/cancellation, and source change after check. Record zero unintended writes, ownership, credential resolution and dispatch where measurable. Preserve 06B's unconditional hold and 03C's no-write stop; no production enablement or joint execution. A bounded revalidation observation is not a fence, permit or guarantee of future state. 06D and 07–08 must address reachable paths and last-boundary enforcement.


## 13. RCEC-06C2 — independent historical custody and readback (proposed)

Review baseline: [3a8627785ed442f1691f33a54ddbf8ff776ab339](https://github.com/veritasfuji-japan/veritas_os/commit/3a8627785ed442f1691f33a54ddbf8ff776ab339), following #2744. **DESIGN ONLY / HOLD / NO ENROLLMENT.** Preserve the existing RCEC body, commitment, v2 record and strict reader without weakening their checks.

### 13.1 Reuse and limits

- [ETR-06F custody](https://github.com/veritasfuji-japan/veritas_os/blob/3a8627785ed442f1691f33a54ddbf8ff776ab339/scripts/validation/issuer_checkpoint_custody.py) demonstrates a domain-separated signed object, externally provisioned Ed25519 public key and exact object digest, with content-addressed no-overwrite publication in a trusted directory. [ETR-06G head](https://github.com/veritasfuji-japan/veritas_os/blob/3a8627785ed442f1691f33a54ddbf8ff776ab339/scripts/validation/issuer_checkpoint_head.py) additionally checks independently pinned sequence/head and freshness. Their signed schemas refer to issuer histories, not RCEC. Reuse design patterns, not issuer checkpoint signatures or validation claims.
- [Audit signed custody](https://github.com/veritasfuji-japan/veritas_os/blob/3a8627785ed442f1691f33a54ddbf8ff776ab339/scripts/validation/audit_checkpoint_signed_custody_v0_1.py) checks an externally pinned key and receipt before consulting the audit registry. Its signature authenticates a statement, not event provenance. [Cross-VM report](https://github.com/veritasfuji-japan/veritas_os/blob/3a8627785ed442f1691f33a54ddbf8ff776ab339/docs/en/validation/audit-cross-vm-custody-rehearsal-v0-1-results.md) describes operator-observed synthetic history checks on two VMs sharing a Mac and administrative environment; it is not independent administration, actual custody rollback proof or evidence of RCEC integration.
- [RCEC reader](https://github.com/veritasfuji-japan/veritas_os/blob/3a8627785ed442f1691f33a54ddbf8ff776ab339/veritas_os/policy/rcec_postgres_reader.py) rebuilds a canonical expected v2 record before querying by authorization identity, checks indexed columns and JSON text (including duplicate keys), and compares the full record. It cannot authenticate the expected body or prove the original transaction was acknowledged.
- [Preparation](https://github.com/veritasfuji-japan/veritas_os/blob/3a8627785ed442f1691f33a54ddbf8ff776ab339/veritas_os/policy/required_control_preconsumption.py) derives the required-control fields but produces no consumption claim. Historical capability verification proof uses a process-local seal; serialized fields are historical evidence only. Neither a stored proof nor an independently signed body restores a live seal.

### 13.2 Proposed minimum independently pinned custody object

Keep RCEC body and record schemas unchanged. Add only a distinct historical custody envelope in a future isolated implementation, with an explicit version/domain (proposed `veritas.rcec-historical-custody/v1`), deployment identity, custodian key fingerprint, operation identity (authorization ID/hash, intent ID/hash, bind context and idempotency key), historical body, exact commitment and consumption record IDs/hashes (computed from that body), and a closed manifest of raw evidence objects. Include capture-stage identity, source revision and schema versions, historical issuance/verification/consumption and custody publication times, and an explicit historical-only scope. Publication time is an attested claim, not independently trusted time. No status that confers execution, commit acknowledgement, non-revocation, current validity or retry permission is permitted. Define precise field types, mandatory roles and canonical encoding in the candidate before implementation.

The manifest must bind each role to exact raw byte length and SHA-256, media/schema version and independently expected source identity. At minimum preserve: original native signed authorization and issuance source/contract/trust inputs; consumption-time current source/risk review and policy/profile pins; authority artifact, signature verification policy and authenticated historical revocation observation; approval artifact and verification policy when required; capability raw evidence, verifier/policy/trust inputs and original verification result/material digest; consumed-at observation and original complete historical body. Mandatory absence is explicit and reviewed (for example approval not required), not inferred from missing files. No secrets, private keys, credential material or production data in Git or fixture exports. Evidence references alone are not sufficient if their resolved original bytes are unavailable. No arbitrary executable objects, serialized verifiers or proof seals are restored.

Use the repository canonical JSON convention for this closed envelope, domain-separated Ed25519 signature, exact byte digest over the full canonical envelope, and independent pin including deployment, expected authorization ID/hash, expected envelope SHA-256 and custodian public key. A digest of parsed canonical content and a raw file digest are distinct commitments; label them explicitly. Require strict UTF-8, exact fields/types, canonical representation, no duplicate keys, NaN/Infinity, unknown roles or ambiguous aliases; bound size, object count and total bytes before allocation/decoding. Content addresses identify evidence, not path names provided by candidates. Verify every object hash/size and role binding before using it; snapshot immutable input bytes before awaiting I/O. No auto-latest, TOFU, self-derived pin, embedded-key fallback or accepting any otherwise valid signature. Independently trusted key policy and pin provisioning are outside the candidate envelope. The custodian signing role must be separate from DB write, native authorization issuance and other governance signing roles; key inequality alone is not proof of independent administration. No production custody signing endpoint or private key handling in runtime code.

### 13.3 Evidence distinctions and read-only rehearsal

A pinned, signed envelope authenticates the custodian statement, not the correctness of native verification or the fact that the statement was captured before database modification. For 06C2B, distinguish **authenticated historical body comparison** from **historical native reconstruction**. The former validates the envelope/manifest and reconstructs the existing v2 encoding from authenticated body fields. The latter requires verifying/reconstructing original issuance and consumption-time inputs using retained authenticated historical status, risk and capability verification observations; this is not obtained by parsing a signed body or calling a current revocation service with an old timestamp. No fabricated historical signatures, backdated live checks, or recreation of process-local seals. If historical evidence is unavailable or a verifier's original result is not independently reproducible, mark the reconstruction unresolved and HOLD. The initial fixture may demonstrate authenticated body comparison without claiming native reconstruction; a manifest digest match alone is not completeness or semantic verification. Require native reconstruction or an explicitly reviewed authenticated historical verification contract before 06C4 readiness.

Proposed 06C2C sequence: obtain the exact externally selected custody pin and expected operation identity; load bounded immutable envelope/evidence bytes from the independent source; verify scope, canonical bytes, signature, digest and required roles; establish expected body independently of DB and reconstruct the existing canonical record; invoke the unmodified strict RCEC reader only with that expected body; compare the entire result and preserve historical hashes. On any failure or cancellation, no fallback, repair, retry, ownership or credential access. A valid readback is a historical observation only and always stops at an explicit HOLD. No promotion of an unknown write acknowledgement even when readback matches. Separate source and DB errors with sanitized refusal reasons. No caller-supplied record or expected-body override from the request. No readback-driven signing or publication: obtaining a valid signature over a DB-exported substituted row is not independent historical verification.

An external exact pin rejects replacement even by a valid custodian signature over another envelope; it cannot detect a stale pin when the trusted pin source itself rolls back, nor collusion or pre-capture corruption. Initial test scope is one immutable exact per-operation pin, not a global append-only history or latest-head protocol. Conflicting versions for the same authorization require a separate authenticated supersession/rollback contract; do not pick a winner from DB or candidate contents. Independent custody service, pin protection/rotation, original capture timing, completeness, access control, retention and administrative independence must be established before live enrollment. ETR/Audit remote custody is a possible reference for deployment, not a claim of reuse without review.

### 13.4 Delivery gates and negative controls

| Gate | Bounded work | Evidence limit |
| --- | --- | --- |
| 06C2A | This design and source review | No code, new signer, storage or runtime changes |
| 06C2B | Strict pinned envelope and bounded manifest verification with deterministic synthetic fixtures | Authenticated body comparison only unless native reconstruction is separately established; test keys are not independent custody |
| 06C2C | Read-only isolated rehearsal using existing strict reader; real PostgreSQL positive and adverse cases | Always HOLD; no runtime enrollment, new writer, effect or proof of commit acknowledgement |
| 06C2D | Historical native reconstruction/capture and independent custody feasibility review | Document unresolved source, historical observation and pin independence gaps; no manufactured retrospective proof |

Minimum tests: exact both capability classes and approval-required/not-required cases; wrong deployment/operation/key/pin, tampered signature with separately matching digest pin, same-key correctly re-signed substituted envelope with original exact pin, malformed/duplicate/noncanonical/oversized objects, missing or altered mandatory evidence role, swapped object and incompatible source, forged/stale historical status or unavailable original verifier material (refuse reconstruction), DB missing/legacy/corrupt/coordinated rehash and indexed-field mismatch, DB unavailable, source unavailable/cancellation, old pin versus externally expected new pin, unknown commit acknowledgement with matching row (still HOLD), and no writes/ownership/credential/dispatch. Report fixture-only checks separately from actual database tests; tests must demonstrate direct signature rejection independently from early digest/pin rejection. Preserve first failures and exact source/tested tree evidence. Full-operation clock ownership and elapsed I/O budget are 06C4 integration requirements, not established by merely passing timestamps into the 06C1 arithmetic helper.
