"""Regression tests for Docker Compose credential hardening docs/config."""

from pathlib import Path


def test_docker_compose_exists() -> None:
    assert Path("docker-compose.yml").exists()


def test_docker_compose_has_no_unsafe_defaults() -> None:
    text = Path("docker-compose.yml").read_text(encoding="utf-8")
    blocked_patterns = [
        "${VERITAS_DB_PASSWORD:-",
        "${VERITAS_DATABASE_URL:-",
        "${VERITAS_BFF_SESSION_TOKEN:-",
        "${VERITAS_BFF_AUTH_TOKENS_JSON:-",
        "veritas-dev-session",
        "postgresql://veritas:veritas@",
        "VERITAS_DB_PASSWORD=veritas",
    ]
    for pattern in blocked_patterns:
        assert pattern not in text


def test_docker_compose_requires_explicit_secrets() -> None:
    text = Path("docker-compose.yml").read_text(encoding="utf-8")
    required = [
        "${VERITAS_DB_PASSWORD:?",
        "${VERITAS_DATABASE_URL:?",
        "${VERITAS_BFF_SESSION_TOKEN:?",
        "${VERITAS_BFF_AUTH_TOKENS_JSON:?",
    ]
    for item in required:
        assert item in text


def test_bff_auth_tokens_json_interpolation_is_quoted() -> None:
    text = Path("docker-compose.yml").read_text(encoding="utf-8")
    assert (
        "VERITAS_BFF_AUTH_TOKENS_JSON: "
        "'${VERITAS_BFF_AUTH_TOKENS_JSON:?"
    ) in text


def test_env_example_keeps_operator_template_tokens() -> None:
    text = Path(".env.example").read_text(encoding="utf-8")
    required = [
        "VERITAS_API_BASE_URL",
        "VERITAS_ENV=production",
        "VERITAS_ENCRYPTION_KEY",
        "VERITAS_DATABASE_URL=",
        "VERITAS_BFF_AUTH_TOKENS_JSON=",
        "CHANGE_ME",
    ]
    assert (
        "VERITAS_DB_PASSWORD=CHANGE_ME" in text
        or "VERITAS_DB_PASSWORD=CHANGE_ME_generate_a_strong_local_password" in text
    )
    assert (
        "VERITAS_BFF_SESSION_TOKEN=CHANGE_ME" in text
        or "VERITAS_BFF_SESSION_TOKEN=CHANGE_ME_generate_a_random_local_session_token" in text
    )
    for item in required:
        assert item in text


def test_env_example_has_no_legacy_insecure_values() -> None:
    text = Path(".env.example").read_text(encoding="utf-8")
    blocked = [
        "veritas-dev-session",
        "postgresql://veritas:veritas@postgres:5432/veritas",
        "postgresql://veritas:veritas@localhost:5432/veritas",
        "VERITAS_DB_PASSWORD=veritas",
    ]
    for item in blocked:
        assert item not in text


def test_docs_exist_and_include_boundaries() -> None:
    en_text = Path("docs/en/operations/docker-compose-security.md").read_text(
        encoding="utf-8"
    ).lower()
    ja_text = Path("docs/ja/operations/docker-compose-security.md").read_text(
        encoding="utf-8"
    )

    en_required = [
        "does not provide default database or admin bff credentials",
        "copy `.env.example` to `.env`",
        "replace every `change_me` value",
        "do not commit `.env`",
        "not production sla",
    ]
    for item in en_required:
        assert item in en_text

    ja_required = [".env.example", "CHANGE_ME", "本番SLA", "コミットしない"]
    for item in ja_required:
        assert item in ja_text


def test_docs_links_exist() -> None:
    readme = Path("README.md").read_text(encoding="utf-8")
    index = Path("docs/INDEX.md").read_text(encoding="utf-8")
    documentation_map = Path("docs/DOCUMENTATION_MAP.md").read_text(encoding="utf-8")

    assert "docs/en/operations/docker-compose-security.md" in readme
    assert "docker-compose-security.md" in index
    assert "docker-compose-security.md" in documentation_map


def test_readme_has_no_known_compose_database_password_examples() -> None:
    text = Path("README.md").read_text(encoding="utf-8")
    blocked = [
        "postgresql://veritas:veritas@postgres",
        "postgresql://veritas:veritas@localhost",
        "veritas:veritas@",
    ]
    for item in blocked:
        assert item not in text


