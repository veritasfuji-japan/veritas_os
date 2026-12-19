# TrustLog Phase 4C-2C-4B-1 — bounded custody transport

Baseline `15f9c2b8a7c087d754fb3cb4e3bf5b83e78a0f1f`. Strengthen only the serial loopback Custody
HTTPS service, including the existing status and optional mTLS profile.
An independent configurable transport_timeout_ms (100–30000 ms,
default 10000) starts at accepted socket and covers TLS negotiation,
request reading and response writes. Each socket operation is limited
to the smaller of the original max_request_elapsed_ms cap (default
5000 ms) and the remaining absolute monotonic budget. This preserves
the previous per-operation cap even when the new total deadline is
longer. TLS progress and partial
HTTP data do not renew it. Late results are not sent as a fresh
successful response after a deadline check fails. Existing observation
elapsed checks and maximum observation counts are not relaxed.

Read one request head using bounded recv operations, at most 8192 bytes,
2048 bytes per request/header line, 32 headers. Require CRLF framing,
HTTP/1.0 or 1.1, exact request-line shape, ASCII header token names,
no folded/control-bearing headers, one nonempty Host for HTTP/1.1,
no duplicate Host, no double-slash target normalization. Reject bytes
already received beyond the head. This does not assert that no further
bytes could arrive; the connection closes after one request and there
is no body or write route. Existing exact GET route and no-body rules
remain, including duplicate Content-Length and Transfer-Encoding/
Expect refusal. Malformed, oversized or incomplete requests never
reach evidence acquisition. Error responses remain generic, no-store
when sendable; timed-out transport closes without promising an error
response. Access policy is checked before parsing.

The server is still serial, loopback only. The deadline begins after
accept, not while waiting in the OS listen queue. TLS handshake and
socket I/O are bounded under normal OS scheduling and monotonic clock
assumptions; trusted provider callbacks, filesystem/SQLite work and
CPU scheduling cannot be forcibly interrupted. A blocked callback can
still occupy the service. A late callback cannot cause a new success
response after expiry, but bytes already sent cannot be recalled.
No comprehensive DoS, RSS, hard end-to-end deadline, production
deployment or remote enforcement proof. Client DNS/TLS/read deadline
hardening is a separate next step; existing client limits unchanged.
No primary ledger, authorization, execution or external effect changes.

Dedicated CI expects 22 new cases and 427 retained cases (449 total).
Actual loopback TLS tests for stalled negotiation, intermittent header
progress, oversized/malformed headers, EOF, normal subsequent request,
late callback refusal, invalid limits; deterministic deadline
non-renewal and monotonic regression tests. The test TLS client
explicitly requires TLS 1.2 or newer. Three additional cases check
the stricter cap selection, and real stalled handshake and request
head refusal when the original operation cap is shorter than the
connection deadline. CI pending.
