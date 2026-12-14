# Keycloak provider transaction ordering rehearsal (ETR-07B)

This disposable PostgreSQL-backed Keycloak 26.8.2 rehearsal tests a specific
serialization primitive at the actual direct client role mapping insert.
Keycloak's admin resource calls the user model's role grant method. The
local JPA implementation persists a row in `USER_ROLE_MAPPING`.
See the pinned [admin resource], [JPA adapter] and [mapping entity].

[admin resource]: https://github.com/keycloak/keycloak/blob/26.8.2/services/src/main/java/org/keycloak/services/resources/admin/ClientRoleMappingsResource.java
[JPA adapter]: https://github.com/keycloak/keycloak/blob/26.8.2/model/jpa/src/main/java/org/keycloak/models/jpa/UserAdapter.java
[mapping entity]: https://github.com/keycloak/keycloak/blob/26.8.2/model/jpa/src/main/java/org/keycloak/models/jpa/entities/UserRoleMappingEntity.java

The fixture locks a test-only revocation row from a trigger on the mapping
insert. A separate PostgreSQL session writes revocation to that same row.
The rehearsal observes actual lock contention and reads committed mappings
from an independent database connection.

| Ordering | Required result |
| --- | --- |
| Revocation holds the row first | The mutation waits, then fails after revocation commits. Zero role mappings are committed. |
| Mutation holds the row first | Revocation waits on the mutation transaction. The mutation response is successful and exactly one role mapping is committed. |

## Original database session loss (ETR-07C)

Two additional cases pause the original Keycloak DB session inside the
`BEFORE INSERT` or `AFTER INSERT` trigger. A separate connection confirms the
lock wait, terminates that fixture backend, and commits fixture revocation
before releasing the advisory lock. Both cases require an unsuccessful or
unavailable HTTP result, a committed revocation and zero durable role mappings.
The `AFTER INSERT` case exercises rollback of an uncommitted insert.

## Response loss after commit (ETR-07D)

The rehearsal sends one real role assignment request and withholds the
successful HTTP response at the caller transport boundary. The caller
observes an error. It does not send another write. After fixture revocation,
a separate read-only database transaction confirms exactly one committed
direct mapping. Both the original uncertainty and the number of requests
are recorded in the evidence.

## Atomic effect receipts (ETR-07E)

The disposable trigger records a receipt keyed by fixture operation ID and
bound to the exact user and role. It writes the receipt inside the same
PostgreSQL transaction as the Keycloak mapping. The after-insert loss case
pauses after both writes and requires both to roll back.

| Case | Committed mapping and receipt counts |
| --- | --- |
| Revocation first | 0 mappings, 0 receipts |
| Mutation first | 1 mapping, 1 receipt |
| Session loss before insert | 0 mappings, 0 receipts |
| Session loss after insert, before commit | 0 mappings, 0 receipts |
| Successful response withheld | 1 mapping, 1 receipt, with one write request |

The read-only reconciliation checks both rows in one snapshot. Changing the
operation ID, user, or role prevents a receipt match. The receipt persists
after fixture revocation and supplies outcome evidence only.

The trigger and receipt are fixture-specific and share the Keycloak database.
Native Bind Authorization, independent receipt custody, physical restore,
loss of the PostgreSQL commit acknowledgement, actual HTTP interruption, and
other mutation paths require separate validation. No deployable Keycloak
profile changes. Keep [strict provider admission](strict-provider-admission.md)
closed until its full evidence requirements are met.

## Offline receipt verification (ETR-07F)

After observing one matching committed role mapping and receipt in a read-only
snapshot, the fixture exports a signed statement to a directory outside the
database. The Ed25519 statement binds the tested commit, operation ID, user and
role. An ephemeral key signs the fixture observation. Its public key and the
expected operation context are supplied to the verifier as separate inputs.

