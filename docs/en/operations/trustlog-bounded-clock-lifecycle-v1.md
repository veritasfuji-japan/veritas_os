# TrustLog Phase 4C-2C-3 — bounded external clock lifecycle

Baseline `31611fac67394c6ac50eb63ebdb48c6a281582ee`. The external UTC evidence boundary is unchanged in
purpose: provider authentication, exact challenge binding, policy and RTT
validation, runtime-only seal; no execution authority or runtime clock
replacement. Previously the two global registries accumulated entries
without a bound, and proof registration was keyed by object ID and digest
without retaining an exact live-object reference.

The TrustLog signed clock observer now uses managed_external_clock_challenge,
a context-managed, internally generated challenge (128-bit random component
plus a process-local non-repeating 128-bit sequence; 256-bit nonce).
The reserved namespace cannot be entered through legacy caller-selected
registration. Each scope releases its challenge on success or exception.
Maximum 1024 concurrent registered managed challenges; expired slots may
be reclaimed on a subsequent allocation, without reusing their IDs.
Both managed and legacy challenges have a 60-second registration lifetime
measured using process monotonic time, checked before verification and
again before atomic seal/consumption. Existing independent RTT checks
remain intact. Time regression fails closed. No forced cancellation of
a blocked callback. Process restarts/forks are not a durable replay store;
fresh RNG and trusted process/clock isolation remain assumptions.

Compatibility: legacy caller-selected IDs retain process-lifetime
duplicate refusal, including expired or consumed entries. A hard cap of
4096 legacy entries refuses new registrations rather than evicting a
duplicate marker. This is intentionally not a long-lived registration
API; use the generated managed scope for new long-running observers.
Legacy IDs and nonces are limited to 256 and 4096 UTF-8 bytes respectively.
The deterministic fixture continues using legacy registration.

Runtime seals use exact weak object references plus the original proof
digest, under the shared lock; garbage collection releases registry
entries. No equality-based or object-ID-only trust, no eviction of a
live valid proof. Maximum 4096 live registrations; capacity failure
refuses proof creation without consuming the challenge. Existing proof
policy/hash/evidence checks remain. Live proof objects are not time
leases and still must not be serialized as runtime trust. Registry
counts are bounded, not total process bytes or callback resource usage.

Dedicated CI expects 17 new and 391 existing cases (408 total).
The new cases cover 256 sequential allocations, cleanup after failure,
replay after cleanup, namespace separation, repeated RNG output,
managed/legacy/proof capacity, expiry and regression, stale handle
refusal, exact-copy rejection, weak-reference cleanup and concurrent
single-use. No primary ledger, authority, execution path, provider
deployment or clock replacement changes. CI pending. Next: access
control, mTLS and hard transport deadlines.
