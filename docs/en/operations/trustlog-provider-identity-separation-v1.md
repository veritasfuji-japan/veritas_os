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


## T2B — explicit bilateral manifest agreement candidate (HOLD)

Parent #2763 4261646947e053356b1faaed30d2ab94425e682b; no parent modification. The v1 request
and native Clock/Status signed artifact contracts remain intact. Existing
T1/T2 entrypoints are historical reference profiles, not agreement
profiles. Add explicitly selected v2 client/service entrypoints; v2
requests carry the exact separately pinned manifest digest in a closed
canonical schema. Server compares to its own pin before challenge
consumption, observation or signing. No automatic protocol negotiation,
downgrade or fallback. A v2 response carries an unchanged native artifact
as ASCII text plus a domain-separated signed receipt over manifest digest,
exact request digest and exact native artifact digest, using the existing
pinned provider signer. Client verifies the receipt before returning the
original artifact bytes to existing native observers. Receipt is not
authority, not proof of independent administration, and not exposed as
portable retained evidence by the callback. Both request and response
frame caps remain unchanged (1024/4096); wrapper overhead reduces the
available native artifact size in the strict profile, failing closed.
Existing deadlines, budgets, session marker and TLS checks unchanged.
Session markers and local endpoint/service pins remain v1 identities,
not standalone manifest agreement evidence. This is explicit synthetic
online agreement under provisioned pins and trusted endpoints, not
global enforcement or independent external pin provenance.

Retain all 765 cases including the v1 historical diagnostic. Add two
agreed full integration scenarios, four live v2 service negatives
(mismatched nonlocal manifest and v1 request for each role), two live v2
client-to-v1 service refusal cases, and eight receipt validation negatives
with positive exact-byte control. Expected 781 cases (765 + 16).
No product or authorization modifications. Local execution and CI pending.
No merge; CAGE and dependency audit requirements unchanged.


### T2B follow-up: deadline and admission precision

Verify the response receipt inside the original transport deadline; no
new timing budget is started. Use the same wire canonicalization for
receipt signing and envelope serialization on both ends, leaving native
artifact serialization unchanged. Add three malformed admission controls
(missing manifest, legacy format with manifest, duplicate manifest)
followed by a valid request with the same challenge/nonce to demonstrate
no observation/replay consumption before admission, plus a deterministic
client deadline refusal after actual TLS and receipt verification. The
latter can occur after the service has sent an artifact: no usable client
result, not a claim of no observation or rollback. Expected 785 cases
(765 retained + 20), superseding 781. HOLD.


## T3A — retained receipt transcripts and actual checkout binding (HOLD)

Exact parent #2764 b6c760d3c90de90affc8e4cbfb90ca5eac5841fe. First prepare evidence before expanding
process topology. No new runtime API or cryptographic protocol. In the
two existing agreed integration cases, a test-only delegating observer
retains exact successfully verified v2 requests/responses and correlates
their native hashes with actually returned artifacts. Preserve plan,
manifest, public policy preimages, synthetic challenges/nonces, signed
receipts and native bytes. No private key or TLS session secret. Caller
labels are fixture observations, not authenticated per-caller identity.

The dedicated CI supplies its actual checked-out commit to the agreed
fixture rather than a toy source repository. Existing local measurement
checks source root, exact HEAD, index flags and clean tracked/untracked
status. Before and after the network integration, 14 explicitly named
file-backed loaded module origins and actual source bytes must match the
pinned Git objects. This is bounded source-file/checkout agreement,
not a measurement of in-memory code, Python/dependency integrity,
ignored files, hostile administrators, or all transitive imports.
Ordinary regression contexts without the dedicated external pin retain
the existing synthetic repository. CI refuses missing capture/source
binding, and rechecks both scenarios in a separate Python invocation:
14 exact receipt signatures/bindings, native signatures, request and
artifact correlations, plan/manifest/policy pins, and status sequence.
The CI artifact includes a canonical public synthetic transcript JSON.
The recheck uses existing validators, not an independent trust provider
or an independent implementation. WORM and external provenance remain
unproven. No portable authority or live freshness claim.