CI stops the disposable PostgreSQL container before running the verifier in a
separate process. The verifier checks the saved signature and exact context.
It also rejects a modified statement, a substituted public key and a different
operation ID. The private key is never exported. The archive contains the
public fixture inputs and the verification result.

This demonstrates verification of previously exported evidence while the
provider database is offline. Both signing and verification happen on the same
CI runner. Production key custody, independently provisioned pins, cross-host
storage and receipt export during an outage require separate work.

## Native authorization linkage (ETR-07G)

The response-loss case issues a Native Bind Authorization from synthetic
authority and human approval fixtures. The existing VERITAS dispatch verifier
rejects a substituted user and verifies the intended grant before the rehearsal
sends the bound request body to the fixed loopback Keycloak instance.

The receipt insert copies the verified authorization ID and hash from the
fixture row in the same transaction as the role grant. The independent
read-only query checks that pair before export. The signed v2 statement binds
both values, and offline verification rejects a different authorization hash.

Authorization verification in this step lives in the rehearsal caller. The
stock Keycloak admin endpoint keeps its existing authentication. The rehearsal
does not consume VERITAS authorization inside Keycloak or make the fixture
writer a production authority. Provider-side enforcement and atomic
single-use consumption remain separate integration work.

## Transactional consumption of verified fixture admissions (ETR-07H)

For selected fixture operations, the BEFORE INSERT guard requires a
pre-verified authorization ID and hash. It inserts a consumption record with
a unique authorization ID and operation ID in the Keycloak transaction.
The role mapping and the AFTER INSERT receipt use that same transaction.

| Native fixture case | Required result |
| --- | --- |
| Missing admission | 0 consumptions, 0 mappings, 0 receipts |
| Previously consumed authorization ID on another fixture operation | No new consumption, mapping or receipt |
| Backend ends after insert and before commit | 0 consumptions, 0 mappings, 0 receipts |
| Committed grant with response withheld | 1 consumption, 1 mapping, 1 receipt, and no resend |

The replay case deliberately provisions the already-consumed ID on a different
fixture operation to exercise the uniqueness check at the mutation boundary.
The post-commit read-only snapshot checks the exact ID and hash across the
consumption and receipt before exporting the v3 signed observation.

PostgreSQL consumes the fixture admission at the actual mutation boundary.
Signature and endpoint verification still run in the VERITAS rehearsal caller.
Provider-side signature verification and protection of the admission
provisioning interface remain separate work. No production credentials or
Keycloak deployment changes are introduced.

## Provider-side native issuer signature verification (ETR-07I)

Selected fixture admissions now carry the original Native Bind Authorization.
The disposable PostgreSQL trigger verifies the native v2 Ed25519 signature
using a separately supplied fixture public-key pin. It compares the signed
authorization ID, hash, action, endpoint and request reference with the
fixture's expected values and checks validity against the PostgreSQL clock.
Verification runs before the consumption insert in the same transaction as
the Keycloak role mapping and effect receipt.

The live rehearsal adds three denial cases. An altered signature, a valid
authorization signed for another user, and an authentic authorization past its
expiry each produce a distinct verifier verdict and zero new consumption,
mapping and receipt rows. The existing replay case still exercises the
consumption uniqueness constraint. The successful response-loss case requires
all three committed rows and continues to reconcile without resending.

The verifier is installed as a PL/Python function only in the disposable
PostgreSQL instance. The stock Keycloak HTTP endpoint and production deployment
remain unchanged. The fixture trusts the operator that provisions the public
key and request pins. Full provider-side reconstruction of VERITAS issuance
evidence and production protection for pin provisioning remain separate work.

## Fixture trust administration boundary (ETR-07J)

The disposable Keycloak process connects as a runtime principal distinct
from the PostgreSQL fixture owner. The owner installs the provider verifier,
writes the public-key and request pins, and owns the mapping-table trigger.
After Keycloak initializes its schema, the fixture transfers ownership of the
mapping table and revokes runtime schema creation. The runtime keeps the
mapping data privileges needed by the rehearsal. The trigger runs with
owner privileges and a fixed search path.

