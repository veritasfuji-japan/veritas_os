# Docker Compose Security Notes

## Purpose

This note explains local Docker Compose credential handling for VERITAS OS and sets clear non-production boundaries.

## Why compose credentials are explicit

docker-compose.yml intentionally does not provide default database or admin BFF credentials.
This fail-fast behavior prevents accidental startup with known credentials during PoC or external review usage.

## Required local `.env` values

Copy `.env.example` to `.env`.
Replace every `CHANGE_ME` value.
At minimum, set:

- `VERITAS_API_KEY` (generate a separate random key for BFF-to-backend requests)
- `VERITAS_DB_PASSWORD`
- `VERITAS_ENCRYPTION_KEY` (stable base64-encoded 32-byte TrustLog key)
- `VERITAS_DATABASE_URL`
- `VERITAS_BFF_SESSION_TOKEN`
- `VERITAS_BFF_AUTH_TOKENS_JSON`

Do not commit `.env`.

## Generating local-only secrets

Use locally generated random values for database passwords and BFF session tokens.
Keep them machine-local and rotate when sharing demos between operators.

Generate the separate TrustLog encryption key using `python -c 'import secrets; print(secrets.token_urlsafe(32) + "=")'` and save it securely in `.env`. Do not generate a new key at each restart; retain the key needed to decrypt existing records. Standard local Compose requires the env key and injects it into the backend only. Other deployment configurations can use supported managed providers, subject to existing posture requirements.

API lifespan refuses startup in every posture if the configured encryption key is missing, malformed or unavailable, before storage allocation and background schedulers. The check establishes current key availability, not successful decryption of historical records or continuing provider availability after startup. Offline diagnostics remain available; key migration and recovery must preserve existing ciphertext.

The local Decision Pipeline PoC's `--omit-encryption-key` negative case exits nonzero before the HTTP route is called. It writes a separate `report.startup-refusal.json` (for `--report report.json`), not a successful decision proof. The refusal report records the startup stage and observed zero HTTP/kernel/provider activity, with `result=FAIL` and `startup_refusal_verified` distinguishing verified rejection from a successful decision. The CI gate retains this report alongside its JUnit results and checked-out commit.

## What not to do

- Do not restore default DB passwords or fixed admin session tokens.
- Do not use local compose secrets in shared, staging, or production environments.
- Do not commit `.env` or real secret values.

## Production boundary

Production should use managed secrets and a managed database where appropriate.
This is not production SLA and does not claim production hardening.

## Preserving emergency halt across restarts

For a Compose deployment that needs durable emergency halt, configure
`VERITAS_HALT_BACKEND=postgresql` and a stable, deployment-specific
`VERITAS_DEPLOYMENT_ID`. Keep the PostgreSQL volume and deployment ID
across backend restarts. Apply database migrations and provision the signed
resume workflow before switching. See
[Strict system resume approval](../architecture/strict-system-resume-approval.md)
for reviewer, executor, and key configuration. The shared backend starts
halted and preserves any existing operator halt. Schedule the switchover so
the designated operators can complete the first signed resume.

The Compose default remains `memory`. That configuration does not
preserve the original operator halt ID, timestamp, actor, or reason across
process replacement. Strict memory-backed startup creates a new startup
halt; it is not durable recovery of the previous operator stop. Do not
treat an unconfigured Compose deployment as providing a durable halt.

The PostgreSQL CI exercises a clean exit of the original API process,
replacement startup with the same database and deployment ID, identical
halt status, and HTTP 503 HALTED from the mounted `/v1/decide` route.
The route test uses separate Python processes and ASGI application
lifespans with an in-process HTTP test client, not a live TCP listener.
It does not establish database disaster recovery, durability under volume
loss, or a production Compose restart guarantee. Do not rotate the
deployment ID or discard the database volume as a way to resume.

## Troubleshooting

If Compose fails before startup with `${VAR:?...}` errors, required variables are missing.
Re-check `.env` and ensure every required key is present with non-placeholder values.
