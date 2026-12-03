"""Disposable container probe; not a production worker or execution API."""
import json
import os
from pathlib import Path
import subprocess
import sys


def verify_probe_environment(observed, expected, image_defaults, forbidden):
    """Reject unexpected environment or forbidden credentials without exposing values."""
    allowed = {**image_defaults, **expected}
    # Docker may provide this generated value; it is not a credential.
    if "HOSTNAME" in observed and "HOSTNAME" not in allowed:
        hostname = observed["HOSTNAME"]
        if len(hostname) != 12 or any(c not in "0123456789abcdef" for c in hostname):
            raise ValueError("unexpected generated HOSTNAME")
        allowed["HOSTNAME"] = hostname
    for key in sorted(set(observed) | set(allowed)):
        if key not in observed or key not in allowed or observed[key] != allowed[key]:
            raise ValueError(f"unexpected or changed environment field: {key}")
    for label, secret in forbidden.items():
        if not isinstance(secret, str) or not secret:
            raise ValueError(f"missing forbidden credential: {label}")
        for key, value in observed.items():
            # Check full values, and embedded credentials in all non-baseline
            # values. The trusted image's unchanged public metadata may
            # coincidentally contain a short fixture password as a substring.
            if secret == value or (secret in value and key not in image_defaults):
                raise ValueError(f"forbidden credential {label} in environment field {key}")
            if secret in value and value != image_defaults.get(key):
                raise ValueError(f"forbidden credential {label} in environment field {key}")


def main():
    assert os.getuid() == os.getgid() == 65534
    status = dict(
        line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines()
        if ":" in line
    )
    assert int(status["CapEff"].strip(), 16) == 0
    assert status["NoNewPrivs"].strip() == "1"
    assert not Path("/var/run/docker.sock").exists()
    assert not Path("/run/other-principal").exists()
    assert not Path("/run/owner").exists()
    assert not Path("/run/issuer-key").exists()
    assert not Path("/run/writer-token").exists()
    assert not Path("/run/read-tokens").exists()
    for key in (
        "VERITAS_DATABASE_URL", "KC_BOOTSTRAP_ADMIN_PASSWORD",
        "KC_BOOTSTRAP_ADMIN_USERNAME", "ISSUER_SIGNING_KEY",
        "KEYCLOAK_WRITER_TOKEN", "KEYCLOAK_READER_TOKEN",
    ):
        assert key not in os.environ

    # The trusted host supplies only this login's password via stdin.
    # Do not persist it in a file or in Docker's container configuration.
    assert "PGPASSWORD" not in os.environ
    password = sys.stdin.read(513)
    assert 0 < len(password) <= 512 and "\n" not in password and "\r" not in password
    expected = os.environ["PGUSER"]
    query = (
        "SELECT session_user, current_user, rolsuper, rolcreaterole, "
        "rolcreatedb, rolreplication, rolbypassrls "
        "FROM pg_catalog.pg_roles WHERE rolname=current_user"
    )
    result = subprocess.run(
        ["psql", "-X", "-A", "-t", "-v", "ON_ERROR_STOP=1", "-c", query],
        check=True, capture_output=True, text=True, timeout=10,
        env={**os.environ, "PGPASSWORD": password},
        stdin=subprocess.DEVNULL,
    )
    assert result.stdout.strip() == expected + "|" + expected + "|f|f|f|f|f"
    # Distinct container namespaces are checked by the trusted host.
    print(json.dumps({
        "principal": sys.argv[1],
        "authenticated": True,
        "unprivileged": True,
        "selected_other_credentials_absent": True,
        "pid_namespace": os.readlink("/proc/self/ns/pid"),
        "mount_namespace": os.readlink("/proc/self/ns/mnt"),
        "network_namespace": os.readlink("/proc/self/ns/net"),
    }))


if __name__ == "__main__":
    main()
