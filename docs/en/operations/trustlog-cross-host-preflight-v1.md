# TrustLog Phase 4C-2C-5B-1 — cross-host rehearsal preflight

Baseline `f58eeb2fb50653a90d7736b28b883221b0bab9a2`. Scope is an offline, synthetic-only plan contract.
The Phase 5A same-host process rehearsal is not an independent host or
administrator proof. The earlier PostgreSQL audit cross-host protocol
is a different profile; do not substitute its service or conclusions.
No production source changes. No service startup, network discovery,
credential collection, remote administration or automated execution.

## Topology and operator prerequisites

A (verifier, e.g. Mac) retains its own snapshot, witness, history and
two epoch DBs. B (custody, e.g. Linux VM) retains separately copied
history and epoch DBs, and a locally provisioned TLS server key.
Keep the existing service on 127.0.0.1. A private, authenticated
TCP tunnel can forward an A loopback port to the B loopback listener.
The actual server DNS SAN and independently pinned leaf must still
be verified; do not disable TLS checks. An SSH local forward is one
candidate, with preverified SSH host key, restricted accounts and
no agent forwarding or public listener. No tunnel is created by
the preflight. The host/port routing, service launcher and provider
transport must be implemented/approved separately before a run.
A Mac and its VM under one administrator are not independent trust
domains. Use synthetic data only.

Clock and status provider roles need separate Ed25519 keys, public
verification policies and challenge-bound artifacts. Their transport,
actual clock trust, status source and lifecycle must be established
before execution. Never transfer signing private keys, encryption
secrets or client/server TLS private keys in the evidence package.
The verifier retains trust inputs outside peer-controlled responses.

## Freeze plan before execution

Use `scripts/validation/trustlog_cross_host_preflight_v1.py`.
Construct a JSON object with the exact fields defined by validate_plan:
format, session_id, source_commit (exact checked-out commit),
deployment_id, ledger_id, synthetic_only=true, topology set to
private_tunnel_to_loopback, roles (verifier/custody/clock_provider/
status_provider; each has host_label and admin_label), key_sha256
(root/custody/witness/clock/status fingerprints of raw public key
bytes), pins (receipt, transition, genesis, epoch, clock policy,
status policy, server/client leaf and CA SHA-256), sequence, epoch,
input_sha256 (eight file digests), scenarios and capture.
The precise field names and expected values are in the module constants
and positive test fixture. DER bytes for leaf fingerprints; pin the
exact provisioned CA bundle bytes for each CA digest. Distinct declared
CA/leaf and role-key digests required in this rehearsal profile.
At genesis the epoch digest equals the genesis digest. The initial
synthetic clean copies of corresponding SQLite files must be byte
identical; the epoch source and retained copies must also agree.
This is a rehearsal fixture requirement, not a general production
database byte-equivalence guarantee.

Serialize with canonical_plan (sorted keys, compact ASCII, no final
newline). The plan is limited to 16 KiB and 16 structural JSON nesting
levels (root container counts as one); quoted brackets and escaped quotes
are not structural. Depth overflow is refused before JSON parsing.
Have the reviewer retain its SHA-256 independently before
any run. Do not calculate the expected digest from the untrusted plan
during verification.

```sh
python -m scripts.validation.trustlog_cross_host_preflight_v1 \
  --plan /operator-owned/plan.json \
  --expected-sha256 REVIEWER_RETAINED_SHA256
```

Exit 0 = PLAN_VALID_EXECUTION_NOT_PERFORMED, exit 2 = PLAN_REFUSED.
The tool validates only plan bytes and internal consistency. Host labels,
key fingerprints, source commit and file hashes are declared inputs,
not measured by the tool. The reviewer must independently check them.
No positive runtime seal, signature authenticity or authority claim.

## Frozen scenarios and evidence

Use fresh service/verifier instances for each case; do not reuse
exhausted observation budgets. Keep original clean inputs unchanged.
Use separate disposable fault copies for rollback/divergence.
For recovery, restore the approved clean configuration in a new
session; do not automatically retry a failed observation.

| Scenario | Expected |
|---|---|
| active | ACCEPT |
| second_status_revoked | REFUSE |
| status_provider_unavailable | REFUSE |
| clock_provider_unavailable | REFUSE |
| replayed_status | REFUSE |
| wrong_server_pin | REFUSE |
| unlisted_client | REFUSE |
| custody_history_rollback | REFUSE |
| epoch_history_divergence | REFUSE |
| transport_interruption | REFUSE |
| slow_response | REFUSE |
| fresh_session_after_recovery | ACCEPT |

For every case preserve exact source identity, host-role observations,
out-of-band trust provisioning evidence, raw signed provider artifacts,
challenge and elapsed observations, pre/post input hashes, expected and
actual verdicts, transport and cleanup evidence and independently
retained originals. Raw sensitive inputs stay private; export only
reviewed synthetic material and redacted metadata. Record any mismatch,
unverified independence, timeout or incomplete capture as NOT PROVEN.
No expected verdict may be used as an actual result.

Independent review and separately retained evidence are mandatory before
asserting separate administration. No output of this preflight verifies
actual host identity, input files, remote enforcement, independent UTC,
live revocation, cross-host execution or execution authority.

Dedicated CI expects 55 new offline cases and 469 retained cases
(524 total). The gate requires all cases to pass. Next: executable operator-owned synthetic
launcher and provider transport, evidence capture and offline result
reconciliation; then actual Mac/VM run, and later independently
administered run. No new cloud account required for preparation.
