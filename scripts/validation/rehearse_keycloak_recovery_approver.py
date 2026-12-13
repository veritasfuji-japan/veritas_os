"""Disposable, separately started issuer for a pre-approved recovery snapshot."""

from argparse import ArgumentParser
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, replace
import json
from pathlib import Path
from select import select
import socket
from socketserver import StreamRequestHandler, UnixStreamServer
import subprocess
import sys
from time import time

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from rehearse_keycloak_reservation_recovery import ReleaseApproval, ReleaseRequest

_MESSAGE_LIMIT = 4096


def serve(address: Path, scope: str, digest: str) -> None:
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
                for generation in (1, 2):
                    request = replace(initial, generation=generation)
                    if payload == asdict(request):
                        reply = sign(request, int(time()) + 120)
                        break
                self.wfile.write(json.dumps(reply).encode() + b"\n")
            except (OSError, ValueError):
                return

    with UnixStreamServer(str(address), Handler) as service:
        print(json.dumps({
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
    address: Path, scope: str, digest: str,
) -> Iterator[tuple[subprocess.Popen[str], bytes, dict[str, ReleaseApproval]]]:
    """Launch the fixture authority and read its public key and verifier samples."""
    with subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve()), str(address), scope, digest],
        stdout=subprocess.PIPE, text=True,
    ) as process:
        try:
            if process.stdout is None or not select([process.stdout], [], [], 10)[0]:
                raise RuntimeError("fixture recovery approver did not start")
            provision = json.loads(process.stdout.readline())
            yield process, bytes.fromhex(provision["public_key"]), {
                name: decode_approval(payload) for name, payload in provision["samples"].items()
            }
        finally:
            process.kill()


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
    parser.add_argument("address", type=Path)
    parser.add_argument("scope")
    parser.add_argument("digest")
    arguments = parser.parse_args()
    serve(arguments.address, arguments.scope, arguments.digest)
