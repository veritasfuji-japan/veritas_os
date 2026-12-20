# Phase 4C-2C-5B-2B-3B-3B — provider identity separation

Baseline f4a24ea9ff7769c91f49d60e070d71fc54c129d4. Opt-in public identity manifest binds the exact plan
digest to three roles: custody, clock and status. Each role records server
CA, server leaf, client CA and client leaf DER, PEM and SPKI hashes.
Require all twelve certificate and public-key identities distinct and
custody material equal to existing plan pins. Manifest must match a
separately supplied digest and actual material, not merely role labels.
Retain existing shared-fixture baseline; add two actual separated TLS
network scenarios and six pre-admission substitution counterexamples.
Existing provider endpoint/service pins are still required by the wire
helpers. Manifest admission is a point-in-time check, not a sealed runtime
or a replacement for certificate chain validation. Separate provider
endpoint digests are generated inside the test after ephemeral binding;
no independently managed provisioning or administrator separation is
claimed. Both role-local callbacks to a given provider share that
provider's client identity; per-caller identity separation remains future
work. No private key digests emitted. No cross-host or production effect.
No product or CAGE modifications. 8 new cases + 725 retained = 733 expected.