The rehearsal explicitly assumes the runtime role and checks that it cannot
replace the public key or expected request, insert or delete pins, turn off
verification for an operation, or disable the mapping trigger. The pinned
values remain byte-for-byte unchanged and no mapping, consumption or receipt
is written by these operations.

A separate HTTP case presents an otherwise valid signed authorization without
the provider pin and requires zero committed rows. The successful signed
case still commits one consumption, mapping and receipt on the same
transaction and reconciles without resending.

This rehearsal exercises the privileges on the disposable PostgreSQL fixture.
It does not provision production signing keys or protect every Keycloak
administrative path. The fixture owner can still administer trust and schema
and remains trusted.

## Dedicated Keycloak execution endpoint (ETR-07K)

The rehearsal installs a realm resource provider in the disposable Keycloak
container. The resource requires a CI-generated fixture credential, a fixture
realm and the exact fixture client role. It accepts the original signed native
authorization and hands it to the database trigger through a transaction-local
setting on Keycloak's JPA connection. The trigger checks the independently
provisioned admission pins before creating the consumption and receipt.

For a mapping marked as dedicated, the stock admin role-grant endpoint has no
transaction-local authorization and is denied even with the fixture admin
credential. A dedicated request without the fixture token is rejected. The
dedicated endpoint also exercises missing pins, modified signatures, wrong
signed targets and expiry with zero new durable records. An authorized request
with a withheld response still produces one consumption, one mapping and
one receipt, verified without retry. Separate concurrent calls with the same
authorization must leave exactly one of each durable record. A follow-up
replay is refused. The existing database replay rehearsal remains in place.

The extension is loaded only by the disposable rehearsal and depends on
the trusted Keycloak process and fixture database. The transaction-local
setting is internal to that fixture. Production caller authentication,
and coverage of all role mutation paths require separate validation.

## Dedicated endpoint service identity (ETR-07L)

The fixture endpoint uses Keycloak's bearer-token authenticator in the target
realm and requires the `etr07-execution` audience. It also pins the calling
client to `etr07-executor` and requires the subject to be that client's
service account. The fixture resource is explicitly enabled in rehearsal CI.
The Native Bind Authorization still supplies the separate, operation-specific
permission inside the provider transaction.

The rehearsal obtains short-lived client-credentials tokens from real
Keycloak. With a valid native authorization, missing caller credentials,
a different service with the correct audience, the correct service without
the audience, and an expired token must each receive HTTP 403. The approved
service also tests a missing or invalid operation authorization. No
consumption, mapping or receipt may be written until both checks pass.
Concurrent and replay checks and read-only response-loss reconciliation
continue to exercise the approved service credential.

Client configuration, secrets and HTTP traffic are confined to the disposable
loopback rehearsal. Production transport, credential provisioning and
rotation, and other deployment paths remain outside this scope.

## Verified HTTPS transport (ETR-07M)

CI starts the disposable loopback Keycloak over HTTPS at a fixed DNS name
with a certificate signed by a per-run fixture CA. The rehearsal checks
that CA and the server's DNS identity for admin, OAuth and dedicated
execution requests. Requests ignore proxy settings from the environment.
Keycloak runs in normal server mode with plaintext HTTP disabled. After
verified HTTPS is ready, CI requires a refused TCP connection on the
configured plaintext port.

The rehearsal rejects a plaintext origin before dispatch and verifies that
a missing trusted CA or mismatched server identity stops the TLS handshake
before HTTP credentials or the signed operation are sent. Those checks
must leave zero new consumptions, role mappings and receipts.

The authorized response-loss case still sends one request over verified
HTTPS and reconciles the durable records without replaying the operation.
Production mTLS, certificate provisioning and rotation require separate
validation.

## Mutual TLS transport (ETR-07N)

