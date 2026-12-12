"""Read-only approval authority for the disposable Keycloak rehearsal."""

from base64 import b64encode
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import sys

from cryptography.hazmat.primitives.serialization import load_pem_private_key


def serve(directory: Path, recovery_record: Path) -> None:
    signer = load_pem_private_key((directory / "signing.pem").read_bytes(), password=None)

    class ApprovalHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            match = re.fullmatch(r"/approval/([0-9a-f-]{36})", self.path)
            if match is None:
                self.send_error(404)
                return
            try:
                head = (directory / "current.txt").read_text(encoding="ascii").strip()
                if not re.fullmatch(r"[0-9a-f]{64} [1-9][0-9]{0,2} [0-9a-f]{64} [0-9]{1,12}", head):
                    raise ValueError("invalid approval")
                # Recovery state lives outside the authority backup and has no network write API.
                if recovery_record.read_text(encoding="ascii").strip() != head.rsplit(" ", 1)[0]:
                    raise ValueError("approval does not match the recovery record")
            except (OSError, ValueError):
                self.send_error(503)
                return
            payload = f"veritas.fixture-crl-approval/v1 {match[1]} {head}".encode("ascii")
            body = payload + b"\n" + b64encode(signer.sign(payload))
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format: str, *args: object) -> None:
            pass

    with ThreadingHTTPServer(("127.0.0.1", 18444), ApprovalHandler) as server:
        server.serve_forever()


if __name__ == "__main__":
    serve(Path(sys.argv[1]), Path(sys.argv[2]))
