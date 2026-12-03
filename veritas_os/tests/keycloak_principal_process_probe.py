"""Disposable container probe; not a production worker or execution API."""
import json
import os
from pathlib import Path
import subprocess
import sys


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

    # psql receives only this login's password through its environment.
    expected = os.environ["PGUSER"]
    query = (
        "SELECT session_user, current_user, rolsuper, rolcreaterole, "
        "rolcreatedb, rolreplication, rolbypassrls "
        "FROM pg_catalog.pg_roles WHERE rolname=current_user"
    )
    result = subprocess.run(
        ["psql", "-X", "-A", "-t", "-v", "ON_ERROR_STOP=1", "-c", query],
        check=True, capture_output=True, text=True, timeout=10,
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
