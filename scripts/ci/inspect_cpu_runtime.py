"""Inspect the actual CPU runtime, not a host Python environment."""
from __future__ import annotations

import importlib
import importlib.metadata as metadata
import importlib.util
import json
import os
import re
from pathlib import Path


def normalize(name):
    return re.sub(r"[-_.]+", "-", name.lower())


def main():
    installed = {
        normalize(dist.metadata["Name"]): dist.version
        for dist in metadata.distributions()
    }
    forbidden = {
        "torch", "torchvision", "torchaudio", "triton", "pytorch-triton",
        "sentence-transformers", "transformers", "scikit-learn", "tensorflow",
        "pytest", "pytest-asyncio", "pytest-cov", "mypy",
    }
    unexpected = sorted(
        name for name in installed
        if name in forbidden or name.startswith(("nvidia-", "cuda-", "cupy"))
    )
    assert not unexpected, unexpected
    for name in ("torch", "sentence_transformers", "transformers", "sklearn", "pytest"):
        assert importlib.util.find_spec(name) is None, name
    pins = {}
    for line in Path("/app/veritas_os/requirements-cpu.txt").read_text().splitlines():
        if not line or line.startswith("#"):
            continue
        spec, version = line.split("==", 1)
        pins[normalize(spec.split("[", 1)[0])] = version
    assert pins and all(installed.get(name) == version for name, version in pins.items())
    required_imports = (
        "fastapi", "uvicorn", "numpy", "cryptography", "psycopg",
        "psycopg_pool", "alembic", "redis", "httpx", "prometheus_client",
        "anthropic", "tokenizers", "huggingface_hub", "httpx2", "httpcore2", "idna",
    )
    for name in required_imports:
        importlib.import_module(name)
    assert os.geteuid() != 0
    assert not os.access("/app/deps", os.W_OK)
    print(json.dumps({
        "installed_distributions": dict(sorted(installed.items())),
        "direct_pins_verified": pins,
        "forbidden_distributions": unexpected,
        "required_imports": required_imports,
        "runtime_uid": os.geteuid(),
        "dependency_directory_writable": False,
    }, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
