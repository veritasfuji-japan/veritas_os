# Paid PoC P13 — Keycloak execution-route inventory (proposed)

Status: PARTIAL / NOT PROVEN. Reviewed baseline: 408f12f3af23312505de41090d95c28fc594a1dc. This is a bounded manual source inventory, not an exhaustive whole-program scanner or independent audit. It does not alter the frozen BCBR V1 conclusion.

## Scope and route classification

| Route / component | Classification | Control and evidence |
| --- | --- | --- |
| `KeycloakLabExecutor.execute` in `veritas_os/policy/keycloak_lab_executor.py` | Governed grant entry | Exact registered runtime, native authorization, current governance, single-use store, reservation/commit, final permit |
| `KeycloakLabExecutor._post_once` | Final write sink | Loopback TLS, current recheck and permit consumption before writer.write; PR #2574 tests five rejected input variants |
| `keycloak_staging_rehearsal_worker` in `veritas_os/api/keycloak_staging_rehearsal.py` | Internal governed caller | Staging opt-in, deployment digest, dedicated DB/Redis, halt and restore gates, single task dispatch; delegates to executor |
| `scripts/validation/run_keycloak_staging_rehearsal.py` | Trusted operator CLI | Reviewed local factory, not a public HTTP route |
| `keycloak_dispatch_reservation.py` | Database control plane | Reserve, commit, revoke, reload; no provider write |
| `keycloak_reconciliation.py`, `keycloak_reconciliation_observation.py`, `keycloak_receipt_outcome.py` | Evidence and local state | Trusted read callbacks, persisted confirmation and receipts; no authority to re-send |
| `veritas_os/tests/test_keycloak_bind_role_rehearsal.py` | Test-only privileged paths | Bootstrap realm and service identities; TLS forwarding, Sandbox comparison bridge, direct provider permission probes, cleanup. Must not be shipped as an untrusted agent interface. |
| External Keycloak Admin API / operator access | Outside VERITAS process | Direct provider access is not mediated by the executor. Requires explicit deployment-level controls. |

The writer currently has provider roles manage-users and view-clients in the disposable realm. It is not proved to be restricted to one target grant by provider policy. The mapping reader and audit reader have distinct identities. Reader-denial testing is not evidence of network isolation.

## Required gates before P13 closure

1. Freeze a deployable profile and enumerate every reachable mutation entry point and caller, including generic HTTP clients, CLI, provisioning, maintenance and recovery paths. Review changed source and dependencies; reject unclassified routes. The current manual inventory is only an initial baseline.
2. Separate untrusted agent execution from the trusted executor and administrative processes. No writer token, signing key, bootstrap credential, writable authority database or arbitrary trusted callback access from the agent. Verify the boundary using actual separate processes/identities, not monkeypatching alone.
3. Enforce network policy so the agent cannot access Keycloak administration or the executor's private transport directly. Record denied connectivity and a positive governed write using the frozen deployment profile.
4. Demonstrate provider-side scoped writer permissions or explicitly limit the PoC to a dedicated disposable realm and record the residual writer privilege. Do not claim one-role provider-side enforcement.
5. Verify direct read-identity mutation denial with non-empty payloads; preserve existing role mapping and audit history. Confirm recovery remains read-only.
6. Record exact-SHA evidence and independently inspect retained artifacts. Any missing or unclassified path is a blocker. No customer deployment or universal bypass-resistance claim follows from lab CI alone.

No new BCBR V1 proof status or production acceptance is assigned by this document.
