"""Linux-only, bounded proposal reception over a private Unix socket.

The trusted owner creates the socket in a dedicated directory and invokes
receive_once explicitly. No execution, approval, callback or credential API.
The receipt is volatile, not durable authorization or business-event identity.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import socket
import stat
import struct
from time import monotonic

from veritas_os.policy.keycloak_grant_proposal import (
    MAX_PROPOSAL_BYTES,
    KeycloakProposalRejected,
    parse_keycloak_grant_proposal,
)


@dataclass(frozen=True)
class ProposalIPCReceipt:
    """Local observation, never an authorization."""

    status: str
    proposal_id: str | None = None


class ProposalIPC:
    """Single-owner synchronous receiver with bounded in-memory deduplication.

    A frame is the entire byte stream until client write shutdown. The
    listener is intentionally not a background worker or a general RPC server.
    """

    def __init__(self, directory: Path, *, agent_uid: int, agent_gid: int) -> None:
        if not hasattr(socket, "SO_PEERCRED"):
            raise RuntimeError("KGP_IPC_LINUX_REQUIRED")
        if (
            type(agent_uid) is not int or type(agent_gid) is not int
            or agent_uid <= 0 or agent_gid <= 0 or agent_uid == os.geteuid()
        ):
            raise ValueError("KGP_IPC_PEER_INVALID")
        info = directory.lstat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_gid != agent_gid
            or stat.S_IMODE(info.st_mode) != 0o750
        ):
            raise ValueError("KGP_IPC_DIRECTORY_INVALID")
        self._uid = agent_uid
        self._gid = agent_gid
        self._seen: set[str] = set()
        self._path = directory / "proposal.sock"
        self._listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        bound = False
        try:
            # Never remove an existing path to make bind succeed.
            self._listener.bind(os.fspath(self._path))
            bound = True
            os.chown(self._path, -1, agent_gid)
            self._path.chmod(0o660)
            self._listener.listen(8)
        except BaseException:
            self._listener.close()
            if bound:
                self._path.unlink()
            raise

    def __enter__(self) -> ProposalIPC:
        return self

    def __exit__(self, *_args: object) -> None:
        self._listener.close()
        self._path.unlink(missing_ok=True)

    def receive_once(self) -> ProposalIPCReceipt:
        """Receive one connection with a fixed total read deadline."""
        self._listener.settimeout(5)
        conn, _ = self._listener.accept()
        with conn:
            raw = b""
            try:
                _, uid, gid = struct.unpack(
                    "3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
                )
                if (uid, gid) != (self._uid, self._gid):
                    return ProposalIPCReceipt("PEER_REJECTED")
                deadline = monotonic() + 2
                while True:
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        return ProposalIPCReceipt("TIMEOUT")
                    conn.settimeout(remaining)
                    chunk = conn.recv(MAX_PROPOSAL_BYTES + 1 - len(raw))
                    if not chunk:
                        break
                    raw += chunk
                    if len(raw) > MAX_PROPOSAL_BYTES:
                        return ProposalIPCReceipt("INPUT_REJECTED")
                proposal = parse_keycloak_grant_proposal(raw)
            except TimeoutError:
                return ProposalIPCReceipt("TIMEOUT")
            except (OSError, KeycloakProposalRejected):
                return ProposalIPCReceipt("INPUT_REJECTED")
            if proposal.proposal_id in self._seen:
                return ProposalIPCReceipt("DUPLICATE")
            if len(self._seen) >= 128:
                return ProposalIPCReceipt("CAPACITY_REJECTED")
            self._seen.add(proposal.proposal_id)
            return ProposalIPCReceipt("PROPOSAL_ONLY", proposal.proposal_id)
