# Security Hardening Checklist

> **Audience**: Operations / DevOps teams deploying Veritas OS to production  
> **Last updated**: 2026-03-28

This document provides a comprehensive security checklist for hardening Veritas OS in production deployments.

---

## 1. API Secret & Authentication

| Item | Action | Priority |
|------|--------|----------|
| Set `VERITAS_API_SECRET` | Generate a strong random secret (≥ 32 chars). **Never** use placeholder values. | **CRITICAL** |
| Set `VERITAS_ENFORCE_API_SECRET=1` | Enforced by default; do not override to `0` in production. | **CRITICAL** |
| Enable external secret manager | Set `VERITAS_ENFORCE_EXTERNAL_SECRET_MANAGER=1` with a supported `VERITAS_SECRET_PROVIDER` (vault, aws_secrets_manager, gcp_secret_manager, azure_key_vault, kms). | HIGH |
| Set `VERITAS_API_SECRET_REF` | Point to the external secret name/path when using an external provider. | HIGH |
| Rotate API secrets periodically | Implement key rotation via your secret manager. | HIGH |
| Restrict SSE/WS query-param API keys | Do **not** set `VERITAS_ALLOW_SSE_QUERY_API_KEY=1` or `VERITAS_ALLOW_WS_QUERY_API_KEY=1` in production. API keys in query strings risk exposure in logs and referrers. | HIGH |

---

## 2. Encryption

| Item | Action | Priority |
|------|--------|----------|
| Set `VERITAS_ENCRYPTION_KEY` | Generate with `python -c "from veritas_os.logging.encryption import generate_key; print(generate_key())"`. Required for TrustLog writes. | **CRITICAL** |
| Store key externally | Keep the encryption key in Vault/KMS, not in `.env` files or source control. | **CRITICAL** |
| Disable legacy decryption | Ensure `VERITAS_ENCRYPTION_LEGACY_DECRYPT` is unset (default) unless actively migrating. | MEDIUM |

---

## 3. TrustLog Signing

| Item | Action | Priority |
|------|--------|----------|
| Protect Ed25519 private key | Store the signing key in an HSM, Vault, or KMS. The current file-based key storage (`trustlog_signed.py`) is acceptable for development only. | HIGH |
| Enable WORM mirror | Set `VERITAS_TRUSTLOG_WORM_MIRROR_PATH` to a write-once storage path for regulatory compliance. | MEDIUM |
| Enable hard-fail on WORM errors | Set `VERITAS_TRUSTLOG_WORM_HARD_FAIL=1` if audit integrity is a regulatory requirement. | MEDIUM |
| Enable transparency log | Set `VERITAS_TRUSTLOG_TRANSPARENCY_LOG_PATH` and `VERITAS_TRUSTLOG_TRANSPARENCY_REQUIRED=1` for blockchain-like anchoring. | LOW |

---

## 4. Runtime Environment

| Item | Action | Priority |
|------|--------|----------|
| Set `VERITAS_ENV=production` | Activates fail-closed auth, strict CSP, security guards, and production logging levels. | **CRITICAL** |
| Set `VERITAS_RUNTIME_NAMESPACE=prod` | Ensures data isolation from dev/test environments. | HIGH |
| Use Redis auth store | Set `VERITAS_AUTH_SECURITY_STORE=redis` and `VERITAS_AUTH_REDIS_URL` for multi-worker setups. In-memory store is single-process only. | HIGH |
| Set `VERITAS_AUTH_STORE_FAILURE_MODE=closed` | Default is `closed`; never set to `open` in production. | **CRITICAL** |
| Restrict CORS origins | Set `VERITAS_CORS_ALLOW_ORIGINS` to specific trusted origins. Never include `*`. | HIGH |
| Configure trusted proxies | Set `VERITAS_TRUSTED_PROXIES` to your reverse proxy IPs only. | MEDIUM |

In production/strict profiles, startup rejects a non-shared auth store when
`WEB_CONCURRENCY` or `UVICORN_WORKERS` declares more than one worker.
Local/development profiles log a warning. Declare worker counts in these
environment variables: the check does not discover replicas or counts passed
only via a server command-line option. Redis selection still requires a valid,
reachable configured backend; the guard does not establish Redis durability,
anti-rollback behavior or shared configuration across replicas.

Review the [API authentication and HMAC replay boundary](../security/api-authentication-replay-boundary.md)
for route coverage and nonce lifetime requirements.