def test_dev_frontend_uses_loopback_and_disables_shared_sessions_by_default() -> None:
    import yaml

    services = yaml.safe_load(Path("docker-compose.yml").read_text())["services"]
    frontend = services["frontend"]
    assert frontend["ports"] == ["127.0.0.1:3000:3000"]
    assert frontend["environment"]["VERITAS_BFF_ENABLE_DEV_SESSION"] == (
        "${VERITAS_BFF_ENABLE_DEV_SESSION:-false}"
    )


def test_bff_and_backend_require_the_same_server_api_key() -> None:
    import yaml

    services = yaml.safe_load(Path("docker-compose.yml").read_text())["services"]
    for name in ("frontend", "backend"):
        assert services[name]["environment"]["VERITAS_API_KEY"].startswith(
            "${VERITAS_API_KEY:?"
        )
    assert "VERITAS_API_KEY=" in Path(".env.example").read_text().splitlines()


def test_compose_requires_encryption_key_only_for_backend() -> None:
    import yaml

    services = yaml.safe_load(Path("docker-compose.yml").read_text())["services"]
    backend = services["backend"]["environment"]
    assert backend["VERITAS_ENCRYPTION_KEY_PROVIDER"] == "env"
    assert backend["VERITAS_ENCRYPTION_KEY"].startswith("${VERITAS_ENCRYPTION_KEY:?")
    for service in ("postgres", "frontend"):
        assert "VERITAS_ENCRYPTION_KEY" not in services[service]["environment"]
    assert "VERITAS_ENCRYPTION_KEY=CHANGE_ME_" in Path(".env.example").read_text()


def test_all_standard_compose_host_ports_are_ipv4_loopback_only() -> None:
    import yaml

    services = yaml.safe_load(Path("docker-compose.yml").read_text())["services"]
    expected = {"postgres": 5432, "backend": 8000, "frontend": 3000}
    assert set(services) == set(expected)
    for name, port in expected.items():
        service = services[name]
        assert service["ports"] == [f"127.0.0.1:{port}:{port}"]
        assert "network_mode" not in service
        assert "privileged" not in service


def test_compose_keeps_internal_service_addresses_and_readiness() -> None:
    import yaml

    services = yaml.safe_load(Path("docker-compose.yml").read_text())["services"]
    backend = services["backend"]
    frontend = services["frontend"]
    assert frontend["environment"]["VERITAS_API_BASE_URL"] == (
        "${VERITAS_API_BASE_URL:-http://backend:8000}"
    )
    assert backend["depends_on"]["postgres"]["condition"] == "service_healthy"
    assert frontend["depends_on"]["backend"]["condition"] == "service_healthy"
    assert "http://localhost:8000/readyz" in " ".join(backend["healthcheck"]["test"])
    assert "@postgres:5432/" in Path(".env.example").read_text()


def test_rendered_compose_model_rejects_exposure_mutations() -> None:
    from copy import deepcopy

    import pytest

    from scripts.validation.verify_compose_loopback_network import PORTS, verify_model

    model = {"services": {
        name: {"ports": [{
            "host_ip": "127.0.0.1", "published": str(port),
            "target": port, "protocol": "tcp",
        }]}
        for name, port in PORTS.items()
    }}
    verify_model(model)
    for name in PORTS:
        for host in (None, "0.0.0.0", "::", "::1", "192.0.2.10"):
            unsafe = deepcopy(model)
            unsafe["services"][name]["ports"][0]["host_ip"] = host
            with pytest.raises(RuntimeError, match="rendered port publication"):
                verify_model(unsafe)
        for field, value in (
            ("published", "9999"), ("target", 9999), ("protocol", "udp"),
        ):
            unsafe = deepcopy(model)
            unsafe["services"][name]["ports"][0][field] = value
            with pytest.raises(RuntimeError, match="rendered port publication"):
                verify_model(unsafe)
        unsafe = deepcopy(model)
        unsafe["services"][name]["ports"].append({"host_ip": "0.0.0.0"})
        with pytest.raises(RuntimeError, match="publication count"):
            verify_model(unsafe)
        for field, value in (("network_mode", "host"), ("privileged", True)):
            unsafe = deepcopy(model)
            unsafe["services"][name][field] = value
            with pytest.raises(RuntimeError, match="host networking or privileged mode"):
                verify_model(unsafe)
    unsafe = deepcopy(model)
    unsafe["services"]["unexpected"] = {"ports": []}
    with pytest.raises(RuntimeError, match="unexpected Compose service"):
        verify_model(unsafe)