Keep the existing 785 test identities, add assertions and a mandatory
post-suite evidence gate; no count inflation. Actual execution pending.
Separate caller credentials, four-role process composition, fixed 12
scenarios and separate hosts remain open. No merge; CAGE and dependency
audits unchanged.


## T3B — explicit caller separation (HOLD)

Exact parent #2765 8192ba16ec55cde86766591b4f21bedf161b42ea. Preserve all earlier reference profiles and
evidence gates. Explicit manifest v2 has fourteen distinct DER and SPKI
identities: custody unchanged, each of clock/status adds a verifier client
leaf alongside the custody client leaf. Same provider-specific client CA
is deliberately retained; four separate leaf keys across the two callers
and providers. Server allowlist must exactly equal the manifest pair.
The v3 request binds caller and leaf DER digest. The service derives
caller and leaf from the actual TLS-authenticated certificate and verifies
its SPKI before reading/processing the request; the parser requires exact
agreement before observation or challenge consumption. Receipt continues
to bind the exact request, including these identities. Native artifacts,
signatures, deadline, sizes and budgets unchanged. No v2 fallback.
Caller assertion is an authenticated credential mapping, not proof of
process identity or independent administration; same OS user still owns
all synthetic keys. The receipt records the provider's assertion under
the existing signer, not an independently attested TLS transcript.

Two added full operational scenarios and fourteen negative controls:
four local wrong-caller repins, four live spoof cases and two live v2
requests against v3 (each followed by valid same-challenge control),
two duplicate identity fields and two incomplete server allowlists.
Retain all 785 cases; 801 expected. Extend actual-checkout capture and
mandatory post-suite recheck to two caller-separated scenarios (14
additional receipt originals, four credential identities, test-observed
authenticated peer correlation). Preserve existing T3A JSON and gate.
No private material retained, no process or host separation yet.
No production/authority or audit policy change. CI pending. HOLD.


### T3B follow-up — independent field mutations and exact request correlation

Add four actual TLS negatives (caller label only and leaf digest only,
for both providers). The real parser must refuse each after mTLS; a
correct request reusing the rejected challenge and nonce must succeed.
Record the authenticated peer tuple at the successfully validated
request parser, keyed by exact request SHA-256, and reconcile it with
the signed receipt transcript and the returned artifact at the
post-suite gate. This is a test-observed correlation, not external TLS
attestation. 805 expected cases (785 retained + 20), superseding 801.
No runtime code changes in this follow-up. HOLD.


## T3C — four fresh interpreter rehearsal (HOLD)

Exact parent #2766 e1148dbfd4dbfcbea39640412c42ae7ba2524bd0. Add two synthetic cases, active and
second_custody_status_revoked, with four fresh Python subprocesses
(clock, status, custody, verifier). Parent generates the synthetic
fixtures and supplies role-specific configuration via inherited pipes.
Only the designated provider receives its own signing seed. Each caller
receives only its own provider client-key paths and its custody-role TLS
material. Private keys remain accessible to the same OS user; this
does NOT establish isolation from a malicious process, independent
provisioning, independent administration, or remote host identity.
No signing/observation requests relayed through the parent. The worker
uses the existing v3 direct loopback TLS transport and measured custody
and verifier paths; no product runtime modifications. Existing budgets,
deadlines, frame bounds and trust contracts unchanged.

Bounded readiness/finish waits, role/PID checks, graceful custody stop,
finite provider loops, explicit zero exit codes, terminate/kill fallback
on failed fixture, and unchanged role input bytes. The retained 14 new
receipts are correlated by exact request hash with provider admission
observations and returned artifacts. Dedicated CI pins real checkout
and rechecks the 14 previously scoped modules plus this worker file
in each process before and after operation. This is file/checkout
agreement, not in-memory attestation. Preserve T3A/T3B artifacts and
post-suite gates; new T3C JSON includes process observations and public
synthetic transcripts, no signing seeds or TLS private keys. 807 expected
cases (805 retained + 2). Only these two scenarios are exercised in this
topology; remaining fixed scenarios, separate hosts and independent
operators are open. Local execution/CI pending. CAGE and dependency audit
remain mandatory; HOLD.


