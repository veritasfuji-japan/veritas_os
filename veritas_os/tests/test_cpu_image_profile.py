"""Static CPU image profile and fail-closed entrypoint contract."""
from __future__ import annotations

from pathlib import Path

import pytest

from veritas_os.api import cpu_image_entrypoint as entrypoint
from veritas_os.api.cpu_image_entrypoint import validate_cpu_image_capabilities

ROOT = Path(__file__).resolve().parents[2]
EXCLUDED = {
    "scikit-learn", "sentence-transformers", "transformers",
    "pytest", "pytest-asyncio", "pytest-cov", "mypy",
}
FLAG = "VERITAS_CAP_MEMORY_SENTENCE_TRANSFORMERS"


def _pins(path):
    rows = [
        line.strip() for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    assert all("==" in line and not line.startswith("-") for line in rows)
    pins = {line.split("==", 1)[0]: line.split("==", 1)[1] for line in rows}
    assert len(pins) == len(rows)
    return pins


def test_cpu_profile_retains_all_non_ml_runtime_pins():
    full = _pins(ROOT / "veritas_os/requirements.txt")
    cpu = _pins(ROOT / "veritas_os/requirements-cpu.txt")
    assert EXCLUDED <= set(full)
    expected = {name: pin for name, pin in full.items() if name not in EXCLUDED}
    expected["redis"] = "5.2.1"
    assert cpu == expected
    for name in ("cryptography", "psycopg[binary]", "psycopg-pool", "alembic",
                 "starlette", "certifi", "idna", "h11", "redis"):
        assert name in cpu


def test_cpu_image_does_not_replace_default_full_image():
    full = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    cpu = (ROOT / "Dockerfile.cpu").read_text(encoding="utf-8")
    assert "COPY ./veritas_os/requirements.txt /tmp/requirements.txt" in full
    assert "COPY ./veritas_os/requirements-cpu.txt /tmp/requirements.txt" in cpu
    assert "ENTRYPOINT" not in full or "cpu_image_entrypoint" not in full
    assert "FROM cpu-runtime AS cpu-evidence-tests" in cpu
    assert cpu.rstrip().endswith("FROM cpu-runtime AS runtime")
    runtime = cpu.split("FROM cpu-runtime AS cpu-evidence-tests", 1)[0]
    for fragment in ("apt-get upgrade -y --no-install-recommends",
                     "libgnutls30=3.7.9-2+deb12u7", "perl-base=5.36.0-7+deb12u4",
                     '"pip==26.2.2"', "USER appuser", "STOPSIGNAL SIGTERM",
                     "HEALTHCHECK", "cpu_image_entrypoint"):
        assert fragment in runtime
    assert "/test-deps" not in runtime
    assert "dockerfile: Dockerfile\n" in (ROOT / "docker-compose.yml").read_text(encoding="utf-8")


@pytest.mark.parametrize("value", ["0", "false", "NO", "off", " false "])
def test_cpu_image_accepts_explicit_disabled_capability(value):
    validate_cpu_image_capabilities({FLAG: value})


@pytest.mark.parametrize("value", ["1", "true", "YES", "on", "", "unexpected"])
def test_cpu_image_refuses_enabled_or_invalid_capability(value):
    with pytest.raises(ValueError, match="CPU_IMAGE_CAPABILITY_REFUSED"):
        validate_cpu_image_capabilities({FLAG: value})


def test_cpu_compose_override_changes_only_image_selection_and_capability():
    import yaml

    override = yaml.safe_load((ROOT / "docker-compose.cpu.yml").read_text(encoding="utf-8"))
    assert override == {"services": {"backend": {
        "image": "veritas-os:cpu-local",
        "build": {"dockerfile": "Dockerfile.cpu", "target": "runtime"},
        "environment": {FLAG: "${VERITAS_CAP_MEMORY_SENTENCE_TRANSFORMERS-0}"},
    }}}


def test_cpu_entrypoint_refuses_custom_command_before_launch(monkeypatch):
    monkeypatch.setenv(FLAG, "0")
    monkeypatch.setattr(entrypoint.sys, "argv", ["entrypoint", "--lifespan", "off"])
    def forbidden(*args):
        pytest.fail("startup reached after custom command")
    monkeypatch.setattr(entrypoint.os, "execv", forbidden)
    assert entrypoint.main() == 78


def test_cpu_entrypoint_preserves_default_lifespan_launch(monkeypatch):
    monkeypatch.setenv(FLAG, "0")
    monkeypatch.setattr(entrypoint.sys, "argv", ["entrypoint"])
    calls = []
    monkeypatch.setattr(entrypoint.os, "execv", lambda executable, args: calls.append((executable, args)))
    entrypoint.main()
    assert calls == [(entrypoint.sys.executable, [
        entrypoint.sys.executable, "-m", "uvicorn", "veritas_os.api.server:app",
        "--host", "0.0.0.0", "--port", "8000",
    ])]
