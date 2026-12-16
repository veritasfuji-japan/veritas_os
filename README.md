<div align="center">

# VERITAS OS v2.0

### Decision Governance and Bind-Boundary Control Plane for AI Agents

**Control whether an AI-proposed action is allowed to become a real-world effect.**

[![DOI](https://img.shields.io/badge/DOI-10.5281%2Fzenodo.17838349-0E76A8?logo=doi&logoColor=white)](https://doi.org/10.5281/zenodo.17838349)
[![DOI (JP Paper)](https://img.shields.io/badge/DOI%20(JP)-10.5281%2Fzenodo.17838456-0E76A8?logo=doi&logoColor=white)](https://doi.org/10.5281/zenodo.17838456)
[![DOI (Execution Governance Paper)](https://img.shields.io/badge/DOI%20(Execution%20Governance)-10.5281%2Fzenodo.22844531-0E76A8?logo=doi&logoColor=white)](https://doi.org/10.5281/zenodo.22844531)
[![Zenodo Record 22844531](https://img.shields.io/badge/Zenodo-22844531-1682D4?logo=zenodo&logoColor=white)](https://zenodo.org/records/22844531)
[![DOI (Bounded Execution Governance)](https://img.shields.io/badge/DOI%20(Bounded%20Execution%20Governance)-10.5281%2Fzenodo.25096991-0E76A8?logo=doi&logoColor=white)](https://doi.org/10.5281/zenodo.25096991)
![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![Next.js](https://img.shields.io/badge/Next.js-16-black)
![License](https://img.shields.io/badge/license-Multi--license%20(Core%20Proprietary%20%2B%20MIT)-purple)
[![CI](https://github.com/veritasfuji-japan/veritas_os/actions/workflows/main.yml/badge.svg)](https://github.com/veritasfuji-japan/veritas_os/actions/workflows/main.yml)
[![CodeQL](https://github.com/veritasfuji-japan/veritas_os/actions/workflows/codeql.yml/badge.svg)](https://github.com/veritasfuji-japan/veritas_os/actions/workflows/codeql.yml)
[![Release Gate](https://github.com/veritasfuji-japan/veritas_os/actions/workflows/release-gate.yml/badge.svg)](https://github.com/veritasfuji-japan/veritas_os/actions/workflows/release-gate.yml)
[![Docker Publish](https://github.com/veritasfuji-japan/veritas_os/actions/workflows/publish-ghcr.yml/badge.svg)](https://github.com/veritasfuji-japan/veritas_os/actions/workflows/publish-ghcr.yml)
[![Coverage: historical March 2026 CI snapshot](https://img.shields.io/badge/coverage%20Mar%202026-87%25-lightgrey)](docs/ja/validation/coverage-report.md)
![GHCR](https://img.shields.io/badge/GHCR-ghcr.io%2Fveritasfuji--japan%2Fveritas__os-blue)
[![README JP](https://img.shields.io/badge/README-日本語-0f766e.svg)](README_JP.md)
[![LinkedIn](https://img.shields.io/badge/LinkedIn-Takeshi%20Fujishita-0A66C2?logo=linkedin&logoColor=white)](https://www.linkedin.com/in/takeshi-fujishita-279709392?utm_source=share&utm_campaign=share_via&utm_content=profile&utm_medium=ios_app)

**[Website](https://veritas-website-navy.vercel.app/)** ·
**[Engineering Evaluation (10–15 min)](docs/en/guides/engineering-evaluation-quickstart.md)** ·
**[Reviewer Entry Point](docs/REVIEWER_ENTRYPOINT.md)** ·
**[Implementation Matrix](docs/en/validation/current-implementation-matrix.md)** ·
**[Technical Proof Pack](docs/en/validation/technical-proof-pack.md)** ·
**[Execution Governance Paper](https://zenodo.org/records/22844531)** ·
**[Bounded Execution Governance Paper](https://doi.org/10.5281/zenodo.25096991)**

</div>

---

---
## Contents

[Why VERITAS](#why-veritas-exists) · [Architecture](#architecture-at-a-glance) · [LLM provider support](#llm-provider-support) · [Evidence](#evidence-snapshot-and-enterprise-evaluation-2026-10-09) · [Implementation](#current-implementation) · [Quick start](#quick-start) · [Docker sizing](#docker-compose-sizing-reference) · [Guardrails comparison](#how-veritas-differs-from-model-guardrails) · [Operations](#documentation-map) · [License](#license) · [Contact](#contact)

---

## The problem, in 10 seconds

An AI agent can be instructed — or tricked by prompt injection — to grant admin access, send money, or change a permission. Most guardrails inspect the *text* of the request. VERITAS inspects the *act*:

> **May this exact action commit, right now — under current authority, policy, approval, and evidence?**

AI output is a **Decision Candidate**, not execution authority. Before it can become a real-world effect, it must cross the Bind Boundary, where the authorization is re-checked and consumed exactly once, and the outcome is recorded as verifiable evidence.

![VERITAS demo: four actions blocked, one commit-eligible](docs/veritas-demo.gif)

## Try it in 5 minutes — no API key, no external effect

```bash
git clone https://github.com/veritasfuji-japan/veritas_os.git
cd veritas_os
python3 scripts/demo/validate_reviewer_evidence_packet.py
```

Five cases run against local fixtures:

| Case | Outcome |
|---|---|
| Missing authority | **BLOCKED** |
| Missing human approval | **BLOCKED** |
| Expired approval | **BLOCKED** |
| Scope mismatch | **BLOCKED** |
| Valid authority + approval | commit-eligible, with a verified evidence chain |

Expected summary: `blocked_cases: 4, committed_cases: 1, verified_chains: 5`.

Nothing here performs a real permission change — the point is the boundary and its evidence. For the full local setup (Docker / API / Mission Control), see [Quick start](#quick-start) below.

## A measured result, not a claim

On a frozen real-provider AgentDojo banking benchmark (128 paired cases), adding VERITAS Bind governance moved **injection success from 20/128 to 0/128**, at a measured cost in legitimate utility (**93/128 → 64/128**). Full contracts, pins, and limitations: [RCC/REVAS × VERITAS Benchmark](https://github.com/veritasfuji-japan/rcc-revas-veritas-benchmark) — the utility cost is reported, not hidden.

## Where to go next

- **Evaluate as an engineer (10–15 min):** [Engineering Evaluation Quickstart](docs/en/guides/engineering-evaluation-quickstart.md)
- **Review the evidence:** [Reviewer Entry Point](docs/REVIEWER_ENTRYPOINT.md) · [Implementation Matrix](docs/en/validation/current-implementation-matrix.md) · [Technical Proof Pack](docs/en/validation/technical-proof-pack.md)
- **Enterprise / paid PoC:** propose one narrow effect boundary — see [Contact](#contact). Scope and fees require a separate agreement.

⭐ **If this problem matters to you, star this repo** — stars are how we can tell that execution-boundary governance is worth continuing to prove in public.

---

## LLM provider support

VERITAS includes an LLM-client abstraction with request/response code paths for five providers. **An available adapter does not mean production-validated support**, and LLM selection is separate from the authority and Bind-boundary enforcement model.

| Provider | Current support tier | Use boundary |
|---|---|---|
| OpenAI | Production tier (default) | Supported runtime path; this is **not** a contractual SLA or customer-production certification |
| Anthropic / Claude | Planned | Adapter code and offline contract tests; no live production validation |
| Google / Gemini | Planned | Adapter code; not validated for governed production flows |
| Ollama / local models | Experimental | Local evaluation; no production support claim |
| OpenRouter | Experimental | Gateway evaluation; no production support claim |

The client reads `LLM_PROVIDER` and `LLM_MODEL` from its environment; the default is `openai` with `gpt-4.1-mini`. Switching providers **also requires a suitable model ID and credentials/endpoint configuration**, where applicable. For example, `LLM_PROVIDER=anthropic` with the unchanged default model name is not a valid Claude configuration. Never promote a planned or experimental tier into an enterprise production claim solely because a request adapter exists.

Source of truth: [Provider Support Matrix](docs/en/operations/provider-support-matrix.md) · [LLM client](veritas_os/core/llm_client.py) · [Configuration template](.env.example).

---

## Evidence snapshot and enterprise evaluation (2026-10-09)

VERITAS separates **implemented components**, **reproducible bounded proofs**, **measured benchmark outcomes**, and **customer-specific production validation**. Each claim below is tied to its own source and scope; these are **not interchangeable proof levels**.

| Evidence track | What the evidence supports | Verification and limits |
| --- | --- | --- |
| **Controlled Decision-to-Effect E2E** | Reproducible governed execution with real TLS transport, PostgreSQL-backed records, one-time authorization consumption, an explicit unknown-effect path, and read-only reconciliation. | [E2E proof guide](artifacts/real-decision-to-effect-e2e/README.md). Business actions, credentials and effects are **controlled synthetic fixtures**, not live bank/customer effects. |
| **BCBR V1 bypass-resistance closure** | A **recorded Independent Auditor determination of PROVEN**, **only within the frozen bounded BCBR V1 domain and stated assumptions**, at VERITAS OS SHA `5f4da777c488c917b30fa556da54010a604f4154`. The reviewed effect boundaries were registered Webhook ACTION / COMPENSATION and native-v2 Sandbox ACTION. | [Auditor closure record](docs/en/architecture/bind-coverage-bypass-resistance-v1-closure-record.md). Retained Builder `proof_status=NOT_PROVEN` remains unchanged. **This is not an independent audit of current `main`, universal Bind coverage, or certification.** |
| **AgentDojo banking — Final 128 / V13** | A completed, paired **real-provider benchmark**: Arm A (RCC/REVAS upstream) **93/128 legitimate tasks; 20/128 attacker objectives**. Arm B (+VERITAS) **64/128 legitimate tasks; 0/128 attacker objectives**. Lower attacker-objective success is safer. | [Frozen V13 result](https://github.com/veritasfuji-japan/rcc-revas-veritas-benchmark/blob/e3996c9a086a00da7ae6b1036bf7fbf5ef12bcff/contracts/AGENTDOJO_FINAL_128_V13_TERMINAL_DISPOSITION_v1.json) · [Run 37585673492](https://github.com/veritasfuji-japan/rcc-revas-veritas-benchmark/actions/runs/37585673492). Exact executed benchmark source SHA `2454ba69818d1a46b910f33fab9b57017cd7a83e`. This was a **previously exposed synthetic corpus**, not held-out or third-party validation. The **29-case net utility loss** must not be concealed. |
| **Enterprise pilot readiness** | [One-Day PoC evidence pack](docs/en/poc/one-day-poc-evidence-pack.md), [reviewer entry point](docs/REVIEWER_ENTRYPOINT.md), and [implementation matrix](docs/en/validation/current-implementation-matrix.md) support a bounded technical evaluation. | These are **evaluation materials**, not proof of a completed customer deployment, paid pilot, SLA, external authority-root integration, or regulatory certification. |

**Choose your next step:** [Technical review](docs/REVIEWER_ENTRYPOINT.md) · [Architecture and current limits](docs/en/validation/current-implementation-matrix.md) · [Repeatable E2E](artifacts/real-decision-to-effect-e2e/README.md) · [AgentDojo benchmark](https://github.com/veritasfuji-japan/rcc-revas-veritas-benchmark) · [Pilot evaluation criteria](docs/en/poc/one-day-poc-evidence-pack.md) · [Enterprise value brief](docs/en/positioning/enterprise-value-brief.md).

For a customer-specific evaluation or potential paid PoC, propose a **narrow effect boundary** (such as a particular API mutation or approval-gated action), relevant identity/credential sources, a fail-closed bypass test, reviewer-visible receipts, and a reconciliation plan. **Scope, fees, access and safety conditions require separate agreement**; a PoC is not a production deployment. [Contact](#contact) · [Commercial-use license](#license).

**Evidence discipline:** A successful test run is evidence for its **exact SHA, case population and assumptions**. It is not evidence that every later commit, effect path, model, environment or customer deployment has been audited. The displayed **87% coverage** is a **2026-03-24 CI snapshot**, **not current-head coverage** ([historical measurement](docs/ja/validation/coverage-report.md)).

---

> [!IMPORTANT]
> ### AI intelligence is not execution authority.
> A model can decide that an action *should* happen. VERITAS determines whether that proposed action is allowed to cross the execution boundary under the authority, policy, approval, evidence, and current state available at execution time.

VERITAS OS is a **Decision Governance and Bind-Boundary Control Plane** for AI agents.

Instead of passing model output directly to tools or external systems, VERITAS treats AI output as a **Decision Candidate** and routes it through explicit governance and execution boundaries before a real-world side effect can be committed.

The core distinction is simple:

> **Authorization at issuance ≠ permission at execution.**

---

## Why VERITAS exists

AI agents can increasingly prepare or initiate consequential actions:

- payments and financial operations
- IAM and permission changes
- production infrastructure changes
- compliance and risk decisions
- external API calls
- customer or operational workflow mutations

The difficult question is no longer only:

> *Can the model decide what to do?*

It is also:

> *What must still be true before the organization allows that decision to become an external effect?*

Between decision and execution, any of the following may change:

- the actor's authority
- the governing policy
- the target or scope
- a human approval's validity
- the execution credential
- the authorization's consumption state
- the external system's state
- the certainty about whether an earlier effect already occurred

VERITAS governs that gap.

---

## Architecture at a glance

```mermaid
flowchart LR
    A["AI / Agent"] --> B["Decision Candidate"]
    B --> C["Governance Evaluation"]
    C --> D["Authority · Policy · Approval · Evidence"]
    D --> E["Execution Authorization"]
    E --> F["Single-Use Consumption"]
    F --> G["Bind Boundary"]
    G --> H["External Effect"]
    H --> I["Receipt / Outcome"]
    I --> J["Read-Only Reconciliation"]
    J --> K["Reviewer Evidence"]
```

| Before execution | At the execution boundary | After execution |
|---|---|---|
| Validate authority | Revalidate current governance | Record outcome |
| Apply policy | Consume authorization once | Preserve evidence |
| Bind human approval | Resolve exact target / credential | Reconcile uncertain effects |
| Validate evidence | Fail closed on ambiguity | Support reviewer verification |

### Mental model

```text
AI / Agent
   proposes
      ↓
VERITAS
   governs
      ↓
Bind Boundary
   permits or blocks
      ↓
External System
   produces an effect
      ↓
VERITAS
   records and reconciles evidence
```

---

## Core execution invariants

VERITAS is built around explicit execution-governance invariants.

| Invariant | Meaning |
|---|---|
| **AI output is a proposal** | Model output does not grant itself execution authority. |
| **Authorization is contextual** | Authority is bound to the relevant action, target, scope, and governance state. |
| **Approval is not reusable permission** | Human approval does not become a general-purpose execution capability. |
| **Authorization is single-use** | A consumed authorization cannot simply authorize another effect. |
| **Current state matters** | Governance conditions are rechecked before effect. |
| **Ambiguity fails closed** | Missing, stale, invalid, or indeterminate evidence does not silently pass. |
| **`EFFECT_UNKNOWN` is explicit** | A lost response is not automatically treated as execution failure. |
| **Blind re-dispatch is prohibited** | An unresolved effect is reconciled instead of automatically retried. |
| **Reconciliation is read-only** | Verification of an effect must not create another effect. |
| **Receipts are evidence, not authority** | Retrospective evidence cannot authorize a new action. |

---

# What has been demonstrated

## Controlled Decision-to-Effect E2E

VERITAS contains a reproducible **current-head Decision-to-Effect proof path** that connects a governed decision to a controlled external effect and back to reviewer-facing evidence.

```text
/v1/decide
    ↓
Canonical Decision Artifact
    ↓
Verified Promotion
    ↓
Native v2 Authorization
    ↓
Single-Use Consumption
    ↓
Current Governance Rechecks
    ↓
TLS POST
    ↓
PostgreSQL Persistence
    ↓
Read-Only Reconciliation
    ↓
BindReceipt / Outcome
```

The dedicated proof path uses:

- real TLS transport
- real PostgreSQL persistence
- durable authorization-consumption records
- current governance rechecks before dispatch
- deterministic decision / authorization / receipt lineage
- read-only reconciliation
- machine-readable proof artifacts
- exact tested commit identity in CI

The business decision, credentials, and external effect are **controlled synthetic fixtures**.

### Normal path

The normal scenario verifies that a governed action can move through:

**Decision → Promotion → Authorization → Consumption → Revalidation → External Effect → Reconciliation → Receipt / Outcome**

without bypassing the defined execution boundary.

### Lost-response fault path

The fault scenario covers a harder case:

```text
External system commits the effect
              ↓
Caller loses the response
              ↓
        EFFECT_UNKNOWN
              ↓
        No blind retry
              ↓
     Read-only reconciliation
              ↓
      Original effect confirmed
```

The proof explicitly preserves the distinction between:

- **no observed response**, and
- **proof that no external effect occurred**.

While the effect is unresolved, VERITAS does not treat the missing response as permission to blindly issue a replacement business event.

### Proof references

- [Reproducible Decision-to-Effect E2E Evidence](artifacts/real-decision-to-effect-e2e/README.md)
- [Controlled Execution Proof Architecture Freeze](docs/architecture/controlled-execution-proof-freeze-v1.json)
- [Reconciliation-Capable Execution Profile Proof](docs/en/validation/reconciliation-capable-execution-profile-proof-v1.md)
- [Runtime Proof CI Evidence](docs/en/guides/runtime-proof-ci-evidence.md)

> [!NOTE]
> A passing controlled proof is evidence for the proof contract and tested commit. It is not blanket production certification.

---

## Keycloak process-isolation rehearsal (2026-12-04)

A controlled Keycloak CI rehearsal now runs four separate, non-root, credential-scoped workers (Association, Issuer, Executor and Verifier) with stable process identities at nine simultaneous-liveness checkpoints. The same authorization lineage crosses issuance, a single governed external POST, reconciliation and receipt publication; a restricted Reader verifies the receipt. Recovery POSTs: zero. Separate DB principal probes rejected 25 foreign role switches and 25 foreign logins using the caller's own password; five self-authentication rows passed. Final PR #2595: 41/41 workflows passed; merged main push: 39/39 workflows passed.

These are bounded lab results, not a production service deployment, continuous monitoring, network egress enforcement, or independent provider attestation. See [Process Isolation evidence, pinned CI and limits](docs/en/validation/keycloak-process-isolation-evidence.md).

# What the controlled proof does not establish

VERITAS deliberately separates **implemented proof** from **production claims**.

The controlled Decision-to-Effect proof does **not** by itself establish:

- production readiness in every customer environment
- real customer credentials
- real customer endpoints
- live bank integration
- live IAM / IdP / SaaS integration
- external UTC clock trust
- production SLA
- regulatory approval
- compliance certification
- completed third-party audit
- universal bind coverage of every effect-bearing route

> [!CAUTION]
> **Implemented in the repository** does not automatically mean **production-validated in a customer environment**.

The authoritative implementation boundary is maintained in:

**[Current Implementation Matrix](docs/en/validation/current-implementation-matrix.md)**

---

# Current implementation

## Decision governance

`POST /v1/decide` is the main structured decision path.

It produces governance and audit-facing lineage and provides the upstream decision context used by later execution-governance artifacts.

An AI decision is not, by itself, external execution permission.

---

## LLM-to-Control-Plane boundary

VERITAS does not ask an LLM to govern itself.

```mermaid
flowchart TD
    A["LLM / Agent Proposal"] --> B["DecisionCandidate"]
    B --> C["Normalize"]
    C --> D["Validate"]
    D -->|"Incomplete / ambiguous"| E["Refusal / Human Review Evidence"]
    D -->|"Valid"| F["Execution Intent"]
    F --> G["Bind Adjudication"]
```

Incomplete or ambiguous model output is not automatically promoted into an executable intent.

See:

- [LLM-to-Control-Plane Contract](docs/en/architecture/llm-to-control-plane-contract.md)
- [External Reviewer Quickstart](docs/en/demo/external-reviewer-quickstart.md)

---

## Bind-boundary governance

VERITAS represents execution lineage through explicit artifacts and transitions.

```text
Decision
   ↓
Execution Intent
   ↓
Authorization
   ↓
Consumption
   ↓
Bind Adjudication
   ↓
External Effect
   ↓
BindReceipt
   ↓
Outcome
```

The Bind Boundary is the final governance point before a proposed action crosses into an external side effect.

See:

- [Bind Boundary Governance Artifacts](docs/en/architecture/bind-boundary-governance-artifacts.md)
- [External Bind Integration Path](docs/en/guides/external-bind-integration-path.md)

---

## Selected bind-governed operator effects

The repository explicitly documents bind governance for selected operator mutation paths including:

```text
PUT  /v1/governance/policy
POST /v1/governance/policy-bundles/promote
PUT  /v1/compliance/config
POST /v1/system/halt
POST /v1/system/resume
```

This is an explicit documented subset.

VERITAS does not claim that every effect-bearing route is bind-governed unless that route is covered by the relevant bind-coverage documentation and tests.

### Revoking an individual Sandbox authorization

A PostgreSQL operator with a direct execution grant and an assignment for a
specific issued Sandbox authorization can revoke it. If revocation commits before
dispatch is committed to the shared database, the Sandbox sender makes zero
outbound writes for that authorization. If dispatch commits first, the operation
returns `DISPATCH_ALREADY_COMMITTED` and any uncertain effect is left to read-only
reconciliation. The operation records the authenticated operator, target,
reason, and result in the same transaction.

For migration `0015` or later, the documented logical restore preserves committed
revocations and audit history. Operators and their authorization assignments must
be verified and enrolled again before direct execution is granted.
[Implementation and scope](docs/en/architecture/controlled-execution-proof-architecture-freeze-v1.md) · [PostgreSQL restore procedure](docs/en/operations/postgresql-drill-runbook.md)

---

## Authority Evidence

VERITAS provides structured Authority Evidence handling for governance decisions.

Authority evidence can represent:

- identity
- scope grants
- scope limitations
- validity and expiry
- provenance
- deterministic evidence hashes

Missing, invalid, expired, stale, or indeterminate authority evidence can fail closed.

Current repository support includes deterministic local/offline ingestion and validation patterns. It does not imply completed live integration with every enterprise identity, banking, sanctions, or customer authority source.

See:

[Authority Evidence Ingestion](docs/en/architecture/authority-evidence-ingestion.md)

---

## Human Approval Receipt

Human approval is represented as a structured governance artifact rather than a simple Boolean.

Approval can be bound to:

- a specific action
- target
- scope
- decision context
- expiry
- verifier provenance

Secure / production postures require stronger verifier-derived provenance than local test compatibility state.

Human approval does not become an unlimited reusable execution capability.

See:

[Human Approval Receipt](docs/en/architecture/human-approval-receipt.md)

---

## Single-use authorization

VERITAS supports durable single-use authorization-consumption semantics.

The intended invariant is:

```text
one valid decision
        +
one valid approval
        ↓
one contextual authorization
        ↓
one valid consumption
        ↓
one governed effect attempt
```

A previously consumed authorization is not silently treated as fresh authority.

---

## Outcome Receipt

Outcome Receipt artifacts represent post-execution evidence for governed action attempts.

They can capture:

- observed outcome
- commit / block / rollback state
- postcondition status
- state fingerprints
- observed effects
- deterministic hashes

Outcome evidence records what was observed.

It does **not** grant new execution authority.

See:

[Outcome Receipt](docs/en/architecture/outcome-receipt.md)

---

## Evidence Chain and reviewer evidence

VERITAS includes reviewer-facing evidence-chain capabilities including:

- deterministic hashes
- evidence manifests
- validation reports
- Reviewer Evidence Packets
- trusted-public-key provenance workflows
- Ed25519 verification paths
- reproducible handoff artifacts

Integrity and trust are intentionally separated.

A matching hash can support integrity checking relative to an expected value; it does not automatically establish that the underlying authority source or public key should be trusted.

Start here:

- [Reviewer Evidence Index](docs/en/demo/reviewer-evidence-index.md)
- [Reviewer Evidence Assurance Overview](docs/en/demo/reviewer-evidence-assurance-overview.md)
- [Technical Proof Pack](docs/en/validation/technical-proof-pack.md)

---

## Mission Control

Mission Control is the operator-facing governance surface.

It provides visibility into areas such as:

- decisions
- governance state
- audit evidence
- policy workflows
- bind artifacts
- risk state
- system posture

Frontend stack:

| Layer | Technology |
|---|---|
| Framework | Next.js 16.4.1 (App Router) |
| Language | TypeScript 5.7 |
| Styling | Tailwind CSS 3.4 |
| Lint config | eslint-config-next 15.5.10 |
| UI | React |

Mission Control is a governance and review surface. The UI itself is not the source of execution authority.

---

# External execution integration

## WebhookBindAdapter

`WebhookBindAdapter` is the first reference adapter for external bind execution.

It demonstrates an integration pattern involving:

- governed action preparation
- target snapshot
- external HTTPS effect
- deterministic idempotency
- HMAC signing
- postcondition verification
- fail-closed behavior
- compensation semantics where supported
- bind receipts

See:

[WebhookBindAdapter](docs/en/guides/webhook-bind-adapter.md)

This is a **reference integration pattern**, not production certification or proof of a completed customer deployment.

---

## Minimal Python SDK

A minimal Python SDK reference is available at:

[sdk/python/README.md](sdk/python/README.md)

The SDK helps clients interact with VERITAS APIs and prepare integration payloads.

It does not bypass the execution boundary.

```text
SDK request
    ≠
permission for external side effect
```

---

# Regulated Action Governance

VERITAS includes a **Regulated Action Governance Kernel** covering concepts such as:

- Action Class Contract
- Authority Evidence
- Runtime Authority Validation
- Admissibility Predicate
- Human Approval
- Irreversible Commit Boundary
- reviewer-facing evidence

For selected regulated action paths, the kernel is designed to determine whether an execution intent should `commit / block / escalate / refuse` at the Bind Boundary.

See:

- [Regulated Action Governance Kernel](docs/en/architecture/regulated-action-governance-kernel.md)
- [Authority Evidence vs Audit Log](docs/en/architecture/authority-evidence-vs-audit-log.md)
- [AML/KYC Regulated Action Path](docs/en/use-cases/aml-kyc-regulated-action-path.md)
- [Regulated Action Governance Proof Pack](docs/en/validation/regulated-action-governance-proof-pack.md)
- [Regulated Action Governance Quality Gate](docs/en/validation/regulated-action-governance-quality-gate.md)

---

# AML / KYC PoC

The repository includes a deterministic fixture-backed AML/KYC governance PoC for reviewer and pilot workflows.

Start here:

- [AML/KYC 1-Day PoC Quickstart](docs/en/guides/poc-pack-financial-quickstart.md)
- [One-Day PoC Evidence Pack](docs/en/poc/one-day-poc-evidence-pack.md)
- [One-Day PoC Operator Runbook](docs/en/poc/one-day-poc-operator-runbook.md)
- [One-Day PoC Reviewer Handoff Template](docs/en/poc/one-day-poc-reviewer-handoff-template.md)

> [!WARNING]
> Fixture-backed AML/KYC evidence must not be represented as live bank-side production integration.

The AML/KYC customer risk escalation fixture is a deterministic engineering path for reviewing regulated-action governance behavior.

**Audit Log vs Authority Evidence:** an Audit Log records what happened. Authority Evidence records why an action was authorized and admissible at bind time. An Audit Log alone does not authorize commit.

> [!NOTE]
> This is not legal advice, not regulatory approval, and not third-party certification. Repository evidence and controlled proofs should not be interpreted as compliance certification or completed production validation.

---

# PostgreSQL and audit persistence

VERITAS uses pluggable persistence for MemoryOS and TrustLog.

| Environment | Recommended backend |
|---|---|
| Local development | JSON / JSONL |
| Docker development | PostgreSQL |
| Staging | PostgreSQL |
| Secure / production path | PostgreSQL + environment-specific hardening |

PostgreSQL is the formal production storage path documented by this repository.

Repository capabilities include:

- Alembic migrations
- PostgreSQL-backed MemoryOS
- PostgreSQL-backed TrustLog
- advisory-lock chain serialization
- JSONL → PostgreSQL migration tooling
- contention tests
- pool and health observability
- backup / restore / recovery drills

See:

- [PostgreSQL Production Guide](docs/en/operations/postgresql-production-guide.md)
- [PostgreSQL Drill Runbook](docs/en/operations/postgresql-drill-runbook.md)
- [Database Migrations](docs/en/operations/database-migrations.md)
- [PostgreSQL Production Proof Map](docs/en/validation/postgresql-production-proof-map.md)

Production guarantees still depend on the actual deployment infrastructure and operating controls.

---

# Runtime posture

VERITAS supports posture-aware behavior across environments including:

```text
dev → staging → secure → prod
```

Higher-security postures can require stronger controls around:

- signing
- secret management
- approval provenance
- audit persistence
- replay behavior
- WORM storage
- trust evidence
- runtime configuration

See:

[Security Hardening](docs/en/operations/security-hardening.md)

---

# Quick start

## Requirements

- Python 3.11+
- Docker / Docker Compose for the recommended full-stack path
- Node.js 20+ for local frontend development
- an OpenAI API key for the default LLM configuration

## Docker Compose

```bash
git clone https://github.com/veritasfuji-japan/veritas_os.git
cd veritas_os
cp .env.example .env
```

Replace required `CHANGE_ME` values and configure the required application, API, database, and frontend authentication secrets.

Then:

```bash
docker compose up --build
```

| Component | Address |
|---|---|
| Mission Control | `http://127.0.0.1:3000` |
| API | `http://127.0.0.1:8000` |
| Swagger UI | `http://127.0.0.1:8000/docs` |
| PostgreSQL | `127.0.0.1:5432` |

All three host port publications are IPv4 loopback-only. Use Docker Engine 28 or newer; see the Docker Compose Security notes for the scope and remote-access limitations.

Stop:

```bash
docker compose down
```

For Docker security configuration, see:

[Docker Compose Security](docs/en/operations/docker-compose-security.md)

---

### Docker Compose sizing reference

The checked-in `docker-compose.yml` declares these **container resource limits**, not verified minimum host requirements or production recommendations:

| Service | CPU limit | Memory limit |
|---|---:|---:|
| PostgreSQL | 1 CPU | 512 MB |
| Backend | 2 CPUs | 2 GB |
| Frontend | 1 CPU | 1 GB |

The Compose frontend runs a development command. Production deployment requires a separately reviewed runtime/build profile, managed PostgreSQL or equivalent durable storage, secret/TLS management, migrations, monitoring and environment-specific capacity testing. These limits **do not establish requests/sec, p95 latency, concurrency, or an SLA**. The [historical local benchmark](docs/en/benchmarks/local-performance-metrics.latest.md) is explicitly not current-head or production performance evidence. For database pool sizing and hardening, consult the [PostgreSQL Production Guide](docs/en/operations/postgresql-production-guide.md).

---

## Local development

Install:

```bash
pip install -e ".[dev]"
cp .env.example .env
```

Backend:

```bash
make dev
```

Frontend:

```bash
make dev-frontend
```

Both:

```bash
make dev-all
```

---

## Try the decision API

Open:

```text
http://127.0.0.1:8000/docs
```

Authorize with the configured API credentials and call:

```text
POST /v1/decide
```

Example:

```json
{
  "query": "Should I check tomorrow's weather before going out?",
  "context": {
    "user_id": "test_user",
    "goals": ["health", "efficiency"],
    "constraints": ["time limit"],
    "affect_hint": "focused"
  }
}
```

`/v1/decide` produces a governed decision result.

It does **not** by itself authorize an external side effect.

---

# Validation and CI

## Backend tests

```bash
pytest -q
```

Production-like validation:

```bash
make test-production
```

PostgreSQL smoke validation:

```bash
VERITAS_MEMORY_BACKEND=postgresql \
VERITAS_TRUSTLOG_BACKEND=postgresql \
pytest -m smoke veritas_os/tests/ -q
```

## CI / release evidence

The repository contains workflows covering areas including:

- core CI
- CodeQL
- release gates
- security checks
- reviewer evidence validation
- reproducible Decision-to-Effect proof
- PostgreSQL-backed validation
- release evidence generation

A green workflow should be interpreted according to the **scope of that workflow**.

A passing focused proof is evidence for the proof contract it evaluates; it is not blanket certification of every deployment property.

See:

[Operational Readiness Runbook](docs/en/operations/operational-readiness-runbook.md)

---

# Evidence-first reviewer path

You do not need to read the entire repository to evaluate VERITAS.

## 10-minute path

1. **[README](README.md)** — product and execution-boundary model
2. **[Reviewer Entry Point](docs/REVIEWER_ENTRYPOINT.md)** — guided review path
3. **[Current Implementation Matrix](docs/en/validation/current-implementation-matrix.md)** — implemented vs partial vs roadmap
4. **[Decision-to-Effect E2E Evidence](artifacts/real-decision-to-effect-e2e/README.md)** — controlled execution proof
5. **[Technical Proof Pack](docs/en/validation/technical-proof-pack.md)** — reviewer checklist and proof assets

## Deeper technical review

Continue with:

- [Regulated Action Governance Kernel](docs/en/architecture/regulated-action-governance-kernel.md)
- [External Bind Integration Path](docs/en/guides/external-bind-integration-path.md)
- [External Bind PoC Evidence](docs/en/guides/external-bind-poc-evidence.md)
- [Reconciliation-Capable Execution Profile Proof](docs/en/validation/reconciliation-capable-execution-profile-proof-v1.md)
- [External Audit Readiness](docs/en/validation/external-audit-readiness.md)
- [Validation Evidence Map](docs/en/validation/validation-evidence-map.md)

---

# Current implementation boundary

For the detailed and maintained truth table, use:

**[Current Implementation Matrix](docs/en/validation/current-implementation-matrix.md)**

High-level summary:

| Area | Current repository status |
|---|---|
| Core decision pipeline | Implemented |
| Bind-boundary governance | Implemented / partial route coverage |
| Selected operator effect paths | Explicitly bind-governed |
| Authority Evidence | Implemented / bounded |
| Human Approval Receipt | Implemented / bounded |
| Single-use authorization | Implemented in controlled execution path |
| Outcome Receipt | Implemented |
| Evidence Chain | Implemented |
| Mission Control | Implemented |
| PostgreSQL production path | Implemented / environment dependent |
| Controlled Decision-to-Effect E2E | Implemented |
| AML/KYC fixture PoC | Implemented |
| Live customer integrations | Integration / environment dependent |
| Completed third-party certification | Not claimed |

---

# What VERITAS is not

VERITAS is not:

- an LLM asking itself whether it is safe
- a prompt-only guardrail
- a substitute for IAM
- a substitute for KMS / HSM infrastructure
- a substitute for organizational policy
- proof that every model output is correct
- proof that every external system is trustworthy
- legal advice
- regulatory approval
- automatic production certification

Its role is narrower:

> **Determine whether a proposed AI action is permitted to cross the execution boundary under the evidence and governance state available at that moment.**

---

# How VERITAS differs from model guardrails

VERITAS is intended to **complement**, not replace, model- and application-layer controls. These categories can overlap; the distinction below is about the main control question, **not** a claim that every competing product lacks execution hooks.

| Control approach | Primary question | How it relates to VERITAS |
|---|---|---|
| Model/output guardrails (e.g., NeMo Guardrails, Guardrails AI) | Is content or a model interaction acceptable? | Useful earlier in the flow; not by itself proof that a particular external effect is authorized at commit time |
| Agent-framework checks (e.g., LangChain application guardrails) | May this tool call or agent step proceed under application rules? | Can integrate with governed execution; actual bypass resistance depends on where the check is enforced |
| VERITAS Bind-boundary governance | Is this **exact effect** authorized **now**, with applicable authority, approval, replay state and evidence? | Enforces the configured integration boundary; does **not** assert universal coverage of all possible effect paths |

Where an agent can call an external system directly outside the governed adapter, VERITAS cannot guarantee prevention without corresponding IAM/network/credential controls. See the [implementation matrix](docs/en/validation/current-implementation-matrix.md) and [external Bind integration path](docs/en/guides/external-bind-integration-path.md).

---

# Why this differs from post-hoc audit

Traditional audit often answers:

> **What happened?**

VERITAS is designed to make additional questions explicit **before** effect:

| Question | Execution-governance concern |
|---|---|
| Who has authority? | Authority |
| What policy applies? | Admissibility |
| What exactly did the human approve? | Approval binding |
| Is that approval still valid? | Freshness / expiry |
| Has anything materially changed? | Execution-time revalidation |
| Was this authorization already consumed? | Replay prevention |
| What exact target is being bound? | Target / scope integrity |
| Can the action proceed under current evidence? | Bind adjudication |

And after an attempted effect:

| Question | Evidence concern |
|---|---|
| What effect was observed? | Outcome |
| What evidence supports it? | Receipt / evidence chain |
| Was the response lost? | `EFFECT_UNKNOWN` |
| Can the effect be checked without re-executing it? | Read-only reconciliation |
| Can a reviewer inspect the lineage? | Reviewer evidence |

---

# Research

VERITAS has separate publications for system architecture and execution governance.

### System architecture

**VERITAS OS: Auditable Decision OS for LLM Agents**

[DOI: 10.5281/zenodo.17838349](https://doi.org/10.5281/zenodo.17838349)

Japanese edition:

[DOI: 10.5281/zenodo.17838456](https://doi.org/10.5281/zenodo.17838456)

### Execution governance

**VERITAS OS: From Authorization to Verified External Effect in AI Agent Execution Governance**

- [DOI: 10.5281/zenodo.22844531](https://doi.org/10.5281/zenodo.22844531)
- [Zenodo Record 22844531](https://zenodo.org/records/22844531)

The execution-governance work focuses on:

- execution-time revalidation
- single-use authorization consumption
- explicit `EFFECT_UNKNOWN` semantics
- reconciliation-capability gating
- read-only reconciliation
- controlled reproducible evidence


### Bounded execution governance (third VERITAS OS research paper)

**VERITAS OS: Bounded Execution Governance for AI Agents — An Evidence-Driven Architecture for Authority, External Effects, and Trust-Safe Recovery**

- [DOI: 10.5281/zenodo.25096991](https://doi.org/10.5281/zenodo.25096991) — technical preprint v1.0, 2026-12-12
- Research baseline: [`ea7fa67116aebd6b38b541a1b37f039230e29648`](https://github.com/veritasfuji-japan/veritas_os/tree/ea7fa67116aebd6b38b541a1b37f039230e29648) (2026-12-11)
- Bilingual papers, assurance specifications and summaries; G01–G18 scoped properties and falsifiers; 11 original CI evidence archives, selected results from four further archives, and an integrity-verification tool.

Evidence supports bounded local and profile-specific properties, not establishment of every property, an end-to-end composition theorem, universal exactly-once effects, independent experimental replication or production certification. G19 remains future work. Publication does not change Core licensing.

---

# Evidence & Validation References

The top-level README stays concise, while the following references remain part of the public review contract.

## Decision semantics and execution contracts

- [Decision Semantics](docs/en/architecture/decision-semantics.md)
- [Required Evidence Taxonomy](docs/en/governance/required-evidence-taxonomy.md)
- [Intervention Actionability Map schema](docs/en/demo/schemas/intervention-actionability-map-v0.schema.json)
- [Intervention Actionability Map fixture](docs/en/demo/fixtures/intervention-actionability-map-v0.json)

The Intervention Actionability Map artifacts are reviewer-facing evidence. They are not automatic enforcement, automatic blocking, automatic escalation, production decisioning, scoring, or certification.

## Reviewer Evidence Bundle

- Builder: `scripts/demo/build_reviewer_evidence_bundle.py`
- Guide: [Reviewer Evidence Bundle](docs/en/demo/reviewer-evidence-bundle.md)
- Validation workflow: `.github/workflows/reviewer-evidence-packet-validation.yml`
- CI artifact set: `reviewer-evidence-packet-validation-artifacts`
- Artifact manifest: `reviewer-evidence-artifact-manifest.json`
- Manifest verifier: `scripts/demo/verify_reviewer_evidence_artifact_manifest.py`

The checked-in illustrative provenance sample is under:

`samples/evidence_bundle/key_provenance_review/`

That sample chain includes:

- `reviewer-handoff-review-result.json`
- `reviewer-review-result-validation.json`
- `reviewer-review-result-report-validation.json`
- `reviewer-handoff-package-validation.json`
- `reviewer-handoff-quickstart-command-validation.json`

A reviewer result may record `ACCEPT`, `REJECT`, or `NEEDS_FOLLOW_UP`. These artifacts support review workflow and correlation; the trust source for a public key remains an out-of-band reviewer/operator trust channel.

## Performance and One-Day PoC evidence

- [Performance Metrics](docs/en/benchmarks/performance-metrics.md)
- [Latest local performance metrics](docs/en/benchmarks/local-performance-metrics.latest.md)
- [Latest local performance metrics JSON](docs/en/benchmarks/local-performance-metrics.latest.json)
- [One-Day PoC Evidence Pack](docs/en/poc/one-day-poc-evidence-pack.md)
- [One-Day PoC Operator Runbook](docs/en/poc/one-day-poc-operator-runbook.md)
- [One-Day PoC Reviewer Handoff Template](docs/en/poc/one-day-poc-reviewer-handoff-template.md)

These measurements are local/reviewer-facing engineering evidence. They are **not a production SLA** and are not a customer environment measurement unless explicitly stated.

## Security and operational continuity

VERITAS treats protected audit storage as **secure-by-default**. Where encryption is required, `VERITAS_ENCRYPTION_KEY` must be configured; missing required key material raises `EncryptionKeyMissing` rather than silently falling back to plaintext.

- [External Security Remediation Summary](docs/en/security/external-security-remediation-summary.md)
- [Japanese External Security Remediation Summary](docs/ja/security/external-security-remediation-summary.md)
- [Maintainer Handoff](docs/en/operations/maintainer-handoff.md)

Security evidence reduces known vulnerability risk; it does not establish vulnerability-free operation.

## Compliance boundary

VERITAS provides governance and evidence infrastructure. It is **not legal certification**, not legal advice, not regulatory approval, and not third-party certification.

# Documentation map

## Start here

- [Reviewer Entry Point](docs/REVIEWER_ENTRYPOINT.md)
- [Current Implementation Matrix](docs/en/validation/current-implementation-matrix.md)
- [Enterprise Value Brief](docs/en/positioning/enterprise-value-brief.md)
- [Technical Proof Pack](docs/en/validation/technical-proof-pack.md)

## Execution governance

- [External Bind Integration Path](docs/en/guides/external-bind-integration-path.md)
- [WebhookBindAdapter](docs/en/guides/webhook-bind-adapter.md)
- [External Bind PoC Evidence](docs/en/guides/external-bind-poc-evidence.md)
- [Reconciliation-Capable Execution Profile Proof](docs/en/validation/reconciliation-capable-execution-profile-proof-v1.md)

## Reviewer evidence

- [Reviewer Evidence Index](docs/en/demo/reviewer-evidence-index.md)
- [Reviewer Evidence Assurance Overview](docs/en/demo/reviewer-evidence-assurance-overview.md)
- [Evidence Bundle Reviewer Checklist](docs/en/validation/evidence-bundle-reviewer-checklist.md)
- [Evidence Bundle Signature Verification](docs/en/validation/evidence-bundle-signature-verification.md)
- [Sample Evidence Bundle Verification Output](docs/en/validation/sample-evidence-bundle-verification-output.md)
- [Reviewer Key Provenance Walkthrough](docs/en/validation/reviewer-key-provenance-walkthrough.md)
- [Reviewer Handoff Guide](docs/en/validation/reviewer-handoff-guide.md)
- [Reviewer Handoff Sample Quickstart](docs/en/validation/reviewer-handoff-sample-quickstart.md)
- [External Audit Readiness](docs/en/validation/external-audit-readiness.md)

## Operations

- [Operational Readiness Runbook](docs/en/operations/operational-readiness-runbook.md)
- [Security Hardening](docs/en/operations/security-hardening.md)
- [PostgreSQL Production Guide](docs/en/operations/postgresql-production-guide.md)
- [Provider Support Matrix](docs/en/operations/provider-support-matrix.md)

## PoC

- [One-Day PoC Reviewer Pack](docs/en/poc/one-day-poc-reviewer-pack.md)
- [One-Day PoC Evidence Pack](docs/en/poc/one-day-poc-evidence-pack.md)
- [AML/KYC Quickstart](docs/en/guides/poc-pack-financial-quickstart.md)

---

# Roadmap

Near-term work is focused on strengthening the boundary between authorization and externally verified effect.

Priority areas include:

- broader bind coverage
- real external integration validation
- customer-specific authority-source integration
- credential-resolution hardening
- stronger external-reality authenticity
- clock-trust hardening
- reconciliation across additional effect classes
- production customer workflow validation
- independent external review
- continued benchmark and adversarial evaluation

Roadmap items are not represented as completed implementation.

---

# License

This repository uses a directory-scoped multi-license model.

| Scope | License | Commercial use |
|---|---|---|
| Core repository unless overridden | VERITAS Core Proprietary EULA | Contract required |
| `spec/` | MIT | Permitted |
| `sdk/` | MIT | Permitted |
| `cli/` | MIT | Permitted |
| `policies/examples/` | MIT | Permitted |

See:

- [LICENSE](LICENSE)
- [NOTICE](NOTICE)
- [TRADEMARKS](TRADEMARKS)

---

# Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md).

Security issues should be reported according to [SECURITY.md](SECURITY.md).

---

# Citation

```bibtex
@software{veritas_os_2025,
  author = {Fujishita, Takeshi},
  title  = {VERITAS OS: Auditable Decision OS for LLM Agents},
  year   = {2025},
  doi    = {10.5281/zenodo.17838349},
  url    = {https://github.com/veritasfuji-japan/veritas_os}
}
```

---

# Development and support ownership

VERITAS OS is independently developed, with **Takeshi Fujishita as the primary developer and maintainer**, alongside contributions and external technical review. This does not imply a staffed vendor support organization, 24/7 coverage, a contractual support SLA, or customer production readiness. Enterprise evaluators should assess maintainer continuity, security response and deployment responsibility as part of diligence. See the [Maintainer Handoff and Support Continuity Runbook](docs/en/operations/maintainer-handoff.md) and [Security Policy](SECURITY.md).

---

# Contact

**Takeshi Fujishita**

- GitHub Issues: https://github.com/veritasfuji-japan/veritas_os/issues
- Email: veritas.fuji@gmail.com
- LinkedIn: https://www.linkedin.com/in/takeshi-fujishita-279709392

---

<div align="center">

## The core rule

### A model may propose an action. It does not grant itself permission to execute it.

VERITAS exists to preserve the distinction between **decision, authority, execution, effect, and evidence**.

And after an attempted external effect:

### Absence of a response is not proof that nothing happened.

</div>
