# CAGE Phase 5 custody offline audit — operational supplement v1

Date: 2026-12-17. The frozen legacy, candidate, transition and historical
custody records remain unchanged. This is not a baseline transition or a
substitute for the original live gate.

## Newly observed availability loss

PR #2679 head aedde7c8643bbac2df3cc905dfaf9b731fddca38:
run 50004891428, job 154139823835 returned HTTP 404 for candidate original
5B artifact 10536845406. The original run 35319465545 artifact listing was
empty. The previously recorded expiration was 2026-12-17T07:26:58Z.
This is consistent with retention expiry; HTTP 404 alone does not prove
the cause or loss of privately preserved bytes. The legacy 5A original
10478654845 remains unavailable. At review, 5C/5D metadata remained listed.
Original 5B ZIP restored from private Library on 2026-12-17 had SHA-256
70e995a1412ec1be9dfb0f186a03f6c38a3ff2502e04e6bb9e8a848abd84d4d1
and valid CRC; all seven restored ZIPs matched the pinned outer SHA-256
and CRC. This observation is not a signed receipt or independent attestation.

## Two distinct operational paths

The existing live candidate job still fails if metadata or downloads fail.
The existing historical live audit remains unchanged. An additional
metadata-only observation runs even when the candidate live job fails:
it records all seven candidate/supporting IDs and legacy 5A independently,
distinguishing 404, 410, explicit expired metadata, other HTTP errors,
transport errors, invalid metadata and identity mismatch. No ZIP or token
is uploaded. Metadata availability is not byte verification.

For a trusted checkout, manually restore the seven exact named private ZIPs
into a private directory and run:

```bash
python -m scripts.governance.verify_cage_phase5_custody_audit \
  --archive-dir /private/cage-evidence \
  --report /private/audit-receipts/new-audit.json
```

The offline audit uses only the frozen pins, reports each missing, unsafe,
unreadable, oversize, size-mismatched, hash-mismatched or invalid archive,
and stages checked bytes in a temporary directory before calling the
existing full semantic transition verifier. No network or credential is
used. Only successful verification of all seven archives and the original
semantic checks returns zero. A positive integrity result does not imply
live availability, legacy completeness, approval, review readiness or
execution authority. Activation remains BLOCKED_PENDING_VERIFIED_DUAL_APPROVAL.
Reports are created outside the input directory without overwriting an
existing file; retain them privately with the trusted checkout identity.

The new CI lane uses synthetic counterexamples and an empty-directory
refusal, not the private archive set. Automated private-store retrieval
requires separately provisioned protected runner access, reviewed identity
and storage credentials; none are added here. Do not put private evidence,
storage IDs or credentials in repository content or workflow artifacts.
Do not bypass failed live checks or substitute new ZIPs for frozen pins.
