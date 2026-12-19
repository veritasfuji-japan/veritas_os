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
Temporary files are removed on normal completion and exceptions; abrupt
process death, filesystem persistence and secure erasure are not guaranteed.

This closes the original certificate-path reopen gap under a trusted local
operator, not a hostile same-user or root adversary. Temporary directory
ancestry, interpreter, OS, libraries, callback and private-key provisioning
remain trusted. It is not a whole-runtime attestation, immutable source
checkout, role-input launch binding, independent time or cross-host proof.
No production or CAGE changes. Existing session marker behavior unchanged.
Next: measured verifier/custody input and runtime launch binding (3B).

CI: 13 added cases + 645 retained = 658 expected.
