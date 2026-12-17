# Opt-in lossless Decide response profile v1

Status: experimental, explicit opt-in. No default API change, persistence
change, new permission, replay execution change, or execution authority.

## Motivation and boundary

At main `4f02485a51c55998674ba484e4c8a441dc12ab4b`,
`pipeline_persist.build_replay_snapshot` (the snapshot-building function in
`pipeline_persist.py`) attaches a copy of the decision payload as
`deterministic_replay.final_output`. Subsequent operator-surface and
response-model processing in `routes_decide.py` can make the visible
response differ from the snapshot. An unconditional removal or reconstruction
from the current response would be incorrect. Disk persistence, canonical
replay source receipt, TrustLog and replay verification are separate; their
existing contracts must remain unchanged even if a response is compacted.

The profile operates only after `validate_and_respond` returns a validated
model, after existing decision processing, events and compliance checks.
All existing error/stop/fallback responses and the default representation
are returned unchanged. No use of content compression, new storage access,
artifact retrieval route, mutation or execution path.

## Request and response contract

Send the single exact request header:

`X-Veritas-Response-Profile: dedup-replay-v1`

Only if the response has a valid, non-null replay snapshot and at least one
top-level entry exactly matches an entry in its `final_output`, and the
result is smaller, the server returns the same response header. Otherwise
it returns the ordinary full response without a profile header. Unknown,
repeated and combined header values do not opt in. The existing SDK,
OpenAPI response model, UI, and proxy defaults remain full; no client
automatically opts in. A proxy may strip the request header and cause a
normal full response. Inspect the actual response header; do not infer
profile selection from the request. Compact responses carry
`Cache-Control: no-store` and `Vary: X-Veritas-Response-Profile`.

In an explicitly negotiated compact response, `deterministic_replay`
is null and a new top-level `deterministic_replay_wire_v1` contains
exactly two entries:

- `replay`: the original snapshot, including its `final_output`
  with exactly the matched keys omitted.
- `final_output_from_response`: a sorted unique list of top-level keys
  whose values replace those omitted entries.

Other response fields, including CDA, trust receipts, decision status,
human-review, Bind and actionability fields, remain unchanged. Only
complete, equal JSON values are referenced; mismatched historical values
stay inline. Null, boolean, integer, floating-point and signed-zero
distinctions are checked by canonical JSON serialization, not Python
loose equality. The server checks a complete round trip before emission.
Optimization is bounded to 4 MiB of full serialized JSON and at most 256
final-output keys; no benefit, malformed content, reserved-key collision,
or serialization trouble returns full. This bounds the optimization
scope, not the server's general response size.

## Decoder

Before any use of replay evidence, require the negotiated header; the
reference Python decoder is `restore_full_response` in
`veritas_os.api.decide_response_profile`. Restore only the explicitly
listed keys from the response top level into a copy of the stored
final-output map, then remove the wire envelope and replace the null
snapshot with the reconstructed snapshot. Reject malformed, missing,
duplicate, self-referential or already-present keys. No automatic
recursive reference expansion. The round trip preserves JSON values, not
original byte formatting or member order; this is not a signature or a
new provenance guarantee. Existing replay validators must still validate
their own canonical source and receipts. Never use profile negotiation or
a decoded decision as authorization.

## Validation scope

31 isolated Python/FastAPI tests of the helper and a controlled HTTP
endpoint passed locally (Python 3.13, FastAPI 0.128.2, Pydantic 2.13.5).
The synthetic repeated Japanese evidence fixture reduced compact UTF-8
JSON from 48,517 to 24,570 bytes (49.36%); it is not Michael's real
172 KB payload, not a production workload, and not a latency benchmark.
The new actual-handler controlled tests exercise final integration,
halt/compliance refusal and response validation fallback. They require
the repository runtime and are pending CI at drafting. Full repository
regression, actual end-to-end decision payload measurements, proxy/SDK
opt-in validation, and runtime CPU/memory overhead remain to be checked.
The previous full output remains the default and the fallback.
