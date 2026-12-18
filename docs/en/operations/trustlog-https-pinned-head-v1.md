# TrustLog Phase 4B-2A — HTTPS pinned-head observation

Baseline `f24463bdc0aba5a894e7367f8e0574cdbb1da999`. This opt-in client follows the separate
audit-custody HTTPS transport pattern without reinterpreting audit registry
receipts as TrustLog receipts. No existing caller or runtime API changes.

The operator supplies a hostname, port, explicit CA PEM, independent raw
Ed25519 custody key, exact current receipt digest and sequence, deployment
and ledger IDs, trusted UTC interval callback and freshness/timeout policy.
The fixed read-only GET path is `/v1/trustlog/snapshot-head/latest`.
The server contract is HTTP 200, application/json, one bounded
Content-Length, no compression or transfer encoding, and the exact
canonical signed Phase 3 receipt bytes. No endpoint or trust input is
accepted from the receipt. No redirects, proxy, ambient CA fallback,
automatic head advancement, retry or fallback to embedded pins.
TLS 1.2 or higher and certificate SAN hostname verification are required.
The head signature, exact digest, sequence and scope are checked before
asking the operator's time observer; existing freshness checks follow.
The adapter implements the existing HeadObservation callable seam and can
be used twice by the composed verifier. A head change or unavailable
transport refuses the verification, not silently selecting a new head.

The local TLS fixture exercises real TLS, encryption and independent
ephemeral keys. It is not an actual independently administered custodian.
The HTTPS server is not deployed or implemented as a production service
by this change. TLS authentication uses the platform clock for certificate
validity; it does not authenticate an independent UTC source. The
supplied time callback remains a trusted prerequisite and is not replaced
by server Date headers or local wall time. The existing external UTC
evidence contract remains unchanged and separate from execution.
The socket timeout is per operation and a monotonic elapsed check refuses
late completed results; this is not a hard DNS, slow-peer or callback
deadline. A matching remote receipt proves the exact observed pinned
head, not global latestness or rollback resistance if the independently
retained pins are also compromised. Actual independently controlled
publication, revocation, authenticated time, complete/atomic source
capture, real WORM contents and deployment integration remain open.
No execution authority, secrets, external effect or CAGE changes.

Dedicated CI requires 27 new tests and 110 existing phase cases (137
total), including actual loopback TLS, wrong CA/hostname, response
bounds, two observations, stale/forked head, signature, scope and
time refusal. No actual external service contact or performance
claim is made. CI pending at drafting.
