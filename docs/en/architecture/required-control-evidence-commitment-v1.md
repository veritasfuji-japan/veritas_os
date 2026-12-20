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
