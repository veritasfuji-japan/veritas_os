# TrustLog Phase 4C-2C-5A — cross-process integration rehearsal

Baseline `041843eac2a8f057795173601ccae35c92c05552`. This is a test-only precursor to independent
environment verification, not a deployment or independent administrator
attestation. No production code changes. The existing verifier calls the
real loopback Custody HTTPS service in a fresh Python interpreter. The
service reads separately copied custody and epoch SQLite files (different
inodes) and uses the existing strict transport deadlines and mTLS access.
The verifier reads its own snapshot, witness, custody and epoch files.
All eight files are hashed before/after; no test writes after provisioning.

The parent harness owns the synthetic clock/status signing callbacks.
A private inherited stdin/stdout JSON channel conveys fresh challenges
and signed responses to the child, with bounded message size and request
count; no pickle or arbitrary executable deserialization. This is not
a public or deployed provider protocol. The service receives public
trust configuration and synthetic TLS server-key path, not the parent
signer closures. The child starts from a minimal environment and uses
an OS-assigned loopback port; test harness terminates/reaps it on exit.
Same host, UID, filesystem access and parent-controlled trust inputs:
no independent key custody, process sandbox, physical separation,
independent clock, continuous revocation, remote peer attestation or
execution authority is demonstrated. No production secrets or data
should be supplied. Provider timestamps are synthetic.

Four new parameterized full-profile tests: ACTIVE succeeds with two
observations on each side; signed REVOKED at the second service status
observation refuses the entire operation; wrong server leaf pin refuses
before any provider call; CA-trusted but unlisted client certificate
refuses before any provider call. Success checks retain the existing
explicit false independence and execution flags. Check distinct
process ID, fresh service challenges, exact observation counts, all
eight file hashes unchanged, and child cleanup. JUnit properties
record scoped checks only. Dedicated CI expects 4 new and 465 retained
tests (469 total). CI pending.

Next: separate-host/administrator rehearsal with externally provisioned
pins and independently retained originals; specify provider transport,
key custody, revocation source, clock trust, and evidence export before
making independent operational claims. Cloud/public exposure not
required for this process-separated stage.
