# TrustLog Phase 4C-2A — bounded custody HTTPS service

Baseline `fcdf8afcf3b691487af4f5748aaffb79cfaf3448`. This is a loopback-only, serial, short-lived
reference service, not a production deployment or new VERITAS API route.
It serves the existing client contract GET /v1/trustlog/snapshot-head/latest
using the actual separately retained SQLite history, not preloaded receipt
bytes. The operator supplies the independent exact HistoryPin, scope,
public key, TLS certificate/private key paths and signed UTC policy and
transport. No receipt signing key is loaded. Custody and clock keys must
differ. The fixed pin cannot advance from a request.

Every eligible GET obtains a new challenge-bound signed clock sample,
reads and verifies the entire persisted history using the independent
pin, checks the exact receipt signature and extends the upper time bound
conservatively using elapsed time before checking freshness again. Return
exact receipt bytes with one Content-Length, application/json, no-store,
and connection close. No cached success on failure. Wrong routes,
unsupported methods and body framing are refused. Error bodies are
generic, request logging suppressed. No write or publication route.
A finite budget of 1–16 eligible observations includes failures and
prevents unlimited clock-registry growth per service instance.
The caller explicitly manages serve/shutdown and context lifetime.

IPv4 loopback only, TLS 1.2 or higher, server authentication by the
existing pinned-CA client. No client authentication; local processes
can read signed receipt metadata and exhaust the budget. Use only on an
isolated test host with trusted directory ancestry, process, TLS
configuration and operator callbacks. No external bind or automatic
startup. Socket timeouts are per operation; elapsed checks refuse late
results but do not interrupt blocking callbacks or slow clients.
The service does not prove provider accuracy, independent administration,
global latestness, durable pin lifecycle, key revocation, atomic capture,
WORM content or execution authority. Repeated service creation in the
same process is not a global registry bound. Production access control,
deadline enforcement, bounded lifecycle, external pin retention and
deployment remain separate prerequisites.

Dedicated CI expects 21 new cases plus 219 retained cases (240 total).
Real SQLite, encrypted snapshot, TLS and ephemeral signing keys;
including an actual service-backed operational verification, restore
and mutation refusal, expiry, clock failure, malformed requests and
observation-budget exhaustion. No external provider or cloud contact.
CI pending at drafting.
