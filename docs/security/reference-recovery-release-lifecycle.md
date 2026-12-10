# Reference recovery-release lifecycle (ETR-06E-5)

The reference consumer links the read-only recovery observation, signed evidence
and [explicit approval](recovery-release-approval.md) to a durable consumption
record. In one PostgreSQL transaction it acquires the existing exclusive restore
advisory lock without waiting, checks that the catalog flag is exactly `on`,
revalidates the signed trust history, and requires a non-revoked root at the
exact pinned checkpoint epoch. A checkpoint for an earlier prefix can support
observation while the consumption boundary requires the exact authenticated tip.

The consumer verifies the approval against the expected context and independently
pinned keys, using the trusted caller clock for the approval window. A successful
insert consumes the challenge for that deployment. A primary key prevents
consuming the same challenge again even if an operator re-signs it. The reference
table records digests and rejects update, deletion and truncation. A database
error or uncertain commit supplies no release result. The test gate includes
11 additional named PostgreSQL cases on top of the 101-case baseline.

The restore flag and existing dispatch and effect ledgers retain their behavior.
This reference operation records an approval consumption while recovery remains
pending. It is not wired to the Sandbox ordering reconciliation script or any
automatic release, dispatch or replay. Applying an actual release requires a
separate integration with ordering reconciliation and the relevant effect
evidence. The single-use record is durable within the trusted database.
A privileged administrator or restoration of a database snapshot can defeat
that durability, so rollback-resistant consumption and independent custody
remain separate requirements.
