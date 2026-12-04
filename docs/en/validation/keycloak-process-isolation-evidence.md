# Keycloak Process Isolation: bounded E2E evidence

**Evidence date:** 2026-12-04. **Scope:** controlled CI rehearsal, not production deployment or independent certification.

## What was demonstrated

PRs [#2588](https://github.com/veritasfuji-japan/veritas_os/pull/2588)–[#2595](https://github.com/veritasfuji-japan/veritas_os/pull/2595) establish a controlled Keycloak execution path using four non-root, read-only, capability-dropped Docker workers with separate DB principals. The workers coexist while association, authorization issuance, governed execution, reconciliation and receipt publication run sequentially under a trusted harness. A restricted Reader verifies the receipt separately.

| Worker | Scoped inputs / role |
| --- | --- |
| Association | Association DB credential; proposal and event |
| Issuer | Issuer DB credential; locally generated Ed25519 key; public trust inputs |
| Executor | Executor DB credential; scoped Writer Token; signed authorization |
| Verifier | Verifier DB credential; mapping and audit read tokens |
| Reader (separate restricted DB role, not a fifth simultaneous worker) | Read-only verification of the outcome receipt |

## Measured acceptance

| Evidence | Result |
| --- | --- |
| Four worker processes coexist at nine lifecycle checkpoints | 4 workers, 9 checkpoints; stable PIDs and pairwise distinct PID, mount and network namespaces |
| Signing and governed external effect | 1 signature, 1 governed POST |
| Recovery POSTs in the E2E scenario | 0 |
| Normal worker exits | 4/4 |
| Cross-principal DB probes (separate disposable containers) | 5 self-authentication rows, 25 foreign SET ROLE denials, 25 foreign login denials using the probe's own password |
| Restricted Reader counterexamples | 0 unsafe acceptances across 9 tested cases |
| Independent consumption regression scenario | 1 successful consumption out of 32 concurrent attempts |
| Final PR checks | 41/41 successful |
| Merged main push workflows | 39/39 successful (not a rerun of the PR-only rehearsal) |

The nine checkpoints are all ready, association report, issuer report, executor lock 1, executor lock 2, executor report, verifier confirmation, verifier receipt and Reader verification. The E2E gate checks the checkout SHA, expected result schema, association digest against mandatory issuance evidence, and confirmation/receipt digests against verifier evidence.

PR #2592 also adds [migration 0026](../../../alembic/versions/0026_keycloak_confirmation_order_guard.py): an existing dispatch-order row cannot be bypassed by passing the optional commitment flag. The Reader/Verifier grants in this proof are provisioned by the disposable harness, not by a production role-deployment migration.

## Source and evidence references

- Base before isolation series: `5f685a2758e3de149feac9637711f6b396d2fd92`.
- PR #2595 head: `d3be2c1c7c08e38e3f25057cd29280f6f17037e4`.
- PR tested checkout: `79a72e95ec5614a034ba91706e6765446fd16d0f`.
- Merged main: `f4b3cbbafc1d68f93722f061f81595f8e831823a`.
- [Cumulative diff](https://github.com/veritasfuji-japan/veritas_os/compare/5f685a2758e3de149feac9637711f6b396d2fd92...f4b3cbbafc1d68f93722f061f81595f8e831823a).
- [Dedicated PR CI run](https://github.com/veritasfuji-japan/veritas_os/actions/runs/47260729704), [job log](https://github.com/veritasfuji-japan/veritas_os/actions/runs/47260729704/job/144799233781).
- [Workflow source](../../../.github/workflows/keycloak-bind-role-rehearsal.yml), [integration test](../../../veritas_os/tests/test_keycloak_bind_role_rehearsal.py).

| Artifact (PR checkout above) | GitHub-reported archive SHA-256 |
| --- | --- |
| [Simultaneous worker E2E (15807277634)](https://github.com/veritasfuji-japan/veritas_os/actions/runs/47260729704/artifacts/15807277634) | `1be3f191e97a19f581f0b3652e5092429e568dfb307c4adfa17fc94a5b1872b5` |
| [Cross-principal boundary (15807322530)](https://github.com/veritasfuji-japan/veritas_os/actions/runs/47260729704/artifacts/15807322530) | `09d2696e23003302347bc0226823ddb93c28cee78a22f225642b40b770820f12` |
| [Reader counterexamples (15807556999)](https://github.com/veritasfuji-japan/veritas_os/actions/runs/47260729704/artifacts/15807556999) | `5a372ab4e2300cce5524b78378ac9eb25993f761dba8ab9aac4e31ed7e68b9f8` |
| [Isolated verifier (15807092797)](https://github.com/veritasfuji-japan/veritas_os/actions/runs/47260729704/artifacts/15807092797) | `f1185cd4abef41765bff8669ab9bd9bcb0010e1a2529e8c30b67534889913f89` |

These are GitHub archive digests, not hashes of the extracted JSON. Artifact availability depends on GitHub access and retention; the listed archives had an expiry of 2027-03-04 when inspected.

## Reviewer reproduction path

1. Inspect the exact tested checkout and workflow, not an unpinned latest branch.
2. Inspect the dedicated job log and download the artifacts while available. Calculate SHA-256 on the original ZIP files before extraction; compare to the table above.
3. Inspect the JSON schema, tested SHA, expected values and companion digest checks in the workflow.
4. To reproduce, use the dedicated Keycloak Bind Role Rehearsal workflow in an authorized disposable GitHub Actions environment, or reproduce its setup and commands exactly in a disposable local Docker/PostgreSQL/Keycloak environment. Do not use production credentials. The short offline reviewer demo is not equivalent to this rehearsal.
5. Distinguish a fresh run and its own checkout/artifact hashes from the historical evidence above.

## Explicit limits

- The harness controls the credentials, fixture time and provider relay; it is trusted. The workers are barrier-held one-shot CI processes, not a deployed permanent service architecture.
- Separate network namespaces do not establish network egress enforcement. The bridge and trusted read proxy remain.
- Foreign login probes use the caller's own password; they do not establish resistance to theft of another principal's actual credential. They run separately from the simultaneous-worker scenario.
- The verifier is a trusted scoped principal; a compromised verifier, owner, host or harness is outside the demonstrated threat model. Independent provider attestation and external key custody are not established.
- The E2E artifact records asserted checkpoint results and digest bindings, not raw PID/namespace samples or a continuous independent monitor.
- The main push checks are distinct from the final PR's dedicated rehearsal. No customer deployment, compliance certification or generic multi-provider isolation guarantee follows from this evidence.

## Next boundaries

External Trust Root, independent External Effect Authenticity, Temporal Integrity, Blast Radius Containment and production deployment hardening remain separate validation targets. The seven-stage process-isolation rehearsal roadmap is complete; these broader objectives are not.
