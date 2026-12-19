# Phase 4C-2C-5B-2A — role-local measured startup prerequisites

Baseline `b255957fac64765e86c77081aa08cab4b8f6392f`. This is a read-only prerequisite to a future
operator-owned launcher, not a service launcher or a cross-host rehearsal.

Use a trusted, clean, operator-controlled checkout and separate private
material directory on each host. The repository must be the Git root.
The expected plan digest is retained out of band. No Git network command
is used; Git HEAD, tracked index flags and porcelain status are checked
three times. Assume-unchanged and skip-worktree entries are refused;
sparse checkouts that omit tracked files are not supported. This is
not a full source-integrity attestation: ignored files, interpreter,
dependencies, Git metadata/configuration and local administrator are
trusted prerequisites. The operator must exclude untrusted ignored files
and ensure the measured checkout is the one later used by the launcher.

Each role measures only its own initial input files: verifier snapshot,
witness, history, epoch source and retained; custody history, epoch
source and retained. Use file names input-<plan field>, e.g.
input-verifier_history. Both roles measure five raw 32-byte public keys
(key-<role>) and ten public trust pin preimages (pin-<plan field>).
Pin preimages must be exact receipt, transition, genesis and epoch
record bytes; canonical policy identity preimages; DER leaf certificates;
and exact CA bundle bytes respectively. This step checks bytes only,
not key validity, policy semantics, certificate parsing or signatures.
Never put private keys or secrets in this directory.

Local Linux/macOS descriptor-relative reads reject symlinks, nonregular
files, hard links, empty and oversized files. Limits: 64 MiB per input,
64 KiB per public pin, 32 bytes per public key, 16 KiB plan.
Two complete measurement passes compare per-name device/inode, mode,
size, modification/change timestamps, link count and digest; metadata
rechecks within each read also detect
ordinary modification; they do not prove immutable snapshots or protect
against a malicious host administrator. Ancestor directories and material
ownership are operator prerequisites. Reports contain digests only,
not paths or file contents. No service starts or remote connection occurs.

```sh
python -m scripts.validation.trustlog_cross_host_local_measurement_v1 \
  --plan /private/plan.json --expected-sha256 REVIEWER_PIN \
  --role verifier --repo /trusted/veritas_os --directory /private/material
```

Exit 0: LOCAL_BYTES_MATCH_EXECUTION_NOT_PERFORMED. Exit 2: refusal.
A single local report cannot establish all eight inputs across hosts,
host identity, key provenance, independent administration, trusted UTC,
live revocation, runtime execution or execution authority. Do not use it
as a bearer authorization or reuse it as a seal. Later launcher must
repeat the measurements and bind actual use, transport and cleanup.
The other role runs separately; no automatic report acceptance.

CI: 48 local cases plus all 524 retained cases (572 total).
No product source, CAGE history or legacy gate changes.
