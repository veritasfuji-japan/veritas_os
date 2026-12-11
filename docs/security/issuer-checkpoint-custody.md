# Independent issuer checkpoint custody (ETR-06F)

The opt-in offline reference in
`scripts.validation.issuer_checkpoint_custody` issues an Ed25519-signed
checkpoint from an authorized history export supplied outside the recovery
target. It verifies the complete exported history against an independently
provisioned genesis and rotation key. The custody signer has its own key, which
must differ from the rotation key. Provision the signer and a digest pin through
independent trusted channels.

1. The custodian calls `issue_checkpoint` with the current exported root, its
   ordered history, the expected anchor and deployment, and the custody signer.
   The module never connects to the recovery target.
2. The custodian calls `publish_checkpoint` on its own trusted POSIX directory
   outside the restored PostgreSQL data and backup boundary. The file is named
   by its SHA-256 digest. Publication flushes the file, links without
   overwriting, and syncs the directory. An exact repeat is idempotent. A
   conflicting object at the same name raises an error.
3. The relying verifier calls `load_checkpoint` with the independently approved
   exact digest, deployment, genesis anchor and custody public key. It checks
   both the object digest and the signature before returning the existing
   `IssuerHistoryCheckpoint` value for explicit use by recovery tooling.

The signed canonical JSON binds the protocol domain, deployment, genesis
commitment, root, epoch and history prefix digest. The custodian is responsible
for authorizing the supplied export. A valid history can still be stale or
forked. The store has no automatically selected latest record and does not
advance a trusted head. Reusing an older approved pin still accepts that older
checkpoint. Independent operation and protection of the directory and pins are
deployment responsibilities. WORM enforcement, monotonic head publication,
freshness, key rotation, and remote custody are separate work. No runtime
restore, release, dispatch, or replay caller is wired to this reference.
