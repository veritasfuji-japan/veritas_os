# RCEC-03E-1 bounded route inventory

Baseline commit: `3ffd2cf6f647e23db7ededf0ec0424dd418d42a7`

Baseline tree: `4722deb62b4fb11316f299ccbd97dc7001186e7c`

The baseline records all 554 regular tracked files matching the
five prefixes and four suffixes in the manifest. This is a source inventory,
not a reviewed call graph. The auditor itself is explicitly excluded from
the monitored product-source set; review changes to the auditor and baseline
as separate trust inputs. The baseline must match its declared historical
Git tree. A jointly replaced baseline and source commit is not independently
authenticated by this tool.

Run from a Git checkout with the baseline commit available:

```sh
python scripts/governance/audit_rcec_route_inventory.py --commit "$(git rev-parse HEAD)"
```

The report reads committed Git objects, verifies blob identities, detects
additions/removals/content or mode changes, parses Python ASTs, and lists
candidate calls by observed terminal name or straightforward imported alias.
Every candidate is UNREVIEWED_CANDIDATE. SQL, Java and shell are inventoried
and byte-checked but not semantically analyzed. The report exits 0 for a
static baseline match, 1 for drift or read/parse failures, and 2 for an
unverified inventory. None of these statuses authorizes enrollment,
consumption, dispatch or measurement admission.

Known boundaries requiring separate review (at baseline):

| Boundary | Source | Status |
| --- | --- | --- |
| Native consume | native_bind_authorization_consumption.py:293–394 | Required policy still optional |
| Legacy consume | live_adapter_bind_authorization_consumption.py:295–361 | Not enrolled |
| Store | live_adapter_bind_authorization_consumption_store.py:126–184 | No durable RCEC record |
| Sandbox ownership | sandbox_pre_effect.py:222–331 | Legacy lineage only |
| Credential | sandbox_credential_resolution.py:204–287 | No RCEC integration |
| Sandbox dispatch | sandbox_bind_execution.py:101–248 | No RCEC integration |
| Keycloak | keycloak_lab_executor.py:229–282 | No required policy supplied |
| Permit | bind_execution_capability.py:505–509 | No RCEC commitment binding |
| Prepared evidence | required_control_preconsumption.py:44–187 | Rehearsal; no-write hold |

Further review must include dynamic imports, aliases assigned at runtime,
higher-order/indirect calls, decorators, other languages, SDKs, migrations,
workers outside these prefixes, deployment credentials and target-side
enforcement. No source-level complete reachability claim is made.


## Fixed snapshot CI reproduction

The separate RCEC Fixed Route Inventory Evidence workflow checks out
`f3cdd6d834fd59d5933d2eb22611d2e615e3f73a`, not the PR's synthetic merge or moving main.
It verifies the pinned tree and auditor/baseline/router blobs and reproduces
the 554-file audit with Python 3.12. The one expected router change from
#2723 remains visible as REVIEW_REQUIRED (exit 1); any other drift, missing
file, parsing failure or unexpected authority flag fails the reproduction.
The job retains the JSON report, original baseline, both source and workflow
commit identities, tool versions, audit exit code and SHA-256 manifest.
All candidates remain unreviewed. A successful job is a reproduction result,
not route coverage, enrollment, CAGE historical approval or permission.
The workflow is deliberately fixed-snapshot, not a continuously updated
main audit; a new snapshot requires explicit review and repinning.
