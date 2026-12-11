# Reference Effect Ledger recovery integrity (ETR-06H)

During recovery pending, the observer compares one synthetic reference provider
and issuer root's complete ledger snapshot with an exact, independently retained
pre-recovery pin. The pin identifies the provider and root and contains the
expected row count (0–10,000) and SHA-256 commitment. Provision it from a trusted
cut captured after writes have stopped and before restoration. A pin derived
from the restored database provides no independent recovery evidence.

The commitment hashes canonical JSON through `effect_ledger_digest`. Each row
contains, in order, authorization UUID, epoch, trust digest, business-event
UUID, resource UUID, and request digest. UUIDs use canonical lowercase text.
Rows are ordered by authorization UUID, and provider and root are bound at the
envelope level. An empty ledger verifies only against an explicit empty pin.

The observer holds the existing shared restore lock and reads the ledger in one
bounded query inside a read-only PostgreSQL transaction. Missing, extra, or
altered rows produce `BLOCK`. Storage or status uncertainty produces
`UNKNOWN`. A missing pin or inactive recovery status produces `REFUSED`.

`VERIFIED` attests to a snapshot match within the pinned scope. The observer
leaves pending state, execution, replay, and release approval untouched. The
pin's authenticity, its capture and custody mechanism, physical restore
rehearsals, and real provider effects remain outside this reference contract.