### T3C startup coordination

Wait for all four workers to report readiness before releasing the two
provider accept loops and verifier operation. The startup command is
fixture lifecycle control only; no observation requests or responses
flow through the parent. This avoids consuming provider accept time
during sequential interpreter startup. Existing connection deadlines,
accept timeout, observation and attempt budgets are unchanged. Require
all four PIDs to be distinct and alive together at this boundary.
Expected 807 unchanged. CI pending; HOLD.


### T3C RED correction — verifier fixture decryption context

Run 52216147960 (job 161471083132, tested merge
7965bb69f9e2c3f4f8b295bbcca03a4eb6db5734) reported 805 PASS / 2 FAIL.
Both new cases reached the verifier worker but reported PinnedLedgerError.
The existing https_case fixture encrypts the snapshot using a freshly
generated VERITAS_ENCRYPTION_KEY with provider env. The fresh-interpreter
environment omitted that key. Restore only that per-case synthetic key
and env provider to the verifier subprocess; no ambient environment
copy, no key to custody/clock/status, no key in evidence, no replacement
snapshot, no decryption bypass. This is a source-supported diagnosis;
the red diagnostic reports only the exception class, so exact exception
cause and remediation success still require rerun confirmation.
No changes to existing validation, deadlines, trial inventory (807),
or evidence gate. Failed diagnostic ZIP 18018477004, size 51759,
SHA-256 e7bc04a1b6dcb658b8d95b45a1eda73beb8b659aa5a34f0191f926e5a6dae11d.
Not passing evidence; post-suite receipt gate skipped. HOLD.


## T3D1 — fixed provider-unavailable cases (HOLD)

Exact parent #2767 5f80737f2038cd95a9d42a0527855b85e5ebf8c6. Extend the existing four-process fixture with
the fixed plan cases clock_provider_unavailable and
status_provider_unavailable. Start all four workers and verify distinct,
simultaneously alive PIDs; deliberately stop the designated provider,
require clean exit and closed listener BEFORE verifier starts. Other
workers remain alive at that boundary. For clock unavailable, keep the
unaffected status listener open until operation ends, with no observations.
For status unavailable, clock must return one genuine signed receipt
before the status connection refusal. No new runtime path or injected
fake transport response. A delegating spy at the actual pinned request
records ConnectionRefusedError, exact request bytes/hash, caller, port,
challenge/nonce and elapsed time. The caller records the normal
transport-unavailable error; the existing verifier must refuse, with no
retry, no verifier provider callback and no usable result.

Clock unavailable: zero receipts, one failed clock attempt, no status
attempt. Status unavailable: one valid clock receipt, one failed status
attempt. Require exact counts, correct shutdown ordering, original input
hashes unchanged, actual source scope, successful worker exit and all
existing T3A/B/C gates. The new post-suite gate rechecks 2 refusal
observations plus 1 receipt and native signature, not a signed receipt
for an unavailable service. Total 809 expected (807 retained + 2).
Total expected signed receipt count 43 (42 retained + 1).
Synthetic orderly shutdown, not abrupt host failure, remote network
partition or independent attestation. Other eight fixed cases remain.
No changes to product runtime, existing limits or CAGE/dependency audits.
Local execution/CI pending; HOLD.


## T3D2 — replay and TLS identity counterexamples (HOLD)

Exact parent #2768 76d62f1d2dd989fdc9b527d5753c762ebd5e1f11. Add three fixed cases, retain all 809
identities and previous evidence gates. All four workers ready and alive.
For replayed_status, the custody callback obtains two genuine v3 status
responses, but on its second status callback returns the first exact
native artifact to the existing native observer. Record both digests,
new challenge/nonce, and actual native epoch_status_binding_mismatch.
Six genuine transport receipts (three clock, three status); the fresh
third status response was obtained at the transport boundary, NOT
accepted by the native observer. This is deliberate callback-boundary
replay injection, not an assertion that v3 accepted an old wire receipt.

