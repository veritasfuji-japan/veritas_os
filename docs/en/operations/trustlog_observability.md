# TrustLog Observability Metrics

This document defines production-focused TrustLog metrics, alerting guidance, and SLO suggestions.

> For the operator-facing **minimum posture check** (`check-trustlog-production-posture`),
> including failure/warning semantics and CI dummy-fixture limitations, see
> [`postgresql-production-guide.md`](postgresql-production-guide.md#trustlog-production-posture-checker-operator-facing-minimum-posture-check).

## Metrics

### Counters
- `trustlog_append_success_total{posture}`
  - Incremented when `append_trust_log` commits a full-ledger entry successfully.
- `trustlog_append_failure_total{posture,reason}`
  - Incremented when append fails (I/O, JSON, encryption, or validation errors).
- `trustlog_sign_failure_total{signer_backend,reason}`
  - Incremented when witness signing fails.
- `trustlog_mirror_failure_total{backend,reason}`
  - Incremented when WORM/object-lock mirror operations fail.
- `trustlog_anchor_failure_total{backend,reason}`
  - Incremented when transparency anchor operations fail.
- `trustlog_verify_failure_total{ledger,reason}`
  - Incremented when full or witness verification reports a failed result.

### Gauges
- `trustlog_last_success_timestamp`
  - Unix timestamp of the latest successful append operation.
- `trustlog_anchor_lag_seconds{backend}`
  - Difference between local anchor time and external timestamp (or 0 for local/no-op backends).

### Histograms
- `trustlog_mirror_latency_seconds{backend}`
  - Mirror operation latency.
- `trustlog_sign_latency_seconds{signer_backend}`
  - TrustLog signing latency.

## Recommended Alerts

### Availability and pipeline health
- **TrustLog append failures sustained**
  - Trigger: `increase(trustlog_append_failure_total[5m]) > 0` with `increase(trustlog_append_success_total[5m]) == 0`.
  - Severity: Critical in `prod` posture.
- **No recent successful appends**
  - Trigger: `time() - trustlog_last_success_timestamp > 300` (tune to your expected traffic).
  - Severity: Warning/Critical depending on ingest expectations.

### Integrity and security
- **Signing failures**
  - Trigger: `increase(trustlog_sign_failure_total[5m]) > 0`.
  - Severity: Critical (can indicate key/KMS outage or signer misconfiguration).
- **Verification failures**
  - Trigger: `increase(trustlog_verify_failure_total[15m]) > 0`.
  - Severity: Critical (potential tampering, corruption, or key/decryption drift).

### Durability and external dependencies
- **Mirror failures**
  - Trigger: `increase(trustlog_mirror_failure_total[10m]) > 0`.
  - Severity: Critical in secure/prod hard-fail mode; Warning in dev/local.
- **Anchor failures / lag drift**
  - Trigger: `increase(trustlog_anchor_failure_total[10m]) > 0` or `max_over_time(trustlog_anchor_lag_seconds[15m]) > 60`.
  - Severity: Warning/Critical based on compliance policy.

## Suggested SLOs

- **Append success ratio (30d):**
  - `sum(increase(trustlog_append_success_total[30d])) / (sum(increase(trustlog_append_success_total[30d])) + sum(increase(trustlog_append_failure_total[30d]))) >= 99.9%`
- **Signer reliability (30d):**
  - `sum(increase(trustlog_sign_failure_total[30d])) == 0` (strict) or error budget under 0.01% of append volume.
- **Mirror durability path (30d):**
  - `sum(increase(trustlog_mirror_failure_total[30d])) / sum(increase(trustlog_append_success_total[30d])) < 0.1%`
- **Verification integrity checks:**
  - Daily scheduled verification with `trustlog_verify_failure_total` increments = 0.

## Reading mirror verification results

Use `mirror_verification.status` in witness verification reports and in the
signed TrustLog verification summary.

| Status | Meaning |
| --- | --- |
| `unverified` | No live S3 metadata checks succeeded, and no mirror check reported an error. This includes an empty witness ledger, offline receipt checks, and a local mirror that the verifier only lists or counts. |
| `partial` | Live S3 metadata checks succeeded for some witness entries. |
| `s3_metadata_verified` | Live S3 metadata checks succeeded for every witness entry in this report. These checks cover object metadata and any retention or legal-hold checks applicable under the verification configuration. |
| `failed` | At least one mirror receipt or live S3 check reported an error. See the detailed errors. |

A receipt that specifies a version ID requires the live response to return
that exact ID. A receipt that specifies a retention deadline requires the
live deadline to be the same timezone-aware instant (including after UTC
normalization). Missing, malformed, shortened, or extended deadlines fail
this receipt-consistency check. An extension may be legitimate, but it is
not an exact receipt match. New single-entry receipts record the submitted
retention timestamp; historical receipts generated from a separate clock
read can require investigation if the timestamps differ. Do not rewrite
historical signed receipts to resolve a mismatch.

This status describes the applicable metadata checks, not retrieval or
hashing of the stored object bytes, proof of immutability, or a successful
mirror write. Receipts without applicable retention or legal-hold checks
do not establish Object Lock protection. Sealed-segment manifest checks
without live object metadata do not count as live S3 coverage.

`s3_metadata_entries_verified` gives the successful entry count.
`worm_mirror.configured` in the signed verification response describes the
current server configuration. The legacy `mirror_ok` field reports whether
the existing receipt and mirror checks recorded an error. Use mirror-write
metrics to monitor write outcomes.

## Security note

Any sustained increase in `trustlog_verify_failure_total`, `trustlog_sign_failure_total`, or mirror/anchor failures in hardened posture should be treated as a potential security and integrity incident until ruled out.

## S3 mirror mode selection (scalability tradeoffs)

`VERITAS_TRUSTLOG_S3_MIRROR_MODE` now supports two modes:

- `single_entry_objects` (default)
  - One S3 object per witness entry.
  - Best when volume is low/moderate and per-entry retrieval simplicity is preferred.
  - Tradeoff: high object-count growth, expensive list operations at large scale.
- `sealed_segments`
  - Buffers entries and seals bounded segments using `VERITAS_TRUSTLOG_S3_SEGMENT_MAX_ENTRIES`.
  - Writes one JSONL payload object plus one manifest object per sealed segment.
  - Manifest stores segment boundaries (`first_hash`/`last_hash`), payload digest, timestamps, and object keys.
  - Best for high-throughput audit pipelines and archive/export packaging.
  - Tradeoff: latest entries remain in a short-lived in-memory buffer until seal threshold is reached.

The resume audit publisher marks a receipt's audit as published after all
required S3 objects are confirmed. In `single_entry_objects` mode it writes one
object per audit record under `trustlog/entries/resume-v1/`. In `sealed_segments`
mode it immediately writes a segment and manifest per audit record under
`trustlog/segments/resume-v1/`. These paths are relative to the configured prefix.
The publisher uses conditional writes and checks the bytes and configured
Object Lock requirements before acknowledging an existing object. For retries,
the retention duration is measured from the signed record's timestamp, and
existing retention must still be active. A mismatch leaves the audit pending.

Use an SDK supporting conditional `PutObject`. Grant the publisher `s3:PutObject`
and `s3:GetObject` on the resume prefix. When configuring explicit Object Lock
retention, also grant `s3:PutObjectRetention` to set it on upload and
`s3:GetObjectRetention` to read the existing retention on retry.

### Upgrading an existing single-entry S3 deployment

Earlier single-entry publishers used timestamp-and-random keys. Retries can
reuse objects starting with the first publication under the new deterministic
keys. A pending receipt carried across the upgrade can already have objects at
legacy keys if the old publisher stopped after uploading and before committing
`published_at`. Retrying that receipt can create a second copy under the new key.

During the upgrade window, stop audit publishers before checking the old
deployment's `deployment_resume_receipts` rows with `published_at IS NULL`.
Identify each pending receipt's signed audit records in the retained TrustLog.
Compare their bytes or SHA-256 digests with legacy S3 objects and record matched
keys and version IDs. Resolve any overlap or missing evidence through the
deployment's audit reconciliation process before resuming publication. Preserve
existing objects and retention settings, and leave the publication state to the
publisher. Verify carried-over receipts after the upgrade and retain the legacy
key-to-receipt mapping so audits can identify copies across both layouts.

Recommended operational guidance:

- Use `single_entry_objects` for small deployments and incident forensics workflows that mostly fetch single rows.
- Use `sealed_segments` when S3 listing cost/object-count pressure becomes material.
- Keep `VERITAS_TRUSTLOG_WORM_HARD_FAIL=1` in secure/prod so mirror write failures continue to fail closed.

### Security warning

If `VERITAS_TRUSTLOG_S3_SEGMENT_MANIFEST_HMAC_KEY` is used, protect it in an external secret manager (do not commit or hardcode). Compromise of this key weakens manifest-authenticity guarantees and should be treated as a security incident.
