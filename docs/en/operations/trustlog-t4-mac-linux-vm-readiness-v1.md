# T4-1: Mac / Linux VM readiness (HOLD; preparation only)

## Frozen evidence and exact source

- Candidate PR #2773: `34f5ce229c277f12d5260810dd6c6e08d7a3d8a8`.
- Tested synthetic merge / T3 evidence source: `2610e545b3db00953fe7f5e3fd31b27bc1e1b937`.
- Fixed main: `bc77957c3afa224dd3cde4879538bcd418265122`.
- Run 52322801615, job 161821557465, artifact 18062007189.
- Artifact SHA-256: `b32712a78af1646be31b1e0aeee7ddd14f1f995789687f40ed50380c4fa9ed6f`.
- Index SHA-256: `90422a61e1191c71f6e0564fa1380bbf1329231f06383de822f539659f394f07`.

The 817 T3 cases, 12 fixed scenarios, 85 signed receipt pairs and 63
source hashes are historical same-host synthetic evidence. This phase
does not change or rerun that evidence contract. Use the ORIGINAL CI
ZIP, not the enclosing organized Evidence Vault ZIP. No automatic
repin, branch substitution, or use of main as the tested source.
If the synthetic merge is unavailable, stop and record the blocker;
do not silently substitute the candidate head even if trees match.

## Proposed topology (not yet approved or measured)

Single physical Mac, same operator, one Linux VM. Proposed roles:
Mac = verifier and clock provider; Linux VM = custody and status
provider. Verify actual environments first. Separate role-local
credentials; distinct role certificates and keys, no production secrets.
Keep each provider listener and tunnel endpoint bound to 127.0.0.1.
Provider transports already require IPv4 loopback. Keep that contract;
do not expose a provider service to the VM network or Internet.

| Service | Native listener | Client-side local endpoint |
|---|---|---|
| Custody HTTPS | VM 127.0.0.1:18443 | Mac 127.0.0.1:18443 (SSH local forwarding) |
| Clock | Mac 127.0.0.1:18444 | VM 127.0.0.1:18444 (SSH remote forwarding) |
| Status | VM 127.0.0.1:18445 | Mac 127.0.0.1:18445 (SSH local forwarding) |

Same-OS callers use the native listener. Proposed ports only; check
availability on each side and explicitly freeze actual settings before
operation. Preserve TLS hostname (localhost SAN), CA, exact leaf pins,
caller identity, endpoint/service pins and existing deadlines. The SSH
channel is not a substitute for mTLS. Require pinned VM SSH host key
verified out of band, no agent forwarding, no wildcard binds, no
GatewayPorts exposure, fail on forwarding failure, retain observed
listener addresses and tunnel cleanup evidence. Do not change UFW,
sshd, network settings or open a tunnel in T4-1. If forwarding is
unavailable, stop and assess; do not bypass loopback or pin checks.

## T4-1 read-only collection

Use a separate tooling checkout of this draft candidate and a clean
baseline checkout of the exact tested merge, with no evidence or
virtual environment files inside the baseline repo. Trusted local
operator controls file ancestors and tools. Obtain the original ZIP
from the organized vault, copy it outside both checkouts and compare
its SHA-256 first. Do not extract or run archived scripts blindly.

On each OS, using existing local Python 3.12, run from the tooling
checkout (replace paths with the actual absolute paths):

```sh
python3.12 -m scripts.validation.trustlog_t4_readiness_v1 \
  --archive /absolute/path/PR2773_T3D6_18062007189.zip \
  --repo /absolute/path/tested-baseline \
  --slot mac
```

Use --slot linux-vm on Linux. Output is JSON to stdout; save outside
both repos. Exit 0 = basic prerequisites present and fixed source/
archive checks pass; 3 = measured environment lacks a basic
prerequisite; 2 = refused. None means execution permitted.
This script reads local OS/Python/OpenSSL/SQLite version, tool
presence and free disk only; no IP, hostname, credentials, service
launch, dependency installation or network action. A Linux kernel
does not prove VM identity. The operator separately records
actual VM type, physical co-location and same administration.
Dependency availability, package lock compatibility and actual
forwarding/listener binding are NOT established by tool presence.
On macOS 12, do not assume current Python support or OpenSSH features;
verify the existing environment. No unsupported OS upgrades required
by this phase. Do not change the existing other VM workloads.

## Later gates (not implemented or authorized here)

1. Review both T4-1 reports; independently compare actual host/VM
   facts and baseline hashes, and explicitly approve the topology.
2. T4-2: freeze compatible environment and role-local public input
   exports. Use measured role input staging, native signature and
   TLS validators, quiescent rollback-journal SQLite exports without
   WAL/SHM/journal; no private material in evidence vault. T3 fixture
   keys are not persisted in evidence and must not be reconstructed.
   Provision fresh synthetic identities under separately approved
   plan and manifest, retain public preimages and independent pins.
3. T4-3: implement role-local launch/control and bounded private
   forwarding without transporting observation results through parent
   pipes; verify actual addresses, host key, mTLS and caller separation.
   Existing four-process harness launches all roles locally and is
   NOT a cross-host runner. Do not label a local pytest run as T4.
4. T4-4: execute the fixed 12 scenarios in the approved topology,
   with 2 ACCEPT / 10 REFUSE, exact diagnostic boundaries, unchanged
   deadlines, no automatic retry or execution authority. Preserve
   generated/unaccepted separately; retain failed runs, cleanup and
   role-local originals. Recompute all signatures and request bindings.
   Recovery must retain old session markers on the same provider-side
   storage and use a new session; no reset or deletion.
5. T4-5: verify exact evidence, source, scenario coverage and
   environment facts separately; only claim Mac/VM separation, not
   separate physical machines, independent administration, live UTC,
   external revocation, WORM or production readiness.

All PRs #2762–#2773 remain HOLD. CAGE/Pillow remain unresolved.
No release, merge, or T4 execution is authorized by this document
or the readiness checker. No additional dependency or runtime
validation path is introduced. T4-1 CI checks are separate from the
frozen T3 roster.