For wrong_server_pin, reissue the same custody server CSR under the
same synthetic CA (different DER, same SPKI), inject the alternate
leaf into the actual server SSL context after measured staging; original
pins and staged bytes unchanged. Existing verifier require_server must
reject the actual TLS peer with custody_server_pin_mismatch. For
unlisted_client, after measured configuration deliberately load the
fixture's CA-valid unlisted client into the actual verifier context;
the real server require_peer must reject its actual DER with
custody_client_not_allowed. No modification to the native checks.
In both TLS cases: zero provider observations, no parsed HTTP head,
no signed receipts, no usable verification result; both idle provider
listeners retained until completion. Retain public certificate preimages,
actual peer DER, pins and refusal reasons. Post-suite gate rechecks
issuer signatures, certificate digests and same-SPKI property (not
independent network capture or full chain validation). Preserve original
input bytes, exit codes and source scope. All fault injections test-only;
no production code changes or new runtime authority. 812 expected
(809 + 3), 49 expected receipts (43 + 6); seven of twelve scenarios
implemented in this topology if CI passes. Remaining five open.
Local execution/CI pending. Existing audit constraints unchanged. HOLD.


## T3D3 — rollback and divergent signed history (HOLD)

Exact parent #2769 326ed1576f101a7c1c36cceb7920dc82d4498f62. Retain 812 tests. Add two four-process
fixed cases. First custody observation reads the measured original
and succeeds. On the second, inject only the alternate database path
at the native read boundary; existing measured source/staged bytes,
expected pin and native verifier remain unchanged. Rollback alternate
is the existing genuine sequence-1 SQLite backup; exact fixed
sequence-2 head required. Native current_pin_mismatch required.
Epoch divergence uses two genuine root-signed epoch-2 renewals of
the same genesis, with differing expiry, independently valid under
their own exact anchors; only branch A is pinned, branch B substituted
for retained input at the second custody observation. Native
trust_epoch_current_pin_mismatch required, not a claim that two
different histories both satisfy the same exact anchor. Source
history remains A. Positive fixture validation of alternate histories
under their own pins occurs before the operation. Both cases must
REFUSE at second custody observation, with three clock and two status
receipts, no second verifier observation, all four child exits zero,
originals and alternate export bytes unchanged. Retain signed history
record preimages, expected/alternate pins, measured and selected file
digests, first successful read and exact rejection. Post-suite
rechecks signed chains using existing validators and correlates
observations and receipt originals; not an independent DB export
attestation (raw SQLite alternates not retained). Deliberate test-only
read-path substitution, not bypass of staging or proof of hostile
same-user isolation. 814 expected, 59 expected receipts, 9/12 fixed
cases if CI passes. No production runtime change. Remaining three
fixed cases open. Local execution/CI pending; HOLD unchanged.


## T3D4 — interrupted frame and slow response (HOLD)

Exact parent #2770 f1e5727df84d310588e3d802c873cb4216bb569d. Two additional fixed cases using the
four fresh processes. Both first custody/verifier observations succeed.
On the third Status admission (second custody status), generate a
genuine native signed artifact and v3 signed receipt via original
service. At the test-only frame construction seam, interruption
returns original declared length plus exactly 32 response bytes,
then the real TLS connection closes; delay sleeps two seconds before
returning original complete frame. Actual pinned client transport
and original 1500 ms endpoint deadline remain unchanged; no fake
clock or simulated exception. Delegating recv probe records actual
TLS bytes without modification. Require incomplete frame or actual
timeout respectively, no usable artifact, no retry, final REFUSE,
three clock/two successfully received status artifacts per case,
and all child exits zero. Ten received receipts plus two distinct
provider-generated but unaccepted receipts; never count the latter
as received. Server result ARTIFACT_SENT means only its actual
sendall path returned; for injected truncation this is the shortened
frame, and for delay delivery may be unknown. No full delivery claim.
Retain exact generated response, frame supplied to sendall, admitted
request, observed read bytes, error and elapsed. Delay observation
allows 10 ms measurement tolerance around 1500 ms, not a change to
the enforced timeout. Post-suite verifies both generated signatures
separately, correlation and refusal. Same-host/user synthetic
fault injection, not independent packet capture or host attestation.
816 expected, 69 received receipts plus 2 generated/unaccepted.
11/12 fixed scenarios if CI passes. Local runtime/CI pending.
No product runtime or audit changes. HOLD.


