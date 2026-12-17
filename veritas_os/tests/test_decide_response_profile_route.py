"""Exercise the actual decide handler with a controlled pipeline response."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest
from fastapi import Request
from fastapi.responses import JSONResponse

from veritas_os.api import routes_decide as rd
from veritas_os.api.decide_response_profile import (
    HEADER, PROFILE, REPLAY, WIRE, restore_full_response,
)
from veritas_os.api.schemas import DecideRequest, DecideResponse


def _request(opt_in):
    headers = [(HEADER.lower().encode(), PROFILE.encode())] if opt_in else []
    return Request({"type": "http", "method": "POST", "path": "/v1/decide",
                    "headers": headers, "state": {}})


@pytest.fixture
def controlled_route(monkeypatch):
    extras = {"large": "evidence" * 4000}
    payload = {
        "ok": True, "request_id": "controlled-profile",
        "extras": extras, "fuji": {"decision_status": "allow"},
        "requires_bind_before_execution": True,
        "canonical_decision_artifact": {"id": "controlled-cda"},
        "canonical_replay_source_receipt": {"digest": "a" * 64},
        REPLAY: {"final_output": {"extras": deepcopy(extras), "late": False}},
    }
    before = deepcopy(payload)
    events = []

    async def run_decide_pipeline(**_kwargs):
        return payload

    srv = SimpleNamespace(
        SystemHaltController=SimpleNamespace(status=lambda: {"halted": False}),
        get_decision_pipeline=lambda: SimpleNamespace(run_decide_pipeline=run_decide_pipeline),
        _publish_event=lambda *args: events.append(args),
    )
    monkeypatch.setattr(rd, "_get_server", lambda: srv)
    monkeypatch.setattr(rd.shared_halt, "enabled", lambda: False)
    monkeypatch.setattr(rd, "get_backend_info", lambda: {})
    monkeypatch.setattr(rd, "get_policy", lambda: {})
    monkeypatch.setattr(rd, "resolve_dynamic_steps", lambda _payload: None)
    monkeypatch.setattr(rd, "_coerce_decide_payload", lambda p, **_: p)
    monkeypatch.setattr(rd, "_attach_bind_operator_surface", lambda **_: None)
    monkeypatch.setattr(rd, "_run_wat_shadow_observer", lambda **_: None)
    monkeypatch.setattr(rd, "record_decide", lambda **_: None)
    monkeypatch.setattr(rd, "set_telos_score", lambda **_: None)
    monkeypatch.setattr(rd._svc, "apply_compliance_stop", lambda p, _: (p, None))
    return payload, before, srv, events


@pytest.mark.asyncio
async def test_real_handler_preserves_full_validated_response(controlled_route):
    payload, before, _, events = controlled_route
    request = DecideRequest(query="controlled", context={})
    full = await rd.decide(request, _request(False))
    assert isinstance(full, DecideResponse)
    expected = full.model_dump(mode="json", by_alias=True)
    compact = await rd.decide(request, _request(True))
    assert isinstance(compact, JSONResponse)
    assert compact.status_code == 200 and compact.headers[HEADER] == PROFILE
    body = json.loads(compact.body)
    assert body[WIRE]["final_output_from_response"] == ["extras"]
    assert restore_full_response(body) == expected
    assert payload == before
    assert events


@pytest.mark.asyncio
async def test_real_handler_halt_stays_503(controlled_route):
    _, _, srv, _ = controlled_route
    srv.SystemHaltController.status = lambda: {"halted": True}
    result = await rd.decide(DecideRequest(query="controlled"), _request(True))
    assert result.status_code == 503
    assert HEADER not in result.headers
    assert json.loads(result.body)["decision_status"] == "rejected"


@pytest.mark.asyncio
async def test_real_handler_compliance_stop_stays_unmodified(controlled_route, monkeypatch):
    response = JSONResponse({"ok": False, "status": "COMPLIANCE_STOP"}, status_code=200)
    monkeypatch.setattr(rd._svc, "apply_compliance_stop", lambda p, _: (p, response))
    result = await rd.decide(DecideRequest(query="controlled"), _request(True))
    assert result is response


@pytest.mark.asyncio
async def test_real_handler_validation_fallback_stays_unmodified(controlled_route, monkeypatch):
    response = JSONResponse({"ok": False, "warn": "response_model_validation_failed"})
    monkeypatch.setattr(rd._svc, "validate_and_respond", lambda *args, **kwargs: response)
    result = await rd.decide(DecideRequest(query="controlled"), _request(True))
    assert result is response
