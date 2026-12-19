# Phase 4C-2C-5B-2B-2 — synthetic provider service

Baseline `a27b8998e4e14b06c6dc1ea07bbcc8120a83f902`. This opt-in service implements the client frame
protocol on IPv4 loopback only. No public listener, remote provisioning,
production changes, or CAGE gate changes.

The operator supplies exact plan bytes and independently retained digest,
actual policy, matching Ed25519 signing key, explicit TLS key/certificate,
client CA and leaf allowlist, and a trusted observation callback. The
clock callback returns (UTC string, uncertainty_ms); the status callback
returns its own current deployment/ledger/root/genesis/epoch/head/status
record. Neither receives the request or its claimed state. Observe only
after authenticated request admission. Status may report a different
current epoch or REVOKED/UNKNOWN; the relying party still refuses an
incompatible assertion. No claim that callback state is independently
administered, durable, accurate or live outside this fixture.

Strict ASCII canonical request JSON; exact shape and plan/policy/session
binding; bounded frames; mTLS peer allowlist before admission. A serial
service with finite accepted-connection and observation budgets. Invalid
requests do not call the observer; admitted failures consume the
observation slot, including challenge/nonce. Reuse rejected across
client callbacks within one service instance. No durable replay registry;
restart requires a new session. No automatic retry, no cached response.
One frame per connection, no assertion about trailing bytes never read.
Absolute monotonic deadline across handshake, request, callback and
response. Trusted blocking callbacks cannot be forcibly cancelled;
late output refused. Generic local outcomes only, no secrets logged.
Operator owns socket lifecycle; server closes on context exit.

CI: 27 new cases plus 601 retained = 628. Loopback actual TLS only.
Further work: external server-side configuration freeze, trusted
observation source provisioning, measured-input-to-launch binding,
12-case cross-host scenarios, retained evidence and independent operators.
Successful TLS/signatures are not execution authority.
