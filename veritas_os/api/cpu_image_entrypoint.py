"""CPU-image entrypoint: reject unavailable ML capabilities before startup.

The normal full image does not invoke this module. This gate is a deployment
contract, not an authorization boundary against a container administrator.
"""
from __future__ import annotations

import os
import sys
from collections.abc import Mapping

_DISABLED = frozenset({"0", "false", "no", "off"})
_FLAG = "VERITAS_CAP_MEMORY_SENTENCE_TRANSFORMERS"


def validate_cpu_image_capabilities(env: Mapping[str, str]) -> None:
    """Require a known disabled value; do not silently downgrade an ML request."""
    if env.get(_FLAG, "0").strip().lower() not in _DISABLED:
        raise ValueError(
            "CPU_IMAGE_CAPABILITY_REFUSED: "
            "VERITAS_CAP_MEMORY_SENTENCE_TRANSFORMERS must be disabled; "
            "use the full image for model-backed embeddings"
        )


def main() -> int:
    try:
        validate_cpu_image_capabilities(os.environ)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 78
    if len(sys.argv) < 2:
        print("CPU_IMAGE_COMMAND_REQUIRED", file=sys.stderr)
        return 78
    os.execvp(sys.argv[1], sys.argv[1:])
    return 1  # pragma: no cover


if __name__ == "__main__":
    raise SystemExit(main())