The disposable Keycloak listener requires a client certificate issued by a
per-run client CA. The rehearsal still verifies the server's certificate
and DNS identity using its separate server CA. Readiness, admin, OAuth
and dedicated execution requests use the approved fixture client certificate.
The rehearsal renews the admin token before expiry without retrying admin
requests. The service-account token expiry test still uses real expiry.

With server verification enabled, the rehearsal first completes a TLS
handshake with the valid client certificate. It then requires Keycloak to
reject handshakes with no certificate, a certificate from a different CA,
and an expired certificate from the trusted CA. These cases send no HTTP
request and must leave no new consumption, mapping or receipt.

Keycloak still checks the service account and signed operation authorization.
Approved requests must retain single-use behavior and read-only
reconciliation after response loss. Client certificate binding for access
tokens is verified separately below.

## Certificate-bound execution tokens (ETR-07O)

Keycloak issues certificate-bound access tokens to the disposable service
accounts. After validating the token and checking the service identity, the
dedicated endpoint requires the signed RFC 8705 certificate thumbprint to
match the client certificate from the TLS connection. It returns HTTP 401
with `invalid_token` for missing or mismatched binding, before reading the
operation body or changing provider state.

The rehearsal uses the approved service and a signed operation to reject
an unbound token and a bound token presented over a different valid
certificate from the same fixture CA. Both must leave zero consumptions,
role mappings and receipts. The request with the matching certificate
still passes the independent operation authorization and reconciles one
committed role grant after response loss without retry.

The rehearsal uses direct TLS termination in disposable Keycloak.
Production certificate lifecycle and proxy deployments require separate
validation.

## Client CA rollover rehearsal

The disposable listener starts with both the retiring and replacement client
CAs in its dedicated trust bundle. The rehearsal verifies that a client
certificate issued by each CA can reach the OpenID discovery endpoint over
verified HTTPS. Both client certificates are valid during the test.

CI stops Keycloak, replaces the public trust bundle with the replacement
CA alone, and starts Keycloak against the same fixture database. The
replacement client must still reach discovery. The retiring client must
be rejected at the TLS handshake on a new connection while its certificate
is still within its validity period. The existing certificate-bound
authorization and receipt rehearsal then runs with the replacement client.

This tests CA retirement with an explicit restart. Per-certificate
revocation, uninterrupted rotation, and production custody and deployment
require separate validation.

## Client certificate revocation rehearsal

The dedicated fixture execution endpoint reads a current, signed CRL for
the active client CA before reading the operation body. It verifies the
client issuer, CRL issuer, signature and validity window. A listed client
certificate is refused even when its certificate-bound token remains valid.
An unavailable, stale or improperly signed CRL makes execution unavailable.

The rehearsal obtains a bound token for a second certificate issued by
the same CA, then publishes a CRL that revokes only that certificate.
The original token must be rejected before any consumption, role mapping
or receipt is written. With the same CRL in place, a request using the
unrevoked certificate still completes once and reconciles after response
loss without retry.

This is a provider-side check on the dedicated fixture route. CI controls
the local, read-only public CRL mount and its publication. Production CRL
distribution, rollback protection, and enforcement on other routes
require separate validation.

## CRL rollback rehearsal

The dedicated route requires the CRL number and SHA-256 of its DER encoding
to match the exact approved revision held in a separate read-only mount.
The fixture publication step advances that approval independently of the
distributed CRL file. During a mismatch or unavailable approval, execution
fails closed. The fixture uses direct CRLs with canonical one-byte numbers.

The rehearsal advances approval from revision 1 to revision 2, then tests
an older, still-current CRL and a different signed CRL with the same number.
Both are rejected before any write. The approved CRL still blocks the
revoked certificate and admits the existing single-use request with the
unrevoked certificate. Keycloak is then restarted with the old CRL in place.
The persisted approval still blocks the rollback, and replacing the old CRL
with the approved one restores the revoked-certificate denial.

The CI runner provisions both mounts. This tests rollback of the distributed
CRL while the approved revision remains trusted and persists across a
Keycloak restart. Production approval custody, distribution, and rollback of
the approval itself require separate validation.

