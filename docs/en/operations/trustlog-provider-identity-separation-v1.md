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


## T1 — manifest-bound runtime TLS profile (candidate)

Baseline bc77957c3afa224dd3cde4879538bcd418265122. The two separated network cases now
use explicit manifest-bound entrypoints on both provider sides. The
shared baseline retains its original legacy entrypoints and is NOT a
manifest-bound profile.

The new entrypoints require exact retained manifest bytes and a separate
expected SHA-256, check canonical closed schema, all twelve distinct DER
and SPKI identities, and the custody pins in the plan. Only the relevant
role's manifest identities are used by the existing TLS transport and
service. No remote private material is needed to parse the manifest.

Client: require the server CA PEM, server leaf DER and client certificate
PEM to match the manifest and the existing external endpoint pin. Recheck
at each request and inside the captured-certificate load callback. Server:
require client CA PEM, exact singleton client leaf allowlist and local
server certificate PEM to match the manifest and the existing external
service pin before session consumption and listener creation. Check the
captured certificate at actual SSLContext loading. Existing peer
authentication, signer-policy checks, limits and session rules remain.

A newly computed endpoint/service digest alone cannot authorize another
TLS role against the fixed manifest. Hostname, port, timeouts and budgets
remain independently pinned by the existing endpoint/service contracts;
this is not an external endpoint provisioning or host attestation proof.
Fixture endpoint pins are still computed at startup; both caller roles
still share each provider's client identity. Custody TLS remains bound by
its existing plan/profile. No hostile same-user/root, continuous file
integrity, independent administration, external effect or live authority
claim. Legacy reference APIs remain callable; the strict profile is
explicit and does not globally enforce all callers.

13 new negative cases: 4 repinned client-side substitutions, 4 repinned
server-side substitutions, 4 malformed/missing/mismatched manifest
contracts and 1 client certificate mutation after binding. Existing
positive and revoked cases run with the strict profile. 746 expected
tests (733 retained + 13). Real cross-role socket counterexamples and
same-SPKI reissue counterexample remain T2. CI evidence is pending.


### T1 follow-up: identity metadata consistency

Recompute DER/PEM/SPKI identities for locally held CA and leaf certificates
on each side, and DER/SPKI for the actual TLS peer before sending or
processing application data. The captured PEM digest check remains
mandatory at load. A self-inconsistent manifest is not proof of role
separation merely because all its digest strings are distinct. Add four
local SPKI counterexamples, two deterministic captured-certificate
substitutions at the load callback (not an OS race experiment), and two
actual TLS peer SPKI refusal cases. No observation callback or usable
artifact is allowed for these peer failures. 21 added cases in total;
754 expected tests (733 retained). Full cross-role socket substitution
and same-key reissue tests remain T2. No new trust enrollment or guarantee.


## T2 — actual TLS counterexamples and manifest agreement diagnostic (HOLD)

Exact parent a982225025fb9d1200e21e1896bf9f17e992e130 (unmerged #2762); main bc77957c3afa224dd3cde4879538bcd418265122.
Only tests, exact expected inventory and this document change relative to T1.

- Two cross-role live-listener connections (clock to status and status to
  clock): locally valid and pinned source configuration with the other
  service's actual port. The live service must return REFUSED.
- Six direct TLS peer negatives: wrong client CA/leaf, a valid but unlisted
  client leaf signed by the target CA, and wrong protocol request role for
  each service. Parser and peer gate spies delegate unchanged to the real
  validators; the wrong-role case must reach the parser. The unlisted case
  must pass TLS but reach and fail the exact peer leaf gate. For all eight
  socket negatives the same
  listener must subsequently send an authentic challenge-bound artifact
  for a correct role, with exactly one observation total and results
  REFUSED then ARTIFACT_SENT. No observation for the negative.
- Two actual OpenSSL reissued certs using a different role's existing CSR
  and key, with valid CA chains, unique DER identities and equal SPKI.
  Require rejection by the existing manifest separation contract.
- One explicit diagnostic: two valid separately pinned manifests agree on
  the clock role but differ on the status role. Existing clock transport
  does not send the complete manifest digest, so it is expected to accept
  the clock request. This is a known limitation, not a security success.
  The test records the actual discrepancy, both manifest hashes and
  global_manifest_agreement_verified=False. Do not treat this case as
  evidence of bilateral manifest agreement. Do not remove it merely to
  make a future gate green; review its expected outcome when implementing
  an explicit shared manifest agreement contract.

Ten refusal cases and one limitation observation added; expected 765
test cases (754 retained + 11). No new provider or production behavior,
no root enrollment, no independent administration, no execution authority,
no host attestation. Actual tests not yet executed for this revision.
The existing protocol binds plan, role and policy but not the whole
identity manifest across peers. T1/T2 remain Draft/HOLD; full manifest
agreement and caller identity separation remain open. Do not merge based
on a green diagnostic suite. CAGE historical review and dependency audits
remain mandatory, unmodified and unresolved.
