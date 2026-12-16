#!/usr/bin/env python3
"""Verify standard Compose port publications on a disposable Linux CI runner.

Uses the real Compose model and PostgreSQL container; backend/frontend are
minimal TCP/HTTP fixture listeners, not the VERITAS application or BFF.
Never run against an operator's existing Compose project or credentials.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import socket
import subprocess
import tempfile
import uuid
from pathlib import Path


PORTS = {"postgres": 5432, "backend": 8000, "frontend": 3000}
ROOT = Path(__file__).resolve().parents[2]


def run(args, *, env=None, timeout=180):
    completed = subprocess.run(
        args, cwd=ROOT, env=env, capture_output=True, text=True,
        timeout=timeout, check=False,
    )
    if completed.returncode:
        # Do not print expanded Compose configuration or environment secrets.
        raise RuntimeError(f"{args[0]} {args[1]} failed (exit {completed.returncode})")
    return completed.stdout.strip()


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def verify_model(model):
    services = model["services"]
    require(set(services) == set(PORTS), "unexpected Compose service")
    for name, port in PORTS.items():
        service = services[name]
        ports = service.get("ports", [])
        require(len(ports) == 1, f"{name}: unexpected publication count")
        binding = ports[0]
        require(
            binding.get("host_ip") == "127.0.0.1"
            and str(binding.get("published")) == str(port)
            and binding.get("target") == port
            and binding.get("protocol", "tcp") == "tcp",
            f"{name}: unsafe or unexpected rendered port publication",
        )
        require(not service.get("network_mode") and not service.get("privileged"),
                f"{name}: unexpected host networking or privileged mode")


def connect(host, port):
    with socket.create_connection((host, port), timeout=2):
        pass


def refuse(host, port):
    try:
        connect(host, port)
    except (ConnectionRefusedError, TimeoutError):
        return
    raise RuntimeError(f"non-loopback TCP publication reachable on port {port}")


def host_addresses():
    interfaces = json.loads(run(["ip", "-j", "-4", "addr", "show", "scope", "global"]))
    return sorted({item["local"] for iface in interfaces for item in iface["addr_info"]
                   if item["family"] == "inet"})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    require(os.getenv("GITHUB_ACTIONS") == "true" and os.getenv("RUNNER_OS") == "Linux",
            "live proof requires a disposable Linux GitHub Actions runner")
    commit = run(["git", "rev-parse", "HEAD"])
    require(commit == os.getenv("GITHUB_SHA"), "checked-out commit mismatch")
    version = run(["docker", "version", "--format", "{{.Server.Version}}"])
    require(int(version.split(".")[0]) >= 28, "Docker Engine >=28 required for proof")
    addresses = host_addresses()
    require(bool(addresses), "no non-loopback IPv4 host address available")

    env = dict(os.environ)
    for key in tuple(env):
        if key.startswith(("VERITAS_", "COMPOSE_")):
            env.pop(key)
    password, token = secrets.token_hex(24), secrets.token_hex(24)
    env.update(
        VERITAS_API_KEY=secrets.token_hex(24),
        VERITAS_ENCRYPTION_KEY=secrets.token_urlsafe(32) + "=",
        VERITAS_DB_PASSWORD=password,
        VERITAS_DATABASE_URL=f"postgresql://veritas:{password}@postgres:5432/veritas",
        VERITAS_BFF_SESSION_TOKEN=token,
        VERITAS_BFF_AUTH_TOKENS_JSON=json.dumps({token: "admin"}),
    )
    project = "veritas-netproof-" + uuid.uuid4().hex[:12]
    compose = ["docker", "compose", "--env-file", "/dev/null", "-p", project,
               "-f", str(ROOT / "docker-compose.yml")]
    model = json.loads(run(compose + ["config", "--format", "json"], env=env))
    verify_model(model)

    # Keep the exact base port mappings, network and dependencies. Replace
    # only expensive application images/commands and readiness implementation
    # with bounded fixture listeners, and assign unique container names.
    def listener(name, port):
        return {
            "container_name": f"{project}-{name}",
            "image": "python:3.12-alpine",
            "command": ["python", "-m", "http.server", str(port),
                        "--bind", "0.0.0.0", "--directory", "/tmp"],
            "healthcheck": {
                "test": ["CMD", "python", "-c",
                         f"import socket; socket.create_connection(('127.0.0.1',{port}),2).close()"],
                "interval": "2s", "timeout": "3s", "retries": 30,
                "start_period": "1s",
            },
        }

    with tempfile.TemporaryDirectory(prefix="compose-network-proof-") as temp:
        override = Path(temp) / "fixture.json"
        override.write_text(json.dumps({"services": {
            "postgres": {"container_name": f"{project}-postgres"},
            "backend": listener("backend", 8000),
            "frontend": listener("frontend", 3000),
        }}), encoding="utf-8")
        fixture = compose + ["-f", str(override)]
        verify_model(json.loads(run(fixture + ["config", "--format", "json"], env=env)))
        try:
            run(fixture + ["up", "-d", "--no-build", "--pull", "always",
                           "--wait", "--wait-timeout", "120"], env=env, timeout=240)
            inspected = {}
            for name, port in PORTS.items():
                container_id = run(fixture + ["ps", "-q", name], env=env)
                require(bool(container_id), f"{name}: missing runtime container")
                bindings = json.loads(run(["docker", "inspect", "--format",
                                           "{{json .NetworkSettings.Ports}}", container_id]))
                active = {key: value for key, value in bindings.items() if value}
                expected = {f"{port}/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(port)}]}
                require(active == expected, f"{name}: unexpected runtime port binding")
                inspected[name] = active
                connect("127.0.0.1", port)
                for address in addresses:
                    refuse(address, port)

            run(fixture + ["exec", "-T", "backend", "python", "-c",
                           "import socket; socket.create_connection(('postgres',5432),3).close()"],
                env=env)
            run(fixture + ["exec", "-T", "frontend", "python", "-c",
                           "import urllib.request; assert urllib.request.urlopen('http://backend:8000/',timeout=3).status == 200"],
                env=env)
        finally:
            run(fixture + ["down", "--volumes", "--timeout", "5"], env=env, timeout=90)

    report = {
        "result": "PASS", "commit": commit, "docker_engine_version": version,
        "scope": "standard Compose publications with real PostgreSQL and synthetic HTTP listeners",
        "runtime_port_bindings": inspected,
        "loopback_tcp_connections_passed": len(PORTS),
        "non_loopback_host_ipv4_addresses_tested": len(addresses),
        "non_loopback_host_tcp_connections_refused_or_timed_out": len(addresses) * len(PORTS),
        "backend_to_postgres_tcp": "PASS", "frontend_to_backend_http": "PASS",
        "cleanup": "PASS",
        "non_claims": ["remote L2 peer or IPv6 packet-path proof", "full VERITAS or BFF runtime",
                       "firewall, direct routing, production network or other Compose overrides"],
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print("Compose loopback network proof: PASS")


if __name__ == "__main__":
    main()
