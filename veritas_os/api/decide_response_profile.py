"""Opt-in, lossless replay deduplication at the final HTTP response boundary."""
from __future__ import annotations

import json
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

HEADER = "X-Veritas-Response-Profile"
PROFILE = "dedup-replay-v1"
WIRE = "deterministic_replay_wire_v1"
REPLAY = "deterministic_replay"
MAX_PROFILE_BYTES = 4 * 1024 * 1024
MAX_PROFILE_KEYS = 256


def _json_bytes(value: Any, *, sorted_keys: bool = False) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, allow_nan=False, sort_keys=sorted_keys,
        separators=(",", ":"),
    ).encode("utf-8")


def restore_full_response(payload: dict[str, Any]) -> dict[str, Any]:
    """Restore a negotiated wire response; malformed references are refused."""
    wire = payload.get(WIRE)
    if (
        type(wire) is not dict
        or set(wire) != {"replay", "final_output_from_response"}
        or REPLAY not in payload
        or payload[REPLAY] is not None
    ):
        raise ValueError("invalid replay wire envelope")
    replay = wire["replay"]
    refs = wire["final_output_from_response"]
    if (
        type(replay) is not dict
        or type(replay.get("final_output")) is not dict
        or type(refs) is not list
        or not refs
        or any(type(key) is not str for key in refs)
        or refs != sorted(set(refs))
    ):
        raise ValueError("invalid replay wire references")
    final = dict(replay["final_output"])
    for key in refs:
        if key in {WIRE, REPLAY} or key in final or key not in payload:
            raise ValueError("invalid replay wire source")
        final[key] = payload[key]
    restored = dict(payload)
    del restored[WIRE]
    restored[REPLAY] = {**replay, "final_output": final}
    return restored


def encode_replay_profile(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Return a smaller reversible JSON representation or leave full JSON alone."""
    if payload.get("ok") is not True or WIRE in payload:
        return None
    replay = payload.get(REPLAY)
    if type(replay) is not dict or type(replay.get("final_output")) is not dict:
        return None
    try:
        original = _json_bytes(payload)
        if len(original) > MAX_PROFILE_BYTES:
            return None
        final = replay["final_output"]
        if len(final) > MAX_PROFILE_KEYS:
            return None
        refs = sorted(
            key for key, value in final.items()
            if type(key) is str and key not in {WIRE, REPLAY} and key in payload
            and _json_bytes(value, sorted_keys=True)
            == _json_bytes(payload[key], sorted_keys=True)
        )
        if not refs:
            return None
        referenced = set(refs)
        remaining = {key: value for key, value in final.items() if key not in referenced}
        encoded = {
            **payload,
            REPLAY: None,
            WIRE: {
                "replay": {**replay, "final_output": remaining},
                "final_output_from_response": refs,
            },
        }
        if len(_json_bytes(encoded)) >= len(original):
            return None
        # Prove JSON-value equality (including numeric/boolean distinctions)
        # against the full response before sending any compact representation.
        if _json_bytes(restore_full_response(encoded), sorted_keys=True) != _json_bytes(
            payload, sorted_keys=True,
        ):
            return None
        return encoded
    except (ValueError, TypeError, OverflowError, RecursionError):
        return None


def apply_response_profile(response: Any, request: Request) -> Any:
    """Only transform a validated success on exact, single-header opt-in."""
    if not isinstance(request, Request) or not isinstance(response, BaseModel):
        return response
    if request.headers.getlist(HEADER) != [PROFILE]:
        return response
    try:
        payload = response.model_dump(mode="json", by_alias=True)
        encoded = encode_replay_profile(payload)
        if encoded is None:
            return response
        return JSONResponse(
            content=encoded,
            headers={HEADER: PROFILE, "Cache-Control": "no-store", "Vary": HEADER},
        )
    except (ValueError, TypeError, OverflowError, RecursionError):
        return response
