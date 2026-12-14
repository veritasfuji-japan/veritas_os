"""Disposable, separately started issuer for a pre-approved recovery snapshot."""

from argparse import ArgumentParser
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import asdict, replace
import json
import os
from pathlib import Path
from select import select
import signal
import socket
import sqlite3
from socketserver import StreamRequestHandler, UnixStreamServer
import subprocess
import sys
from time import monotonic, sleep, time

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from rehearse_keycloak_reservation_recovery import ReleaseApproval, ReleaseRequest

_MESSAGE_LIMIT = 4096
_ISSUER_USER = "etr-recovery-issuer"
_CLIENT_USER = "etr-recovery-client"
_SOCKET_GROUP = "etr-recovery-ipc"


def run_as_role(user: str, *args: str) -> list[str]:
    """Build a command for a fixture role with privilege escalation disabled."""
    return ["sudo", "-n", "-u", user, "--", "setpriv", "--no-new-privs", *args]


def recovery_client_command(*args: str) -> list[str]:
    """Use the unprivileged restore and approval-requesting OS account."""
    return run_as_role(_CLIENT_USER, *args)


def fixture_command(user: str, *args: str) -> list[str]:
    """Run a fixture Python entry point as the selected OS account."""
    return run_as_role(user, sys.executable, os.environ["ETR07_RECOVERY_ROLE_SCRIPT"], *args)


def signal_issuer(pid: int, action: signal.Signals) -> None:
    """Inject lifecycle faults from the trusted fixture harness."""
    subprocess.run(["sudo", "-n", "kill", f"-{action.name[3:]}", str(pid)], check=True, timeout=5)
    if action == signal.SIGSTOP:
        status = Path(f"/proc/{pid}/status")
        deadline = monotonic() + 5
        while not any(line.startswith("State:\tT ") for line in status.read_text().splitlines()):
            if monotonic() >= deadline:
                raise TimeoutError("fixture issuer did not stop")
            sleep(0.02)


def serve(address: Path, scope: str, digest: str, next_digest: str) -> None:
    """Keep the key in this process and sign only pre-approved release requests."""
    key = Ed25519PrivateKey.generate()
    initial = ReleaseRequest(scope, 1, digest)

    def sign(request: ReleaseRequest, expiry: int) -> dict[str, str | int]:
        return {"expires_at": expiry, "signature": key.sign(request.signing_payload(expiry)).hex()}

    class Handler(StreamRequestHandler):
        timeout = 2

        def handle(self) -> None:
            try:
                payload = json.loads(self.rfile.readline(_MESSAGE_LIMIT))
                if not isinstance(payload, dict) or type(payload.get("generation")) is not int:
                    self.wfile.write(b"null\n")
                    return
                reply = None
                subsequent = replace(initial, generation=2, snapshot_digest=next_digest)
                for request in (initial, subsequent):
                    if payload == asdict(request):
                        reply = sign(request, int(time()) + 120)
                        break
                self.wfile.write(json.dumps(reply).encode() + b"\n")
            except (OSError, ValueError):
                return

    with UnixStreamServer(str(address), Handler) as service:
        address.chmod(0o660)
        print(json.dumps({
            "pid": os.getpid(),
            "uid": os.geteuid(),
            "public_key": key.public_key().public_bytes_raw().hex(),
            # Fixed negative verifier samples. The request socket cannot mint them.
            "samples": {
                "expired": sign(initial, int(time()) - 1),
                "other_scope": sign(replace(initial, scope=scope + "/other"), int(time()) + 600),
                "other_snapshot": sign(replace(initial, snapshot_digest="0" * 64), int(time()) + 600),
            },
        }), flush=True)
        service.serve_forever()


def decode_approval(payload: dict) -> ReleaseApproval:
    """Decode a response from the isolated fixture approver."""
    return ReleaseApproval(payload["expires_at"], bytes.fromhex(payload["signature"]))


@contextmanager
def start_approver(
    address: Path, scope: str, digest: str, next_digest: str,
) -> Iterator[tuple[int, bytes, dict[str, ReleaseApproval]]]:
    """Provision group-only socket access and launch the dedicated issuer UID."""
    directory = str(address.parent)
    subprocess.run(["sudo", "-n", "chown", f"{_ISSUER_USER}:{_SOCKET_GROUP}", directory], check=True, timeout=5)
    try:
        subprocess.run(["sudo", "-n", "chmod", "2750", directory], check=True, timeout=5)
        with subprocess.Popen(
            fixture_command(_ISSUER_USER, "serve", str(address), scope, digest, next_digest),
            stdout=subprocess.PIPE, text=True, start_new_session=True,
        ) as process:
            issuer_pid = None
            try:
                if process.stdout is None or not select([process.stdout], [], [], 10)[0]:
                    raise RuntimeError("fixture recovery approver did not start")
                provision = json.loads(process.stdout.readline())
                issuer_pid = provision["pid"]
                assert provision["uid"] not in (0, os.geteuid())
                yield issuer_pid, bytes.fromhex(provision["public_key"]), {
                    name: decode_approval(payload) for name, payload in provision["samples"].items()
                }
            finally:
                if issuer_pid is not None:
                    signal_issuer(issuer_pid, signal.SIGKILL)
                else:
                    process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    signal_issuer(process.pid, signal.SIGKILL)
                    process.wait(timeout=5)
    finally:
        subprocess.run(["sudo", "-n", "chown", f"{os.geteuid()}:{os.getegid()}", directory], check=True, timeout=5)


