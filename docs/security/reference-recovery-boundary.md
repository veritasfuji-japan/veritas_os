# Reference provider recovery boundary (ETR-06E-1)

The existing issuer epoch store acquires a transaction-scoped shared restore advisory lock and checks the database-level recovery catalog setting before bootstrap, read, fence and transition. Both reference execution and reconciliation inherit this guard. No runtime change is required for these supported states. The four new PostgreSQL cases require both authenticated history and a pinned checkpoint where applicable.

- Both `restoring` and `on`: a real catalog setting under the exclusive restore lock prevents bootstrap, get, fence, transition, and fresh execution; reconciliation of a previously committed effect returns UNKNOWN without a receipt. The existing effect is retained.
- Shared fence excludes a competing exclusive restore lock on a separate connection until the fence exits.
- A simulated unavailable/indeterminate status (SQL NULL) fails closed on the real database connection; no new durable effect.

The catalog setting is changed only in the disposable test database, with cleanup in finally. Resetting the flag in teardown is not a recovery protocol or authorization. The test suite verifies exclusion, not every possible restore ordering. The status fault is simulated, not a database outage. Unknown arbitrary catalog values, bypass by privileged administrators, loss of the catalog setting in a physical restore, independent checkpoint custody and freshness, effect-ledger rollback, and controlled recovery/replay authorization remain outside this PR. No runtime or migration change. The 53 named cases must pass; CI pending.
