# Signed recovery trust evidence (ETR-06E-3)

The reference collector calls [ETR-06E-2](recovery-trust-root-revalidation.md) with
an independently supplied genesis anchor and history checkpoint. Once the reader
has left its PostgreSQL transaction, the collector asks a caller-supplied,
dedicated Ed25519 signer to attest the observation. The collector checks the
resulting signature against the configured evidence key before returning it.
The verification contract returns the authenticated observation, including
revocation state when available. No execution or recovery state consumer uses it.

The canonical JSON payload uses domain `veritas.recovery-trust-evidence/v1`.
It binds the deployment identifier, a caller-managed 32-byte challenge, the
SHA-256 digest of canonical genesis data (including the rotation key digest),
the checkpoint (including the root ID, epoch and prefix digest), and the
observation's status, reason and revocation flag. The evidence key must be
provisioned independently from the evidence and differ from the rotation key.
Verifiers need the expected context from a trusted source, and an archive must
retain that context alongside the observation and detached signature.

A valid signature authenticates what the collector observed for the supplied
context. A signed BLOCK, REFUSED or UNKNOWN preserves its original meaning.
The same evidence can still verify against the same expected challenge, so
challenge lifecycle, uniqueness enforcement, freshness and durable independent
custody require separate controls. This stage adds no recovery-release approval,
execution permission, automatic replay, public API, key provisioning or schema
migration.

The PostgreSQL Evidence Gate retains the 73 existing cases and adds 12 named
cases for the signed observation, signer and context checks, revocation and
preservation of the recovery authority boundary.
