# Phase 4C-2C-5B-2B-3B-2 — public configuration binding

Baseline bc180072c22203b93b83091eadd9d5fd2d5a7e40. Synthetic-only admission wrapper checks five actual
Ed25519 public keys (raw 32-byte SHA-256), exact scope, sequence and epoch,
receipt/transition/genesis/epoch pins, and both canonical policy identities.
For this profile leaf preimages are DER single certificates, CA preimages
are exact ASCII PEM, policy preimages are existing canonical policy JSON,
and receipt/transition/epoch preimages are exact signed artifact bytes.
The verifier requires localhost (operator-managed tunnel), pinned server
CA and leaf; custody requires exact client CA and singleton client leaf.
Actual local leaf is captured and checked before OpenSSL matching-key
validation, then private copies are passed through existing measured-input
wrappers. This is not a change to legacy reference entrypoints. Trusted
operator and temporary directory ancestry required; not protection against
same-user/root mutation, secure erasure or abrupt death. The plan does not
pin every transport parameter, callback implementation or DNS resolution.
Provider callback enforcement, full material provisioning and actual
integrated network proof remain next. No production or CAGE changes.
Strict single ASCII PEM certificate syntax and DER parsing; reject trailing
material. Recheck private staging directory identity, exact file metadata,
permissions, ownership and captured bytes before handing off and on normal
or exceptional exit. Key bytes compared only in memory, never emitted.
This does not eliminate the downstream path reopen race under a hostile
same-user process, and post-check failure cannot retract sent responses.
35 new cases + 688 retained = 723 expected.
