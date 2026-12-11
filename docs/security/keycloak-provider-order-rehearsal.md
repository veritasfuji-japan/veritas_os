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

A passing run demonstrates these two orderings for one local user and direct
client role per case. The fixture has no Native Bind Authorization, real
issuer authority, or durable receipt, and it changes no deployable Keycloak
profile. Session loss, response loss and all other mutation paths require
separate validation. Keep [strict provider admission](strict-provider-admission.md)
closed until its full evidence requirements are met.