## Independent CRL approval authority rehearsal

A separate loopback process serves the current CRL approval from a
fixture directory outside the Keycloak mounts and database. Each response
signs a fresh Keycloak challenge, the client CA fingerprint, the approved
CRL number and hash, and the approval expiry. Keycloak verifies the
response against a separately provisioned Ed25519 public key. The HTTP
transport carries no credentials, and the execution endpoint requires a
valid response for each operation.

The fixture publisher advances the independent approval from revision 1
to 2. The test restores both Keycloak-side files to revision 1 and restarts
Keycloak while the authority still holds revision 2. Execution must fail
without writes. An expired approval and an unreachable authority must also
block execution. The approved revision and an unrevoked certificate still
permit one execution with read-only reconciliation after response loss.

The authority is read-only over the network. CI controls the publisher,
authority storage and trust key provisioning. The rehearsal assumes the
independent authority and its state are outside the rollback being tested.
Production custody, recovery of the independent authority, and distributed
publication ordering require separate validation.

## Independent authority restore rehearsal

The read-only approval service checks its active approval against a recovery
record outside the authority backup. The record binds the client CA
fingerprint, CRL number and CRL digest. The fixture publisher advances the
record before activating the new approval. A mismatch, missing record or
unreadable record stops the authority from issuing a signed response.

CI stops the authority, restores its old publication state and the matching
Keycloak CRL and local approval, then starts the authority with the same
signing key. The external recovery record still identifies the latest CRL.
Requests must fail without writes. The test also removes the recovery record
while the current approval is active. Once the latest state and record are
restored, the unrevoked client can complete the existing single-use operation
and response-loss reconciliation.

CI provisions all fixture paths on one runner. This rehearsal relies on the
recovery record surviving the tested restore. Production storage protection,
custody and recovery of that record require separate validation.

## TCP proxy rehearsal

HAProxy listens on the fixture's public loopback origin and forwards TCP to
the separate Keycloak loopback port. The proxy does not terminate TLS or
retry connections. Keycloak observes the original client certificate,
and all fixture clients continue verifying the same server CA and DNS name.

The workflow stops HAProxy while Keycloak remains running and requires a
connection refusal at the fixture origin. After the proxy restarts, the
full certificate, CRL, operation authorization, single-use and response-loss
verification runs through that proxy. The exported receipt is still
verified after PostgreSQL stops.

This covers TLS passthrough on one CI runner. The backend is reachable by
other processes on that runner. Production network isolation, load
balancing, and proxies that terminate TLS require separate validation.

## Client network isolation rehearsal

A Linux client network namespace reaches the runner over a dedicated virtual
Ethernet link. HAProxy listens on the link's runner address. PostgreSQL,
the approval authority and Keycloak's backend stay on runner loopback. The
fixture hostname resolves to the proxy address, and Keycloak still terminates
mutual TLS.

The isolated client verifies HTTPS through HAProxy and checks that a direct
connection to Keycloak's backend port at that address is refused. Both
connections must be refused while HAProxy is stopped and Keycloak is
running. After HAProxy recovers, the suite exercises the same frontend
address for certificate checks, single-use execution and read-only
reconciliation after response loss.

The test covers reachability from the isolated client namespace. Runner-side
processes still have loopback access, and a customer deployment needs its own
network and access-control validation.

## In-flight TCP disconnect rehearsal

Two dedicated role grants exercise real TCP response loss through HAProxy.
Each request is dispatched once. A PostgreSQL lock holds the provider
transaction after its writes and before commit. The runner blocks reply
packets for the exact established proxy connection while holding that lock.
It then terminates the blocked database session or releases the lock and
observes a durable commit. It shuts down the client socket while replies
are still blocked. A transport read failure is required in both cases.

