# TrustLog Phase 4C-2C-4A — mTLS and explicit client access

Baseline `0785f6fb99abf18b997a9ea9a1db27b8847b319a`. Add an explicit optional client certificate
access configuration to the existing loopback custody HTTPS reference.
A non-null configuration requires the existing authenticated-status
profile, not a weaker one. Use explicit client CA PEM, TLS CERT_REQUIRED,
and 1–64 unique exact allowed leaf certificate SHA-256 DER digests.
No ambient CA loading or HTTP-header identity. Authenticate and check
allowlist on the accepted socket before HTTP parsing or clock/status
observation. Refused connections close without consuming the evidence
observation budget; authenticated connections remain subject to all
existing read-only, budget, time, receipt, epoch and status checks.
No public bind, write route or deployment change.

The relying party optionally configures absolute distinct client
certificate/private-key paths and an independent exact server leaf
digest. TLS client context preserves explicit server CA and hostname
verification, loads only configured credentials, connects, then
checks the exact server leaf digest before issuing GET. This pin is
checked after TLS negotiation (not before possible presentation of
the client certificate). No fallback or credential discovery. The
operational client requires the existing status profile and selects
trustlog-operational-authenticated-status-mtls-v1. Both observations
must pass the transport checks plus all existing evidence checks.
Report configured client identity use and matching server leaf pin;
does not prove that the remote server required or authorized the
client certificate, or performed its status checks. Legacy profiles
remain available by explicit selection. No runtime activation or
execution authority.

Operator-managed CA, exact pins, private-key protection, trusted
filesystem and certificate lifecycle are prerequisites. TLS validation
uses the local system clock; no independent UTC proof of certificate
validity, online certificate revocation, key rotation or independent
administration claim. Static leaf allowlist changes require explicit
reconfiguration. No hard transport deadline or denial-of-service
protection claim: serial service and per-socket timeout remain.
Unapproved clients can still consume handshake resources, not the
evidence observation budget. No cloud or live provider needed.
Next: bounded request parsing and transport deadlines.

Dedicated CI expects 18 new cases and 408 retained cases (426 total).
Real ephemeral CA/client certificates, approved client end-to-end,
missing/unlisted/untrusted clients and header spoofing, exact server
pin mismatch before GET, post-success revocation, profile refusal and
configuration errors. CI pending.
