# Phase 4C-2C-5B-2B-3B-3A: measured same-host network composition

Baseline b3b1d23e7d8fa84c4a2d56f09660653f9d291c7c. Test-only integration: actual synthetic signed history,
epoch records, encrypted ledger and witness, plan preimages, measured role
inputs and public configuration wrappers, actual IPv4 loopback mTLS provider
services and custody HTTPS. Two role-local client callbacks per provider,
four service observations for the active scenario. Negative scenario
returns REVOKED on custody's second status observation, with three signed
clock and status responses and no positive verifier result. Assert exact
artifact identities, distinct challenges/nonces and unchanged source
material; bounded thread shutdown and retained session markers.

Fixture computes pins before admission in the same trusted process. TLS
material is reused among the synthetic listeners, not separately managed
provider identities. Synthetic UTC is constant by design, not a real clock.
Fixture Git identity is a small temporary checkout, not attestation of
the running source; CI separately records the actual tested commit.
No cross-host, independent administration, real UTC, live revocation,
production execution, or all twelve scenarios are claimed. This is the
first integrated baseline, not the final deployment rehearsal. Existing
production and CAGE paths unchanged. Two added cases + 723 = 725 expected.
