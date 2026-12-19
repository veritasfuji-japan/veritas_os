# Phase 4C-2C-5B-2B-1 — bounded authenticated provider client

Baseline `cee2b0a5523cb653e6b7415e3a0c5a807e61e42e`. Synthetic opt-in rehearsal only. The new client
binds actual immutable clock/status policy identities and raw public
key digests to the externally pinned v1 plan, refuses a transport timeout
larger than policy elapsed limit, and supplies the existing signed
observers with raw artifact bytes. It is not a provider implementation
or a service launcher. No production code or CAGE gate changes.

Each operator must separately provision an explicit provider CA digest,
exact provider server leaf digest, DNS SAN, local client certificate and
key, and a private loopback forwarding port. These are NOT the v1
plan's custody TLS pins. Do not derive them from a peer response.
Provider endpoint pin freeze and actual measured-input-to-launch
binding are still required before cross-host execution. No DNS lookup,
proxy, public listener, tunnel creation or remote administration.
Client certificate configured does not establish remote enforcement.

Protocol: one TLS connection per request; 4-byte unsigned big-endian
length then canonical ASCII JSON request (max 1024 bytes); keys format,
kind, session_id, plan_sha256, policy_sha256, challenge, nonce. The
response is one 4-byte length then raw signed artifact (1..4096 bytes).
Never accept a response merely because TLS succeeded. The existing
clock/status observers independently verify signature, challenge, nonce
and policy/epoch binding. Provider must sample actual time or state
after request; a server implementation and capture are later work.
No cached artifact, automatic retry, or trust enrollment. Two attempts
per callback including failed transport; duplicate challenge or nonce
refused. Absolute monotonic budget covers local TLS context setup,
loopback TCP, TLS handshake, writes and framed reads; trusted local
filesystem/configuration calls are not forcibly cancelled. No claim
of continuous validity, independent administration, remote enforcement
or execution authority.

Dedicated CI: 15 new synthetic client cases + 572 retained = 587.
Real loopback TLS test fixture only; no Mac/VM result.
