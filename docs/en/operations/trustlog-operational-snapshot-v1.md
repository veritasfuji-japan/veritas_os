# TrustLog Phase 4C-1 — opt-in operational snapshot reference

Baseline `eabce2828d86795d74b4a92987f9d6ef1e39bf4b`. Add one explicit Python entry point,
`verify_operational_snapshot`, with no existing caller, CLI, live API,
primary storage, governance or execution change.

The relying party independently supplies the retained HistoryPin
(sequence, receipt digest, transition digest), custody scope, witness
key, signed-clock policy, configured CA/hostname, local paths, timing
limits and explicit remote-mirror requirement. All three Ed25519 key
bytes must be distinct; this does not prove independent administrators.
No auto-discovery, pin advancement, fallback or retry. The clock
transport remains an operator-supplied callback.

At each of the two observations the HTTPS observer validates the exact
pinned receipt and obtains a fresh challenge-bound signed time interval.
Read the separately retained local SQLite history using the same
independent pin and interval, validating all retained signatures.
Require byte equality with the HTTPS receipt. Extend the upper bound
outward by the entire HTTPS/history observation duration (a deliberately
conservative extra margin), reapply the freshness and uncertainty
policy and check elapsed and mirror configuration bounds. Compose with
the existing single-pass full-chain, witness, linkage and configured
mirror verifier and exact source reread. All checks precede the second
observation. Preserve negative checks. Report only allowlisted flags,
pin/key/policy identities, intervals and elapsed time. No raw nested
report, clock artifact, plaintext or environment values.

The history replica is assumed independently administered and accessed
through trusted local directories; the HTTPS endpoint is not required to
serve directly from this database. Local replica/remote equality is not
proof of global latestness or a live atomic snapshot. Mirror environment
values are compared at boundaries; transient ABA/configuration changes
are not ruled out. Operators must keep the process environment, key
providers and transport configuration stable. The elapsed limit rejects
late results; it cannot forcibly interrupt blocking I/O. Time bounds
depend on the provider contract and conservative monotonic timing.
Existing process-lifetime challenge registries make this a bounded
one-operation reference, not a long-running server. No automatic
execution permission, portable runtime trust, WORM content proof,
source completeness or independent clock accuracy claim.

Dedicated CI includes 18 new cases plus 201 preserved cases (219 total).
Real encrypted snapshot, SQLite history, loopback TLS and three ephemeral
keys are used; no production provider or cloud is contacted. CI pending.
Phase 4C-2 must establish a separately operated publication service,
independent pin lifecycle, revocation, bounded clock state and deployment
configuration before any live API routing. No deployment in this PR.