Review the [authentication Redis restart boundary](../security/auth-redis-restart-boundary.md)
before relying on nonce retention after Redis restart. Connectivity checks do
not establish retained-state identity. Strict Redis startup additionally reads
back AOF/fsync/noeviction settings and current AOF write health; missing,
unsupported or unreadable settings refuse startup. Provision the documented
read-only inspection ACLs and storage separately; VERITAS does not configure
Redis or prove persistent mounts, rollback resistance or later config stability.

---

## 5. Network & Transport

| Item | Action | Priority |
|------|--------|----------|
| TLS termination | Deploy behind a reverse proxy (nginx, Caddy, ALB) with TLS 1.2+. Veritas OS does not terminate TLS itself. | **CRITICAL** |
| Restrict listening interfaces | Bind uvicorn to `127.0.0.1` when behind a reverse proxy. | HIGH |
| Set `VERITAS_MAX_REQUEST_BODY_SIZE` | Limit request body size (default is enforced by middleware). | MEDIUM |
| Configure graceful shutdown | Set `VERITAS_SHUTDOWN_DRAIN_SEC` (default: 10s) appropriate for your load profile. | LOW |

---

## 6. Docker & Container Deployment

| Item | Action | Priority |
|------|--------|----------|
| Non-root execution | The Dockerfile uses `appuser` (non-root). Do not override `USER` in production. | **CRITICAL** |
| Resource limits | CPU/memory limits are set in `docker-compose.yml` (`deploy.resources`). Review and adjust for your workload. | HIGH |
| Read-only filesystem | Mount application code as read-only where possible. Runtime directories (`/runtime`) need write access. | MEDIUM |
| No privileged mode | Never run with `--privileged` or `--cap-add=ALL`. | **CRITICAL** |
| Image scanning | Trivy scanning is built into `publish-ghcr.yml` workflow. Verify scans pass before deployment. | HIGH |
| SBOM tracking | Nightly CycloneDX SBOMs are generated by `sbom-nightly.yml`. Review SBOM drift alerts. | MEDIUM |

---

## 7. Governance & Compliance

| Item | Action | Priority |
|------|--------|----------|
| Enable RBAC | Set `VERITAS_GOVERNANCE_ENFORCE_RBAC=1` (default). | HIGH |
| Four-eyes principle | Set `VERITAS_GOVERNANCE_REQUIRE_FOUR_EYES=1` (default) for policy change dual-approval. | HIGH |
| Restrict governance roles | Set `VERITAS_GOVERNANCE_ALLOWED_ROLES` to allowed API-key roles; `X-Role` is only an additional assertion. | HIGH |
| Bind governance tenant | Set `tenant_id` on authorized `VERITAS_API_KEYS` entries and the same `VERITAS_GOVERNANCE_TENANT_ID`; headers alone do not establish tenant membership. This does not provide full multi-tenant data isolation. | MEDIUM |
| EU AI Act mode | Set `VERITAS_EU_AI_ACT_MODE=1` if subject to EU AI Act requirements. | Situational |
| Human review webhook | Set `VERITAS_HUMAN_REVIEW_WEBHOOK_URL` for escalation notifications. | HIGH |

---

## 8. Logging & Monitoring

| Item | Action | Priority |
|------|--------|----------|
| Encrypted log directory | Set `VERITAS_ENCRYPTED_LOG_ROOT` and `VERITAS_REQUIRE_ENCRYPTED_LOG_DIR=1` for sensitive logs. | HIGH |
| Log rotation | Set `VERITAS_LOG_MAX_LINES` for log file rotation. | MEDIUM |
| Monitor capability manifests | Review `[CapabilityManifest]` log entries to detect disabled features. | LOW |
| Pipeline warnings | Keep `VERITAS_PIPELINE_WARN=1` (default) to detect anomalies. | LOW |

---

## 9. Web Search / SSRF Prevention

| Item | Action | Priority |
|------|--------|----------|
| Host allowlist | Set `VERITAS_WEBSEARCH_HOST_ALLOWLIST` to restrict outbound web search domains. | HIGH |
| Toxicity filter | Keep `VERITAS_WEBSEARCH_ENABLE_TOXICITY_FILTER=1` (default). | MEDIUM |
| Review SSRF protections | `web_search_security.py` blocks private/local IPs, strips IPv6 scope IDs, and canonicalizes hostnames. No action needed unless extending. | Info |

---

## 10. PostgreSQL Backend

