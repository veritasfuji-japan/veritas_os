"""CPU-image entrypoint: reject unavailable ML capabilities before startup.

The normal full image does not invoke this module. This gate is a deployment
contract, not an authorization boundary against a container administrator.
"""
from __future__ import annotations

import ipaddress
import os
import sys
from collections.abc import Mapping

_DISABLED = frozenset({"0", "false", "no", "off"})
_FLAG = "VERITAS_CAP_MEMORY_SENTENCE_TRANSFORMERS"
_BIND_FLAG = "VERITAS_CPU_BIND_HOST"
_LOOPBACK = "127.0.0.1"


def validate_cpu_image_capabilities(env: Mapping[str, str]) -> None:
    """Require a known disabled value; do not silently downgrade an ML request."""
    if env.get(_FLAG, "0").strip().lower() not in _DISABLED:
        raise ValueError(
            "CPU_IMAGE_CAPABILITY_REFUSED: "
            "VERITAS_CAP_MEMORY_SENTENCE_TRANSFORMERS must be disabled; "
            "use the full image for model-backed embeddings"
        )


def resolve_cpu_bind_host(env: Mapping[str, str]) -> str:
    """Default to loopback; allow only explicit IPv4 container-network binding."""
    try:
        address = ipaddress.IPv4Address(env.get(_BIND_FLAG, _LOOPBACK))
    except ValueError:
        raise ValueError("CPU_IMAGE_BIND_HOST_REFUSED") from None
    if str(address) != _LOOPBACK and not address.is_unspecified:
        raise ValueError("CPU_IMAGE_BIND_HOST_REFUSED")
    return str(address)


def main() -> int:
    try:
        validate_cpu_image_capabilities(os.environ)
        bind_host = resolve_cpu_bind_host(os.environ)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 78
    if len(sys.argv) != 1:
        print("CPU_IMAGE_CUSTOM_COMMAND_REFUSED", file=sys.stderr)
        return 78
    # Fixed normal startup: do not permit accidental lifespan disabling via CMD.
    os.execv(sys.executable, [
        sys.executable, "-m", "uvicorn", "veritas_os.api.server:app",
        "--host", bind_host, "--port", "8000",
    ])
    return 1  # pragma: no cover


if __name__ == "__main__":
    raise SystemExit(main())