def request_as_client(address: Path, request: ReleaseRequest) -> ReleaseApproval | None:
    """Fetch an approval under the same unprivileged UID tested by the probe."""
    result = subprocess.run(
        fixture_command(_CLIENT_USER, "request", str(address)),
        input=json.dumps(asdict(request)), capture_output=True, text=True, check=True, timeout=8,
    )
    payload = json.loads(result.stdout)
    return decode_approval(payload) if payload is not None else None


def check_client_isolation(pid: int) -> None:
    """Require kernel permission denial for the dedicated requester UID."""
    subprocess.run(
        fixture_command(_CLIENT_USER, "probe", str(pid)),
        check=True, timeout=8,
    )


def probe_issuer(pid: int) -> None:
    """Probe only the disposable issuer created by the fixture harness."""
    issuer_uid = Path(f"/proc/{pid}").stat().st_uid
    assert os.geteuid() not in (0, issuer_uid)
    # Linux allows SIGCONT across UIDs within one session.
    assert os.getsid(pid) != os.getsid(0), "issuer and approval client share a session"
    try:
        with Path(f"/proc/{pid}/mem").open("rb"):
            raise AssertionError("issuer process memory was accessible")
    except PermissionError:
        pass
    for action in (signal.SIGCONT, signal.SIGSTOP):
        try:
            os.kill(pid, action)
        except PermissionError:
            continue
        raise AssertionError(f"client could signal issuer with {action.name}")


def check_record_isolation(path: Path) -> None:
    """Exercise the real restore UID's access to the verifier-owned record."""
    subprocess.run(
        fixture_command(_CLIENT_USER, "probe-record", str(path)),
        check=True, timeout=8,
    )


def probe_record(path: Path) -> None:
    """Require denial of key substitution, direct release and record replacement."""
    assert os.geteuid() != 0
    try:
        with path.open("r+b"):
            raise AssertionError("restore client could open the verifier's record for writing")
    except PermissionError:
        pass
    for statement in (
        "UPDATE recovery SET approver_key = zeroblob(32) WHERE id = 1",
        "UPDATE recovery SET pending = 0 WHERE id = 1",
    ):
        try:
            with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as connection, connection:
                connection.execute(statement)
        except sqlite3.OperationalError as error:
            if error.sqlite_errorcode in (sqlite3.SQLITE_CANTOPEN, sqlite3.SQLITE_READONLY):
                continue
            raise
        raise AssertionError("restore client could change the pinned key or recovery state")
    try:
        path.rename(path.with_suffix(".replacement"))
    except PermissionError:
        return
    raise AssertionError("restore client could replace the protected record")


def request_approval(address: Path, request: ReleaseRequest) -> ReleaseApproval | None:
    """Return no approval when the independent issuer declines or is unavailable."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(1)
            client.connect(str(address))
            client.sendall(json.dumps(asdict(request)).encode() + b"\n")
            with client.makefile("rb") as response:
                payload = json.loads(response.readline(_MESSAGE_LIMIT))
        return decode_approval(payload) if payload is not None else None
    except (OSError, ValueError, TypeError, KeyError):
        return None


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    server = commands.add_parser("serve")
    server.add_argument("address", type=Path)
    server.add_argument("scope")
    server.add_argument("digest")
    server.add_argument("next_digest")
    requester = commands.add_parser("request")
    requester.add_argument("address", type=Path)
    probe = commands.add_parser("probe")
    probe.add_argument("pid", type=int)
    record_probe = commands.add_parser("probe-record")
    record_probe.add_argument("path", type=Path)
    arguments = parser.parse_args()
    if arguments.command == "serve":
        # Keep the sudo-supervised process running when the actual signer is
        # suspended for the outage rehearsal. A child stop is not a launcher stop.
        signer_pid = os.fork()
        if signer_pid == 0:
            serve(arguments.address, arguments.scope, arguments.digest, arguments.next_digest)
        else:
            _, status = os.waitpid(signer_pid, 0)
            sys.exit(os.waitstatus_to_exitcode(status))
    elif arguments.command == "request":
        approval = request_approval(arguments.address, ReleaseRequest(**json.load(sys.stdin)))
        print(json.dumps(None if approval is None else {
            "expires_at": approval.expires_at, "signature": approval.signature.hex(),
        }))
    elif arguments.command == "probe":
        probe_issuer(arguments.pid)
    else:
        probe_record(arguments.path)
