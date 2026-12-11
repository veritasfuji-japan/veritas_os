# Strict provider admission (ETR-07A)

This first step of real provider integration makes the current Keycloak lab's
strict admission decision explicit at both dispatch reservation entry points.
A reviewed deployment that requires strict revocation ordering is rejected
after deployment identity matching and before issuer pin validation, native
authorization verification, or any database access. The requirement remains
part of the signed deployment reference. See the
[existing Keycloak lab guarantee](keycloak-revocation-order-guarantee.md).

A future strict provider must supply independent, version-pinned evidence for
each of the following conditions before it can be connected to dispatch:

| Condition | Required evidence |
| --- | --- |
| Provider admission | The reviewed deployment identifies the endpoint, provider identity and capability. Missing or unverified capability leaves admission closed. Capability evidence cannot authorize an operation. |
| Native authorization | The provider enforces the exact authorized action, target, deployment, expiry and issuer epoch at the mutation boundary. |
| Revocation ordering | Revocation and the actual provider mutation share an authoritative serialization boundary. Exercise both orderings, including original-session loss. |
| Single use | One authorization can commit at most once. A replacement authorization cannot repeat the same business operation. Prove both under contention. |
| Atomic evidence | The mutation and its durable receipt commit together. Inject loss before commit and loss of the response after commit, and verify the result using an independent read path. |
| Recovery | Recovery pending blocks dispatch. Missing or indeterminate evidence stays unknown and never authorizes replay. Restoration preserves reconciliation and requires separate release approval. |

The [transactional reference provider](provider-fence-reference.md) proves its
local synthetic effect boundary. Its ledger and the
[recovery snapshot comparison](reference-effect-ledger-recovery.md) supply
reference evidence. The next implementation step requires a disposable real
provider proof of the actual mutation boundary. No strict Keycloak write path,
SPI, or production deployment is introduced here.