## T3D5 — fresh session after failed transport (HOLD)

Exact parent #2771 900b547bb93be18852fbabf00439616ed4f6f12e. Add one fixed case without changing
the prior 816 test identities. Reuse the existing four-process
interruption scenario as session A (REFUSE, five received receipts
plus one provider-generated unaccepted). Wait for all four workers
to exit normally. Retain both actual fsynced startup marker files.
Launch two fresh provider interpreters against the exact old plan,
manifest, service configuration and retained directories. The
original service startup must refuse provider_session_already_used,
without yielding a listener, observations or admitted requests;
marker bytes unchanged. Then session B has a fresh UUID-based
session ID, new plan/manifest pins and new endpoint/service pins
as required; all input exports, history/epoch pins, keys and TLS
identities unchanged. Run four fresh workers with the healthy
scenario, using the SAME retained directories, requiring eight
new received receipts, ACCEPT and clean exits. Preserve both old
marker bytes; require two new marker files with exact expected
identity and canonical content. All 14 challenge/nonce pairs unique
across A/B. Two local contract controls reject the exact prior
request and prior signed response under B, not wire replay tests.
The post-suite gate reuses complete T3D4/T3C checks for both
phases, independently recomputes marker identities/config pins and
repeats cross-session controls. No automatic restart, no deletion of
markers, no cached positive result, no production authority.
817 expected (816+1), 82 received receipts (69+13), three generated
unaccepted (2+1). Twelve fixed cases implemented if CI passes;
T3D6 consolidated matrix and independent original-byte review still
open. Same host/user, local retained marker not rollback-proof or
external immutable custody, not an actual crash or separate host.
Local runtime/CI pending; existing product/audit conditions unchanged.


## T3D6 — fixed scenario evidence index (HOLD)

The exact #2772 parent passed 817 tests; artifact 18056372274,
SHA-256 0e6ab4830539104327ef32c6424ff34a6947e0b397ed19931b556de8cda9de88.
Freeze the sorted canonical test identity roster digest and the 60
source path inventory digest from that original, not just counts.
After all existing cryptographic and scenario gates succeed, a new
stdlib index step correlates all 16 JUnit transcript properties with
eight reports, normalizes the sole fixed scenario alias
second_custody_status_revoked -> second_status_revoked, and requires
exact 12/12 coverage with 2 ACCEPT / 10 REFUSE. Keep 28 reference
receipts separate from 54 four-process received receipts; 3 generated
unaccepted, 2 failed unsigned requests, 87 unique requests, 54 child
exit records. Require exact per-group receipt counts and bind report
bytes and scenario rows by SHA-256. Compare all 60 inventory file bytes
against Git plus this index script, workflow and pyproject (63).
Six structural negative controls use copies only. The new index is
not a second independent cryptographic verifier; it runs after and
depends on the existing mandatory signature/semantic gates. It does
not authorize merge, cross-host execution or external effects.
T4 handoff: pin candidate and tested merge separately, retain exact
artifact and index, independently repeat original-byte verification,
provision separate Mac/Linux VM role credentials and input exports,
explicitly agree network topology, fixed conditions and execution scope
before running. No claim of independent administration, runtime
attestation, live revocation/UTC, external immutable storage or
production readiness. All prior holds remain. 817 identities retained;
no new product code or runtime test cases. CI pending.
