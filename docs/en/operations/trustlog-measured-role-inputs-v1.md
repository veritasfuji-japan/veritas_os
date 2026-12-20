# Phase 4C-2C-5B-2B-3B-1 — frozen role-input binding

Baseline `5d42d70e35d57ad528145e41fee0287327951f64`. Synthetic rehearsal only. Existing source and public
material measurement is required. Capture each role's pinned bytes again
and stage them in a private temporary directory. Use exact staged paths
in the existing verifier and custody entrypoints, with status and mTLS
configuration required. Reject SQLite WAL-mode headers and any journal,
WAL or SHM sidecar, including empty sidecars. Run a read-only quick check
on the staged SQLite export. No writer or recovery operation is performed.
Read-only file modes and before/after digest checks are not hostile-user
immutability. A trusted operator must export quiescent databases and retain
external pins. Copies do not reflect live source changes; this is not
live revocation, cross-host or atomic multi-file snapshot proof. Existing
signed status checks are still required. Configuration keys, TLS and
provider policies are not yet bound to the measured public material by
these wrappers; that is the next subphase. Tests include real SQLite
reads and instrumented entrypoint path substitution, not full integrated
network proof. A failed post-check cannot retract already sent responses.
Recheck on normal and exceptional exit; compare exact staged inode and metadata,
effective-user ownership and 0400 permissions. Detect same-byte replacement.
Silent cleanup failure refuses successful completion; retained files need
operator remediation. No production/CAGE changes.
20 additional cases + 668 = 688 expected.
