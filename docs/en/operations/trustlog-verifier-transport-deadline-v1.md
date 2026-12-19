# TrustLog Phase 4C-2C-4B-2 — verifier transport deadline

Baseline `42f52ec10ee0be9f731541cdac0246a61d205284`. Keep the read-only pinned-head observer API and
existing 0.1–10 second timeout (default 5 seconds). Replace buffered
HTTP response acquisition with one monotonic transport budget for TLS
context preparation, DNS return check, TCP connection attempts, TLS
handshake, request write, bounded response head and exact body receive.
Before each socket operation set the remaining budget; after each
operation refuse expired results. Partial data does not extend the
deadline. Resolve once (at most 32 returned address entries); TCP
address attempts share the remaining budget. No retry after TCP
connection, failed TLS/pin, or GET; no redirect or proxy discovery.

Preserve TLS 1.2+, explicit CA and hostname/SAN verification, operator
configured client identity and exact server leaf pin before GET.
Pin is checked after handshake, not before possible presentation of
client credentials. No remote mutual authentication proof. Require
one HTTP/1.0 or 1.1 status 200 response with strict CRLF head; at most
8192 head bytes, 2048 bytes per line and 32 headers. Reject folded or
control-bearing headers, invalid field names, duplicate Content-Type
or Content-Length, encoding/transfer framing, non-JSON content type,
missing/invalid/oversized Content-Length and truncated receipt.
Existing body limit 8192 bytes unchanged. Reject surplus bytes already
received with the body; do not read beyond the declared length or wait
for EOF. No claim of detecting bytes sent later. Close on all exits.
Receipt signature, exact pin, scope, sequence, independent UTC and
final observation elapsed checks remain unchanged. Failed transport
does not invoke the UTC callback or return a head observation.

DNS resolution, trust configuration file reads, local CPU scheduling
and trusted UTC callbacks are not forcibly cancellable. DNS return
after expiry is refused before TCP. The overall elapsed check includes
receipt and clock checks but does not stop a blocked callback. This
is a bounded socket I/O reference under normal OS scheduling and
monotonic clock assumptions, not a guaranteed hard end-to-end deadline,
DoS guarantee, independent deployment or execution authority. No
primary ledger, runtime or external effect changes.

Dedicated CI expects 16 new cases plus 449 retained cases (465 total).
Real ephemeral TLS response header/body trickle, strict response
framing/size failures, valid fragmented response; deterministic buffered
surplus, late DNS refusal and shared TCP address attempt budget.
Existing full mTLS/status and custody service regressions retained.
CI pending.
