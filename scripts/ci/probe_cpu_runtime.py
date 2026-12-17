"""Network-isolated HTTP probes executed inside the real CPU API container."""
from __future__ import annotations

import json
import os
import sys
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def request(path, key=None, body=None):
    headers = {}
    if key is not None:
        headers["X-API-Key"] = key
    payload = None if body is None else json.dumps(body).encode()
    if payload is not None:
        headers["Content-Type"] = "application/json"
    req = Request("http://127.0.0.1:8000" + path, data=payload, headers=headers)
    try:
        with urlopen(req, timeout=20) as response:
            return response.status, json.load(response)
    except HTTPError as exc:
        return exc.code, json.load(exc)


def main():
    phase = sys.argv[1]
    key = os.environ["VERITAS_API_KEY"]
    if phase == "healthy":
        assert request("/livez") == (200, {"ok": True})
        assert request("/readyz") == (200, {"ok": True})
        status, public = request("/health")
        assert status == 200 and set(public) == {"ok", "status"}
        assert request("/v1/health/details")[0] == 401
        status, details = request("/v1/health/details", key)
        assert status == 200
        assert details["storage_backends"]["memory"] == "postgresql"
        assert details["storage_backends"]["trustlog"] == "postgresql"
        assert details["auth_store"]["effective_mode"] == "redis"
        assert details["auth_store"]["failure_mode"] == "closed"
        assert request("/v1/decide", body={"min_evidence": -1})[0] == 401
        assert request("/v1/decide", key, {"min_evidence": -1})[0] == 422
        assert request("/v1/trust/logs", key)[0] == 200
    elif phase == "postgres-down":
        assert request("/livez") == (200, {"ok": True})
        assert request("/readyz") == (503, {"ok": False})
        status, response = request("/v1/decide", key, {"query": "synthetic outage refusal"})
        assert status == 503
        assert response["decision_status"] == "rejected"
        assert response["failure_category"] == "postgresql_unavailable"
    elif phase == "redis-down":
        assert request("/livez") == (200, {"ok": True})
        assert request("/v1/trust/logs", key)[0] == 429
        assert request("/v1/decide", key, {"min_evidence": -1})[0] == 429
    else:
        raise ValueError("unknown CPU image probe phase")
    print(json.dumps({"phase": phase, "result": "PASS"}))


if __name__ == "__main__":
    main()