The deliberately aborted transaction leaves zero mappings, consumptions
and receipts. The committed case leaves exactly one of each. A fresh
read-only transaction checks the mapping and the receipt and consumption
against the exact authorization. An unavailable evidence-reader
connection yields UNKNOWN. With no committed evidence, the caller still
has UNKNOWN even though the test controller independently observed the
database abort. Neither result sends another request.

The zero-write case depends on aborting the provider transaction.
A TCP disconnect by itself does not establish whether the provider
committed the operation.

## Caller process restart rehearsal

A disposable caller commits a SQLite reservation for the exact operation,
target and authorization before sending its POST. The journal keeps identity
fields only. A matching reservation sends the caller directly to read-only
reconciliation. An operation ID with different identity fields is rejected.

CI sends one real request through HAProxy, holds the provider at the
PostgreSQL transaction barrier, then deliberately aborts the transaction
or observes a durable commit. The caller process is killed before it reads
the HTTP response. A new process uses the same journal and entry point for
the same operation. It sends no additional POST with an unavailable reader
or after database access is restored. A committed matching effect becomes
VERIFIED. An aborted case remains UNKNOWN to the caller.

The SQLite file survives the process crash in this fixture. Host or disk
loss, restoration of an old journal, and recovery without a journal
require separate validation.

## Shared dispatch reservation rehearsal

Callers in the shared-reservation fixture mode must reserve the exact realm,
operation, target and authorization in a separate PostgreSQL service before
consulting the caller-local SQLite journal or sending anything. The shared
primary key admits one reservation. New callers also pass the recovery checks
described below before sending. A matching prior reservation can enter
read-only reconciliation. If the store is unavailable or the
reservation cannot be confirmed, the result is UNKNOWN with zero sends.

CI runs two callers with different local journals against the same operation.
Exactly one sends. After observing a commit, CI kills the sender before it
reads the response. CI then stops the reservation store and verifies that a
fresh operation cannot send during the outage. After the store restarts, a
caller uses the same entry point for the original operation with its local
journal missing, and then with a snapshot from before the reservation. Both
invocations verify the committed operation without sending again.

The shared PostgreSQL service is outside the caller-local snapshot in the
rehearsal. Callers preserve the exact operation identity across restarts.

## Shared caller reservation store restore

The disposable workflow uses an independent SQLite recovery record on the CI
runner, outside the caller journal directories and the reservation PostgreSQL
service. A fresh dispatch requires the full set of exact reservations in
PostgreSQL to match the recovery record while the gate is open. The caller
commits PostgreSQL first and then commits its independent record before it can
send. A split commit leaves the records inconsistent and blocks new dispatches.
A matching prior reservation can enter read-only provider reconciliation with
zero HTTP dispatches.

After all existing callers have exited, the fixture controller simulates an
unexpected rollback by restoring a pre-dispatch PostgreSQL table dump using
pg_dump and psql. Fresh dispatches are blocked by the mismatch, while the
prior operation still reconciles to VERIFIED with zero resends. The controller
marks recovery pending and checks that release fails against the older snapshot.
It restores the current dump and confirms that a matching snapshot with a
pending gate still blocks dispatch. After an explicit comparison and release,
a missing recovery record still blocks a fresh dispatch. Once the record is
available again, a fresh signed operation dispatches once and a repeat
reconciles without another send.
The evidence artifact records the dispatch and durable provider-effect counts.

This exercises logical table restore with quiesced callers and separate
fixture storage. Production custody of the recovery record, physical
PostgreSQL restoration, restore with in-flight callers, rollback of both stores
and integration with production recovery approval remain outside this rehearsal.

### Signed recovery release

The disposable controller pins a dedicated Ed25519 approval public key in the
independent recovery record before the rehearsal. Entering recovery increments a
generation in that record. The release statement binds a versioned purpose,
the fixture realm and reservation service, the recovery generation, the digest
of every exact reservation, and an expiry. Release compares the restored table
with the independent record and verifies the approval under lock. The same
SQLite transaction clears the pending state, consuming the release for that
generation.

