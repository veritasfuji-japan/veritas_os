# TrustLog Phase 4A — observed local source recheck

Baseline `f4dd706eb86f65c4208371c7770417ffb05dec2a`. This is an opt-in read-only acquisition and
re-observation boundary around the existing Phase 2/3 proof, not a live
TrustLog API replacement. No existing callers are redirected. The same
Phase 3 observation policy is extracted into a shared private helper,
with its existing regression suite retained.

The caller provides configured local snapshot/reference paths, a pinned
public key and scope, and an independently trusted observation provider.
Each observation carries the exact independently retained head digest and
sequence, signed receipt and UTC interval. Before source acquisition,
authenticate the first receipt and evaluate the Phase 3 freshness policy.
Read bounded regular files using descriptor-based checks (no final
symlink, no hard links, no FIFO, no devices); compare identity, size,
mtime and ctime before/after each read and against the path. Decrypt
and verify the pinned snapshot once using Phase 3. Read both files
again, compare exact bytes and identities, then obtain a second signed
head observation. Refuse a changed head, invalid interval, expiry,
snapshot age, backwards interval endpoints, invalid signature or
unavailable observation. Preserve any negative linkage result.

The observer must be supplied independently of the monitored source and
must authenticate its own current head and clock. This code does not
provide such a service, manage or advance pins, prove signer revocation
status, or perform monotonic publication. The two file observations
are sequential, not a database transaction or a simultaneous snapshot.
No guarantee against ABA between samples, a privileged filesystem
administrator, changes after the final sample, or parent-directory
substitution; trusted local parent directories are a prerequisite.
The file byte limits bound reads (16 MiB and 4 MiB), not all process
memory or remote filesystem latency. No retry or fallback on drift.
No key cache, data write, full ledger chain, witness signature or mirror
verification is added. The report explicitly marks all such claims and
execution authority false. No raw plaintext is returned.

The dedicated workflow requires 25 new counterexamples and 52 retained
Phase 2/3 cases, including real encryption, signed observations, single
decryption, source replacement/append/delete, nonregular paths,
head changes, expiry and negative linkage. Tests are pending CI.

Phase 4B must independently establish authenticated head acquisition,
clock and anti-rollback publication, consistent snapshot capture,
full chain/signature/mirror checks, and explicit deployment integration
before any live API can use this path as its verification result.
