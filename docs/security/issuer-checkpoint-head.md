# Issuer checkpoint-head freshness and monotonic publication (ETR-06G)

This offline reference extends [independent checkpoint custody](issuer-checkpoint-custody.md).
A signed head binds the deployment, genesis commitment, publication sequence,
predecessor head digest, checkpoint record digest and issuance/expiry window.
It uses the independently configured Ed25519 custody key and the
`veritas.issuer-checkpoint-head/v1` domain.

1. Publish the signed checkpoint object in the trusted custody directory using
   ETR-06F. Sign a `CheckpointHead` referencing that object.
2. Call `publish_checkpoint_head` with the independently pinned predecessor
   digest. Sequence 1 has no predecessor. Each successor must follow the pinned
   slot and increase the signed issuance time. It may renew an identical
   checkpoint or advance to an authenticated extension. Advancement requires
   the exported rows to match both the old prefix and the new commitment.
   An expired predecessor can be verified as history and superseded.
3. Register the resulting sequence and digest through the independent trust
   channel. Relying callers use `load_current_checkpoint` with both values and
   their trusted UTC time and maximum allowed age. The loader reads the exact
   pinned head. It never searches for or falls back to a different head.

The directory installs each deployment/root/sequence slot without overwrite.
Concurrent conflicting successors for one slot have at most one winner under
the trusted local POSIX directory contract. Exact repeats can be retried while
current. The signed interval and caller age limit are both half-open. A
missing file, incorrect pin, stale head, unsupported scope or signature
failure prevents a checkpoint from being returned.

External pin advancement and trusted clock provision are deployment
responsibilities. This component does not authenticate a time provider or
discover the latest head independently. If both the store and the relying
party's trusted pin are rolled back, this reference cannot detect the rollback.
No external effect, recovery release, runtime caller, or dispatch permission
is introduced.
