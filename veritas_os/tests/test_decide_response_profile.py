"""Counterexamples for the opt-in, lossless HTTP replay profile."""
from copy import deepcopy
import json

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict

from veritas_os.api.decide_response_profile import (
    HEADER,
    PROFILE,
    REPLAY,
    WIRE,
    apply_response_profile,
    encode_replay_profile,
    restore_full_response,
)


def _bytes(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode()


def _payload():
    extras = {"large": "監査証拠" * 2000, "flag": True}
    return {
        "ok": True,
        "request_id": "r-1",
        "decision_status": "allow",
        "requires_bind_before_execution": True,
        "actionability_status": "reviewable_only",
        "canonical_decision_artifact": {"id": "cda-1"},
        "canonical_replay_source_receipt": {"digest": "a" * 64},
        "trust_log": {"id": "log-1"},
        "extras": extras,
        "meta": {"late": True},
        REPLAY: {
            "stage_outputs": {"reason": {"original": True}},
            "final_output": {"extras": deepcopy(extras), "meta": {"late": False}},
        },
    }


def test_lossless_reduction_and_no_mutation():
    full = _payload()
    before = deepcopy(full)
    encoded = encode_replay_profile(full)
    assert encoded is not None
    assert full == before
    assert encoded[REPLAY] is None
    assert encoded[WIRE]["final_output_from_response"] == ["extras"]
    assert encoded[WIRE]["replay"]["final_output"]["meta"] == {"late": False}
    assert _bytes(restore_full_response(encoded)) == _bytes(before)
    assert len(_bytes(encoded)) < len(_bytes(before)) * 0.6
    for key in full.keys() - {REPLAY}:
        assert encoded[key] == full[key]


@pytest.mark.parametrize("left,right", [(True, 1), (1, 1.0), (-0.0, 0.0), (None, False)])
def test_json_type_or_value_difference_is_not_deduplicated(left, right):
    full = _payload()
    full["different"] = left
    full[REPLAY]["final_output"]["different"] = right
    encoded = encode_replay_profile(full)
    assert encoded is not None
    assert "different" not in encoded[WIRE]["final_output_from_response"]
    assert _bytes(restore_full_response(encoded)) == _bytes(full)


@pytest.mark.parametrize("change", ["no_replay", "bad_final", "no_match", "no_gain", "collision", "error", "oversized", "many_keys", "non_json"])
def test_fallback_preserves_full_payload(change):
    full = _payload()
    if change == "no_replay":
        full.pop(REPLAY)
    elif change == "bad_final":
        full[REPLAY]["final_output"] = []
    elif change == "no_match":
        full[REPLAY]["final_output"] = {"missing": 1}
    elif change == "no_gain":
        full[REPLAY]["final_output"] = {"ok": True}
    elif change == "collision":
        full[WIRE] = {"already": "present"}
    elif change == "error":
        full["ok"] = False
    elif change == "oversized":
        full["large"] = "x" * (4 * 1024 * 1024 + 1)
    elif change == "many_keys":
        full[REPLAY]["final_output"].update({str(i): i for i in range(257)})
    else:
        full["invalid"] = object()
    assert encode_replay_profile(full) is None


@pytest.mark.parametrize("change", ["missing", "duplicate", "self", "collision", "non_string", "not_sorted", "non_null", "extra_field", "empty", "missing_replay"])
def test_malformed_references_refused(change):
    encoded = encode_replay_profile(_payload())
    assert encoded is not None
    wire = encoded[WIRE]
    if change == "missing":
        wire["final_output_from_response"] = ["absent"]
    elif change == "duplicate":
        wire["final_output_from_response"] = ["extras", "extras"]
    elif change == "self":
        wire["final_output_from_response"] = [WIRE]
    elif change == "collision":
        wire["replay"]["final_output"]["extras"] = {}
    elif change == "non_string":
        wire["final_output_from_response"] = [1]
    elif change == "not_sorted":
        wire["final_output_from_response"] = ["request_id", "extras"]
    elif change == "non_null":
        encoded[REPLAY] = {}
    elif change == "extra_field":
        wire["unknown"] = True
    elif change == "empty":
        wire["final_output_from_response"] = []
    else:
        encoded.pop(REPLAY)
    with pytest.raises(ValueError):
        restore_full_response(encoded)


class _ValidatedModel(BaseModel):
    model_config = ConfigDict(extra="allow")
    ok: bool
    deterministic_replay: dict | None = None


def _client():
    app = FastAPI()

    @app.post("/decide", response_model=_ValidatedModel)
    def route(request: Request):
        response = _ValidatedModel.model_validate(_payload())
        return apply_response_profile(response, request)

    @app.post("/error")
    def error(request: Request):
        response = JSONResponse({"ok": False, "error": "halted"}, status_code=503)
        return apply_response_profile(response, request)

    return TestClient(app)


@pytest.mark.parametrize("headers", [[], [(HEADER, "full")], [(HEADER, PROFILE.upper())], [(HEADER, PROFILE), (HEADER, PROFILE)], [(HEADER, PROFILE + ", full")]])
def test_http_requires_exact_single_opt_in(headers):
    with _client() as client:
        response = client.post("/decide", headers=headers)
    assert response.status_code == 200
    assert HEADER not in response.headers
    assert WIRE not in response.json()
    assert _bytes(response.json()) == _bytes(_payload())


def test_http_negotiated_response_round_trips():
    with _client() as client:
        full = client.post("/decide")
        compact = client.post("/decide", headers={HEADER: PROFILE})
    assert full.status_code == compact.status_code == 200
    assert compact.headers[HEADER] == PROFILE
    assert compact.headers["cache-control"] == "no-store"
    assert compact.headers["vary"] == HEADER
    assert len(compact.content) < len(full.content)
    assert _bytes(restore_full_response(compact.json())) == _bytes(full.json())


def test_http_error_body_and_status_untouched():
    with _client() as client:
        response = client.post("/error", headers={HEADER: PROFILE})
    assert response.status_code == 503
    assert response.json() == {"ok": False, "error": "halted"}
    assert HEADER not in response.headers
