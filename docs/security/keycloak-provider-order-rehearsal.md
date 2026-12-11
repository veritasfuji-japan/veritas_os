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

A passing run demonstrates these orderings and fault cases for one local user and direct
client role per case. The fixture has no Native Bind Authorization, real
issuer authority, or durable receipt, and it changes no deployable Keycloak
profile. Loss of the PostgreSQL commit acknowledgement, wire-level HTTP interruption,
independently retained receipts, and other mutation paths require separate validation. Keep [strict provider admission](strict-provider-admission.md)
closed until its full evidence requirements are met.