The rehearsal supplies absent, expired, wrong-store, wrong-snapshot and
untrusted-signer approvals. It also reuses a consumed approval while the gate
is open and in a later generation over the same snapshot. Rejected approvals
leave pending recovery closed to new sends. A valid current approval allows the
existing execution path to proceed, including its per-operation signed
authorization checks.

A separate fixture approver process generates and holds the private key. At
provisioning, the test harness supplies an allowlist for the expected snapshot
in the two rehearsal recovery generations. The controller receives the public
key for pinning and requests approvals over a private Unix socket. The issuer
rejects other scopes, snapshots, or generations. Fixed negative samples emitted
at provisioning preserve the signature verifier's rejection coverage.

The rehearsal pauses the issuer before requesting the second approval. The
request times out and the pending gate blocks new sends. After the issuer
resumes, a current approval clears that gate and the existing per-operation
authorization permits one fresh dispatch.

CI runs the issuer and approval-request client with distinct unprivileged Linux
UIDs and no-new-privileges. The issuer starts in a separate Linux session
because Linux allows SIGCONT between members of the same session. The issuer
owns the socket directory, and a shared group can traverse the directory and
connect to the socket. The client confirms the session IDs differ and checks
that the kernel denies read access to the issuer's memory and denies stop and
continue signals. The same client UID obtains valid approvals. The privileged CI harness provisions both accounts and injects the issuer outage.

The same unprivileged client UID applies the PostgreSQL table dumps using a
dedicated login with SELECT, INSERT and TRUNCATE on the reservation table. The
recovery verifier's SQLite record and its parent directory are owned by the CI
harness. The restore UID cannot open the record for writing, execute SQL to
change the pinned public key or pending flag, or rename the record. The verifier
checks that the original key and pending generation remain in place. The
restored PostgreSQL table alone still cannot enable a fresh dispatch.

The CI harness remains trusted. Production key custody, privileged host access
and rollback of the independent recovery record remain outside this rehearsal.

### Checkpoint outside both restore targets

The fixture keeps a separate SQLite checkpoint outside the reservation store
and the recovery record's restore directory. It binds the recovery generation,
pending state, scope, public-key pin and exact reservations. Dispatch and
release compare the local record against the checkpoint under their SQLite
locks. Updates advance the checkpoint only from the previously recorded state.
The checkpoint commits before the updated recovery record, so a partial update
leaves a mismatch and does not permit dispatch. Repair of a partial update
requires restoring a record that matches the current checkpoint.

The rehearsal restores the shared PostgreSQL table and its matching older,
open SQLite record. The caller sends no fresh request while the checkpoint
remains current. It also tries an unexpired prior approval after restoring its old
pending generation, and checks that loss of the checkpoint blocks new sends
even when the otherwise-current gate is open. Restoring the record that
matches the surviving checkpoint and obtaining a current signed release
allows the existing authorized execution checks to complete.

The harness keeps the checkpoint outside the two restore operations. The
logical restores run with callers quiesced. Rollback or loss of all three
stores and production checkpoint custody remain outside this rehearsal.

### Recovery transition before HTTP dispatch

A fresh shared reservation carries the recovery generation observed at
reservation time. Immediately before the initial HTTP request, the fixture
caller checks the same open generation, exact reservation, checkpoint and
PostgreSQL contents. It holds the recovery and table locks through the request
send so the recovery transition and the start of HTTP dispatch are ordered.
It releases the locks before reading the HTTP response.

The controller pauses a transport canary after it commits its reservation,
enters a new recovery generation, and releases the paused caller. The caller
sends zero requests and retains the reservation. After signed recovery
clearance, the same reservation is limited to read-only reconciliation and
still makes no HTTP requests. The canary identity is synthetic. The fresh
positive operation uses a real Native Bind grant and must produce exactly
one send and zero repeat sends. The behavior of a request already sent when
recovery starts is outside this scenario.

### Recovery transition after HTTP dispatch

