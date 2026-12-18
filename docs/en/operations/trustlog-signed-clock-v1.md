# TrustLog Phase 4B-2C — signed UTC interval observation

Baseline `7918ee559f7d528c10e6c11c3dd44749b98699a3`. This opt-in adapter composes the existing
provider-neutral external clock evidence boundary with the existing
HTTPS pinned-head observer. It adds no network provider or runtime
clock replacement and changes no existing callers, execution or
governance policy. The adapter is a reference profile, not a standardized
provider-native protocol or a live independently operated UTC service.

A deployment-controlled policy pins provider ID, source-clock ID, raw
Ed25519 public key, maximum uncertainty, elapsed duration and interval
width. The provider transport is a trusted, separately supplied callback
receiving a fresh random challenge ID and nonce. It returns at most
4096 canonical UTF-8 JSON bytes: exactly payload and signature.
The payload has domain `veritas.trustlog.signed-utc-sample/v1`,
provider_id, source_clock_id, challenge_id, challenge_nonce_hash
(SHA-256 of the UTF-8 nonce), utc_time (ISO UTC Z, optional 1–6
fractional digits), uncertainty_ms (integer). The signature is lowercase
128-character hexadecimal Ed25519 over canonical payload bytes. The
provider must sample UTC after receiving the fresh challenge and before
signing; a valid signature authenticates the assertion, not its actual
clock accuracy. Trust and provider/key identity never come from the
sample. The operator must independently provision an appropriate clock
key and not reuse custody/witness keys; the standalone adapter does not
enforce cross-component key separation or revocation.

Each invocation registers a fresh challenge using the existing
non-executing clock evidence API, verifies the native signature and
binding through the existing approved-verifier, single-use and
monotonic RTT checks, revalidates its runtime seal and artifact hash,
and converts the signed UTC sample into an integer seconds interval.
The lower endpoint is floor(sample minus provider uncertainty); the
upper is ceil(sample plus provider uncertainty plus the whole elapsed
challenge-to-final-check duration, rounded upward to microseconds).
Both endpoints must fit existing nonnegative bounds and the width
must fit operator policy. This is conditional on provider honesty
about uncertainty and sample timing, and a monotonic clock that
conservatively measures elapsed time (no suspend or unbounded rate
error). The final interval is not a guarantee of freshness at later
use. No wall-clock fallback. The callback can block: elapsed checks
refuse late returned results, not a hard end-to-end deadline.

Each observer allows at most two attempts, including failed attempts,
for one verification operation. This leaves the existing clock
challenge/seal registries unchanged; their process-lifetime retention
must be bounded or lifecycle-managed before long-running deployment.
The interval callback fits HttpsPinnedHeadObserver; start/end samples
are separately challenge-bound. The composed report retains its
existing conservative false live-freshness and independent-clock
authentication flags, since generic callers may supply other callbacks.
No portable runtime trust, authority, live provider or production
clock claim is introduced. This PR tests ephemeral signed assertions
and actual loopback TLS, not a deployed independent time service.
Actual provider transport, independent pin management and time
accuracy assurance, full deadline enforcement, durable head service
and production integration remain separate work.

Dedicated CI expects 27 new cases, 13 existing clock boundary cases
and 161 prior phase cases (201 total). Tests include signed but invalid
samples, replay, outward rounding, independent elapsed/width limits
and two real TLS observations with signed time inputs, including expiry
and replay refusal. CI pending at drafting.