| Item | Action | Priority |
|------|--------|----------|
| Set `VERITAS_DB_SSLMODE=verify-full` | Full certificate chain + hostname verification for database connections. | **CRITICAL** |
| Use external secret manager for `VERITAS_DATABASE_URL` | Database credentials must not be stored in `.env` files, `docker-compose.yml`, or source control in production. | **CRITICAL** |
| Disable `SUPERUSER` for application role | The PostgreSQL role used by VERITAS should have only `INSERT`, `SELECT`, `UPDATE`, `DELETE` on managed tables. | **CRITICAL** |
| Restrict `pg_hba.conf` | Limit database access to application server IPs only. | **CRITICAL** |
| Set `password_encryption = scram-sha-256` | Use SCRAM-SHA-256 over MD5 for password hashing. | HIGH |
| Set `idle_in_transaction_session_timeout` | Kill leaked transactions that the application fails to close (recommend `60s`). | HIGH |
| Set `VERITAS_DB_STATEMENT_TIMEOUT_MS` ≤ `10000` | Prevent runaway queries from holding advisory locks. | HIGH |
| Set `VERITAS_DB_AUTO_MIGRATE=false` | Run migrations as a discrete deployment step, not on application startup. | HIGH |
| Enable `log_min_duration_statement` | Log slow queries (recommend `500` ms) for performance monitoring. | MEDIUM |
| Enable `pg_stat_statements` | Query performance analytics. | MEDIUM |
| Disable unused PostgreSQL extensions | Reduce attack surface. | LOW |

> See [`postgresql-production-guide.md`](postgresql-production-guide.md) for the full PostgreSQL production guide.

---

## 11. Pre-Deployment Verification

```bash
# Run production validation (requires running services)
make test-production

# Run smoke tests
pytest -m "production or smoke" veritas_os/tests/

# Verify security gates
make security-audit

# Check dependency advisories
pip-audit
pnpm audit

# Verify SBOM baseline
sha256sum -c security/sbom/baseline/python.cdx.sha256
sha256sum -c security/sbom/baseline/node.cdx.sha256
```

---

## Quick Reference: Critical Environment Variables

| Variable | Required | Production Value |
|----------|----------|-----------------|
| `VERITAS_ENV` | Yes | `production` |
| `VERITAS_API_SECRET` | Yes | Strong random (≥ 32 chars) |
| `VERITAS_ENCRYPTION_KEY` | Yes | Base64-encoded 32-byte key |
| `VERITAS_AUTH_SECURITY_STORE` | Yes | `redis` |
| `VERITAS_AUTH_REDIS_URL` | Yes (with redis) | `redis://host:6379/0` |
| `VERITAS_CORS_ALLOW_ORIGINS` | Yes | Specific trusted origins |
| `OPENAI_API_KEY` | Yes | Valid API key |

## 12. TrustLog Secure-Default Posture Gate

- `dev`: `VERITAS_TRUSTLOG_BACKEND=jsonl` is allowed; a usable encryption key is required at API startup in all postures.
- `staging`: diagnostics report `degraded` when TrustLog is non-PostgreSQL and/or encryption key is missing so operators can close production-parity gaps.
  - If `VERITAS_TRUSTLOG_BACKEND=postgresql` is selected without `VERITAS_DATABASE_URL`, startup still aborts in staging via existing backend fail-fast validation (`validate_backend_config()`).
- `secure` and `prod`: fail-closed startup is enforced. The process raises a `RuntimeError` unless all of the following are configured:
  - `VERITAS_TRUSTLOG_BACKEND=postgresql`
  - `VERITAS_DATABASE_URL` is set
  - TrustLog encryption key is configured (`VERITAS_ENCRYPTION_KEY` or a supported KMS/Vault provider)
- Authorized administrators and auditors can verify current gate status in `/v1/health/details` and `/v1/status/details` under `security_posture.trustlog_secure_default`.

## 13. Bind Coverage Reviewer Evidence

- Reviewer-facing artifact paths:
  - `docs/en/validation/bind-coverage-evidence.latest.json`
  - `docs/en/validation/bind-coverage-evidence.latest.md`
- Regenerate with:
  - `python -m scripts.governance.export_bind_coverage_evidence`
- Interpretation boundaries:
  - The artifact proves runtime route classification coverage, not external legal certification.
  - The artifact does not prove every business action is safe.
  - Audited exemptions remain subject to periodic governance review.


## 14. Performance Evidence Artifacts (Reviewer-facing)

- Performance evidence artifacts are generated from `scripts/performance/export_performance_evidence.py`.
- Regenerate command:
  - `python -m scripts.performance.export_performance_evidence`
- These artifacts are operational review aids, not security guarantees or production SLA evidence.
- External provider and customer infrastructure latency remain out of scope.

## Health and status disclosure boundary