Two additional cases use the shared reservation, checkpoint and real Native Bind
authorization. The caller sends once. The controller observes the provider's
PostgreSQL backend waiting at the post-insert transaction barrier and marks
recovery pending before it releases that barrier or terminates that backend.
Read-only reconciliation sees UNKNOWN while the outcome remains uncommitted.

In the commit case, the controller observes one durable mapping, receipt and
consumption. Reconciliation returns VERIFIED. In the abort case, it observes
zero durable effects and reconciliation stays UNKNOWN. Both cases kill the
original caller before it reads the HTTP response and restart it with the
same operation. Restart during recovery and again after a signed release
produces zero resends. A new reservation attempted while pending also produces
zero sends. The original local-journal-only restart tests still run separately.

Recovery pending controls new dispatches. The test harness determines whether
the already-sent request commits or aborts. The test does not establish that
a recovery transition cancels a request already dispatched, or cover physical
database restore concurrent with a provider transaction.

### Physical restore of the shared reservation PostgreSQL cluster

The harness takes and verifies two PostgreSQL base backups with streamed WAL:
one before the first shared reservation and one after it. Each is restored to
a fresh Docker volume and started as a separate PostgreSQL container on the
fixture reservation endpoint. The source service is stopped while a restored
cluster serves that endpoint. The Keycloak provider database, recovery
record, and independent checkpoint remain outside the restored cluster.

The older physical restore has zero reservations. It must block a new
dispatch and still allow the already committed operation to reconcile
read-only as VERIFIED with zero resends. The current physical restore has
the expected reservation but must hold new dispatches until a signed
recovery release. The existing final case sends one authorized operation
and confirms zero repeat sends against the restored cluster.

This covers base-backup recovery of the reservation cluster with quiesced
callers. Physical restoration of the Keycloak provider cluster and recovery
of the checkpoint together with either cluster are outside the rehearsal.

### Physical restore of the Keycloak provider database

The harness also verifies physical backups of the Keycloak PostgreSQL cluster.
It stops Keycloak, switches the database endpoint to a fresh restored volume
and restarts Keycloak against that volume. The original volume is retained.
The Docker image used to start the restored provider comes from the disposable
service with the required PostgreSQL extensions installed. The shared dispatch
reservations, recovery record and checkpoint remain outside these provider
restore operations.

The pre-dispatch backup must contain no role mapping, receipt or authorization
consumption for the previously committed operation. The caller reports
UNKNOWN through read-only reconciliation and sends zero requests for that
operation. A new dispatch is also blocked while recovery is pending. The
current provider backup must return VERIFIED for the previously committed
operation, still with zero resends. The controller checks that result before
requesting signed release. The existing authorized fresh-send case then
runs against the restored provider and must send once with zero repeats.

This scenario restores the provider with callers quiesced. The harness orders
evidence verification before release for this scenario. Simultaneous rollback
of the provider and the independent dispatch/checkpoint records, and physical
restore during an in-flight provider transaction, remain separate scenarios.

### Joint physical restore of the Provider and reservation database

With recovery pending, the harness first starts both PostgreSQL clusters from
their pre-dispatch backups. The independent recovery record and checkpoint are
kept current. The old Provider has no committed record for the operation, so
read-only reconciliation returns UNKNOWN. The old reservation database has
no reservations. Both fresh sends and resends are zero, and a current signed
release is refused against the mismatched reservation database.

The harness also exercises both asymmetric states. With the older Provider
and current reservation database, the prior operation remains UNKNOWN and the
pending gate stays closed while the harness withholds release. With the current
Provider and older reservation database, the prior operation reconciles as
VERIFIED with zero resends, and a signed release still fails because reservations
are stale. With both clusters current, the existing signed release and fresh
authorized dispatch checks must pass, with one new send and zero repeats.

All physical switches in these cases run with callers quiesced. The tests do
not rewind the independent record or checkpoint, or test physical substitution
while a Provider transaction is active.
