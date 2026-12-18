# TrustLog Phase 4B-2B — bounded durable custody history

Baseline `6487844e97bd3aec45c1f0af1a98662b152cc11c`. A separate opt-in SQLite custody history, not
TrustLog primary publication storage. Existing audit registry custody
and issuer checkpoint stores inspire the signed predecessor and
transactional compare-and-append design; their receipt types remain
separate. No modification to execution, primary ledger, encryption,
existing verification callers or live APIs.

Each history entry consists of the exact canonical Phase 3 receipt bytes
plus an additional canonical JSON envelope with exactly payload and
signature. The payload contains domain
`veritas.trustlog.custody-transition/v1`, deployment_id, ledger_id,
sequence, previous_transition_sha256, receipt_sha256. Sign the canonical
UTF-8 payload with the independently provisioned custody Ed25519 key;
signature is lowercase 128-character hex. Sequence 1 has a null previous
transition digest. Every successor binds the prior transition digest
and exact new receipt digest. The existing receipt signature is separately
verified. No private key is generated, loaded or retained by the store.

An operator retains an exact HistoryPin (sequence, receipt digest,
transition digest) outside the store. Genesis is explicitly (0,null,null).
All operations require an independently supplied scope/key. Creation is
exclusive, publication uses BEGIN IMMEDIATE with exact previous pin,
validates the complete retained history and the candidate, verifies the
supplied observation interval, inserts one row, and commits. The
issuance time must increase and observation time and row/reference
counts must not regress. These metadata checks are not evidence of
append-only source-data continuity. Read-only retrieval starts a read
transaction, revalidates history and exact current pin and checks
freshness of the current receipt. A stale expected pin never silently
advances. No automatic retry on uncertain commit: independently
reconcile the exact intended candidate pin before proceeding.
Historic receipts are signature-checked without applying today's expiry
to old history. The current head must meet the current interval policy.

SQLite DELETE journal and FULL synchronous, unique sequence/digests,
immutable config and append-only triggers support ordinary local
transactional integrity. The explicit path must be a regular single-link
file under a trusted non-group/world-writable parent. The writer owns
both. The process requires trusted local directory ancestry and OS
administration. No guarantee against malicious SQLite/OS administrator,
schema replacement, disk or directory rollback if external pins also
roll back, physical power-loss, or distributed writers. Commit durability
depends on filesystem and storage. Capacity 4096 heads, receipt 8192
bytes, transition 2048 bytes; no implicit truncation or rotation.
Each operation rechecks all retained signatures, O(history length).
No global currentness, independent clock authentication, source
completeness, WORM provenance or execution authority claim.

The output pin is a candidate for independently controlled retention,
not automatic approval or pin advancement. The read API returns exact
Phase 3 receipt bytes suitable for the existing HTTPS observer contract;
a separately administered publisher/service, external pin persistence,
clock authentication, signer rotation/revocation and live deployment
remain future work. No new server listener or external service.

Dedicated CI expects 24 new tests and 137 preserved phase cases (161
total), with real signatures and SQLite, competing concurrent forks,
reopen, externally pinned restore, SQL tampering, scope and expiry
refusals. CI pending at drafting.
