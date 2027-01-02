# VERITAS OS — Dependency Profiles

> Last updated: 2026-09-19

## Overview

VERITAS OS uses **extras** (`[project.optional-dependencies]` in `pyproject.toml`)
to separate **core** dependencies from **optional** feature groups.
This allows lighter installs for backend-only or CI-lint scenarios while
keeping full backward compatibility via the `[full]` extra.

## Install Profiles

| Profile | Command | Use-case |
|---|---|---|
| **Core** | `pip install .` | API server + primary LLM (OpenAI). Smallest footprint. |
| **+ ML** | `pip install ".[ml]"` | Adds sentence-transformers & scikit-learn for memory model training. |
| **+ Reports** | `pip install ".[reports]"` | Adds matplotlib, pandas, PDF tooling for report generation. |
| **+ Anthropic** | `pip install ".[anthropic]"` | Adds the Anthropic SDK for Claude LLM support. |
| **+ System** | `pip install ".[system]"` | Adds psutil, trio, pinned starlette for system monitoring scripts. |
| **+ PostgreSQL** | `pip install ".[postgresql]"` | Adds psycopg 3, psycopg-pool, Alembic for PostgreSQL storage backend. |
| **Full** | `pip install ".[full]"` | All optional groups. Equivalent to the old flat install. |
| **requirements-core.txt** | `pip install -r veritas_os/requirements-core.txt` | Core pinned production set (blocking Python dependency audit target). |
| **requirements.txt** | `pip install -r veritas_os/requirements.txt` | Full pinned list (core + optional groups), used for compatibility/full environments. |

## Dependency Classification

### Core (always installed)

| Package | Version | Role |
|---|---|---|
| fastapi | 0.137.2 | API framework |
| uvicorn | 0.30.3 | ASGI server |
| pydantic | 2.8.2 | Data validation / schemas |
| python-dotenv | 1.2.2 | `.env` file loading |
| PyYAML | 6.0.1 | Policy YAML parsing |
| jinja2 | 3.1.6 | Template support (FastAPI transitive) |
| openai | 1.51.0 | Primary LLM provider SDK |
| httpx | 0.27.2 | HTTP client (used by LLM client) |
| numpy | 1.26.4 | Numerical operations (memory subsystem) |

### Optional `[ml]`

| Package | Version | Role | Graceful degradation |
|---|---|---|---|
| scikit-learn | 1.5.2 | Memory model training (scripts) | Lazy import in `memory_train.py` |
| sentence-transformers | 5.6.0 | Sentence embeddings (memory vector) | Lazy import with env-var guard in `memory_vector.py`; GHSA-jhr6-gm9c-rqjv audit-reported fixed pin |
| transformers | 5.25.0 | ML runtime used by sentence-transformers | Optional ML profile; direct `save_pretrained()` use is absent from VERITAS runtime |

### Optional `[reports]`

| Package | Version | Role | Graceful degradation |
|---|---|---|---|
| matplotlib | 3.9.2 | Graph generation (scripts) | `HAS_MPL` flag in `generate_report.py` |
| pandas | 2.2.3 | Data analysis (reserved) | Not imported in current codebase |
| pdfplumber | 0.11.9 | PDF memory import (scripts) | Script-only; not loaded at runtime |
| pdfminer.six | 20251230 | PDF text extraction (pdfplumber dep) | Not directly imported |

### Optional `[anthropic]`

| Package | Version | Role | Graceful degradation |
|---|---|---|---|
| anthropic | 0.34.2 | Anthropic/Claude LLM provider | Not imported; provider selection via env var |

### Optional `[system]`

| Package | Version | Role | Graceful degradation |
|---|---|---|---|
| psutil | 6.0.0 | System monitoring utilities | Not imported in current codebase |
| trio | 0.26.2 | Async framework (reserved) | Not imported in current codebase |
| starlette | 1.3.1 | ASGI toolkit (FastAPI transitive; full-profile compatibility pin) | Installed transitively by FastAPI |