The public aliases `/health`, `/v1/health`, `/status`, `/v1/status`, and `/api/status` return only `ok` and aggregate `status` (ok/degraded/unavailable) on HTTP 200. Unexpected health evaluation errors return a generic HTTP 500. The public status aliases now share health semantics: `ok` is false for degraded or unavailable. No public uptime, backend inventory, runtime checks, paths, alert details or security posture. Headers and query parameters do not opt into detailed output.

Use `/v1/health/details` or `/v1/status/details` with an `X-API-Key` authorized for `compliance_read` (admin/auditor), and a matching server-configured tenant if deployment tenant enforcement is configured. Operator-only keys cannot retrieve those diagnostics. Do not share diagnostic responses publicly; they may contain operationally sensitive details. Both diagnostic and aggregate responses disable caching. `/livez` and `/readyz` keep their existing unauthenticated probe contracts, including the bounded PostgreSQL readiness probe. Docker healthchecks do not need a credential. This change addresses response disclosure, not the security of logs, other diagnostic surfaces, or full production monitoring deployments.


## Authenticated HTTP rate-limit partitioning

The existing rate-limited Decide, Memory, Trust and WAT routers use
two fixed quotas per authenticated API key and per class: 40 governance/update
requests and 20 read requests, each in the existing 60-second first-use
window. The sum of the nominal budgets remains 60; the windows are independent,
not a single aligned or sliding aggregate window. No borrowing is permitted.
Read-only exhaustion does not consume the governance quota, and vice versa.

Classification uses the resolved FastAPI route template and HTTP method, not
client-selected headers, query values, tenant identifiers or raw URL text.
Memory search/get are reads despite POST; replay, feedback, WAT issue/validate/
revoke and memory mutation stay in the governance/update class. Unknown
rate-limited routes fail closed (503) until explicitly classified. Existing
authentication, RBAC, tenant, HMAC, nonce and execution authority checks remain
in force. The quota is admission control, not authorization.

This change is deliberately scoped to the four previously metered routers.
The previously unmetered governance policy, system halt/resume, diagnostics,
public probes, SSE and WebSocket routes retain their existing controls.
In particular emergency halt is not made dependent on these quotas.
No new Bind execution endpoint or execution permission is introduced.

The rate counter key is a versioned class namespace plus PBKDF2-HMAC-SHA256
of the normalized API key (600,000 iterations, 32-byte output, fixed public
domain salt, v2). This is a deterministic quota identifier, not a password
verifier or a keyed confidentiality guarantee. The KDF slows offline guessing
compared with plain SHA-256; strong random API keys remain necessary.
Raw keys are not persisted in the new HTTP counter names. A process-local
128-entry LRU cache retains recently used normalized keys and their derived
digests in memory to amortize the KDF cost; it is not an authorization cache,
is not persisted, and never bypasses fresh authentication. Cache misses incur
KDF work; performance under high key-cardinality churn is not guaranteed.
Memory-mode partition capacity is reserved independently (2,500 live key
entries per class by default); new keys exceeding that capacity are denied,
not admitted by evicting another live quota. Legacy internal direct-helper
behavior is unchanged. Redis uses the existing atomic increment/expiry
transaction and shared store/failure policy; no local fallback is added.
Strict profiles continue to reject store failure. Explicit existing
non-production fail-open configuration is unchanged.

Memory-mode rate headers describe only the charged partition:
`X-RateLimit-Partition`, `X-RateLimit-Limit`, `X-RateLimit-Remaining`,
`X-RateLimit-Reset`. Unmetered requests have no partition headers;
Redis continues to omit local count headers. Headers are advisory
snapshots, not authorization or a reservation.

**Migration:** counters are in a new namespace, so old live counters
cannot be carried forward as a single partition count. Use a coordinated
deployment (quiesce the old request path for at least a complete 60-second
window, then start all new workers); do not run old and new quota versions
concurrently against the same traffic and claim a common cap. Existing
clients must adapt to per-class 429 and header limits rather than assuming
60 for every class. No distributed global request, CPU, connection,
bandwidth or per-tenant availability guarantee is made.

The source-bound rate-partition JUnit artifact from the main governance-smoke
job checks mounted HTTP quota isolation (decision body deliberately fails
validation; no business action), route inventory, denied authentication/RBAC,
memory capacity and concurrency, unknown routes and store outage. Existing
real Redis process tests also assert shared class counts across workers,
independent class exhaustion and outage rejection, without expanding
their original persistence/production claims. Existing CAGE historical
evidence and runtime control boundaries remain unchanged.
