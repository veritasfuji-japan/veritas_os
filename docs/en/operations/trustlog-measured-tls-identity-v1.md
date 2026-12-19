# Phase 4C-2C-5B-2B-3A — measured provider TLS identity loading

Baseline `34b7598cacc993355225b67d378edbe65fa05e68`. The provider client and service now capture bounded
regular single-link certificate/key files using the existing descriptor-
relative measurement reader. The independently retained endpoint/service
pin is recomputed with the digest of the actual captured certificate bytes
before OpenSSL loading. A private temporary directory holds exclusive
0600 copies, and OpenSSL loads those copies, not the original paths.
Original-path rechecks remain; mismatch refuses before connection or
session claim/listener. OpenSSL verifies the private key matches the
certificate. No new private-key digest, output, log or persistence intended.
Directory and file type, effective-user ownership, exact 0700/0600 modes
and file single-link count are checked before OpenSSL loads the copies.
Write/load/cleanup OS errors are mapped to generic refusal codes without
raw OS exception text; a surviving directory after normal cleanup refuses.
No socket or session claim follows a failed load or cleanup. Cleanup is
attempted on normal completion and exceptions, but cleanup failure, abrupt
process death, filesystem persistence and secure erasure remain limitations.
Retained files require trusted operator remediation; do not reuse the context.
No guarantee against explicit inspection of Python exception internals.

This closes the original certificate-path reopen gap under a trusted local
operator, not a hostile same-user or root adversary. Temporary directory
ancestry, interpreter, OS, libraries, callback and private-key provisioning
remain trusted. It is not a whole-runtime attestation, immutable source
checkout, role-input launch binding, independent time or cross-host proof.
No production or CAGE changes. Existing session marker behavior unchanged.
Next: measured verifier/custody input and runtime launch binding (3B).

CI: 23 added cases + 645 retained = 668 expected. Includes partial writes,
permission mutations, same-file alias, pin refusal before staging and
raised/silent cleanup failures before service or client network activity.
