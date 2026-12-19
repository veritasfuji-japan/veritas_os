# TrustLog Phase 4C-2B-3B — epoch-bound operational verification

Baseline `0f24b8a40582e161f760ffc26c220cf7c54548ff`. The existing opt-in operational verifier gains an
explicit OperationalEpochContext containing two separately retained
epoch store paths, an independently configured exact TrustEpochAnchor
and maximum epoch age. Passing this context selects the distinct
trustlog-operational-epoch-bound-snapshot-v1 profile. Omitting it
preserves the legacy profile without any epoch-check claim. Invalid
non-null context, wrong scope, colliding root/role keys and direct
path collisions fail before transport.

At each existing start/end Head observation, after challenge-bound
signed UTC and HTTPS/local custody receipt comparison, read both
SQLite epoch stores in read-only transactions. Require distinct
files, exact externally pinned scope, genesis/current epoch/digest,
complete authenticated history and byte-identical records. No cache,
discovery, adoption or fallback. Extend the existing time interval
upper bound over the HTTPS, custody and epoch read duration. Verify
both the receipt and epoch against that interval, including exact
configured custody scope/key, witness key, clock policy, HistoryPin
and signed validity/maximum age. Terminal revocation, change,
missing source, invalid signature or pin mismatch prevents a
positive verification result. Both observations must succeed and
match. Keep existing full chain, witness, linkage, mirror and
source re-read checks; epoch success cannot promote their failure.
Return only selected pin identities and bounded observation flags;
no raw records, runtime activation or execution permission.

This is observed local retained revocation state, not a live
revocation service. Distinct local files do not prove separate
administrators; operator inputs and path ancestry remain trusted.
Two read transactions and two observations do not establish atomic
snapshot, continuously current trust, detection of transient ABA,
or simultaneous rollback of both stores and external pin. Clock
provider truth and independent administration are not established.
The extended interval covers read duration, not a hard deadline
or a proof at the instant the result is used. The custody service
itself remains unchanged; the new profile is relying-party
verification only. Existing runtime, primary ledger, issuer
policy, API, execution and cloud deployment remain unchanged.
A separately authenticated current-status source, service-side
enforcement, bounded lifecycle, access control and independent-host
rehearsal remain prerequisites for a production profile.

Dedicated CI expects 21 new cases plus 313 retained cases (334 total):
actual custody HTTPS service and local epoch stores, read-only
success, final changes or revocation, initial revoked/expired/
missing/fork/mismatched profile, legacy separation, invalid context,
and no promotion of failed mirror checks. CI pending.