## CI / Docker Behavior

- **CI blocking core dependency audit** (`main.yml`, `security-gates.yml`): `pip-audit -r veritas_os/requirements-core.txt --desc` with no Starlette advisory exceptions.
- **CI blocking full-profile audit**: `pip-audit -r veritas_os/requirements.txt --desc`. Optional ML dependencies are therefore security-gated even though they are not installed by the core-only profile.
- TASK-017F moved FastAPI to a Starlette-1.x-compatible release, pinned the full profile to `starlette==1.3.1`, and moved `transformers` to `5.10.0`; the prior temporary Starlette ignores are removed rather than broadened.
- **CI install paths**: Some jobs still install `requirements.txt` for full-coverage test environments.
- **Docker** (`Dockerfile`): Installs via `requirements.txt` → full dependency set. No change needed.
- **`setup.sh`**: Installs via `requirements.txt` → full dependency set. No change needed.

This split keeps core production dependency audit blocking, while tracking
optional ML and other full-profile risks without turning optional packages into
default production blockers.

## Future Candidates for Optional-ization

| Package | Current group | Notes |
|---|---|---|
| jinja2 | core | FastAPI transitive; could be optional if template features are confirmed unused |
| numpy | core | Used in memory subsystem; could move to `[ml]` if memory modules add lazy imports |
| openai | core | Could move to `[llm]` extra if a provider-agnostic fallback is added |


2026-12-22 SEC-01: Transformers 5.25.0 is the proposed minimum fixed pin for GHSA-p9cj-vqc4-6qf6. This is a remediation candidate, not an audited closure. TASK-017F historical observations remain unchanged. Full-profile resolver and blocking dependency audit must pass before claiming closure. Pillow remains separately unresolved.

2026-12-22 SEC-03/04: The SEC-01 candidate audit (run 50953021740, job 157296801827) no longer reported GHSA-p9cj-vqc4-6qf6, but reported httpx2 2.3.0 (PYSEC-2026-3849, -3848, -3846) and httpcore2 2.3.0 (PYSEC-2026-3844), plus unresolved Pillow. Propose paired httpx2/httpcore2 2.18.1 in the ML/full profiles only. Both PyPI wheel listings show publishing provenance; cryptographic attestation and downloaded wheel verification have not been performed. Version compatibility, resolved dependency tree, TLS behavior and audit closure remain unverified. Existing httpx pin and CPU/lightweight profiles unchanged; no audit waiver.

2026-12-22 resolver follow-up: run 50958410067 (slow shard job 157316610557 and dependency audit job 157314656958) rejected the candidate before installation because httpx2 2.18.1 requires idna >=3.18 but the full/core profiles pinned 3.15. Align the explicit core/full/project pins to 3.22, already used in the CPU profile (unchanged). PyPI lists the 3.22 release with publishing provenance: https://pypi.org/project/idna/3.22/. This addresses the observed version-constraint conflict only; complete resolver, audits, TLS behavior and compatibility remain to be verified. Historical failed results remain valid; no waiver. Pillow remains unresolved.

2027-01-02 SEC-02: Pillow 13.1.0 is the upstream-designated fixed release for GHSA-rr9w-vmjp-9cg9. PyPI lists the official release for Python >=3.11 with provenance metadata: https://pypi.org/project/pillow/13.1.0/. Upstream advisory: https://github.com/python-pillow/Pillow/security/advisories/GHSA-rr9w-vmjp-9cg9. Align full, CI, CPU and project ML/reports pins and the exact installed-version assertion in Docker Security PR. Core-only dependencies remain unchanged. The earlier observations above remain historical; package bytes/attestations have not been independently verified. Resolver compatibility, installed-image evidence, blocking dependency audits, existing Trivy policy and regression results must be checked at the exact candidate revision before closure. No audit waiver, CAGE routing change or release approval.
