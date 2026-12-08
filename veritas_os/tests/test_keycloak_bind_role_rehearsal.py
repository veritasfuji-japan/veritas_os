"""Opt-in integration proof against an isolated, disposable Keycloak server."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime
import json
from multiprocessing import get_all_start_methods, get_context
import os
from pathlib import Path
from secrets import token_urlsafe
import signal
import subprocess
import sys
from time import time_ns
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio

from veritas_os.policy import sandbox_bind_execution as execution
from veritas_os.policy import sandbox_reconciliation as reconciliation
from veritas_os.policy.bind_effect_reconciliation import (
    BindEffectStateError,
    PostgresAtomicEffectStateStore,
)
from veritas_os.policy.keycloak_dispatch_reservation import (
    get_keycloak_dispatch_intent,
    reserve_and_commit_keycloak_dispatch,
    reserve_keycloak_dispatch,
)
from veritas_os.policy.keycloak_reconciliation import (
    AUDIT_PAGE_LIMIT,
    confirm_keycloak_reconciliation,
    keycloak_reconciliation_policy_digest,
    read_verified_keycloak_confirmation,
)
from veritas_os.policy.keycloak_reconciliation_observation import (
    KeycloakReconciliationObservation,
    archive_keycloak_reconciliation_observation,
    get_keycloak_reconciliation_observation,
)
from veritas_os.policy.keycloak_receipt_outcome import (
    KeycloakReceiptError,
    publish_keycloak_receipts,
    read_verified_keycloak_receipts,
)
from veritas_os.policy.keycloak_role_grant_binding import (
    ACTION,
    KeycloakRoleGrantTarget,
    build_keycloak_role_grant_binding,
    verify_keycloak_role_grant_binding,
)
from veritas_os.policy.live_adapter_bind_authorization_consumption_store import (
    PostgresAtomicAuthorizationConsumptionStore,
    build_authorization_consumption_record,
)
from veritas_os.policy.native_bind_authorization import _verified_source
from veritas_os.policy.sandbox_event_store import parse_event, validate_uuid
from veritas_os.policy.sandbox_https_transport import SandboxHTTPSTransport
from veritas_os.policy.trusted_https_reconciliation import ApprovedReconciliationVerifier
from veritas_os.security.hash import sha256_of_canonical_json
from veritas_os.storage.db import close_pool
from veritas_os.tests.test_native_bind_authorization_consumption import _Revocation
from veritas_os.tests.test_saas_role_grant_bind_rehearsal import (
    READER_TOKEN, WRITER_TOKEN, WriterProvider,
)
from veritas_os.tests.test_sandbox_action_binding import contract
from veritas_os.tests.test_sandbox_action_binding_integration import issue_for_action, issue_for_payload
from veritas_os.tests.test_sandbox_pre_effect import _args, consume_fixture_authorization
from veritas_os.tests.test_sandbox_reconciliation import ReaderProvider

pytestmark = [
    pytest.mark.slow,
    pytest.mark.skipif(os.getenv("VERITAS_KEYCLOAK_REHEARSAL") != "1",
                       reason="requires a disposable local Keycloak server"),
]

ORIGIN = "http://127.0.0.1:18080"
ROLE = "report-viewer"
STAGING_SCENARIOS = (
    "restore_then_resume_staging",
    "restore_then_resume_staging_clean_restart",
    "restore_then_resume_staging_kill_restart",
)


# One changed input per case; expected codes come from the actual verifier.
NEGATIVE_GRANT_CASES = {
    "missing_authority": ("P02", "LABA_AUTHORITY_VERIFICATION_FAILED"),
    "missing_human": ("P03", "LABA_HUMAN_APPROVAL_REQUIRED"),
    "expired_authorization": ("P04", "SPE_AUTHORIZATION_OUTSIDE_TIME_WINDOW"),
    "substituted_role": ("P06", "KGR_REFERENCE_MISMATCH"),
    "current_risk_denial": ("P15", "PRRR_RISK_NOT_ACCEPTABLE"),
    "changed_gate_context": ("P16", "NABC_CURRENT_CONTEXT_MISMATCH"),
    "tampered_signature": ("P17", "LABA_SIGNATURE_INVALID"),
    "untrusted_issuer_key": ("P18", "LABA_SIGNATURE_INVALID"),
}


def expect(response: httpx.Response, status: int) -> httpx.Response:
    assert response.status_code == status
    return response


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def keycloak(request):
    """Isolate each run in a fresh realm with separate writer and reader principals."""
    realm = f"veritas-rehearsal-{uuid4().hex}"
    realm_id = str(uuid4())
    resource = f"/admin/realms/{realm}"
    with httpx.Client(base_url=ORIGIN, trust_env=False, timeout=10) as client:
        def bootstrap_headers() -> dict[str, str]:
            token = expect(client.post("/realms/master/protocol/openid-connect/token", data={
                "client_id": "admin-cli",
                "grant_type": "password",
                "username": os.environ["KC_BOOTSTRAP_ADMIN_USERNAME"],
                "password": os.environ["KC_BOOTSTRAP_ADMIN_PASSWORD"],
            }), 200).json()["access_token"]
            return bearer(token)

        auth = bootstrap_headers()
        expect(client.post("/admin/realms", headers=auth, json={
            "id": realm_id, "realm": realm, "enabled": True,
        }), 201)
        try:
            def create(path, body):
                response = expect(client.post(resource + path, headers=auth, json=body), 201)
                return response.headers["Location"].rsplit("/", 1)[1]

            application = create("/clients", {"clientId": "reports", "enabled": True})
            target = create("/users", {"username": "fixture-user", "enabled": True})
            create(f"/clients/{application}/roles", {"name": ROLE})
            role = expect(client.get(
                f"{resource}/clients/{application}/roles/{ROLE}", headers=auth,
            ), 200).json()
            managers = expect(client.get(
                f"{resource}/clients", params={"clientId": "realm-management"}, headers=auth,
            ), 200).json()
            assert len(managers) == 1
            management = managers[0]["id"]
            scopes = expect(client.get(f"{resource}/client-scopes", headers=auth), 200).json()
            admin_scope = next(scope["id"] for scope in scopes if scope["name"] == "kc-admin-api")

            def principal(name, *permissions):
                secret = token_urlsafe(32)
                app = create("/clients", {
                    "clientId": name, "enabled": True, "publicClient": False,
                    "secret": secret, "serviceAccountsEnabled": True, "fullScopeAllowed": False,
                    "standardFlowEnabled": False, "directAccessGrantsEnabled": False,
                })
                expect(client.put(
                    f"{resource}/clients/{app}/default-client-scopes/{admin_scope}",
                    headers=auth,
                ), 204)
                service_user = expect(client.get(
                    f"{resource}/clients/{app}/service-account-user", headers=auth,
                ), 200).json()["id"]
                roles = [
                    expect(client.get(
                        f"{resource}/clients/{management}/roles/{label}", headers=auth,
                    ), 200).json()
                    for label in permissions
                ]
                expect(client.post(
                    f"{resource}/users/{service_user}/role-mappings/clients/{management}",
                    headers=auth, json=roles,
                ), 204)
                expect(client.post(
                    f"{resource}/clients/{app}/scope-mappings/clients/{management}",
                    headers=auth, json=roles,
                ), 204)
                token = expect(client.post(
                    f"/realms/{realm}/protocol/openid-connect/token",
                    data={"grant_type": "client_credentials", "client_id": name,
                          "client_secret": secret},
                ), 200).json()["access_token"]

                return token, service_user, app

            writer, writer_user, writer_client = principal(
                "bind-writer", "manage-users", "view-clients"
            )
            reader, _, reader_client = principal(
                "bind-reader", "view-users", "view-clients"
            )
            assert writer != reader
            fixture = {
                "realm": realm,
                "realm_id": realm_id,
                "user": target,
                "client": application,
                "role": {"id": role["id"], "name": ROLE},
                "writer": writer,
                "reader": reader,
                "writer_user": writer_user,
                "writer_client": writer_client,
                "reader_client": reader_client,
            }
            if getattr(request, "param", False):
                audit_reader, _, audit_reader_client = principal(
                    "bind-audit-reader", "view-events"
                )
                expect(
                    client.put(
                        f"{resource}/events/config",
                        headers=auth,
                        json={
                            "adminEventsEnabled": True,
                            "adminEventsDetailsEnabled": True,
                        },
                    ),
                    204,
                )
                fixture.update(
                    audit_reader=audit_reader, audit_reader_client=audit_reader_client
                )
                if request.node.callspec.params.get("scenario") in {
                    "restore_then_resume", "restore_then_resume_worker",
                    *STAGING_SCENARIOS,
                }:
                    resume_role = "report-editor"
                    create(f"/clients/{application}/roles", {"name": resume_role})
                    role_data = expect(client.get(
                        f"{resource}/clients/{application}/roles/{resume_role}", headers=auth,
                    ), 200).json()
                    fixture["resume_role"] = {"id": role_data["id"], "name": resume_role}
            yield fixture
        finally:
            # Long restore rehearsals can outlive the setup admin token.
            expect(client.delete(resource, headers=bootstrap_headers()), 204)


class KeycloakPostTimeout(httpx.AsyncHTTPTransport):
    """Inject a client-side timeout before forwarding or after Keycloak commits."""

    def __init__(self, *, forward: bool) -> None:
        super().__init__(trust_env=False, retries=0)
        self.forward = forward
        self.post_attempts = 0
        self.upstream_status = None
        self.role_reads = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            self.role_reads += 1
            return await super().handle_async_request(request)

        assert request.method == "POST"
        self.post_attempts += 1
        if self.forward:
            response = await super().handle_async_request(request)
            try:
                self.upstream_status = response.status_code
                expect(response, 204)
            finally:
                await response.aclose()
        raise httpx.ReadTimeout("Injected Keycloak response timeout", request=request)


class KeycloakBridge:
    """Translate only the exact test command and look up actual Keycloak state.

    The operation envelope is generated here for the Sandbox test protocol.
    Its association with the write is scoped to this run's fresh, isolated realm.
    """

    def __init__(self, client, fixture, event):
        self.client = client
        self.fixture = fixture
        self.event = event
        self.connections = 0
        self.writes = 0
        self.post_status = None
        self.reads = 0
        self.lookup_available = True
        self.request_key = None
        self.write_started_ms = None
        self.audit_path = f"users/{fixture['user']}/role-mappings/clients/{fixture['client']}"
        self.path = f"/admin/realms/{fixture['realm']}/{self.audit_path}"

    async def mappings(self):
        result = expect(await self.client.get(
            self.path, headers=bearer(self.fixture["reader"]),
        ), 200)
        return [{key: role[key] for key in ("id", "name")} for role in result.json()]

    def grant_payload(self):
        role = self.fixture["role"]
        if "audit_reader" in self.fixture:
            role = {**role, "description": f"veritas-rehearsal:{self.event['event_id']}"}
        return [role]

    async def audit_events(self, *, require_available=False):
        response = await self.client.get(
            f"/admin/realms/{self.fixture['realm']}/admin-events",
            headers=bearer(self.fixture["audit_reader"]),
            params={"resourcePath": self.audit_path, "max": AUDIT_PAGE_LIMIT},
        )
        if require_available:
            expect(response, 200)
        if response.status_code != 200:
            return []
        return response.json()

    def audited_operation(self, events, *, role_payload=None) -> str | None:
        if (
            self.write_started_ms is None
            or not isinstance(events, list)
            or len(events) >= AUDIT_PAGE_LIMIT
        ):
            return None
        payload = self.grant_payload() if role_payload is None else role_payload
        expected_roles = [{**payload[0], "composite": False}]
        matches = []
        for event in events:
            try:
                actor = event["authDetails"]
                roles = json.loads(event["representation"])
                if (
                    event["realmId"] == self.fixture["realm_id"]
                    and actor["realmId"] == self.fixture["realm_id"]
                    and actor["userId"] == self.fixture["writer_user"]
                    and actor["clientId"] == self.fixture["writer_client"]
                    and event["operationType"] == "CREATE"
                    and event["resourceType"] == "CLIENT_ROLE_MAPPING"
                    and event["resourcePath"] == self.audit_path
                    and self.write_started_ms <= event["time"] <= time_ns() // 1_000_000
                    and not event.get("error")
                    and roles == expected_roles
                ):
                    matches.append(validate_uuid(event["id"]))
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
        return matches[0] if len(matches) == 1 else None

    async def respond(self, wire):
        headers, _, body = wire.partition(b"\r\n\r\n")
        start, *fields = headers.split(b"\r\n")
        method, path, _ = start.split()
        values = dict(field.split(b": ", 1) for field in fields)
        if method == b"POST":
            assert path == b"/v1/events"
            assert values[b"Authorization"] == b"Bearer " + WRITER_TOKEN
            assert parse_event(body).model_dump() == self.event
            self.writes += 1
            self.request_key = values[b"Idempotency-Key"].decode()
            self.write_started_ms = time_ns() // 1_000_000
            try:
                response = await self.client.post(
                    self.path,
                    headers=bearer(self.fixture["writer"]),
                    json=self.grant_payload(),
                )
            except httpx.TimeoutException:
                return b""
            expect(response, 204)
            self.post_status = response.status_code
            # Keycloak completed the write. Lose the response at the Sandbox boundary.
            return b""
        assert method == b"GET"
        assert values[b"Authorization"] == b"Bearer " + READER_TOKEN
        assert not body and self.request_key is not None
        assert path == f"/v1/operations?idempotency_key={self.request_key}".encode()
        self.reads += 1
        if not self.lookup_available:
            return b"HTTP/1.1 503 Unavailable\r\nContent-Length: 0\r\n\r\n"
        mappings = await self.mappings()
        operation_id = self.event["event_id"] if self.post_status == 204 else None
        if "audit_reader" in self.fixture:
            operation_id = self.audited_operation(await self.audit_events())
        if operation_id is None or self.fixture["role"] not in mappings:
            return b"HTTP/1.1 404 Missing\r\nContent-Length: 0\r\n\r\n"
        payload = json.dumps({
            "operation_id": operation_id,
            "event_id": self.event["event_id"],
            "idempotency_key": self.request_key,
            "payload_digest": sha256_of_canonical_json(self.event),
            "state": "PERSISTED",
        }).encode()
        return (b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                + f"Content-Length: {len(payload)}\r\n\r\n".encode() + payload)

    async def connect(self, host, port, **_options):
        assert (host, port) == ("sandbox.example.invalid", 443)
        self.connections += 1
        reader = asyncio.StreamReader()
        bridge = self

        class Connection:
            def __init__(self):
                self.transport = self
                self.wire = None

            def write(self, wire):
                assert self.wire is None
                self.wire = wire

            async def drain(self):
                reader.feed_data(await bridge.respond(self.wire))
                reader.feed_eof()

            def abort(self):
                self.wire = None

        return reader, Connection()


@pytest.fixture
def keycloak_grant(keycloak, tmp_path):
    command = {
        "realm": keycloak["realm"], "user": keycloak["user"],
        "client": keycloak["client"], "role": keycloak["role"]["id"],
    }
    event = {
        "event_id": str(uuid4()),
        "message": json.dumps(command, sort_keys=True, separators=(",", ":")),
    }
    prepared = consume_fixture_authorization(*issue_for_payload(tmp_path, event))
    return command, event, prepared


async def reconcile_grant(artifact, args, event, clock):
    options = args.copy()
    historical = options.pop("governance_inputs")
    options.pop("load_current_inputs")
    reader = reconciliation.SandboxReaderPolicy(
        "keycloak-rehearsal-reader", "reader-v1", "synthetic", "sandbox",
    )
    verifier = ApprovedReconciliationVerifier(
        reconciliation.VERIFIER_ID,
        reconciliation.sandbox_reconciliation_policy_hash(options["deployment"], reader),
    )
    return await reconciliation.reconcile_sandbox_effect(
        artifact, json.dumps(event), historical_governance_inputs=historical,
        reader_policy=reader,
        verifier_policy=reconciliation.ReconciliationVerifierPolicy((verifier,)),
        provider=ReaderProvider(clock), **options,
    )


@pytest.mark.asyncio
async def test_keycloak_grant_reconciles_after_lost_response(keycloak, keycloak_grant, monkeypatch):
    command, event, prepared = keycloak_grant
    async with httpx.AsyncClient(base_url=ORIGIN, trust_env=False, timeout=3) as client:
        bridge = KeycloakBridge(client, keycloak, event)
        assert await bridge.mappings() == []
        # Exercise Keycloak's write authorization with the read-only principal.
        # An empty mapping list tests authorization without granting any role.
        expect(await client.post(
            bridge.path, headers=bearer(keycloak["reader"]), json=[],
        ), 403)
        monkeypatch.setattr(asyncio, "open_connection", bridge.connect)

        async def execute(artifact, args, request):
            transport = SandboxHTTPSTransport(endpoint_url=args["deployment"].endpoint_url)
            return await execution.execute_sandbox_bind(
                artifact, json.dumps(request), provider=WriterProvider(prepared, args),
                transport=transport, **args,
            )

        for field in command:
            artifact, args = await _args(prepared)
            changed = {**command, field: str(uuid4())}
            request = {**event, "message": json.dumps(changed, sort_keys=True,
                                                     separators=(",", ":"))}
            with pytest.raises(execution.SandboxBindExecutionError):
                await execute(artifact, args, request)

        artifact, args = await _args(prepared)
        current = prepared[3]
        revoked = replace(current.governance, authority_revocation_checker=_Revocation(
            current.governance, "revoked",
        ))
        args["load_current_inputs"] = lambda _now: replace(current, governance=revoked)
        with pytest.raises(execution.SandboxBindExecutionError):
            await execute(artifact, args, event)
        assert bridge.connections == bridge.writes == 0
        assert await bridge.mappings() == []

        artifact, args = await _args(prepared)
        observation = await execute(artifact, args, event)
        assert observation.reason_code == "TRANSPORT_FAILED_OR_UNKNOWN"
        assert bridge.writes == 1 and bridge.post_status == 204
        row = await args["effect_store"].get(observation.attempt_id)
        assert row.state == execution.EffectExecutionState.EFFECT_UNKNOWN
        with pytest.raises(execution.SandboxBindExecutionError):
            await execute(artifact, args, event)
        assert bridge.connections == bridge.writes == 1

        bridge.lookup_available = False
        unavailable = await reconcile_grant(artifact, args, event, prepared[4])
        assert unavailable.record == row and unavailable.evidence is None
        assert bridge.writes == 1

        bridge.lookup_available = True
        result = await reconcile_grant(artifact, args, event, prepared[4])
        assert result.record.state == execution.EffectExecutionState.CONFIRMED_EFFECT
        assert result.evidence is not None
        assert bridge.writes == 1 and bridge.reads == 2
        assert await bridge.mappings() == [keycloak["role"]]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "forward", [False, True], ids=["request-not-forwarded", "response-lost-after-commit"],
)
async def test_keycloak_post_timeout_keeps_effect_unknown(
    keycloak, keycloak_grant, monkeypatch, forward,
):
    _, event, prepared = keycloak_grant
    artifact, args = await _args(prepared)
    store = args["effect_store"]
    transport = SandboxHTTPSTransport(endpoint_url=args["deployment"].endpoint_url)
    upstream = KeycloakPostTimeout(forward=forward)
    async with httpx.AsyncClient(
        base_url=ORIGIN, transport=upstream, trust_env=False, timeout=3,
    ) as client:
        bridge = KeycloakBridge(client, keycloak, event)
        assert await bridge.mappings() == []
        monkeypatch.setattr(asyncio, "open_connection", bridge.connect)
        payload = json.dumps(event)
        provider = WriterProvider(prepared, args)
        observed = await execution.execute_sandbox_bind(
            artifact, payload, provider=provider, transport=transport, **args,
        )
        assert observed.reason_code == "TRANSPORT_FAILED_OR_UNKNOWN"
        assert bridge.post_status is None
        assert upstream.upstream_status == (204 if forward else None)
        row = await store.get(observed.attempt_id)
        assert row.state == execution.EffectExecutionState.EFFECT_UNKNOWN

        result = await reconcile_grant(artifact, args, event, prepared[4])
        assert bridge.reads == 1 and upstream.role_reads == 2
        assert result.record == row and result.evidence is None
        assert await store.get(observed.attempt_id) == row
        with pytest.raises(BindEffectStateError, match="BES_ARCHIVE_MISSING_OR_MISMATCHED"):
            await store.get_reconciliation(observed.attempt_id)
        assert await bridge.mappings() == ([keycloak["role"]] if forward else [])

        with pytest.raises(execution.SandboxBindExecutionError):
            await execution.execute_sandbox_bind(
                artifact, payload, provider=provider, transport=transport, **args,
            )
        assert bridge.connections == 2
        assert bridge.writes == upstream.post_attempts == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("keycloak", [True], indirect=True, ids=["admin-audit-enabled"])
@pytest.mark.parametrize(
    "role_revoked", [False, True], ids=["role-still-present", "role-revoked-before-lookup"],
)
async def test_keycloak_post_timeout_reconciliation_checks_current_role(
    keycloak, keycloak_grant, monkeypatch, role_revoked,
):
    _, event, prepared = keycloak_grant
    artifact, args = await _args(prepared)
    store = args["effect_store"]
    transport = SandboxHTTPSTransport(endpoint_url=args["deployment"].endpoint_url)
    provider = WriterProvider(prepared, args)
    payload = json.dumps(event)
    upstream = KeycloakPostTimeout(forward=True)
    async with (
        httpx.AsyncClient(base_url=ORIGIN, trust_env=False, timeout=3) as permissions_client,
        httpx.AsyncClient(base_url=ORIGIN, transport=upstream, trust_env=False, timeout=3) as client,
    ):
        bridge = KeycloakBridge(client, keycloak, event)
        expect(await permissions_client.post(
            bridge.path, headers=bearer(keycloak["audit_reader"]), json=[],
        ), 403)
        assert await bridge.mappings() == []
        assert await bridge.audit_events() == []
        monkeypatch.setattr(asyncio, "open_connection", bridge.connect)
        observed = await execution.execute_sandbox_bind(
            artifact, payload, provider=provider, transport=transport, **args,
        )
        assert observed.reason_code == "TRANSPORT_FAILED_OR_UNKNOWN"
        assert bridge.post_status is None and upstream.upstream_status == 204
        row = await store.get(observed.attempt_id)
        assert row.state == execution.EffectExecutionState.EFFECT_UNKNOWN
        assert await bridge.mappings() == [keycloak["role"]]

        events = await bridge.audit_events()
        assert len(events) == 1
        record = events[0]
        assert bridge.audited_operation(events) == record["id"]
        role = json.loads(record["representation"])[0]
        unrelated = [
            {**record, "representation": json.dumps([{**role, "description": str(uuid4())}])},
            {**record, "representation": json.dumps([{**role, "id": str(uuid4())}])},
            {**record, "authDetails": {**record["authDetails"], "userId": str(uuid4())}},
            {**record, "resourcePath": f"users/{uuid4()}/role-mappings"},
            {**record, "time": bridge.write_started_ms - 1},
            {**record, "error": "synthetic-failure"},
        ]
        for wrong_event in unrelated:
            assert bridge.audited_operation([wrong_event]) is None

        for inconclusive in (
            [],
            [unrelated[0]],
            [record, {**record, "id": str(uuid4())}],
        ):

            async def audit_response(events=inconclusive):
                return events

            with monkeypatch.context() as patch:
                patch.setattr(bridge, "audit_events", audit_response)
                unresolved = await reconcile_grant(artifact, args, event, prepared[4])
                assert unresolved.record == row and unresolved.evidence is None
                assert await store.get(observed.attempt_id) == row

        if role_revoked:
            expect(await permissions_client.request(
                "DELETE", bridge.path, headers=bearer(keycloak["writer"]), json=[keycloak["role"]],
            ), 204)
            assert await bridge.mappings() == []
            # The original success event still qualifies after the direct role is removed.
            events = await bridge.audit_events(require_available=True)
            assert bridge.audited_operation(events) == record["id"]
            assert any(event["operationType"] == "DELETE" for event in events)

        result = await reconcile_grant(artifact, args, event, prepared[4])
        if role_revoked:
            assert result.record == row and result.evidence is None
            assert await store.get(observed.attempt_id) == row
            with pytest.raises(BindEffectStateError, match="BES_ARCHIVE_MISSING_OR_MISMATCHED"):
                await store.get_reconciliation(observed.attempt_id)
        else:
            assert result.record.state == execution.EffectExecutionState.CONFIRMED_EFFECT
            assert result.evidence.evidence.external_operation_reference == record["id"]
        with pytest.raises(execution.SandboxBindExecutionError):
            await execution.execute_sandbox_bind(
                artifact, payload, provider=provider, transport=transport, **args,
            )
        assert bridge.writes == upstream.post_attempts == 1


def _issue_durable_grant(directory, target, event_id, deployment_policy_digest):
    request = {
        "target": target,
        "event_id": event_id,
        "attempt_id": str(uuid4()),
        "deployment_policy_digest": deployment_policy_digest,
    }
    binding = build_keycloak_role_grant_binding(**request)
    authorization, inputs = issue_for_action(
        directory,
        {
            "intended_action": ACTION,
            "target_system": "synthetic-keycloak",
            "target_resource": binding.endpoint_url,
            "evidence_refs": [binding.reference],
        },
        replace(contract(), id=ACTION, action_class=ACTION),
        endpoint_overrides={
            "endpoint_host": "keycloak.example.invalid", "endpoint_path_prefix": "/admin",
        },
        credential_overrides={},
    )
    _, _, context = _verified_source(
        authorization.source_runtime_risk_packet, inputs["source_inputs"], inputs["governance_inputs"],
    )
    consumption = build_authorization_consumption_record(
        live_adapter_bind_authorization_id=authorization.authorization_id,
        live_adapter_bind_authorization_hash=authorization.authorization_hash,
        idempotency_key=authorization.idempotency_key,
        bind_context_hash=authorization.bind_context_hash,
        execution_intent_id=authorization.execution_intent_id,
        execution_intent_hash=authorization.execution_intent_hash,
        endpoint_identity_binding_digest=context.endpoint_identity_binding_digest,
        credential_reference_digest=context.credential_reference_digest,
        credential_scope_binding_digest=context.credential_scope_binding_digest,
        consumed_at=authorization.valid_from,
    )
    return request | inputs | {"authorization": authorization, "consumption": consumption}


async def _dispatch_for_process_crash(attempts, writer_token, send, ready):
    consumptions = PostgresAtomicAuthorizationConsumptionStore()
    for attempt in attempts:
        assert await consumptions.consume_once(attempt["consumption"])
    # The crash fixture must obey the production ordering boundary before
    # sending a POST. A reservation alone does not authorize dispatch.
    reserve = reserve_and_commit_keycloak_dispatch if send else reserve_keycloak_dispatch
    results = await asyncio.gather(*(reserve(**attempt) for attempt in attempts))
    winner, = (record for record in results if record is not None)
    assert winner.state == execution.EffectExecutionState.EFFECT_UNKNOWN

    if send:
        original = attempts[results.index(winner)]
        binding = build_keycloak_role_grant_binding(**{
            field: original[field]
            for field in ("target", "event_id", "attempt_id", "deployment_policy_digest")
        })
        # Map the signed HTTPS identity to the disposable loopback server.
        transport = KeycloakPostTimeout(forward=True)
        async with httpx.AsyncClient(
            base_url=ORIGIN, transport=transport, trust_env=False,
            follow_redirects=False, timeout=3,
        ) as writer:
            with pytest.raises(httpx.ReadTimeout):
                await writer.post(
                    binding.endpoint_url.removeprefix(original["target"].origin),
                    headers={**bearer(writer_token), "Content-Type": "application/json"},
                    content=binding.body,
                )
        assert transport.post_attempts == 1 and transport.upstream_status == 204

    # Publish the crash checkpoint only after the reservation commit and, when
    # requested, after Keycloak has accepted the POST and its response was lost.
    ready.send_bytes(json.dumps([winner.operation_id, winner.record_hash]).encode("ascii"))
    await asyncio.Event().wait()


def _dispatch_crash_worker(attempts, writer_token, send, ready):
    asyncio.run(_dispatch_for_process_crash(attempts, writer_token, send, ready))


def _kill_dispatch_worker(attempts, writer_token, send):
    context = get_context("fork")
    checkpoint, ready = context.Pipe(duplex=False)
    with checkpoint, ready:
        worker = context.Process(
            target=_dispatch_crash_worker, args=(attempts, writer_token, send, ready),
        )
        worker.start()
        ready.close()
        try:
            assert checkpoint.poll(60), "sender did not reach the crash checkpoint"
            operation_id, record_hash = json.loads(checkpoint.recv_bytes(256))
            assert worker.is_alive()
        finally:
            if worker.is_alive():
                worker.kill()
            worker.join(timeout=10)
            assert worker.exitcode is not None, "sender did not exit after SIGKILL"
            exit_code = worker.exitcode
            worker.close()
    assert exit_code == -signal.SIGKILL
    return operation_id, record_hash


async def _check_dispatch_claims_after_crash(attempts, operation_id, record_hash):
    try:
        store = PostgresAtomicEffectStateStore()
        row = await store.get(operation_id)
        assert row is not None and row.state == execution.EffectExecutionState.EFFECT_UNKNOWN
        assert row.record_hash == record_hash
        for attempt in attempts:
            assert await reserve_keycloak_dispatch(**attempt) is None
        assert await store.get(operation_id) == row
        return row
    finally:
        await close_pool()


async def _read_durable_grant(
    operation_id, record_hash, keycloak, *, lab_deployment=None, close_owned_pool=True
):
    """Recover with read credentials; caller-owned pools stay open."""
    try:
        store = PostgresAtomicEffectStateStore()
        row = await store.get(operation_id)
        assert row is not None and row.state == execution.EffectExecutionState.EFFECT_UNKNOWN
        assert row.record_hash == record_hash
        recovered = await get_keycloak_dispatch_intent(operation_id)
        assert recovered is not None
        binding = verify_keycloak_role_grant_binding(
            target=recovered.target,
            event_id=recovered.event_id,
            attempt_id=recovered.attempt_id,
            deployment_policy_digest=recovered.deployment_policy_digest,
            approved_reference=recovered.approved_reference,
        )

        recovery_methods = []

        async def require_read(request: httpx.Request) -> None:
            recovery_methods.append(request.method)
            assert request.method == "GET"

        async with httpx.AsyncClient(
            base_url=ORIGIN, trust_env=False, timeout=3, event_hooks={"request": [require_read]},
        ) as reader:
            bridge = KeycloakBridge(reader, keycloak, None)
            assert binding.endpoint_url == recovered.target.origin + bridge.path
            bridge.write_started_ms = int(datetime.fromisoformat(row.updated_at).timestamp() * 1000)
            events = await bridge.audit_events(require_available=True)
            assert isinstance(events, list) and len(events) < AUDIT_PAGE_LIMIT
            audit_id = bridge.audited_operation(events, role_payload=json.loads(binding.body))
            mappings = await bridge.mappings()
            observed_at = datetime.now(UTC)

        grant_events = [
            event for event in events
            if event.get("resourcePath") == bridge.audit_path and event.get("operationType") == "CREATE"
        ]
        observation = None
        role = {"id": recovered.target.role_id, "name": recovered.target.role_name}
        if audit_id is not None and role in mappings:
            event, = (event for event in grant_events if event.get("id") == audit_id)
            observation = KeycloakReconciliationObservation(
                reservation_record_hash=record_hash,
                approved_reference=recovered.approved_reference,
                attempt_id=recovered.attempt_id,
                audit_event_id=audit_id,
                audit_event_digest=sha256_of_canonical_json(event),
                direct_mapping_digest=sha256_of_canonical_json(role),
                mapping_observed_at=observed_at,
            )
            stale = observation.model_copy(update={"reservation_record_hash": "0" * 64})
            assert not await archive_keycloak_reconciliation_observation(operation_id, stale)
            results = await asyncio.gather(*(
                archive_keycloak_reconciliation_observation(operation_id, observation)
                for _ in range(2)
            ))
            assert sorted(results) == [False, True]

        assert await store.get(operation_id) == row
        async with httpx.AsyncClient(
            base_url=ORIGIN, trust_env=False, timeout=3, event_hooks={"request": [require_read]},
        ) as verifier_client:
            verifier = KeycloakBridge(verifier_client, keycloak, None)

            async def read_events(intent):
                assert intent.endpoint_url == recovered.target.origin + verifier.path
                return await verifier.audit_events(require_available=True)

            async def read_mappings(intent):
                assert intent.endpoint_url == recovered.target.origin + verifier.path
                return await verifier.mappings()

            async def missing_mappings(_intent):
                return []

            verifier_inputs = {
                "writer_user": keycloak["writer_user"],
                "writer_client": keycloak["writer_client"],
                "read_admin_events": read_events,
                "lab_deployment": lab_deployment,
            }
            assert await confirm_keycloak_reconciliation(
                operation_id, **verifier_inputs, read_direct_mappings=missing_mappings,
            ) is None
            assert await store.get(operation_id) == row
            confirmed = await confirm_keycloak_reconciliation(
                operation_id, **verifier_inputs, read_direct_mappings=read_mappings,
            )
            assert await confirm_keycloak_reconciliation(
                operation_id, **verifier_inputs, read_direct_mappings=read_mappings,
            ) is None

        return {
            "attempt_id": recovered.attempt_id,
            "grant_events": len(grant_events),
            "recovery_post_requests": recovery_methods.count("POST"),
            "audit_id": audit_id,
            "mappings": mappings,
            "archive": observation.model_dump(mode="json") if observation is not None else None,
            "confirmation_hash": confirmed.reconciliation_evidence_hash if confirmed else None,
        }
    finally:
        if close_owned_pool:
            await close_pool()


async def _read_observation_after_recovery(operation_id):
    try:
        return (
            await get_keycloak_reconciliation_observation(operation_id),
            await PostgresAtomicEffectStateStore().get(operation_id),
            await read_verified_keycloak_confirmation(operation_id),
        )
    finally:
        await close_pool()


async def _reject_corrupted_confirmation_lineage(record, observation):
    from psycopg.types.json import Jsonb

    from veritas_os.storage.db import get_pool

    stored = observation.model_dump(mode="json")
    mutations = (
        None,
        Jsonb({**stored, "attempt_id": str(uuid4())}),
        Jsonb({**stored, "audit_event_digest": "0" * 64}),
    )
    pool = await get_pool()

    async def replace_observation(value):
        async with pool.connection() as conn:
            await conn.execute(
                "UPDATE bind_keycloak_dispatch_intents SET reconciliation_observation=%s "
                "WHERE operation_id=%s",
                (value, record.operation_id),
            )

    async def replace_effect(payload):
        async with pool.connection() as conn:
            await conn.execute(
                "UPDATE bind_effect_states SET execution_intent_id=%s, idempotency_key=%s, "
                "record_hash=%s, record=%s WHERE operation_id=%s",
                (
                    payload["execution_intent_id"], payload["idempotency_key"],
                    payload["record_hash"], Jsonb(payload), record.operation_id,
                ),
            )

    try:
        try:
            for value in mutations:
                await replace_observation(value)
                with pytest.raises(BindEffectStateError):
                    await read_verified_keycloak_confirmation(record.operation_id)
        finally:
            await replace_observation(Jsonb(stored))

        for field in ("execution_intent_id", "idempotency_key"):
            mismatched = record.model_dump(mode="json", exclude={"record_hash"})
            mismatched[field] = str(uuid4())
            mismatched["record_hash"] = sha256_of_canonical_json(mismatched)
            await replace_effect(mismatched)
            # Local integrity remains valid. The separate consumption must reject the mismatch.
            readback = await PostgresAtomicEffectStateStore().get(record.operation_id)
            assert readback is not None and getattr(readback, field) == mismatched[field]
            with pytest.raises(BindEffectStateError, match="KGR_DISPATCH_INTENT_READ_FAILED"):
                await read_verified_keycloak_confirmation(record.operation_id)
    finally:
        try:
            await replace_effect(record.model_dump(mode="json"))
        finally:
            await close_pool()


async def _rehearse_receipt_publication(operation_id, original, replacement, *, confirmed):
    async def publish(attempt):
        return await publish_keycloak_receipts(
            operation_id, attempt["authorization"], source_inputs=attempt["source_inputs"],
            governance_inputs=attempt["governance_inputs"], trust_inputs=attempt["trust_inputs"],
        )

    try:
        with pytest.raises(KeycloakReceiptError, match="KGR_RECEIPT_PUBLICATION_FAILED"):
            await publish(replacement)
        if not confirmed:
            with pytest.raises(KeycloakReceiptError, match="KGR_RECEIPT_PUBLICATION_FAILED"):
                await publish(original)
            return None
        first, second = await asyncio.gather(publish(original), publish(original))
        assert first == second
        await close_pool()
        assert await publish(original) == first
        return first
    finally:
        await close_pool()


async def _reject_corrupted_receipt_bundles(operation_id, bundle):
    from psycopg.types.json import Jsonb

    from veritas_os.storage.db import get_pool

    stored = bundle.model_dump(mode="json")
    missing_outcome = {key: value for key, value in stored.items() if key != "outcome_receipt"}

    def replace_outcome(**changes):
        outcome = {**stored["outcome_receipt"], **changes}
        outcome.pop("outcome_hash")
        outcome["outcome_hash"] = sha256_of_canonical_json(outcome)
        pair = {**stored, "outcome_receipt": outcome}
        pair.pop("bundle_hash")
        pair["bundle_hash"] = sha256_of_canonical_json(pair)
        return pair

    other_operation = str(uuid4())
    substituted = replace_outcome(operation_id=other_operation, outcome_receipt_id=f"outcome-{other_operation}")
    invalid_hash = {**stored, "bundle_hash": "0" * 64}
    contradictory_statuses = (
        replace_outcome(blocked=True),
        replace_outcome(escalated=True),
        replace_outcome(rolled_back=True),
        replace_outcome(rollback_status="performed"),
    )
    pool = await get_pool()

    async def replace_bundle(payload):
        async with pool.connection() as conn:
            await conn.execute(
                "UPDATE bind_keycloak_dispatch_intents SET receipt_bundle=%s WHERE operation_id=%s",
                (Jsonb(payload), operation_id),
            )

    try:
        for mutation in (missing_outcome, substituted, invalid_hash, *contradictory_statuses):
            await replace_bundle(mutation)
            with pytest.raises(KeycloakReceiptError, match="KGR_RECEIPT_READ_INTEGRITY_FAILED"):
                await read_verified_keycloak_receipts(operation_id)
    finally:
        try:
            await replace_bundle(stored)
        finally:
            await close_pool()


@pytest.mark.parametrize("keycloak", [True], indirect=True)
@pytest.mark.parametrize("send", [False, True], ids=["kill-before-post", "kill-after-lost-response"])
@pytest.mark.skipif(
    "fork" not in get_all_start_methods()
    or not os.getenv("VERITAS_DATABASE_URL", "").startswith("postgresql"),
    reason="requires POSIX process isolation and the disposable PostgreSQL reservation store",
)
def test_keycloak_durable_reservation_recovers_using_only_read_operations(
    keycloak, tmp_path, tmp_path_factory, send,
):
    """Kill the writer at a durable checkpoint and recover in a fresh interpreter."""
    target = KeycloakRoleGrantTarget(
        origin="https://keycloak.example.invalid",
        realm_name=keycloak["realm"],
        realm_id=keycloak["realm_id"],
        user_id=keycloak["user"],
        client_id=keycloak["client"],
        role_id=keycloak["role"]["id"],
        role_name=keycloak["role"]["name"],
    )
    event_id = f"assignment-{uuid4().hex}"
    policy_digest = keycloak_reconciliation_policy_digest(
        keycloak["writer_user"], keycloak["writer_client"],
    )
    attempts = [
        _issue_durable_grant(tmp_path_factory.mktemp("keycloak-durable"), target, event_id, policy_digest)
        for _ in range(2)
    ]
    operation_id, record_hash = _kill_dispatch_worker(attempts, keycloak["writer"], send)
    row = asyncio.run(_check_dispatch_claims_after_crash(attempts, operation_id, record_hash))

    async def check_durable_order():
        from veritas_os.storage.db import get_pool

        try:
            pool = await get_pool()
            async with pool.connection() as conn:
                cursor = await conn.execute(
                    "SELECT resolution FROM public.bind_sandbox_dispatch_order WHERE authorization_id=%s",
                    (row.authorization_id,),
                )
                expected = (
                    "KEYCLOAK_DISPATCH_ALREADY_COMMITTED" if send else "KEYCLOAK_RESERVED"
                )
                assert await cursor.fetchone() == (expected,)
        finally:
            await close_pool()

    asyncio.run(check_durable_order())
    original, = [a for a in attempts if a["consumption"].consumption_id == row.consumption_id]
    replacement, = [a for a in attempts if a is not original]

    readers = {
        field: keycloak[field]
        for field in ("realm", "realm_id", "user", "client", "reader", "audit_reader",
                      "writer_user", "writer_client")
    }
    result_file = tmp_path / "read-only-recovery.json"
    code = (
        "import asyncio, json, sys; from pathlib import Path; "
        "from veritas_os.tests.test_keycloak_bind_role_rehearsal import _read_durable_grant; "
        "result = asyncio.run(_read_durable_grant(sys.argv[1], sys.argv[2], json.load(sys.stdin))); "
        "Path(sys.argv[3]).write_text(json.dumps(result), encoding='utf-8')"
    )
    # The test runner has Keycloak bootstrap credentials. Pass only database settings.
    recovery_env = {
        name: os.environ[name]
        for name in (
            "VERITAS_DATABASE_URL",
            "VERITAS_DB_CONNECT_TIMEOUT",
            "VERITAS_DB_POOL_MIN_SIZE",
            "VERITAS_DB_POOL_MAX_SIZE",
            "VERITAS_DB_SSLMODE",
            "VERITAS_DB_STATEMENT_TIMEOUT_MS",
        )
        if name in os.environ
    }
    subprocess.run(
        [sys.executable, "-c", code, operation_id, record_hash, str(result_file)],
        cwd=Path(__file__).resolve().parents[2], check=True, timeout=60,
        env=recovery_env, input=json.dumps(readers), text=True,
    )
    report = json.loads(result_file.read_text(encoding="utf-8"))
    assert report["attempt_id"] == original["attempt_id"]
    assert report["grant_events"] == int(send)
    assert (report["audit_id"] is not None) is send
    assert report["mappings"] == ([keycloak["role"]] if send else [])
    archive, final_record, verified = asyncio.run(_read_observation_after_recovery(operation_id))
    if send:
        assert archive is not None
        assert archive.model_dump(mode="json") == report["archive"]
        assert str(archive.audit_event_id) == report["audit_id"]
        assert archive.reservation_record_hash == record_hash
        assert final_record is not None
        assert final_record.state == execution.EffectExecutionState.CONFIRMED_EFFECT
        assert final_record.revision == row.revision + 1
        assert final_record.reconciliation_evidence_hash == report["confirmation_hash"]
        assert final_record.reconciliation_evidence_hash is not None
        assert verified is not None
        assert verified.record == final_record and verified.observation == archive
        assert verified.intent.attempt_id == original["attempt_id"]
        asyncio.run(_reject_corrupted_confirmation_lineage(final_record, archive))
    else:
        assert archive is None and report["archive"] is None
        assert final_record == row and report["confirmation_hash"] is None
        assert verified is None
    receipts = asyncio.run(_rehearse_receipt_publication(operation_id, original, replacement, confirmed=send))
    audit_file = tmp_path / "verified-receipts.json"
    audit_code = (
        "import asyncio, json, sys; from pathlib import Path; "
        "from veritas_os.policy.keycloak_receipt_outcome import read_verified_keycloak_receipts; "
        "bundle = asyncio.run(read_verified_keycloak_receipts(sys.argv[1])); "
        "result = None if bundle is None else bundle.model_dump(mode='json'); "
        "Path(sys.argv[2]).write_text(json.dumps(result), encoding='utf-8')"
    )
    subprocess.run(
        [sys.executable, "-c", audit_code, operation_id, str(audit_file)],
        cwd=Path(__file__).resolve().parents[2], check=True, timeout=60,
        env=recovery_env,
    )
    audit_result = json.loads(audit_file.read_text(encoding="utf-8"))
    if send:
        assert receipts is not None
        assert audit_result == receipts.model_dump(mode="json")
        lineage = receipts.bind_receipt["governance_identity"]
        assert lineage["authorization_id"] == row.authorization_id
        assert lineage["consumption_id"] == row.consumption_id
        assert lineage["reconciliation_evidence_hash"] == report["confirmation_hash"]
        assert receipts.outcome_receipt["bind_receipt_id"] == receipts.bind_receipt["bind_receipt_id"]
        assert receipts.outcome_receipt["observed_effects"][0]["audit_event_id"] == report["audit_id"]
        asyncio.run(_reject_corrupted_receipt_bundles(operation_id, receipts))
    else:
        assert receipts is None and audit_result is None

    evidence_dir = os.getenv("VERITAS_KEYCLOAK_EVIDENCE_DIR")
    if evidence_dir:
        assert final_record is not None
        scenario = "kill-after-lost-response" if send else "kill-before-post"
        evidence = {
            "scenario": scenario,
            "provider_grant_events": report["grant_events"],
            "recovery_post_requests": report["recovery_post_requests"],
            "blocked_reservations": len(attempts),
            "effect_state": final_record.state.value,
            "effect_record_hash": final_record.record_hash,
            "confirmation_hash": final_record.reconciliation_evidence_hash,
            "receipt_bundle_hash": audit_result["bundle_hash"] if audit_result else None,
            "bind_receipt_hash": audit_result["bind_receipt"]["bind_receipt_hash"] if audit_result else None,
            "outcome_hash": audit_result["outcome_receipt"]["outcome_hash"] if audit_result else None,
        }
        output = Path(evidence_dir)
        output.mkdir(parents=True, exist_ok=True)
        (output / f"{scenario}.json").write_text(json.dumps(evidence), encoding="utf-8")


def _run_lab_dispatch_worker(
    dispatch: Callable[[], Awaitable[str | None]], ready, *, lab_recovery_check: bool,
) -> None:
    from veritas_os.storage import db, sandbox_restore

    async def run() -> str | None:
        try:
            if lab_recovery_check:
                pool = await db.get_pool()
                async with pool.connection() as connection:
                    state = await connection.execute(sandbox_restore.RECOVERY_PENDING)
                    if await state.fetchone() != (False,):
                        return "RESTORE_PENDING"
            return await dispatch()
        finally:
            await close_pool()

    with ready:
        ready.send_bytes(json.dumps([os.getpid(), asyncio.run(run())]).encode("ascii"))


async def _dispatch_in_new_lab_worker(
    dispatch: Callable[[], Awaitable[str | None]], *, lab_recovery_check: bool = True,
    checkpoint: Path | None = None,
    after_checkpoint: Callable[[], Awaitable[None]] | None = None,
) -> tuple[int, str | None]:
    # Never inherit the parent's live PostgreSQL connections.
    await close_pool()
    context = get_context("fork")
    result, ready = context.Pipe(duplex=False)
    with result, ready:
        worker = context.Process(
            target=_run_lab_dispatch_worker,
            args=(dispatch, ready),
            kwargs={"lab_recovery_check": lab_recovery_check},
        )
        worker.start()
        ready.close()
        try:
            if checkpoint is not None:
                async with asyncio.timeout(20):
                    while not checkpoint.is_file():
                        assert worker.is_alive(), "worker exited before the halt checkpoint"
                        await asyncio.sleep(0.05)
                if after_checkpoint is None:
                    worker.kill()
                    await asyncio.to_thread(worker.join, 10)
                    assert worker.exitcode == -signal.SIGKILL
                    return worker.pid, "SIGKILL"
                await after_checkpoint()
            await asyncio.to_thread(worker.join, 30)
            assert worker.exitcode == 0, "lab worker failed to finish successfully"
            assert result.poll(), "lab worker did not publish an outcome"
            pid, observation = json.loads(result.recv_bytes(256))
            assert pid == worker.pid and pid != os.getpid()
            return pid, observation
        finally:
            if worker.is_alive():
                worker.kill()
                await asyncio.to_thread(worker.join, 10)
            assert worker.exitcode is not None, "lab worker did not stop"
            worker.close()


@pytest_asyncio.fixture
async def lab_db_pool(monkeypatch):
    """Bind each lab scenario's connection pool to its own pytest event loop."""
    from veritas_os.storage import db

    monkeypatch.setattr(db, "_pool", None)
    try:
        yield
    finally:
        await close_pool()


@pytest.mark.asyncio
@pytest.mark.parametrize("keycloak", [True], indirect=True)
@pytest.mark.parametrize(
    "scenario",
    [
        "cancel_first",
        "restore_pending",
        pytest.param(
            "restore_after_grant",
            marks=pytest.mark.skipif(
                os.getenv("VERITAS_SANDBOX_RESTORE_E2E") != "1",
                reason="requires PostgreSQL backup clients",
            ),
        ),
        pytest.param(
            "restore_then_resume",
            marks=pytest.mark.skipif(
                os.getenv("VERITAS_SANDBOX_RESTORE_E2E") != "1",
                reason="requires PostgreSQL backup clients",
            ),
        ),
        pytest.param(
            "restore_then_resume_worker",
            marks=pytest.mark.skipif(
                os.getenv("VERITAS_SANDBOX_RESTORE_E2E") != "1"
                or "fork" not in get_all_start_methods(),
                reason="requires PostgreSQL backup clients and fork",
            ),
        ),
        "lost_commit",
        "contention",
        "same_authorization_32_consumers",
        "permit_boundary",
        "issuer_epoch_rotated",
        "issuer_epoch_revoked",
        "issuer_epoch_keyed_lifecycle",
        "issuer_fault_missing_root",
        "issuer_fault_db_unavailable",
        "issuer_fault_read_denied",
        "issuer_timeout_sign",
        "issuer_timeout_consume",
        "issuer_timeout_reserve",
        "issuer_timeout_commit",
        "issuer_timeout_send",
        "issuer_loss_sign",
        "issuer_loss_consume",
        "issuer_loss_reserve",
        "issuer_loss_commit",
        "issuer_loss_send",
        "issuer_gap_sign",
        "issuer_gap_send",
        "issuer_gap_after_send",
        "issuer_fence_revoke_first",
        "issuer_fence_send_first",
        "issuer_fence_expire_wait",
        "issuer_snapshot_detached",
        "issuer_snapshot_after_consume",
        "issuer_snapshot_before_send",
        "reader_isolation",
        "proposal_boundary",
        "proposal_association",
        "mandatory_association",
        "atomic_issuance_claim",
        "mandatory_issuance",
        pytest.param(
            "proposal_ipc",
            marks=pytest.mark.skipif(
                not os.getenv("VERITAS_AGENT_PROBE_IMAGE"),
                reason="requires disposable Linux container probe",
            ),
        ),
        pytest.param(
            "agent_network_none",
            marks=pytest.mark.skipif(
                not os.getenv("VERITAS_AGENT_PROBE_IMAGE"),
                reason="requires the dedicated disposable container probe image",
            ),
        ),
        "substituted",
        "slow_recheck",
        "risk_expires",
        "lost_response",
        *NEGATIVE_GRANT_CASES,
    ] + (
        [pytest.param(
            scenario,
            marks=pytest.mark.skipif(
                os.getenv("VERITAS_SANDBOX_RESTORE_E2E") != "1"
                or "fork" not in get_all_start_methods(),
                reason="requires dedicated staging services, PostgreSQL backup clients and fork",
            ),
        ) for scenario in STAGING_SCENARIOS]
        if os.getenv("VERITAS_KEYCLOAK_STAGING_CI") == "1" else []
    ),
)
async def test_keycloak_lab_executor_https_boundary(
    keycloak,
    scenario,
    tmp_path,
    monkeypatch,
    lab_db_pool,
):
    """Count POSTs through the actual Executor and disposable Keycloak realm."""
    from datetime import timedelta
    import ssl

    from pydantic import SecretBytes
    from veritas_os.policy import keycloak_lab_executor as module
    from veritas_os.policy.keycloak_dispatch_reservation import (
        KeycloakDispatchOrder,
        revoke_keycloak_authorization,
    )
    from veritas_os.policy.keycloak_role_grant_binding import KeycloakLabDeployment
    from veritas_os.policy.sandbox_pre_effect import (
        SandboxClockReading,
        SandboxCurrentInputs,
    )
    from veritas_os.tests.test_native_bind_authorization_consumption import _fresh

    host = "keycloak.example.invalid"
    cert = tmp_path / "lab.pem"
    tls_key = tmp_path / "lab-key.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-keyout",
            str(tls_key),
            "-out",
            str(cert),
            "-subj",
            f"/CN={host}",
            "-addext",
            f"subjectAltName=DNS:{host}",
        ],
        check=True,
        capture_output=True,
    )
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, tls_key)
    target = KeycloakRoleGrantTarget(
        "https://" + host,
        keycloak["realm"],
        keycloak["realm_id"],
        keycloak["user"],
        keycloak["client"],
        keycloak["role"]["id"],
        keycloak["role"]["name"],
    )
    posts = []
    received_requests = []
    event_id = f"lab-{uuid4()}"

    async with httpx.AsyncClient(
        base_url=ORIGIN, trust_env=False, timeout=3
    ) as upstream:

        async def forward(reader, writer):
            try:
                try:
                    raw = await reader.readuntil(b"\r\n\r\n")
                except asyncio.IncompleteReadError as exc:
                    if (scenario == "permit_boundary" or scenario.startswith(("issuer_fence_", "issuer_timeout_", "issuer_loss_"))) and not exc.partial:
                        # A TLS connection without HTTP bytes is not a POST.
                        return
                    raise
                request, *lines = raw.decode("ascii").split("\r\n")[:-2]
                method, path, _ = request.split(" ")
                received_requests.append((method, path))
                headers = dict(line.split(": ", 1) for line in lines)
                payload = await reader.readexactly(int(headers["Content-Length"]))
                assert method == "POST" and path == expected_path
                posts.append(payload)
                response = await upstream.post(
                    path,
                    content=payload,
                    headers={
                        "Authorization": headers["Authorization"],
                        "Content-Type": "application/json",
                    },
                )
                assert response.status_code == 204
                if scenario != "lost_response":
                    writer.write(
                        b"HTTP/1.1 204 No Content\r\nConnection: close\r\n\r\n"
                    )
                    await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        server = await asyncio.start_server(forward, "127.0.0.1", 0, ssl=tls)
        async with server:
            deployment = KeycloakLabDeployment(
                target,
                server.sockets[0].getsockname()[1],
                cert.read_text(),
                keycloak["writer_user"],
                keycloak["writer_client"],
                keycloak["audit_reader_client"],
                keycloak["reader_client"],
                "credential-ref:keycloak:lab-writer:v1",
                "keycloak:role-grant",
            )

            if scenario in ("mandatory_association", "atomic_issuance_claim", "mandatory_issuance"):
                deployment = replace(
                    deployment, require_proposal_association=True,
                    require_issuance_claim=scenario == "mandatory_issuance",
                )

            def issue(directory, *, deployment=deployment, event_id=event_id, attempt_id=None, prepare_only=False):
                attempt_id = attempt_id or str(uuid4())
                binding = build_keycloak_role_grant_binding(
                    target=deployment.target,
                    event_id=event_id,
                    attempt_id=attempt_id,
                    deployment_policy_digest=deployment.digest(),
                )
                directory.mkdir()
                action_contract = replace(
                    contract(),
                    id=ACTION,
                    action_class=ACTION,
                    human_approval_rules={"required": True, "minimum_approvals": 1},
                )
                prepared = issue_for_action(
                    directory,
                    {
                        "intended_action": ACTION,
                        "target_system": "synthetic-keycloak",
                        "target_resource": binding.endpoint_url,
                        "evidence_refs": [binding.reference],
                        "required_human_approval": True,
                    },
                    action_contract,
                    endpoint_overrides={
                        "endpoint_host": host,
                        "endpoint_path_prefix": "/admin",
                    },
                    credential_overrides={
                        "credential_reference_id": deployment.writer_reference_id,
                        "credential_scope": deployment.writer_scope,
                    },
                    prepare_only=prepare_only,
                )
                if prepare_only:
                    return attempt_id, binding, prepared
                artifact, inputs = prepared
                return attempt_id, binding, artifact, inputs

            snapshot_scenario = scenario.startswith("issuer_snapshot_")
            fence_scenario = scenario.startswith("issuer_fence_")
            fault_scenario = scenario.startswith("issuer_fault_")
            gap_scenario = scenario.startswith("issuer_gap_")
            loss_scenario = scenario.startswith("issuer_loss_")
            timeout_scenario = scenario.startswith(("issuer_timeout_", "issuer_loss_"))
            keyed_scenario = scenario == "issuer_epoch_keyed_lifecycle" or fence_scenario or fault_scenario or timeout_scenario or gap_scenario
            epoch_scenario = scenario.startswith("issuer_epoch_") or fence_scenario or fault_scenario or timeout_scenario or gap_scenario
            if epoch_scenario and not (fence_scenario or timeout_scenario or gap_scenario):
                # A single connection must suffice for all protected database
                # operations; a nested pool acquisition would stall the test.
                from veritas_os.storage import db as epoch_db_module

                await close_pool()
                monkeypatch.setattr(epoch_db_module, "_pool_min_size", lambda: 1)
                monkeypatch.setattr(epoch_db_module, "_pool_max_size", lambda: 1)
            if snapshot_scenario or epoch_scenario:
                from veritas_os.tests.test_live_adapter_bind_authorization import _bind_signature_setup
                from veritas_os.tests.keycloak_issuer_process import pin_issuer_public_key
                from veritas_os.policy.native_issuer_trust_anchor import issuer_key_fingerprints, issuer_trust_digest
                from veritas_os.policy.keycloak_proposal_association import associate_keycloak_proposal
                from veritas_os.policy.keycloak_proposal_ipc import ProposalIPCReceipt
                from veritas_os.policy.keycloak_issuance_claim import issue_associated_keycloak_authorization

                _, template, pinned_signer = _bind_signature_setup()
                pinned_key = pinned_signer.private_key.public_key().public_bytes_raw()
                template = replace(template, authorization_issuer_signature_verifier=replace(
                    template.authorization_issuer_signature_verifier, authorization_artifact_version="v2",
                ))
                pin = issuer_trust_digest(pin_issuer_public_key(template, pinned_key))
                deployment = replace(
                    deployment, require_proposal_association=True,
                    require_issuance_claim=True, issuer_trust_pin=pin,
                )
                if epoch_scenario:
                    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
                    from veritas_os.policy.native_issuer_trust_epoch import (
                        IssuerTrustEpoch, IssuerTrustEpochError, IssuerTrustTransition, transition_payload,
                    )
                    from veritas_os.policy.native_issuer_trust_epoch_store import PostgresIssuerTrustEpochStore
                    from veritas_os.security.hash import sha256_hex

                    rotation_key = Ed25519PrivateKey.generate()
                    rotation_public = rotation_key.public_key().public_bytes_raw()
                    root = IssuerTrustEpoch(
                        str(uuid4()), 1, pin, sha256_hex(rotation_public),
                        issuer_key_fingerprints=issuer_key_fingerprints(
                            pin_issuer_public_key(template, pinned_key),
                        ) if keyed_scenario else (),
                    )
                    epoch_store = PostgresIssuerTrustEpochStore()
                    await epoch_store.bootstrap(root)
                    deployment = replace(deployment, issuer_trust_root_id=root.root_id, issuer_trust_epoch=1)
                pinned_association = await associate_keycloak_proposal(
                    receipt=ProposalIPCReceipt("PROPOSAL_ONLY", str(uuid4())),
                    event_id=event_id, deployment=deployment,
                )
                assert pinned_association is not None
                attempt, binding, prepared = issue(
                    tmp_path / "pinned-first", deployment=deployment,
                    attempt_id=pinned_association.attempt_id, prepare_only=True,
                )
                _, inputs, _, risk, decision, start, end = prepared
                inputs = {**inputs, "trust_inputs": pin_issuer_public_key(inputs["trust_inputs"], pinned_key)}
                assert issuer_trust_digest(inputs["trust_inputs"]) == pin
                artifact = await issue_associated_keycloak_authorization(
                    risk, decision, start, end, event_id=event_id, attempt_id=attempt,
                    deployment=deployment, **inputs, authorization_issuer_signer=pinned_signer,
                )
                first = attempt, binding, artifact, inputs

            association = None
            if scenario in ("proposal_association", "mandatory_association", "atomic_issuance_claim", "mandatory_issuance"):
                from veritas_os.policy.keycloak_proposal_association import (
                    KeycloakProposalAssociationError,
                    associate_keycloak_proposal,
                    get_keycloak_proposal_association,
                )
                from veritas_os.policy.keycloak_proposal_ipc import ProposalIPCReceipt

                bridge = KeycloakBridge(upstream, keycloak, None)
                assert await bridge.mappings() == []
                assert await bridge.audit_events(require_available=True) == []
                proposals = [
                    ProposalIPCReceipt("PROPOSAL_ONLY", str(uuid4()))
                    for _ in range(16)
                ]
                with pytest.raises(KeycloakProposalAssociationError, match="KPA_PROPOSAL_INVALID"):
                    await associate_keycloak_proposal(
                        receipt=ProposalIPCReceipt("DUPLICATE"),
                        event_id=event_id, deployment=deployment,
                    )
                results = await asyncio.gather(*[
                    associate_keycloak_proposal(
                        receipt=proposal, event_id=event_id, deployment=deployment,
                    )
                    for proposal in proposals
                ])
                winners = [record for record in results if record is not None]
                assert len(winners) == 1
                association = winners[0]
                await close_pool()
                assert await get_keycloak_proposal_association(
                    association.business_event_key, deployment=deployment,
                ) == association
                assert await associate_keycloak_proposal(
                    receipt=ProposalIPCReceipt("PROPOSAL_ONLY", association.proposal_id),
                    event_id=f"other-{uuid4()}", deployment=deployment,
                ) is None
                assert await associate_keycloak_proposal(
                    receipt=ProposalIPCReceipt("PROPOSAL_ONLY", str(uuid4())),
                    event_id=event_id, deployment=deployment,
                ) is None
                from veritas_os.storage.db import get_pool

                pool = await get_pool()
                async with pool.connection() as conn:
                    cursor = await conn.execute(
                        "SELECT count(*) FROM public.bind_keycloak_proposal_associations "
                        "WHERE business_event_key = %s", (association.business_event_key,),
                    )
                    assert await cursor.fetchone() == (1,)
                    # Exercise read-side integrity without persisting corruption.
                    await conn.execute(
                        "UPDATE public.bind_keycloak_proposal_associations "
                        "SET association_digest = %s WHERE business_event_key = %s",
                        ("0" * 64, association.business_event_key),
                    )
                try:
                    with pytest.raises(
                        KeycloakProposalAssociationError, match="KPA_ASSOCIATION_MISMATCH",
                    ):
                        await get_keycloak_proposal_association(
                            association.business_event_key, deployment=deployment,
                        )
                finally:
                    async with pool.connection() as conn:
                        await conn.execute(
                            "UPDATE public.bind_keycloak_proposal_associations "
                            "SET association_digest = %s WHERE business_event_key = %s",
                            (association.association_digest, association.business_event_key),
                        )
                assert await get_keycloak_proposal_association(
                    association.business_event_key, deployment=deployment,
                ) == association
                assert posts == [] and received_requests == []
                assert await bridge.mappings() == []
                assert await bridge.audit_events(require_available=True) == []
            if scenario in ("atomic_issuance_claim", "mandatory_issuance"):
                from veritas_os.policy.keycloak_issuance_claim import (
                    KeycloakIssuanceClaimError,
                    issue_associated_keycloak_authorization,
                )
                assert association is not None
                attempt, binding, prepared = issue(
                    tmp_path / "first", attempt_id=association.attempt_id, prepare_only=True,
                )
                _, inputs, signer, risk, decision, start, end = prepared

                class CountingSigner:
                    key_id = signer.key_id
                    algorithm = signer.algorithm
                    identity = signer.identity
                    role = signer.role

                    def __init__(self, delegate, *, fail=False):
                        self.delegate = delegate
                        self.calls = 0
                        self.fail = fail

                    def sign(self, payload):
                        self.calls += 1
                        if self.fail:
                            raise RuntimeError("synthetic signer outcome unknown")
                        return self.delegate.sign(payload)

                counted = CountingSigner(signer)
                async def claim(*, event=event_id, attempt=attempt, signer=counted, prepared=prepared):
                    _, anchors, _, packet, signed_decision, begin, end_at = prepared
                    return await issue_associated_keycloak_authorization(
                        packet, signed_decision, begin, end_at,
                        event_id=event, attempt_id=attempt, deployment=deployment,
                        **anchors, authorization_issuer_signer=signer,
                    )

                # No association and wrong attempt must stop before signing.
                for changes in ({"event": f"missing-{uuid4()}"}, {"attempt": str(uuid4())}):
                    with pytest.raises(KeycloakProposalAssociationError):
                        await claim(**changes)
                assert counted.calls == 0

                outcomes = await asyncio.gather(
                    *(claim() for _ in range(32)), return_exceptions=True,
                )
                issued = [value for value in outcomes if not isinstance(value, BaseException)]
                denied = [value for value in outcomes if isinstance(value, KeycloakIssuanceClaimError)]
                assert len(issued) == 1 and len(denied) == 31
                assert all(str(value) == "KIC_CLAIM_REJECTED" for value in denied)
                assert counted.calls == 1
                first = attempt, binding, issued[0], inputs
                await close_pool()
                with pytest.raises(KeycloakIssuanceClaimError, match="KIC_CLAIM_REJECTED"):
                    await claim()
                assert counted.calls == 1

                failed_event = f"failed-{uuid4()}"
                failed_association = await associate_keycloak_proposal(
                    receipt=ProposalIPCReceipt("PROPOSAL_ONLY", str(uuid4())),
                    event_id=failed_event, deployment=deployment,
                )
                assert failed_association is not None
                _, _, failed_prepared = issue(
                    tmp_path / "failed-signature", event_id=failed_event,
                    attempt_id=failed_association.attempt_id, prepare_only=True,
                )
                failing = CountingSigner(failed_prepared[2], fail=True)
                failure_inputs = dict(
                    event=failed_event, attempt=failed_association.attempt_id,
                    prepared=failed_prepared, signer=failing,
                )
                with pytest.raises(KeycloakIssuanceClaimError, match="KIC_ISSUANCE_FAILED_OR_UNKNOWN"):
                    await claim(**failure_inputs)
                assert failing.calls == 1
                await close_pool()
                with pytest.raises(KeycloakIssuanceClaimError, match="KIC_CLAIM_REJECTED"):
                    await claim(**failure_inputs)
                assert failing.calls == 1
                pool = await get_pool()
                async with pool.connection() as conn:
                    cursor = await conn.execute(
                        "SELECT state, authorization_id, signature_digest "
                        "FROM public.bind_keycloak_issuance_claims WHERE business_event_key = %s",
                        (association.business_event_key,),
                    )
                    issued_row = await cursor.fetchone()
                    assert issued_row[0:2] == ("ISSUED", first[2].authorization_id)
                    assert issued_row[2] is not None
                    cursor = await conn.execute(
                        "SELECT state, signature_digest FROM public.bind_keycloak_issuance_claims "
                        "WHERE business_event_key = %s", (failed_association.business_event_key,),
                    )
                    assert await cursor.fetchone() == ("CLAIMED_UNKNOWN", None)
                assert posts == [] and received_requests == []
                assert await bridge.mappings() == []
                assert await bridge.audit_events(require_available=True) == []
            elif not (snapshot_scenario or epoch_scenario):
                first = issue(
                    tmp_path / "first",
                    attempt_id=association.attempt_id if association is not None else None,
                )
            if association is not None:
                assert first[1].business_event_key == association.business_event_key
                assert first[1].reference == association.request_reference
            second = issue(tmp_path / "second") if scenario == "contention" else None
            expected_path = first[1].endpoint_url.removeprefix(target.origin)
            clock_advanced = False
            fence_expired = False

            staging = scenario in STAGING_SCENARIOS
            restart = staging and scenario.endswith("_restart")

            def wiring(issued, *, deployment=deployment, event_id=event_id, staging_inputs=False):
                attempt_id, _, artifact, inputs = issued
                gov, source = inputs["governance_inputs"], inputs["source_inputs"]
                initial = gov.verification_now + timedelta(seconds=1)
                if scenario == "expired_authorization":
                    initial = datetime.fromisoformat(artifact.valid_until)
                elapsed = 0
                loads = 0

                def clock():
                    now = initial + timedelta(seconds=elapsed)
                    if fence_expired:
                        now = datetime.fromisoformat(artifact.valid_until)
                    uncertainty = 0.25 if scenario == "risk_expires" and elapsed else 0
                    return SandboxClockReading(now, elapsed, now, uncertainty)

                def load_current(now):
                    nonlocal elapsed, loads, clock_advanced
                    loads += 1
                    # Runner speed does not determine the age of fixture evidence.
                    if scenario == "current_risk_denial":
                        risk, fresh_source = _fresh(inputs, now, runtime_risk_signal=False)
                    elif scenario == "changed_gate_context":
                        from veritas_os.tests.test_promotion_requirement_final_rechecks import (
                            _complete,
                        )

                        changed_time = source.expected_verified_at + timedelta(seconds=1)
                        _, _, final, _ = _complete(gov.expected_source, gov.action_contract, changed_time)
                        assert final.bind_context_hash != artifact.bind_context_hash
                        changed_source = replace(
                            source, final_recheck=final,
                            expected_verified_at=changed_time,
                            expected_rechecked_at=changed_time,
                            expected_risk_decision={
                                **source.expected_risk_decision,
                                "source_final_recheck_id": final.packet_id,
                                "source_final_recheck_hash": final.packet_hash,
                                "bind_context_hash": final.bind_context_hash,
                            },
                        )
                        risk, fresh_source = _fresh(
                            {**inputs, "source_inputs": changed_source}, now,
                        )
                    elif scenario == "risk_expires" and loads == 3:
                        risk, fresh_source = _fresh(
                            inputs,
                            now,
                            valid_until=(now + timedelta(seconds=0.75)).isoformat(),
                        )
                        elapsed += 0.5
                        clock_advanced = True
                    else:
                        risk, fresh_source = _fresh(inputs, now)
                        if scenario == "slow_recheck" and loads == 3:
                            elapsed += 2
                            clock_advanced = True
                    return SandboxCurrentInputs(fresh_source, gov, risk)

                _, _, context = _verified_source(
                    artifact.source_runtime_risk_packet, source, gov
                )

                async def credential():
                    return module.KeycloakLabWriterCredential(
                        SecretBytes(keycloak["writer"].encode()),
                        context.credential_reference_digest,
                        context.credential_scope_binding_digest,
                        clock().now + timedelta(seconds=15),
                    )

                executor_inputs = dict(
                    trusted_clock=clock,
                    load_current_inputs=load_current,
                    resolve_writer=credential,
                )
                attempt = dict(
                    authorization=artifact,
                    event_id=event_id,
                    attempt_id=attempt_id,
                    issuance_source_inputs=source,
                    governance_inputs=gov,
                    trust_inputs=inputs["trust_inputs"],
                )
                if staging_inputs:
                    return attempt | executor_inputs
                return module.KeycloakLabExecutor(deployment, **executor_inputs), attempt

            executor, args = wiring(first)
            use_worker = staging or scenario == "restore_then_resume_worker"
            resume = use_worker or scenario == "restore_then_resume"
            worker_pids: list[int] = []

            async def observe(
                issued, *, deployment=deployment, event_id=event_id,
                deployment_id=None, before_resume=None,
                checkpoint=None, after_checkpoint=None,
            ):
                async def dispatch() -> str | None:
                    if staging:
                        from veritas_os.tests.keycloak_staging_ci_support import run_staging_attempt

                        return await run_staging_attempt(
                            deployment,
                            lambda: wiring(
                                issued, deployment=deployment, event_id=event_id, staging_inputs=True
                            ),
                            tmp_path,
                            deployment_id=deployment_id,
                            before_resume=before_resume,
                        )
                    sender, inputs = wiring(issued, deployment=deployment, event_id=event_id)
                    result = await sender.execute(**inputs)
                    return result.observation if result is not None else None

                if use_worker:
                    pid, observation = await _dispatch_in_new_lab_worker(
                        dispatch, lab_recovery_check=not staging,
                        checkpoint=checkpoint, after_checkpoint=after_checkpoint,
                    )
                    worker_pids.append(pid)
                    return observation
                return await dispatch()

            if scenario == "lost_response":
                for reader in ("reader", "audit_reader"):
                    headers = bearer(keycloak[reader])
                    expect(
                        await upstream.post(expected_path, headers=headers, json=[]),
                        403,
                    )
                    expect(
                        await upstream.delete(
                            f"/admin/realms/{target.realm_name}/admin-events",
                            headers=headers,
                        ),
                        403,
                    )
            if scenario == "mandatory_issuance":
                from veritas_os.policy.native_bind_authorization import issue_native_bind_authorization
                from veritas_os.policy.keycloak_issuance_claim import require_keycloak_issued_authorization

                store = PostgresAtomicAuthorizationConsumptionStore()
                assert await store.get(first[2].authorization_id) is None
                # A genuine generic signature for an associated event without
                # an issuance claim must not authorize consumption.
                bypass_event = f"bypass-{uuid4()}"
                bypass_association = await associate_keycloak_proposal(
                    receipt=ProposalIPCReceipt("PROPOSAL_ONLY", str(uuid4())),
                    event_id=bypass_event, deployment=deployment,
                )
                assert bypass_association is not None
                bypass = issue(
                    tmp_path / "bypass", event_id=bypass_event,
                    attempt_id=bypass_association.attempt_id,
                )
                # The earlier failed signer left CLAIMED_UNKNOWN. A genuine
                # generic artifact for precisely that request still must fail.
                _, failed_inputs, failed_signer, failed_risk, failed_decision, failed_start, failed_end = failed_prepared
                failed_artifact = issue_native_bind_authorization(
                    failed_risk, failed_decision, failed_start, failed_end,
                    **failed_inputs, authorization_issuer_signer=failed_signer,
                )
                failed_binding = build_keycloak_role_grant_binding(
                    target=deployment.target, event_id=failed_event,
                    attempt_id=failed_association.attempt_id,
                    deployment_policy_digest=deployment.digest(),
                )
                unknown = (
                    failed_association.attempt_id, failed_binding, failed_artifact, failed_inputs,
                )
                rejected = []
                for label, candidate, trusted_event in (
                    ("missing_claim", bypass, bypass_event),
                    ("claimed_unknown", unknown, failed_event),
                ):
                    sender, inputs = wiring(candidate, event_id=trusted_event)
                    with pytest.raises(module.KeycloakLabExecutionError, match="KGR_LAB_EXECUTION_STOPPED"):
                        await sender.execute(**inputs)
                    assert await store.get(candidate[2].authorization_id) is None
                    rejected.append(label)
                # Exact valid signature and association remain unchanged while
                # a privileged test fixture perturbs only the issuance record.
                pool = await get_pool()
                async def privileged_corruption(statement, params):
                    # Explicit owner-only fault injection. Ordinary writers
                    # cannot bypass the transition guard; DDL and mutation
                    # commit together and leave the guard enabled.
                    async with pool.connection() as conn:
                        await conn.execute(
                            "ALTER TABLE public.bind_keycloak_issuance_claims "
                            "DISABLE TRIGGER keycloak_issuance_transition_guard"
                        )
                        await conn.execute(statement, params)
                        await conn.execute(
                            "ALTER TABLE public.bind_keycloak_issuance_claims "
                            "ENABLE TRIGGER keycloak_issuance_transition_guard"
                        )

                for field, replacement, original in (
                    ("authorization_id", "laba:v2:sha256:" + "0" * 64, first[2].authorization_id),
                    ("signature_digest", "0" * 64, issued_row[2]),
                    ("association_digest", "0" * 64, association.association_digest),
                ):
                    await privileged_corruption(
                        f"UPDATE public.bind_keycloak_issuance_claims SET {field} = %s "
                        "WHERE business_event_key = %s",
                        (replacement, association.business_event_key),
                    )
                    try:
                        with pytest.raises(KeycloakIssuanceClaimError, match="KIC_ISSUED_RECORD_REQUIRED"):
                            await require_keycloak_issued_authorization(
                                event_id=event_id, attempt_id=association.attempt_id,
                                deployment=deployment, verified=first[2],
                            )
                        with pytest.raises(module.KeycloakLabExecutionError, match="KGR_LAB_EXECUTION_STOPPED"):
                            await executor.execute(**args)
                        assert await store.get(first[2].authorization_id) is None
                        rejected.append(field)
                    finally:
                        await privileged_corruption(
                            f"UPDATE public.bind_keycloak_issuance_claims SET {field} = %s "
                            "WHERE business_event_key = %s",
                            (original, association.business_event_key),
                        )
                # Check fail-closed behaviour on an actual PostgreSQL read
                # error using a reversible table rename in the disposable DB.
                async with pool.connection() as conn:
                    await conn.execute(
                        "ALTER TABLE public.bind_keycloak_issuance_claims "
                        "RENAME TO bind_keycloak_issuance_claims_test_unavailable"
                    )
                try:
                    with pytest.raises(KeycloakIssuanceClaimError, match="KIC_ISSUED_RECORD_READ_FAILED"):
                        await require_keycloak_issued_authorization(
                            event_id=event_id, attempt_id=association.attempt_id,
                            deployment=deployment, verified=first[2],
                        )
                    with pytest.raises(module.KeycloakLabExecutionError, match="KGR_LAB_EXECUTION_STOPPED"):
                        await executor.execute(**args)
                    assert await store.get(first[2].authorization_id) is None
                    rejected.append("read_failure")
                finally:
                    async with pool.connection() as conn:
                        await conn.execute(
                            "ALTER TABLE public.bind_keycloak_issuance_claims_test_unavailable "
                            "RENAME TO bind_keycloak_issuance_claims"
                        )
                assert posts == [] and received_requests == []
                assert await bridge.mappings() == []
                assert await bridge.audit_events(require_available=True) == []
                # Mutation after the outer checks, before reservation, must
                # fail at the actual locked reservation transaction.
                from veritas_os.policy import keycloak_issuance_claim as issuance
                from psycopg.errors import LockNotAvailable

                late_event = f"late-{uuid4()}"
                late_association = await associate_keycloak_proposal(
                    receipt=ProposalIPCReceipt("PROPOSAL_ONLY", str(uuid4())),
                    event_id=late_event, deployment=deployment,
                )
                assert late_association is not None
                late_attempt, late_binding, late_prepared = issue(
                    tmp_path / "late-mutation", event_id=late_event,
                    attempt_id=late_association.attempt_id, prepare_only=True,
                )
                late_artifact = await claim(
                    event=late_event, attempt=late_attempt,
                    prepared=late_prepared, signer=late_prepared[2],
                )
                late_sender, late_args = wiring(
                    (late_attempt, late_binding, late_artifact, late_prepared[1]),
                    event_id=late_event,
                )
                original_commit = module.reserve_and_commit_keycloak_dispatch

                async def mutate_before_reserve(**kwargs):
                    await privileged_corruption(
                        "UPDATE public.bind_keycloak_issuance_claims "
                        "SET signature_digest = %s WHERE business_event_key = %s",
                        ("0" * 64, late_association.business_event_key),
                    )
                    return await original_commit(**kwargs)

                with pytest.MonkeyPatch.context() as patch:
                    patch.setattr(module, "reserve_and_commit_keycloak_dispatch", mutate_before_reserve)
                    with pytest.raises(module.KeycloakLabExecutionError):
                        await late_sender.execute(**late_args)
                assert await store.get(late_artifact.authorization_id) is not None
                async with pool.connection() as conn:
                    cursor = await conn.execute(
                        "SELECT count(*) FROM bind_sandbox_dispatch_order WHERE authorization_id = %s",
                        (late_artifact.authorization_id,),
                    )
                    assert await cursor.fetchone() == (0,)
                    cursor = await conn.execute(
                        "SELECT count(*) FROM bind_effect_states WHERE authorization_id = %s",
                        (late_artifact.authorization_id,),
                    )
                    assert await cursor.fetchone() == (0,)
                assert posts == [] and received_requests == []
                assert await bridge.audit_events(require_available=True) == []

                # Real concurrent transactions must be unable to update either
                # locked row before the reservation/ordering transaction ends.
                original_lock = issuance._lock_keycloak_issued_authorization
                lock_checks = []

                async def probe_locked_rows(conn, **kwargs):
                    await original_lock(conn, **kwargs)
                    for table in (
                        "bind_keycloak_proposal_associations",
                        "bind_keycloak_issuance_claims",
                    ):
                        with pytest.raises(LockNotAvailable):
                            async with pool.connection() as competing:
                                await competing.execute("SET LOCAL lock_timeout = '250ms'")
                                await competing.execute(
                                    f"UPDATE public.{table} SET association_digest = association_digest "
                                    "WHERE business_event_key = %s",
                                    (association.business_event_key,),
                                )
                        lock_checks.append(table)

                # Verify independently authenticated, unprivileged database
                # principals in the disposable database. This is a capability
                # probe, not yet a split-process production deployment.
                from psycopg import AsyncConnection, sql
                from psycopg.errors import InsufficientPrivilege
                from veritas_os.storage.db import build_conninfo

                roles = {
                    name: f"kc_probe_{name}_{uuid4().hex[:12]}"
                    for name in ("association", "issuer", "executor", "reader")
                }
                passwords = {name: token_urlsafe(32) for name in roles}
                created_roles = []
                principal_denials = []
                principal_reads = []
                try:
                    async with pool.connection() as conn:
                        for name, role in roles.items():
                            await conn.execute(sql.SQL(
                                "CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
                                "NOINHERIT NOREPLICATION NOBYPASSRLS PASSWORD {}"
                            ).format(sql.Identifier(role), sql.Literal(passwords[name])))
                            created_roles.append(role)
                            await conn.execute(sql.SQL(
                                "GRANT USAGE ON SCHEMA public TO {}"
                            ).format(sql.Identifier(role)))
                        grants = (
                            ("association", "SELECT, INSERT", "bind_keycloak_proposal_associations"),
                            ("issuer", "SELECT", "bind_keycloak_proposal_associations"),
                            ("issuer", "SELECT, INSERT", "bind_keycloak_issuance_claims"),
                            ("issuer", "UPDATE (state, signature_digest)", "bind_keycloak_issuance_claims"),
                            ("executor", "SELECT", "bind_keycloak_proposal_associations"),
                            ("executor", "SELECT", "bind_keycloak_issuance_claims"),
                            ("reader", "SELECT", "bind_keycloak_proposal_associations"),
                            ("reader", "SELECT", "bind_keycloak_issuance_claims"),
                            ("reader", "SELECT", "bind_authorization_consumptions"),
                            ("reader", "SELECT", "bind_effect_states"),
                            ("reader", "SELECT", "bind_keycloak_dispatch_intents"),
                            ("reader", "SELECT", "bind_sandbox_dispatch_order"),
                            ("executor", "SELECT, INSERT", "bind_authorization_consumptions"),
                            ("executor", "SELECT, INSERT", "bind_effect_states"),
                            ("executor", "SELECT, INSERT (operation_id, intent)", "bind_keycloak_dispatch_intents"),
                            ("executor", "SELECT, INSERT", "bind_sandbox_dispatch_order"),
                        )
                        for name, privileges, table in grants:
                            await conn.execute(sql.SQL("GRANT {} ON public.{} TO {}").format(
                                sql.SQL(privileges), sql.Identifier(table), sql.Identifier(roles[name]),
                            ))
                        await conn.execute(sql.SQL(
                            "GRANT EXECUTE ON FUNCTION public.lock_keycloak_issuance_lineage(text) TO {}"
                        ).format(sql.Identifier(roles["executor"])))
                        await conn.execute(sql.SQL(
                            "GRANT EXECUTE ON FUNCTION public.commit_keycloak_dispatch_order(text,text,text) TO {}"
                        ).format(sql.Identifier(roles["executor"])))

                    # Separate the read-only principal from the trusted evidence
                    # verifier. The verifier is deliberately not counted as an
                    # isolated worker in this stage.
                    roles["verifier"] = f"kc_probe_verifier_{uuid4().hex[:12]}"
                    passwords["verifier"] = token_urlsafe(32)
                    async with pool.connection() as conn:
                        await conn.execute(sql.SQL(
                            "CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
                            "NOINHERIT NOREPLICATION NOBYPASSRLS PASSWORD {}"
                        ).format(sql.Identifier(roles["verifier"]), sql.Literal(passwords["verifier"])))
                        created_roles.append(roles["verifier"])
                        await conn.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(
                            sql.Identifier(roles["verifier"]),
                        ))
                        for name, privileges, table in grants:
                            if name == "reader":
                                await conn.execute(sql.SQL("GRANT {} ON public.{} TO {}").format(
                                    sql.SQL(privileges), sql.Identifier(table), sql.Identifier(roles["verifier"]),
                                ))
                        for signature in (
                            "archive_keycloak_observation(text,text,jsonb,text,text)",
                            "confirm_keycloak_effect(text,integer,text,jsonb,jsonb,integer,timestamptz,text,jsonb,boolean)",
                            "archive_keycloak_receipt_bundle(text,text,jsonb,jsonb,jsonb,jsonb)",
                        ):
                            await conn.execute(sql.SQL("GRANT EXECUTE ON FUNCTION public.{} TO {}").format(
                                sql.SQL(signature), sql.Identifier(roles["verifier"]),
                            ))

                    async def principal_connection(name):
                        return await AsyncConnection.connect(
                            build_conninfo(), user=roles[name], password=passwords[name],
                        )

                    for name in ("association", "issuer", "executor", "reader"):
                        async with await principal_connection(name) as conn:
                            cursor = await conn.execute(
                                "SELECT session_user, current_user, rolsuper, rolcreaterole, "
                                "rolcreatedb, rolreplication, rolbypassrls FROM pg_catalog.pg_roles "
                                "WHERE rolname = current_user"
                            )
                            assert await cursor.fetchone() == (
                                roles[name], roles[name], False, False, False, False, False,
                            )
                            cursor = await conn.execute(
                                "SELECT count(*) FROM public.bind_keycloak_proposal_associations "
                                "WHERE business_event_key = %s", (association.business_event_key,),
                            )
                            assert await cursor.fetchone() == (1,)
                            principal_reads.append(name)

                    # Fresh containers, not forked copies of the credential-bearing
                    # test harness. Supply the login password via stdin only;
                    # neither the host workspace nor secret environment is mounted.
                    probe_image = os.environ["VERITAS_PRINCIPAL_PROBE_IMAGE"]
                    process_probes = []
                    from psycopg.conninfo import conninfo_to_dict

                    db_params = conninfo_to_dict(build_conninfo())
                    assert db_params["host"] in ("localhost", "127.0.0.1")
                    from veritas_os.tests.keycloak_principal_process_probe import verify_probe_environment

                    image_info = json.loads(subprocess.check_output(
                        ["docker", "image", "inspect", probe_image], text=True, timeout=10,
                    ))[0]
                    image_defaults = dict(
                        entry.split("=", 1) for entry in image_info["Config"]["Env"]
                    )
                    assert set(image_defaults) <= {
                        "PATH", "LANG", "LC_ALL", "GPG_KEY", "PYTHON_VERSION",
                        "PYTHON_SHA256", "PYTHON_PIP_VERSION", "PYTHON_SETUPTOOLS_VERSION",
                        "PYTHON_GET_PIP_URL", "PYTHON_GET_PIP_SHA256",
                    }
                    probe_source = Path(__file__).with_name("keycloak_principal_process_probe.py").read_text()
                    cross_principal = {}
                    assert len(set(passwords.values()) | {db_params["password"]}) == 6
                    assert db_params["user"] not in roles.values()
                    for name in ("association", "issuer", "executor", "reader", "verifier"):
                        targets = {other: role for other, role in roles.items() if other != name}
                        targets["owner"] = db_params["user"]
                        container_name = f"kc-principal-{uuid4().hex}"
                        # Password is not placed in the docker command line.
                        env = {
                            "PGHOST": "host.docker.internal",
                            "PGPORT": db_params.get("port", "5432"),
                            "PGDATABASE": db_params["dbname"],
                            "PGUSER": roles[name],
                            "PGCONNECT_TIMEOUT": "5",
                        }
                        try:
                            subprocess.run([
                                "docker", "create", "-i", "--name", container_name,
                                "--network", "bridge", "--add-host", "host.docker.internal:host-gateway",
                                "--user", "65534:65534", "--read-only",
                                "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true",
                                "--pids-limit", "32", "--memory", "128m",
                                *[arg for key, value in env.items() for arg in ("--env", f"{key}={value}")],
                                "--entrypoint", "python3",
                                probe_image, "-c", probe_source, name, json.dumps(targets),
                            ], check=True, capture_output=True, timeout=30)
                            inspection = json.loads(subprocess.check_output(
                                ["docker", "inspect", container_name], text=True, timeout=10,
                            ))[0]
                            config = inspection["HostConfig"]
                            assert not config["Privileged"]
                            assert config["ReadonlyRootfs"]
                            assert config["CapDrop"] == ["ALL"]
                            assert not config["Binds"] and not inspection["Mounts"]
                            assert config["PidMode"] != "host"
                            assert config["NetworkMode"] == "bridge"
                            assert not config["PortBindings"]
                            observed_env = dict(
                                entry.split("=", 1) for entry in inspection["Config"]["Env"]
                            )
                            forbidden = {
                                f"db:{other}": passwords[other]
                                for other in roles if other != name
                            }
                            forbidden.update({
                                "db:owner": db_params["password"],
                                "db:own": passwords[name],
                                "provider:writer": keycloak["writer"],
                                "provider:reader": keycloak["reader"],
                                "provider:audit_reader": keycloak["audit_reader"],
                                "provider:bootstrap": os.environ["KC_BOOTSTRAP_ADMIN_PASSWORD"],
                            })
                            verify_probe_environment(observed_env, env, image_defaults, forbidden)
                            # Reject injected values without starting a container.
                            for label, secret in forbidden.items():
                                injected = {**observed_env, "PGPASSWORD": secret}
                                with pytest.raises(ValueError):
                                    verify_probe_environment(injected, env, image_defaults, forbidden)
                            with pytest.raises(ValueError):
                                verify_probe_environment(
                                    {**observed_env, "UNEXPECTED_SECRET": forbidden["db:owner"]},
                                    env, image_defaults, forbidden,
                                )
                            completed = await asyncio.to_thread(
                                subprocess.run, ["docker", "start", "-a", "-i", container_name],
                                input=passwords[name],
                                check=True, capture_output=True, text=True, timeout=30,
                            )
                            report = json.loads(completed.stdout)
                            assert report["principal"] == name
                            for field in ("authenticated", "unprivileged",
                                          "selected_other_credentials_absent"):
                                assert report[field] is True
                            for field in ("pid_namespace", "mount_namespace", "network_namespace"):
                                assert report[field] != os.readlink(
                                    "/proc/self/ns/" + field.removesuffix("_namespace").replace("mount", "mnt").replace("network", "net")
                                )
                            assert report["role_denials"] == list(targets)
                            assert report["authentication_denials"] == list(targets)
                            cross_principal[name] = {
                                "authenticated": report["authenticated"],
                                "role_denials": report["role_denials"],
                                "authentication_denials": report["authentication_denials"],
                            }
                            # Preserve the legacy four-role evidence schema.
                            if name != "verifier":
                                process_probes.append(name)
                        finally:
                            subprocess.run(
                                ["docker", "rm", "-f", container_name],
                                capture_output=True, timeout=15, check=False,
                            )
                    assert process_probes == ["association", "issuer", "executor", "reader"]
                    assert set(cross_principal) == set(roles)
                    directory = os.getenv("VERITAS_KEYCLOAK_WORKER_EVIDENCE_DIR")
                    if directory:
                        matrix_path = Path(directory) / "cross_principal_boundary.json"
                        matrix_path.parent.mkdir(parents=True, exist_ok=True)
                        matrix_path.write_text(json.dumps({
                            "tested_sha": subprocess.check_output(
                                ["git", "rev-parse", "HEAD"], text=True,
                            ).strip(),
                            "scope": "sequential_disposable_db_probe_containers",
                            "principals": cross_principal,
                        }, indent=2) + "\n", encoding="utf-8")

                    # Existing real rows, not empty-table privilege probes.
                    # Every statement is a real SQL operation with a distinct
                    # authenticated login, and must fail with SQLSTATE 42501.
                    denials = (
                        ("association", "issue", "UPDATE public.bind_keycloak_issuance_claims SET state = state"),
                        ("association", "rewrite_association", "UPDATE public.bind_keycloak_proposal_associations SET association_digest = association_digest"),
                        ("issuer", "rewrite_association", "UPDATE public.bind_keycloak_proposal_associations SET association_digest = association_digest"),
                        ("issuer", "rewrite_authorization_id", "UPDATE public.bind_keycloak_issuance_claims SET authorization_id = authorization_id"),
                        ("issuer", "reserve", "INSERT INTO public.bind_sandbox_dispatch_order (authorization_id, resolution) VALUES ('probe', 'RESERVED')"),
                        ("executor", "rewrite_association", "UPDATE public.bind_keycloak_proposal_associations SET association_digest = association_digest"),
                        ("executor", "rewrite_issuance", "UPDATE public.bind_keycloak_issuance_claims SET signature_digest = signature_digest"),
                        ("executor", "direct_row_lock", "SELECT * FROM public.bind_keycloak_issuance_claims FOR UPDATE"),
                        ("executor", "delete_issuance", "DELETE FROM public.bind_keycloak_issuance_claims"),
                        ("reader", "rewrite_issuance", "UPDATE public.bind_keycloak_issuance_claims SET state = state"),
                        ("reader", "reserve", "INSERT INTO public.bind_sandbox_dispatch_order (authorization_id, resolution) VALUES ('probe', 'RESERVED')"),
                        ("reader", "lock_function", "SELECT * FROM public.lock_keycloak_issuance_lineage('probe')"),
                    )
                    for name, label, statement in denials:
                        with pytest.raises(InsufficientPrivilege) as denied:
                            async with await principal_connection(name) as conn:
                                await conn.execute(statement)
                        assert denied.value.sqlstate == "42501"
                        principal_denials.append(f"{name}:{label}")
                    for name in ("association", "issuer", "executor", "reader"):
                        with pytest.raises(InsufficientPrivilege):
                            async with await principal_connection(name) as conn:
                                await conn.execute(sql.SQL("SET ROLE {}").format(
                                    sql.Identifier("veritas"),
                                ))
                        principal_denials.append(f"{name}:set_owner_role")

                    # Execute the real application functions against distinct
                    # authenticated pools. The test harness owns both credentials;
                    # deployment process isolation is a separate requirement.
                    from psycopg_pool import AsyncConnectionPool
                    from veritas_os.storage import db

                    async def run_as(name, operation):
                        async with AsyncConnectionPool(
                            conninfo=build_conninfo(),
                            kwargs={"user": roles[name], "password": passwords[name]},
                            min_size=1, max_size=2, open=False,
                        ) as restricted_pool:
                            async with restricted_pool.connection() as conn:
                                cursor = await conn.execute("SELECT session_user, current_user")
                                assert await cursor.fetchone() == (roles[name], roles[name])

                            async def restricted_get_pool():
                                return restricted_pool

                            with pytest.MonkeyPatch.context() as patch:
                                patch.setattr(db, "get_pool", restricted_get_pool)
                                return await operation()

                    principal_event = f"principal-{uuid4()}"
                    principal_proposal = str(uuid4())
                    from veritas_os.policy.keycloak_proposal_association import KeycloakProposalAssociation
                    from dataclasses import asdict

                    worker_image = os.environ["VERITAS_ASSOCIATION_WORKER_IMAGE"]
                    worker_defaults = dict(
                        entry.split("=", 1) for entry in json.loads(subprocess.check_output(
                            ["docker", "image", "inspect", worker_image], text=True, timeout=10,
                        ))[0]["Config"]["Env"]
                    )
                    assert set(worker_defaults) <= set(image_defaults) | {"PYTHONDONTWRITEBYTECODE"}
                    worker_env = {
                        "PGHOST": "host.docker.internal", "PGPORT": db_params.get("port", "5432"),
                        "PGDATABASE": db_params["dbname"], "PGUSER": roles["association"],
                        "PGCONNECT_TIMEOUT": "5",
                    }
                    worker_forbidden = {f"db:{name}": passwords[name] for name in roles}
                    worker_forbidden.update({
                        "db:owner": db_params["password"],
                        "provider:writer": keycloak["writer"],
                        "provider:reader": keycloak["reader"],
                        "provider:audit_reader": keycloak["audit_reader"],
                        "provider:bootstrap": os.environ["KC_BOOTSTRAP_ADMIN_PASSWORD"],
                    })
                    worker_names = {}
                    worker_processes = {}
                    lifecycle = []
                    original_pids = None

                    async def send_worker(proc, message):
                        proc.stdin.write(message)
                        await proc.stdin.drain()

                    async def receive_worker(proc, timeout=90):
                        raw = await asyncio.wait_for(proc.stdout.readline(), timeout=timeout)
                        assert raw, "worker closed output before report"
                        return json.loads(raw)

                    async def start_worker(name):
                        container = f"kc-{name}-{uuid4().hex}"
                        env = {**worker_env, "PGUSER": roles[name]}
                        subprocess.run([
                            "docker", "create", "-i", "--name", container,
                            "--network", "bridge", "--add-host", "host.docker.internal:host-gateway",
                            "--user", "65534:65534", "--read-only", "--cap-drop", "ALL",
                            "--security-opt", "no-new-privileges:true", "--pids-limit", "64",
                            "--memory", "512m",
                            *[arg for key, value in env.items() for arg in ("--env", f"{key}={value}")],
                            "--entrypoint", "python3", worker_image, "-m",
                            f"veritas_os.tests.keycloak_{name}_process",
                        ], check=True, capture_output=True, timeout=30)
                        worker_names[name] = container
                        info = json.loads(subprocess.check_output(
                            ["docker", "inspect", container], text=True, timeout=10,
                        ))[0]
                        cfg = info["HostConfig"]
                        assert not cfg["Privileged"] and cfg["ReadonlyRootfs"]
                        assert cfg["CapDrop"] == ["ALL"] and not cfg["Binds"] and not info["Mounts"]
                        assert cfg["PidMode"] != "host" and cfg["NetworkMode"] == "bridge"
                        assert not cfg["PortBindings"]
                        verify_probe_environment(
                            dict(entry.split("=", 1) for entry in info["Config"]["Env"]),
                            env, worker_defaults, worker_forbidden,
                        )
                        proc = await asyncio.create_subprocess_exec(
                            "docker", "start", "-a", "-i", container,
                            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                            stderr=asyncio.subprocess.DEVNULL, limit=8 * 1024 * 1024,
                        )
                        worker_processes[name] = proc
                        assert await receive_worker(proc, 60) == {"ready": name}

                    def checkpoint_workers(stage):
                        nonlocal original_pids
                        assert len(worker_names) == len(worker_processes) == 4
                        assert all(proc.returncode is None for proc in worker_processes.values())
                        inspected = json.loads(subprocess.check_output(
                            ["docker", "inspect", *worker_names.values()], text=True, timeout=10,
                        ))
                        assert len(inspected) == 4
                        states = {info["Name"].lstrip("/"): info["State"] for info in inspected}
                        pids = {}
                        for name, container in worker_names.items():
                            state = states[container]
                            assert state["Running"] and not state["Restarting"] and state["Pid"] > 0
                            pids[name] = state["Pid"]
                        assert len(set(pids.values())) == 4
                        if original_pids is None:
                            original_pids = pids
                        assert pids == original_pids
                        lifecycle.append(stage)

                    async def deliver(name, payload, allowed):
                        raw = json.dumps(payload) if isinstance(payload, dict) else payload
                        for label, secret in worker_forbidden.items():
                            if label not in allowed:
                                assert secret not in raw
                        await send_worker(worker_processes[name], raw.encode() + b"\n")

                    for name in ("association", "issuer", "executor", "verifier"):
                        await start_worker(name)
                    checkpoint_workers("all_ready")
                    # Provision the issuer public key before the association is
                    # requested. This is an ordering prerequisite for a pinned
                    # deployment, not yet a pinned deployment itself.
                    issuer_proc = worker_processes["issuer"]
                    await send_worker(issuer_proc, b"begin\n")
                    hello = await receive_worker(issuer_proc, 30)
                    assert set(hello) == {"public_key"}
                    public_key = bytes.fromhex(hello["public_key"])
                    assert len(public_key) == 32
                    issuer_public_key_digest = sha256_of_canonical_json({
                        "domain": "keycloak-lab-issuer-public-key/v1",
                        "public_key_hex": public_key.hex(),
                    })
                    checkpoint_workers("issuer_key_ready")
                    from veritas_os.tests.test_live_adapter_bind_authorization import _bind_signature_setup
                    from veritas_os.tests.keycloak_issuer_process import pin_issuer_public_key
                    from veritas_os.policy.native_issuer_trust_anchor import issuer_trust_digest

                    # Provision the issuer policy independently of the proposal
                    # and before deriving its signed deployment reference.
                    template_authorizer, template, template_signer = _bind_signature_setup()
                    template = replace(
                        template,
                        authorization_issuer_signature_verifier=replace(
                            template.authorization_issuer_signature_verifier,
                            authorization_artifact_version="v2",
                        ),
                    )
                    template = pin_issuer_public_key(template, public_key)
                    issuer_pin = issuer_trust_digest(template)
                    del template, template_authorizer, template_signer
                    principal_deployment = replace(deployment, issuer_trust_pin=issuer_pin)
                    assert principal_deployment.digest() != deployment.digest()
                    checkpoint_workers("issuer_trust_pinned")
                    worker_proc = worker_processes["association"]
                    await send_worker(worker_proc, b"begin\n")
                    worker_input = json.dumps({
                        "password": passwords["association"], "event_id": principal_event,
                        "proposal_id": principal_proposal, "deployment": asdict(principal_deployment),
                    })
                    await deliver("association", worker_input, {"db:association"})
                    worker_report = await receive_worker(worker_proc)
                    checkpoint_workers("association_report")
                    for field, namespace in (("pid_namespace", "pid"), ("mount_namespace", "mnt"),
                                             ("network_namespace", "net")):
                        assert worker_report[field] != os.readlink(f"/proc/self/ns/{namespace}")
                    assert worker_report["duplicate_rejected"] is True
                    assert worker_report["denials"] == ["issue", "consume", "reserve", "confirm", "receipt"]
                    principal_association = KeycloakProposalAssociation(**worker_report["association"])
                    assert principal_association.event_id == principal_event
                    assert principal_association.proposal_id == principal_proposal
                    # Independently reload the committed record through the actual
                    # production verification path before issuance.
                    assert await get_keycloak_proposal_association(
                        principal_association.business_event_key, deployment=principal_deployment,
                    ) == principal_association
                    async with pool.connection() as conn:
                        cursor = await conn.execute(
                            "SELECT count(*) FROM public.bind_keycloak_proposal_associations "
                            "WHERE business_event_key = %s", (principal_association.business_event_key,),
                        )
                        assert await cursor.fetchone() == (1,)
                        cursor = await conn.execute(
                            "SELECT count(*) FROM public.bind_keycloak_issuance_claims "
                            "WHERE business_event_key = %s", (principal_association.business_event_key,),
                        )
                        assert await cursor.fetchone() == (0,)
                    assert posts == [] and received_requests == []
                    principal_attempt, principal_binding, principal_prepared = issue(
                        tmp_path / "principal-issuance", event_id=principal_event,
                        attempt_id=principal_association.attempt_id, deployment=principal_deployment, prepare_only=True,
                    )
                    from veritas_os.tests.keycloak_issuer_process import (
                        FixtureRevocationChecker, encode, decode,
                    )
                    from veritas_os.policy.native_bind_authorization import verify_native_bind_authorization

                    _, anchors, unused_signer, packet, signed_decision, begin, end_at = principal_prepared
                    assert public_key != unused_signer.private_key.public_key().public_bytes_raw()
                    # The fixture's unrelated issuer key is never trusted for this
                    # operation. Pin only the public key of the launched worker.
                    anchors = {
                        **anchors,
                        "trust_inputs": pin_issuer_public_key(anchors["trust_inputs"], public_key),
                        "governance_inputs": replace(
                            anchors["governance_inputs"],
                            authority_revocation_checker=FixtureRevocationChecker(),
                        ),
                    }
                    assert issuer_trust_digest(anchors["trust_inputs"]) == issuer_pin
                    assert principal_association.deployment_policy_digest == principal_deployment.digest()
                    public_anchors = encode(anchors)
                    assert encode(decode(public_anchors)) == public_anchors
                    issuer_input = json.dumps({
                        "password": passwords["issuer"], "event_id": principal_event,
                        "attempt_id": principal_attempt, "deployment": encode(principal_deployment),
                        "anchors": public_anchors, "risk": encode(packet),
                        "decision": signed_decision, "begin": begin.isoformat(), "end": end_at.isoformat(),
                    })
                    await deliver("issuer", issuer_input, {"db:issuer"})
                    issuer_probe = await receive_worker(issuer_proc)
                    assert set(issuer_probe) == {
                        "issuer_trust_denials", "governed_sign_calls",
                        "alternate_artifact", "alternate_public_key",
                    }
                    assert issuer_probe["issuer_trust_denials"] == {
                        "alternate_key_and_policy": "ETR_ISSUER_PIN_MISMATCH",
                        "pin_changed": "ETR_ISSUER_PIN_MISMATCH",
                        "pin_removed": "KPA_ASSOCIATION_MISMATCH",
                        "pin_and_trust_replaced": "KPA_ASSOCIATION_MISMATCH",
                    }
                    assert issuer_probe["governed_sign_calls"] == 0
                    alternate_public_key = bytes.fromhex(issuer_probe["alternate_public_key"])
                    assert len(alternate_public_key) == 32 and alternate_public_key != public_key
                    alternate_trust = pin_issuer_public_key(anchors["trust_inputs"], alternate_public_key)
                    alternate_artifact = verify_native_bind_authorization(
                        issuer_probe["alternate_artifact"], **{**anchors, "trust_inputs": alternate_trust},
                    )
                    assert issuer_trust_digest(alternate_trust) != issuer_pin
                    async with pool.connection() as conn:
                        cursor = await conn.execute(
                            "SELECT count(*) FROM public.bind_keycloak_issuance_claims WHERE business_event_key = %s",
                            (principal_association.business_event_key,),
                        )
                        assert await cursor.fetchone() == (0,)
                    assert posts == [] and received_requests == []
                    checkpoint_workers("issuer_trust_denials")
                    await send_worker(issuer_proc, b"continue\n")
                    issuer_report = await receive_worker(issuer_proc)
                    if "error" in issuer_report:
                        # The worker emits only fixed metadata on failure.
                        # Validate its shape before showing any diagnostic.
                        try:
                            diagnostic = issuer_report
                        except (ValueError, UnicodeError):
                            diagnostic = {}
                        allowed_stages = {
                            "startup", "stdin", "decode_anchors", "pin_check",
                            "deployment", "database_pool", "database_identity",
                            "decode_risk", "preflight_source", "preflight_issuer", "issue", "duplicate", "report",
                            "denial_associate", "denial_consume", "denial_reserve",
                            "denial_confirm", "denial_receipt",
                        }
                        stage = diagnostic.get("stage") if isinstance(diagnostic, dict) else None
                        safe_stage = stage if stage in allowed_stages else "unknown"
                        frames = diagnostic.get("frames", []) if isinstance(diagnostic, dict) else []
                        locations = []
                        for frame in frames:
                            name = frame.get("file", "")
                            line = frame.get("line")
                            if (
                                name in {
                                    "keycloak_issuer_process.py", "keycloak_issuance_claim.py",
                                    "native_bind_authorization.py", "keycloak_proposal_association.py",
                                    "live_adapter_bind_authorization.py",
                                    "live_adapter_bind_authorization_validation.py",
                                    "promotion_requirement_runtime_risk.py",
                                }
                                and type(line) is int and 0 < line < 100000
                            ):
                                locations.append(f"{name}:{line}")
                        code = diagnostic.get("code") if isinstance(diagnostic, dict) else None
                        allowed_codes = {
                            "KIC_PROFILE_REQUIRED", "KIC_SIGNED_REQUEST_MISMATCH",
                            "KIC_CLAIM_REJECTED", "KIC_ISSUANCE_FAILED_OR_UNKNOWN",
                            "KIC_FINALIZATION_UNKNOWN", "KIC_RESTORE_PENDING",
                            "KPA_ASSOCIATION_REQUIRED", "KPA_ASSOCIATION_REQUEST_MISMATCH",
                            "KPA_ASSOCIATION_MISMATCH", "KPA_READ_FAILED",
                            "NABA_INDEPENDENT_INPUTS_REQUIRED", "NABA_RECONSTRUCTION_MISMATCH",
                            "NABA_VALIDITY_OUTSIDE_CURRENT_RISK", "LABA_SIGNATURE_INVALID",
                            "LABA_AUTHORITY_VERIFICATION_FAILED", "LABA_HUMAN_APPROVAL_REQUIRED",
                            "PRRR_RECONSTRUCTION_MISMATCH", "PRRR_RISK_NOT_ACCEPTABLE",
                        }
                        safe_code = code if isinstance(code, str) and code in allowed_codes else "UNCLASSIFIED"
                        pytest.fail(
                            f"isolated issuer failed: {safe_stage}; code={safe_code}; locations={locations}"
                        )
                    checkpoint_workers("issuer_report")
                    assert set(issuer_report) == {
                        "artifact", "sign_calls", "duplicate_rejected", "denials", "issuer_trust_denials",
                        "pid_namespace", "mount_namespace", "network_namespace",
                    }
                    for field, namespace in (("pid_namespace", "pid"), ("mount_namespace", "mnt"),
                                             ("network_namespace", "net")):
                        assert issuer_report[field] != os.readlink(f"/proc/self/ns/{namespace}")
                    assert issuer_report["issuer_trust_denials"] == issuer_probe["issuer_trust_denials"]
                    assert issuer_report["sign_calls"] == 1
                    assert issuer_report["duplicate_rejected"] is True
                    assert issuer_report["denials"] == ["associate", "consume", "reserve", "confirm", "receipt"]
                    principal_artifact = verify_native_bind_authorization(
                        issuer_report["artifact"], **anchors,
                    )
                    assert anchors["trust_inputs"].authorization_issuer_signature_verifier.trusted_public_keys == {
                        principal_artifact.authorization_issuer_signer.key_id: public_key,
                    }
                    assert issuer_public_key_digest == sha256_of_canonical_json({
                        "domain": "keycloak-lab-issuer-public-key/v1",
                        "public_key_hex": public_key.hex(),
                    })
                    # Downstream verification uses public anchors only, not the
                    # unrelated private signer from the legacy fixture.
                    principal_prepared = (None, anchors, None, packet, signed_decision, begin, end_at)
                    del unused_signer
                    assert posts == [] and received_requests == []

                    # The issuer has column UPDATE grants, but the transition
                    # trigger rejects valid-shaped backward and replacement writes.
                    transition_denials = []
                    for label, statement, parameters in (
                        ("backward", "UPDATE public.bind_keycloak_issuance_claims "
                         "SET state = 'CLAIMED_UNKNOWN', signature_digest = NULL "
                         "WHERE business_event_key = %s", (principal_association.business_event_key,)),
                        ("replace_signature", "UPDATE public.bind_keycloak_issuance_claims "
                         "SET signature_digest = %s WHERE business_event_key = %s",
                         ("0" * 64, principal_association.business_event_key)),
                        ("direct_issued_insert", "INSERT INTO public.bind_keycloak_issuance_claims "
                         "(business_event_key, association_digest, authorization_id, state, signature_digest) "
                         "VALUES (%s, %s, %s, 'ISSUED', %s)",
                         (bypass_association.business_event_key, bypass_association.association_digest,
                          bypass[2].authorization_id, "0" * 64)),
                    ):
                        with pytest.raises(InsufficientPrivilege, match="Keycloak issuance transition forbidden"):
                            async with await principal_connection("issuer") as conn:
                                await conn.execute(statement, parameters)
                        transition_denials.append(label)
                    async with await principal_connection("reader") as conn:
                        cursor = await conn.execute(
                            "SELECT state, authorization_id, signature_digest "
                            "FROM public.bind_keycloak_issuance_claims WHERE business_event_key = %s",
                            (principal_association.business_event_key,),
                        )
                        from veritas_os.security.hash import sha256_hex

                        assert await cursor.fetchone() == (
                            "ISSUED", principal_artifact.authorization_id,
                            sha256_hex(principal_artifact.authorization_signature.encode("ascii")),
                        )
                        cursor = await conn.execute(
                            "SELECT count(*) FROM public.bind_keycloak_issuance_claims "
                            "WHERE business_event_key = %s", (bypass_association.business_event_key,),
                        )
                        assert await cursor.fetchone() == (0,)
                    assert posts == [] and received_requests == []

                    # The restricted executor can still take the real row
                    # locks via the narrowly scoped SECURITY DEFINER function.
                    async with await principal_connection("executor") as conn:
                        await probe_locked_rows(
                            conn, event_id=event_id, attempt_id=association.attempt_id,
                            deployment=deployment, verified=first[2],
                        )
                    assert len(lock_checks) == 2
                    lock_checks.clear()

                    executor_denials = []
                    for label, statement in (
                        ("rewrite_consumption", "UPDATE public.bind_authorization_consumptions SET record = record"),
                        ("rewrite_effect", "UPDATE public.bind_effect_states SET state = state"),
                        ("rewrite_order", "UPDATE public.bind_sandbox_dispatch_order SET resolution = resolution"),
                        ("rewrite_intent", "UPDATE public.bind_keycloak_dispatch_intents SET intent = intent"),
                        ("delete_consumption", "DELETE FROM public.bind_authorization_consumptions"),
                        ("delete_effect", "DELETE FROM public.bind_effect_states"),
                    ):
                        with pytest.raises(InsufficientPrivilege):
                            async with await principal_connection("executor") as conn:
                                await conn.execute(statement)
                        executor_denials.append(label)
                    for name in ("association", "issuer", "reader"):
                        with pytest.raises(InsufficientPrivilege):
                            async with await principal_connection(name) as conn:
                                await conn.execute(
                                    "SELECT * FROM public.commit_keycloak_dispatch_order(%s,%s,%s)",
                                    (principal_artifact.authorization_id, "probe", "0" * 64),
                                )
                        executor_denials.append(f"{name}:commit_function")

                    # The real executor remains fixed to loopback TLS. Expose only
                    # a disposable TLS peer on the Docker bridge gateway; the
                    # worker's byte relay does not terminate or weaken TLS.
                    gateway = subprocess.check_output(
                        ["docker", "network", "inspect", "bridge", "--format",
                         "{{(index .IPAM.Config 0).Gateway}}"],
                        text=True, timeout=10,
                    ).strip()
                    from ipaddress import IPv4Address
                    from veritas_os.policy.keycloak_lab_executor import KeycloakLabDispatchObservation

                    assert IPv4Address(gateway).is_private
                    executor_peer = await asyncio.start_server(forward, gateway, 0, ssl=tls)
                    executor_proc = worker_processes["executor"]
                    try:
                        await send_worker(executor_proc, b"begin\n")
                        executor_input = json.dumps({
                            "password": passwords["executor"],
                            "writer_token": keycloak["writer"],
                            "event_id": principal_event, "attempt_id": principal_attempt,
                            "deployment": encode(principal_deployment),
                            "anchors": encode(principal_prepared[1]),
                            "artifact": principal_artifact.model_dump(mode="json"),
                            "relay_port": executor_peer.sockets[0].getsockname()[1],
                            "alternate_artifact": alternate_artifact.model_dump(mode="json"),
                            "alternate_public_key": alternate_public_key.hex(),
                        })
                        await deliver("executor", executor_input, {"db:executor", "provider:writer"})
                        trust_probe = await receive_worker(executor_proc, 90)
                        assert trust_probe == {
                            "alternate_denials": [
                                "alternate_original_trust", "alternate_replaced_trust",
                                "alternate_replaced_pin_and_trust", "alternate_removed_pin",
                            ],
                            "trust_denials": [
                                "public_key_replaced", "key_and_policy_replaced",
                                "pin_changed", "pin_removed", "pin_and_trust_replaced",
                            ],
                            "credential_resolutions": 0, "lock_calls": 0,
                            "consumption_absent": True,
                        }
                        assert posts == [] and received_requests == []
                        async with pool.connection() as conn:
                            for table in ("bind_authorization_consumptions", "bind_sandbox_dispatch_order"):
                                cursor = await conn.execute(
                                    f"SELECT count(*) FROM public.{table} WHERE authorization_id = %s",
                                    (principal_artifact.authorization_id,),
                                )
                                assert await cursor.fetchone() == (0,)
                                cursor = await conn.execute(
                                    f"SELECT count(*) FROM public.{table} WHERE authorization_id = %s",
                                    (alternate_artifact.authorization_id,),
                                )
                                assert await cursor.fetchone() == (0,)
                        checkpoint_workers("executor_trust_denials")
                        await send_worker(executor_proc, b"continue\n")
                        # Keep the existing four actual competing UPDATE denials:
                        # two rows for each product lock invocation in the worker.
                        for index in (1, 2):
                            message = json.loads(await asyncio.wait_for(
                                executor_proc.stdout.readline(), timeout=90,
                            ))
                            assert message == {"lock_probe": index}, "isolated executor lock probe failed"
                            checkpoint_workers(f"executor_lock_{index}")
                            assert posts == [] and received_requests == []
                            for table in ("bind_keycloak_proposal_associations", "bind_keycloak_issuance_claims"):
                                with pytest.raises(LockNotAvailable):
                                    async with pool.connection() as competing:
                                        await competing.execute("SET LOCAL lock_timeout = '250ms'")
                                        await competing.execute(
                                            f"UPDATE public.{table} SET association_digest = association_digest "
                                            "WHERE business_event_key = %s",
                                            (principal_association.business_event_key,),
                                        )
                                lock_checks.append(table)
                            executor_proc.stdin.write(b"continue\n")
                            await executor_proc.stdin.drain()
                        executor_report = json.loads(await asyncio.wait_for(
                            executor_proc.stdout.readline(), timeout=90,
                        ))
                        checkpoint_workers("executor_report")
                        assert set(executor_report) == {
                            "result", "negative_rejected", "replay_rejected", "credential_resolutions",
                            "lock_calls", "trust_denials", "alternate_denials", "pid_namespace", "mount_namespace", "network_namespace",
                        }
                        for field, namespace in (("pid_namespace", "pid"), ("mount_namespace", "mnt"),
                                                 ("network_namespace", "net")):
                            assert executor_report[field] != os.readlink(f"/proc/self/ns/{namespace}")
                        assert executor_report["trust_denials"] == trust_probe["trust_denials"]
                        assert executor_report["alternate_denials"] == trust_probe["alternate_denials"]
                        assert executor_report["negative_rejected"] is True
                        assert executor_report["replay_rejected"] is True
                        assert executor_report["credential_resolutions"] == 1
                        assert executor_report["lock_calls"] == 2
                        result = KeycloakLabDispatchObservation(**executor_report["result"])
                    finally:
                        executor_peer.close()
                        await executor_peer.wait_closed()

                    assert result.observation == "HTTP_204_UNVERIFIED"
                    assert len(lock_checks) == 4
                    async with pool.connection() as conn:
                        cursor = await conn.execute(
                            "SELECT count(*) FROM public.bind_authorization_consumptions WHERE authorization_id = %s",
                            (principal_artifact.authorization_id,),
                        )
                        assert await cursor.fetchone() == (1,)
                        cursor = await conn.execute(
                            "SELECT resolution FROM public.bind_sandbox_dispatch_order WHERE authorization_id = %s",
                            (principal_artifact.authorization_id,),
                        )
                        assert await cursor.fetchone() == (KeycloakDispatchOrder.COMMITTED.value,)

                    reconciliation_denials = []
                    for label, statement in (
                        ("insert_consumption", "INSERT INTO public.bind_authorization_consumptions SELECT * FROM public.bind_authorization_consumptions"),
                        ("insert_effect", "INSERT INTO public.bind_effect_states SELECT * FROM public.bind_effect_states"),
                        ("insert_order", "INSERT INTO public.bind_sandbox_dispatch_order SELECT * FROM public.bind_sandbox_dispatch_order"),
                        ("rewrite_effect", "UPDATE public.bind_effect_states SET state = state"),
                        ("rewrite_observation", "UPDATE public.bind_keycloak_dispatch_intents SET reconciliation_observation = NULL"),
                        ("rewrite_receipt", "UPDATE public.bind_keycloak_dispatch_intents SET receipt_bundle = NULL"),
                        ("rewrite_issuance", "UPDATE public.bind_keycloak_issuance_claims SET state = state"),
                    ):
                        with pytest.raises(InsufficientPrivilege):
                            async with await principal_connection("reader") as conn:
                                await conn.execute(statement)
                        reconciliation_denials.append(label)
                    for name in ("association", "issuer", "executor"):
                        for label, statement in (
                            ("archive", "SELECT * FROM public.archive_keycloak_observation(NULL,NULL,NULL,NULL,NULL)"),
                            ("confirm", "SELECT * FROM public.confirm_keycloak_effect(NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL)"),
                            ("receipt", "SELECT public.archive_keycloak_receipt_bundle(NULL,NULL,NULL,NULL,NULL,NULL)"),
                        ):
                            with pytest.raises(InsufficientPrivilege):
                                async with await principal_connection(name) as conn:
                                    await conn.execute(statement)
                            reconciliation_denials.append(f"{name}:{label}")

                    effect = await PostgresAtomicEffectStateStore().get(result.operation_id)
                    assert effect is not None
                    # Characterize the actual restricted reader's SQL boundary.
                    # Every counterexample is rolled back, and the ordinary
                    # provider-backed positive control runs against intact data.
                    from psycopg.types.json import Jsonb

                    intent = await get_keycloak_dispatch_intent(effect.operation_id)
                    assert intent is not None
                    assert intent.deployment_policy_digest == principal_deployment.digest()
                    assert intent.approved_reference == principal_binding.reference
                    pending = effect.model_dump(mode="json")
                    reader_boundary = {}
                    synthetic = {
                        "format_version": "keycloak-reconciliation-observation/v1",
                        "reservation_record_hash": effect.record_hash,
                        "approved_reference": intent.approved_reference,
                        "attempt_id": intent.attempt_id,
                        "audit_event_id": str(uuid4()),
                        "audit_event_digest": "0" * 64,
                        "direct_mapping_digest": sha256_of_canonical_json({
                            "id": intent.target.role_id, "name": intent.target.role_name,
                        }),
                        "mapping_observed_at": datetime.now(UTC).isoformat(),
                    }

                    async def archive_probe(conn, observation):
                        try:
                            async with conn.transaction():
                                return await archive_call(conn, observation)
                        except InsufficientPrivilege as exc:
                            assert exc.sqlstate == "42501"
                            return False

                    async def archive_call(conn, observation):
                        cursor = await conn.execute(
                            "SELECT * FROM public.archive_keycloak_observation(%s,%s,%s,%s,%s)",
                            (effect.operation_id, effect.record_hash, Jsonb(observation),
                             intent.approved_reference, intent.attempt_id),
                        )
                        return await cursor.fetchone() is not None

                    async def confirm_probe(conn, observation, require_commitment):
                        try:
                            async with conn.transaction():
                                return await confirm_call(conn, observation, require_commitment)
                        except InsufficientPrivilege as exc:
                            assert exc.sqlstate == "42501"
                            return False

                    async def confirm_call(conn, observation, require_commitment):
                        now = datetime.now(UTC).isoformat()
                        candidate = {
                            **pending, "state": "CONFIRMED_EFFECT",
                            "revision": effect.revision + 1, "updated_at": now,
                            "reason_code": "KEYCLOAK_AUDIT_AND_DIRECT_MAPPING_REVERIFIED",
                            "reconciliation_evidence_hash": "0" * 64,
                        }
                        candidate.pop("record_hash")
                        digest = sha256_of_canonical_json(candidate)
                        candidate["record_hash"] = digest
                        cursor = await conn.execute(
                            "SELECT * FROM public.confirm_keycloak_effect(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                            (effect.operation_id, effect.revision, effect.record_hash,
                             Jsonb(pending), Jsonb(observation), candidate["revision"],
                             datetime.fromisoformat(now), digest, Jsonb(candidate), require_commitment),
                        )
                        return await cursor.fetchone() is not None

                    async with await principal_connection("reader") as conn:
                        async with conn.transaction(force_rollback=True):
                            reader_boundary["confirmation_without_observation_accepted"] = await confirm_probe(
                                conn, synthetic, True,
                            )
                    async with await principal_connection("reader") as conn:
                        async with conn.transaction(force_rollback=True):
                            reader_boundary["malformed_observation_accepted"] = await archive_probe(conn, {})
                    async with await principal_connection("reader") as conn:
                        async with conn.transaction(force_rollback=True):
                            archived = await archive_probe(conn, synthetic)
                            reader_boundary["unverified_observation_accepted"] = archived
                            reader_boundary["unverified_confirmation_accepted"] = (
                                await confirm_probe(conn, synthetic, True)
                            )

                    # Owner-only fault injection: emulate a reserved but not
                    # committed ordering row for this disposable operation.
                    # The independently authenticated reader receives no owner
                    # credentials; restore the original ordering in all cases.
                    async with pool.connection() as conn:
                        cursor = await conn.execute(
                            "UPDATE public.bind_sandbox_dispatch_order SET resolution=%s "
                            "WHERE authorization_id=%s AND resolution=%s RETURNING authorization_id",
                            (KeycloakDispatchOrder.RESERVED.value, effect.authorization_id,
                             KeycloakDispatchOrder.COMMITTED.value),
                        )
                        assert await cursor.fetchone() == (effect.authorization_id,)
                    try:
                        for flag, label in (
                            (True, "uncommitted_confirmation_required_accepted"),
                            (False, "uncommitted_confirmation_optional_accepted"),
                        ):
                            async with await principal_connection("reader") as conn:
                                async with conn.transaction(force_rollback=True):
                                    await archive_probe(conn, synthetic)
                                    reader_boundary[label] = (
                                        await confirm_probe(conn, synthetic, flag)
                                    )
                        # Exercise the actual stored-order guard with the trusted
                        # verifier, not merely a role without function privileges.
                        for flag in (True, False):
                            async with await principal_connection("verifier") as conn:
                                async with conn.transaction(force_rollback=True):
                                    assert await archive_call(conn, synthetic)
                                    assert not await confirm_call(conn, synthetic, flag)
                    finally:
                        async with pool.connection() as conn:
                            cursor = await conn.execute(
                                "UPDATE public.bind_sandbox_dispatch_order SET resolution=%s "
                                "WHERE authorization_id=%s AND resolution=%s RETURNING authorization_id",
                                (KeycloakDispatchOrder.COMMITTED.value, effect.authorization_id,
                                 KeycloakDispatchOrder.RESERVED.value),
                            )
                            assert await cursor.fetchone() == (effect.authorization_id,)
                    assert await PostgresAtomicEffectStateStore().get(effect.operation_id) == effect
                    assert await get_keycloak_reconciliation_observation(effect.operation_id) is None
                    assert posts == [principal_binding.body] and len(received_requests) == 1
                    reader_boundary["pending_state_restored"] = True

                    # Reader cannot assume the separately authenticated verifier.
                    with pytest.raises(InsufficientPrivilege):
                        async with await principal_connection("reader") as conn:
                            await conn.execute(sql.SQL("SET ROLE {}").format(
                                sql.Identifier(roles["verifier"]),
                            ))
                    # Fixed read-only bridge proxy. The harness remains trusted
                    # for transport; no writer credential is delivered to the worker.
                    from urllib.parse import parse_qs, urlsplit

                    read_requests = []
                    audit_path = f"/admin/realms/{keycloak['realm']}/admin-events"
                    mapping_path = urlsplit(principal_binding.endpoint_url).path

                    async def read_forward(reader, writer):
                        try:
                            raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
                            request, *lines = raw.decode("ascii").split("\r\n")[:-2]
                            method, raw_path, _ = request.split(" ")
                            parsed = urlsplit(raw_path)
                            headers = {key.lower(): value for key, value in
                                       (line.split(": ", 1) for line in lines)}
                            assert method == "GET" and not parsed.netloc and not parsed.scheme
                            assert headers.get("content-length", "0") == "0"
                            assert "transfer-encoding" not in headers
                            if parsed.path == audit_path:
                                assert headers["authorization"] == "Bearer " + keycloak["audit_reader"]
                                assert parse_qs(parsed.query) == {
                                    "resourcePath": [bridge.audit_path], "max": [str(AUDIT_PAGE_LIMIT)],
                                }
                            else:
                                assert parsed.path == mapping_path and not parsed.query
                                assert headers["authorization"] == "Bearer " + keycloak["reader"]
                            read_requests.append(parsed.path)
                            response = await upstream.get(
                                raw_path, headers={"Authorization": headers["authorization"]},
                            )
                            assert response.status_code == 200
                            body = response.content
                            writer.write(
                                f"HTTP/1.1 200 OK\r\nContent-Length: {len(body)}\r\n"
                                "Content-Type: application/json\r\nConnection: close\r\n\r\n".encode()
                                + body
                            )
                            await writer.drain()
                        finally:
                            writer.close()
                            await writer.wait_closed()

                    verifier_peer = await asyncio.start_server(read_forward, gateway, 0)
                    verifier_proc = worker_processes["verifier"]
                    try:
                        await send_worker(verifier_proc, b"begin\n")
                        verifier_input = json.dumps({
                            "password": passwords["verifier"], "reader_token": keycloak["reader"],
                            "audit_token": keycloak["audit_reader"], "operation_id": effect.operation_id,
                            "reservation_hash": effect.record_hash, "deployment": encode(principal_deployment),
                            "anchors": encode(principal_prepared[1]),
                            "artifact": principal_artifact.model_dump(mode="json"),
                            "read_port": verifier_peer.sockets[0].getsockname()[1],
                        })
                        await deliver("verifier", verifier_input, {
                            "db:verifier", "provider:reader", "provider:audit_reader",
                        })
                        checkpoint = json.loads(await asyncio.wait_for(verifier_proc.stdout.readline(), timeout=90))
                        assert set(checkpoint) == {"confirmation_hash"}, (
                            "isolated verifier checkpoint failed: " + str(checkpoint.get("stage"))
                        )
                        assert checkpoint["confirmation_hash"] is not None
                        checkpoint_workers("verifier_confirmation")
                        assert await db.get_pool() is pool
                        # Test first-write receipt admission against genuine
                        # confirmed lineage before publishing the legitimate bundle.
                        confirmation = await read_verified_keycloak_confirmation(effect.operation_id)
                        assert confirmation is not None
                        confirmed_record = confirmation.record.model_dump(mode="json")
                        stored_intent = confirmation.intent.model_dump(mode="json")
                        stored_observation = confirmation.observation.model_dump(mode="json")

                        async def receipt_probe(conn, payload):
                            try:
                                async with conn.transaction():
                                    await receipt_call(conn, payload)
                            except InsufficientPrivilege as exc:
                                assert exc.sqlstate == "42501"
                            cursor = await conn.execute(
                                "SELECT receipt_bundle FROM public.bind_keycloak_dispatch_intents "
                                "WHERE operation_id=%s", (effect.operation_id,),
                            )
                            return (await cursor.fetchone())[0]

                        async def receipt_call(conn, payload):
                            await conn.execute(
                                "SELECT public.archive_keycloak_receipt_bundle(%s,%s,%s,%s,%s,%s)",
                                (effect.operation_id, confirmation.record.record_hash,
                                 Jsonb(confirmed_record), Jsonb(payload), Jsonb(stored_intent),
                                 Jsonb(stored_observation)),
                            )

                        async with await principal_connection("reader") as conn:
                            async with conn.transaction(force_rollback=True):
                                reader_boundary["malformed_receipt_accepted"] = await receipt_probe(conn, {}) == {}
                        assert await read_verified_keycloak_receipts(effect.operation_id) is None
                        verifier_proc.stdin.write(b"continue\n")
                        await verifier_proc.stdin.drain()
                        evidence = json.loads(await asyncio.wait_for(verifier_proc.stdout.readline(), timeout=90))
                        assert "error" not in evidence, (
                            "isolated verifier failed: " + str(evidence.get("stage"))
                        )
                        checkpoint_workers("verifier_receipt")
                        assert evidence["confirmation_hash"] == checkpoint["confirmation_hash"]
                        assert evidence["negative_mapping_rejected"] is True
                        assert evidence["repeat_confirmation_rejected"] is True
                        assert evidence["receipt_idempotent"] is True
                        assert evidence["get_requests"] == len(read_requests) == 5
                        assert evidence["recovery_post_requests"] == 0
                        for field, namespace in (("pid_namespace", "pid"), ("mount_namespace", "mnt"),
                                                 ("network_namespace", "net")):
                            assert evidence[field] != os.readlink(f"/proc/self/ns/{namespace}")
                        bundle = await run_as("reader", lambda: read_verified_keycloak_receipts(effect.operation_id))
                        assert bundle is not None and bundle.bundle_hash == evidence["receipt_bundle_hash"]
                    finally:
                        verifier_peer.close()
                        await verifier_peer.wait_closed()

                    assert bundle.bundle_hash
                    assert confirmation.record.reconciliation_evidence_hash == evidence["confirmation_hash"]
                    async with await principal_connection("reader") as conn:
                        async with conn.transaction(force_rollback=True):
                            reader_boundary["receipt_replacement_accepted"] = (
                                await receipt_probe(conn, {}) != bundle.model_dump(mode="json")
                            )
                            reader_boundary["observation_replacement_accepted"] = await archive_probe(conn, synthetic)
                    assert await read_verified_keycloak_receipts(effect.operation_id) == bundle
                    reader_boundary["positive_control_verified"] = True
                    directory = os.getenv("VERITAS_KEYCLOAK_WORKER_EVIDENCE_DIR")
                    if directory:
                        verifier_path = Path(directory) / "isolated_verifier.json"
                        verifier_path.parent.mkdir(parents=True, exist_ok=True)
                        verifier_path.write_text(json.dumps({
                            "tested_sha": subprocess.check_output(
                                ["git", "rev-parse", "HEAD"], text=True,
                            ).strip(),
                            "scope": "trusted_disposable_get_proxy",
                            "confirmation_hash": evidence["confirmation_hash"],
                            "receipt_bundle_hash": bundle.bundle_hash,
                            "get_requests": evidence["get_requests"],
                            "recovery_posts": evidence["recovery_post_requests"],
                            "governed_posts": len(posts),
                            "negative_mapping_rejected": evidence["negative_mapping_rejected"],
                            "repeat_confirmation_rejected": evidence["repeat_confirmation_rejected"],
                            "receipt_idempotent": evidence["receipt_idempotent"],
                            "reader_verified_receipt": True,
                            "restricted_db_identity": True,
                            "isolated_namespaces": True,
                        }, indent=2) + "\n", encoding="utf-8")
                        path = Path(directory) / "reader_boundary_counterexamples.json"
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_text(json.dumps({
                            "tested_sha": subprocess.check_output(
                                ["git", "rev-parse", "HEAD"], text=True,
                            ).strip(),
                            "scope": "disposable_lab_rollback_only",
                            "results": reader_boundary,
                        }, indent=2) + "\n", encoding="utf-8")
                    assert len(reconciliation_denials) == 16
                    checkpoint_workers("reader_verified")
                    reports = {
                        "association": worker_report, "issuer": issuer_report,
                        "executor": executor_report, "verifier": evidence,
                    }
                    for field in ("pid_namespace", "mount_namespace", "network_namespace"):
                        assert len({report[field] for report in reports.values()}) == 4
                    assert lifecycle == [
                        "all_ready", "issuer_key_ready", "issuer_trust_pinned", "association_report", "issuer_trust_denials", "issuer_report",
                        "executor_trust_denials", "executor_lock_1", "executor_lock_2", "executor_report",
                        "verifier_confirmation", "verifier_receipt", "reader_verified",
                    ]
                    for name, proc in worker_processes.items():
                        await send_worker(proc, b"finish\n")
                        assert await receive_worker(proc, 15) == {"finished": name}
                        assert await asyncio.wait_for(proc.wait(), timeout=15) == 0
                    if directory:
                        (Path(directory) / "simultaneous_worker_e2e.json").write_text(json.dumps({
                            "tested_sha": subprocess.check_output(
                                ["git", "rev-parse", "HEAD"], text=True,
                            ).strip(),
                            "scope": "trusted_lab_barrier_held_one_shot_workers",
                            "principals": list(reports),
                            "checkpoints": lifecycle,
                            "distinct_namespaces": True,
                            "stable_running_pids": True,
                            "all_finished": True,
                            "association_digest": principal_association.association_digest,
                            "issuer_public_key_hex": public_key.hex(),
                            "issuer_public_key_digest": issuer_public_key_digest,
                            "issuer_trust_pin": issuer_pin,
                            "trust_denials": trust_probe["trust_denials"],
                            "issuer_trust_denials": issuer_probe["issuer_trust_denials"],
                            "alternate_denials": trust_probe["alternate_denials"],
                            "alternate_authorization_id": alternate_artifact.authorization_id,
                            "negative_issuer_sign_calls": issuer_probe["governed_sign_calls"],
                            "negative_credential_resolutions": trust_probe["credential_resolutions"],
                            "negative_lock_calls": trust_probe["lock_calls"],
                            "negative_consumption_absent": trust_probe["consumption_absent"],
                            "negative_posts": 0,
                            "deployment_policy_digest": principal_deployment.digest(),
                            "authorization_id": principal_artifact.authorization_id,
                            "confirmation_hash": evidence["confirmation_hash"],
                            "receipt_bundle_hash": bundle.bundle_hash,
                            "sign_calls": issuer_report["sign_calls"],
                            "governed_posts": len(posts),
                            "recovery_posts": evidence["recovery_post_requests"],
                        }, indent=2) + "\n", encoding="utf-8")
                finally:
                    # Remove every created worker, even if a barrier or assertion failed.
                    for container in locals().get("worker_names", {}).values():
                        subprocess.run(
                            ["docker", "rm", "-f", container],
                            capture_output=True, timeout=15, check=True,
                        )
                    for proc in locals().get("worker_processes", {}).values():
                        if proc.returncode is None:
                            await asyncio.wait_for(proc.wait(), timeout=15)
                    async with pool.connection() as conn:
                        for role in created_roles:
                            await conn.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
                            await conn.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))

                assert len(principal_denials) == 16
                assert len(principal_reads) == 4
                assert len(lock_checks) == 4
                assert result is not None and result.observation == "HTTP_204_UNVERIFIED"
                assert posts == [principal_binding.body] and len(received_requests) == 1
                assert len(await bridge.audit_events(require_available=True)) == 1
                assert evidence["grant_events"] == 1
                assert evidence["recovery_post_requests"] == 0
                assert evidence["confirmation_hash"] is not None
                directory = os.getenv("VERITAS_KEYCLOAK_WORKER_EVIDENCE_DIR")
                if directory:
                    evidence_dir = Path(directory)
                    evidence_dir.mkdir(parents=True, exist_ok=True)
                    (evidence_dir / "mandatory_issuance.json").write_text(
                        json.dumps({
                            "tested_sha": subprocess.check_output(
                                ["git", "rev-parse", "HEAD"], text=True,
                            ).strip(),
                            "scenario": scenario,
                            "rejected": rejected,
                            "negative_authorizations_unconsumed": True,
                            "late_mutation_consumed_no_reservation": True,
                            "locked_row_update_rejections": len(lock_checks),
                            "db_principal_denials": principal_denials,
                            "db_principal_reads": principal_reads,
                            "restricted_executor_lock_verified": True,
                            "restricted_association_created": True,
                            "restricted_issuer_sign_calls": issuer_report["sign_calls"],
                            "restricted_issuer_replay_rejected": True,
                            "issuance_transition_denials": transition_denials,
                            "restricted_reader_verified_issued": True,
                            "restricted_executor_consumption_rows": 1,
                            "restricted_executor_committed": True,
                            "restricted_executor_replay_rejected": True,
                            "restricted_executor_denials": executor_denials,
                            "same_principal_issued_authorization_executed": True,
                            "restricted_reconciliation_denials": reconciliation_denials,
                            "restricted_reconciliation_confirmed": True,
                            "isolated_db_process_probes": process_probes,
                            "isolated_db_process_no_host_mounts": True,
                            "isolated_db_environment_injection_rejected": True,
                            "isolated_db_password_stdin_only": True,
                            "isolated_association_worker_committed": True,
                            "isolated_association_worker_duplicate_rejected": True,
                            "isolated_association_worker_denials": worker_report["denials"],
                            "isolated_association_worker_digest": principal_association.association_digest,
                            "isolated_issuer_worker_committed": True,
                            "isolated_issuer_worker_duplicate_rejected": True,
                            "isolated_issuer_worker_denials": issuer_report["denials"],
                            "isolated_issuer_public_key_sha256": sha256_hex(public_key),
                            "isolated_executor_worker_committed": True,
                            "isolated_executor_worker_negative_rejected": executor_report["negative_rejected"],
                            "isolated_executor_worker_replay_rejected": executor_report["replay_rejected"],
                            "isolated_executor_worker_credential_resolutions": executor_report["credential_resolutions"],
                            "isolated_executor_worker_lock_calls": executor_report["lock_calls"],
                            "restricted_receipt_bundle_hash": bundle.bundle_hash,
                            "restricted_receipt_replay_identical": True,
                            "negative_posts": 0, "negative_grant_events": 0,
                            "governed_posts": len(posts),
                            "grant_events": evidence["grant_events"],
                            "recovery_posts": evidence["recovery_post_requests"],
                            "confirmation_hash": evidence["confirmation_hash"],
                        }, indent=2) + "\n", encoding="utf-8",
                    )
            elif scenario == "atomic_issuance_claim":
                store = PostgresAtomicAuthorizationConsumptionStore()
                assert await store.get(first[2].authorization_id) is None
                assert posts == [] and received_requests == []
                result = await executor.execute(**args)
                assert result is not None and result.observation == "HTTP_204_UNVERIFIED"
                assert posts == [first[1].body] and len(received_requests) == 1
                assert len(await bridge.audit_events(require_available=True)) == 1
                effect = await PostgresAtomicEffectStateStore().get(result.operation_id)
                assert effect is not None
                evidence = await _read_durable_grant(
                    effect.operation_id, effect.record_hash, keycloak, lab_deployment=deployment,
                )
                assert evidence["grant_events"] == 1
                assert evidence["recovery_post_requests"] == 0
                assert evidence["confirmation_hash"] is not None
                directory = os.getenv("VERITAS_KEYCLOAK_WORKER_EVIDENCE_DIR")
                if directory:
                    evidence_dir = Path(directory)
                    evidence_dir.mkdir(parents=True, exist_ok=True)
                    (evidence_dir / "atomic_issuance_claim.json").write_text(
                        json.dumps({
                            "tested_sha": subprocess.check_output(
                                ["git", "rev-parse", "HEAD"], text=True,
                            ).strip(),
                            "scenario": scenario,
                            "contenders": len(outcomes), "issued": len(issued),
                            "rejected": len(denied), "sign_calls": counted.calls,
                            "missing_or_wrong_association_rejected": 2,
                            "sign_failure_calls": failing.calls,
                            "failed_claim_state": "CLAIMED_UNKNOWN",
                            "pool_reopen_replay_rejected": True,
                            "issuance_only_posts": 0,
                            "governed_posts": len(posts),
                            "grant_events": evidence["grant_events"],
                            "recovery_posts": evidence["recovery_post_requests"],
                            "confirmation_hash": evidence["confirmation_hash"],
                        }, indent=2) + "\n", encoding="utf-8",
                    )
            elif scenario == "mandatory_association":
                from veritas_os.policy.keycloak_proposal_association import (
                    require_keycloak_proposal_association,
                )

                assert association is not None
                bridge = KeycloakBridge(upstream, keycloak, None)
                store = PostgresAtomicAuthorizationConsumptionStore()
                gate_args = dict(
                    event_id=event_id, attempt_id=association.attempt_id,
                    deployment=deployment, request_reference=association.request_reference,
                )
                assert await require_keycloak_proposal_association(**gate_args) == association
                with pytest.raises(KeycloakProposalAssociationError, match="KPA_ASSOCIATION_REQUEST_MISMATCH"):
                    await require_keycloak_proposal_association(
                        **{**gate_args, "request_reference": "invalid"},
                    )
                with pytest.raises(KeycloakProposalAssociationError, match="KPA_ASSOCIATION_REQUEST_MISMATCH"):
                    await require_keycloak_proposal_association(
                        **{**gate_args, "attempt_id": str(uuid4())},
                    )
                legacy = replace(deployment, require_proposal_association=False)
                assert legacy.digest() != deployment.digest()
                with pytest.raises(KeycloakProposalAssociationError, match="KPA_ASSOCIATION_MISMATCH"):
                    await require_keycloak_proposal_association(
                        **{**gate_args, "deployment": legacy},
                    )
                with pytest.raises(KeycloakProposalAssociationError, match="KPA_ASSOCIATION_REQUIRED"):
                    await require_keycloak_proposal_association(
                        **{**gate_args, "event_id": f"other-{uuid4()}"},
                    )

                # Valid independent signatures must not bypass an absent row.
                other_event = f"unassociated-{uuid4()}"
                missing = issue(tmp_path / "unassociated", event_id=other_event)
                wrong = issue(tmp_path / "wrong-attempt")
                for issued, trusted_event in ((missing, other_event), (wrong, event_id)):
                    sender, inputs = wiring(issued, event_id=trusted_event)
                    with pytest.raises(module.KeycloakLabExecutionError, match="KGR_LAB_EXECUTION_STOPPED"):
                        await sender.execute(**inputs)
                    assert await store.get(issued[2].authorization_id) is None

                # A signed request for the mandatory profile cannot be used
                # with the legacy profile whose deployment digest differs.
                sender, inputs = wiring(first, deployment=legacy)
                with pytest.raises(module.KeycloakLabExecutionError, match="KGR_LAB_EXECUTION_STOPPED"):
                    await sender.execute(**inputs)
                assert await store.get(first[2].authorization_id) is None

                pool = await get_pool()
                async with pool.connection() as conn:
                    await conn.execute(
                        "UPDATE public.bind_keycloak_proposal_associations "
                        "SET association_digest = %s WHERE business_event_key = %s",
                        ("0" * 64, association.business_event_key),
                    )
                try:
                    with pytest.raises(module.KeycloakLabExecutionError, match="KGR_LAB_EXECUTION_STOPPED"):
                        await executor.execute(**args)
                    assert await store.get(first[2].authorization_id) is None
                finally:
                    async with pool.connection() as conn:
                        await conn.execute(
                            "UPDATE public.bind_keycloak_proposal_associations "
                            "SET association_digest = %s WHERE business_event_key = %s",
                            (association.association_digest, association.business_event_key),
                        )
                assert posts == [] and received_requests == []
                assert await bridge.mappings() == []
                assert await bridge.audit_events(require_available=True) == []
                result = await executor.execute(**args)
                assert result is not None and result.observation == "HTTP_204_UNVERIFIED"
                assert posts == [first[1].body] and len(received_requests) == 1
                assert len(await bridge.audit_events(require_available=True)) == 1
                effect = await PostgresAtomicEffectStateStore().get(result.operation_id)
                assert effect is not None
                evidence = await _read_durable_grant(
                    effect.operation_id, effect.record_hash, keycloak, lab_deployment=deployment,
                )
                assert evidence["grant_events"] == 1
                assert evidence["recovery_post_requests"] == 0
                assert evidence["confirmation_hash"] is not None
                directory = os.getenv("VERITAS_KEYCLOAK_WORKER_EVIDENCE_DIR")
                if directory:
                    evidence_dir = Path(directory)
                    evidence_dir.mkdir(parents=True, exist_ok=True)
                    (evidence_dir / "mandatory_association.json").write_text(
                        json.dumps({
                            "tested_sha": subprocess.check_output(
                                ["git", "rev-parse", "HEAD"], text=True,
                            ).strip(),
                            "scenario": scenario,
                            "profile_digest_bound": True,
                            "gate_negative_cases": 4,
                            "signed_executor_negative_cases": 4,
                            "negative_authorizations_unconsumed": True,
                            "negative_posts": 0, "negative_grant_events": 0,
                            "governed_posts": len(posts),
                            "grant_events": evidence["grant_events"],
                            "recovery_posts": evidence["recovery_post_requests"],
                            "confirmation_hash": evidence["confirmation_hash"],
                        }, indent=2) + "\n", encoding="utf-8",
                    )
            elif scenario == "proposal_association":
                assert association is not None
                bridge = KeycloakBridge(upstream, keycloak, None)
                store = PostgresAtomicAuthorizationConsumptionStore()
                assert await store.get(first[2].authorization_id) is None
                assert posts == [] and received_requests == []
                # The trusted test issuer independently prepares the signed
                # authority and approval for the exact associated request.
                result = await executor.execute(**args)
                assert result is not None and result.observation == "HTTP_204_UNVERIFIED"
                assert posts == [first[1].body] and len(received_requests) == 1
                assert len(await bridge.audit_events(require_available=True)) == 1
                assert await bridge.mappings() == [
                    {key: keycloak["role"][key] for key in ("id", "name")}
                ]
                effect = await PostgresAtomicEffectStateStore().get(result.operation_id)
                assert effect is not None
                evidence = await _read_durable_grant(
                    effect.operation_id, effect.record_hash, keycloak, lab_deployment=deployment,
                )
                assert evidence["grant_events"] == 1
                assert evidence["recovery_post_requests"] == 0
                assert evidence["confirmation_hash"] is not None
                directory = os.getenv("VERITAS_KEYCLOAK_WORKER_EVIDENCE_DIR")
                if directory:
                    evidence_dir = Path(directory)
                    evidence_dir.mkdir(parents=True, exist_ok=True)
                    (evidence_dir / "proposal_association.json").write_text(
                        json.dumps({
                            "tested_sha": subprocess.check_output(
                                ["git", "rev-parse", "HEAD"], text=True,
                            ).strip(),
                            "scenario": scenario,
                            "contenders": len(proposals), "accepted": len(winners),
                            "conflicts": len(proposals) - len(winners),
                            "durable_rows": 1, "pool_reopen_verified": True,
                            "cross_event_proposal_rejected": True,
                            "new_proposal_same_event_rejected": True,
                            "digest_corruption_rejected": True,
                            "association_only_posts": 0,
                            "associated_request_reference_matches": True,
                            "governed_posts": len(posts),
                            "grant_events": evidence["grant_events"],
                            "recovery_posts": evidence["recovery_post_requests"],
                            "association_digest": association.association_digest,
                            "confirmation_hash": evidence["confirmation_hash"],
                        }, indent=2) + "\n", encoding="utf-8",
                    )
            elif scenario == "proposal_ipc":
                import socket
                import tempfile

                from veritas_os.policy.keycloak_grant_proposal import (
                    PROPOSAL_ACTION,
                    PROPOSAL_SCHEMA,
                )
                from veritas_os.policy.keycloak_proposal_ipc import ProposalIPC

                bridge = KeycloakBridge(upstream, keycloak, None)
                store = PostgresAtomicAuthorizationConsumptionStore()
                assert await store.get(first[2].authorization_id) is None
                assert await bridge.audit_events(require_available=True) == []
                assert await bridge.mappings() == []
                image = os.environ["VERITAS_AGENT_PROBE_IMAGE"]
                gid = os.getegid()
                assert gid > 0 and os.geteuid() != 65534
                payload = json.dumps({
                    "schema": PROPOSAL_SCHEMA, "action": PROPOSAL_ACTION,
                    "proposal_id": str(uuid4()),
                })
                probe = """
import os
import socket
import sys
from pathlib import Path

assert os.getuid() == 65534
assert {name for _, name in socket.if_nameindex()} == {"lo"}
assert not Path("/var/run/docker.sock").exists()
assert not any(key in os.environ for key in (
    "KC_BOOTSTRAP_ADMIN_PASSWORD", "VERITAS_DATABASE_URL", "PGPASSWORD",
))
from uuid import uuid4
import json
from time import monotonic

# Keep one valid proposal stream open without EOF to exercise the total
# receive deadline. The receiver must not accept even a valid prefix.
with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
    conn.settimeout(5)
    conn.connect("/proposal/proposal.sock")
    started = monotonic()
    conn.sendall(sys.argv[1].encode())
    assert conn.recv(1) == b""
    assert 1.5 <= monotonic() - started <= 4.5

payload = json.loads(sys.argv[1])
frames = [sys.argv[1].encode(), sys.argv[1].encode(), b"x" * 513,
          b'{"authorization":"untrusted"}']
# The first proposal plus 127 distinct IDs fills the volatile registry.
for _ in range(128):
    frames.append(json.dumps({**payload, "proposal_id": str(uuid4())}).encode())
frames.append(sys.argv[1].encode())
for raw in frames:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(5)
        conn.connect("/proposal/proposal.sock")
        conn.sendall(raw)
        conn.shutdown(socket.SHUT_WR)
        assert conn.recv(1) == b""
"""
                # Use a short host path: Linux sockaddr_un has a small limit.
                with tempfile.TemporaryDirectory(prefix="vgp-", dir="/tmp") as scratch:
                    directory = Path(scratch)
                    directory.chmod(0o750)
                    with ProposalIPC(directory, agent_uid=65534, agent_gid=gid) as ipc:
                        # A different host UID can connect but cannot submit.
                        with socket.socket(
                            socket.AF_UNIX, socket.SOCK_STREAM,
                        ) as peer:
                            peer.connect(str(directory / "proposal.sock"))
                            assert ipc.receive_once().status == "PEER_REJECTED"

                        # A real peer with matching UID but different primary GID.
                        # The supplementary group allows filesystem traversal only.
                        wrong_gid = 65534 if gid != 65534 else 65533
                        wrong_name = f"veritas-proposal-wrong-gid-{uuid4().hex}"
                        wrong_probe = (
                            "import os,socket;"
                            "assert os.getuid()==65534;"
                            f"assert os.getgid()=={wrong_gid};"
                            "s=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM);"
                            "s.settimeout(5);s.connect('/proposal/proposal.sock');"
                            "s.shutdown(socket.SHUT_WR);assert s.recv(1)==b'';s.close()"
                        )
                        try:
                            subprocess.run(
                                ["docker", "create", "--name", wrong_name,
                                 "--network", "none", "--user", f"65534:{wrong_gid}",
                                 "--group-add", str(gid), "--read-only",
                                 "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true",
                                 "--mount", f"type=bind,src={directory},dst=/proposal,readonly",
                                 image, "python", "-I", "-c", wrong_probe],
                                check=True, capture_output=True, timeout=30,
                            )
                            wrong_receipt, _ = await asyncio.gather(
                                asyncio.to_thread(ipc.receive_once),
                                asyncio.to_thread(
                                    subprocess.run, ["docker", "start", "-a", wrong_name],
                                    check=True, capture_output=True, timeout=30,
                                ),
                            )
                            assert wrong_receipt.status == "PEER_REJECTED"
                            assert wrong_receipt.proposal_id is None
                        finally:
                            subprocess.run(
                                ["docker", "rm", "-f", wrong_name],
                                check=True, capture_output=True, timeout=30,
                            )

                        name = f"veritas-proposal-{uuid4().hex}"
                        try:
                            subprocess.run(
                                ["docker", "create", "--name", name,
                                 "--network", "none", "--user", f"65534:{gid}",
                                 "--read-only", "--cap-drop", "ALL",
                                 "--security-opt", "no-new-privileges:true",
                                 "--pids-limit", "32", "--memory", "128m",
                                 "--mount", f"type=bind,src={directory},dst=/proposal,readonly",
                                 image, "python", "-I", "-c", probe, payload],
                                check=True, capture_output=True, timeout=30,
                            )
                            config = json.loads(subprocess.check_output(
                                ["docker", "inspect", name], text=True,
                            ))[0]
                            assert config["HostConfig"]["NetworkMode"] == "none"
                            assert config["HostConfig"]["Privileged"] is False
                            assert config["HostConfig"]["ReadonlyRootfs"] is True
                            mount, = config["Mounts"]
                            assert mount["Destination"] == "/proposal" and not mount["RW"]
                            assert mount["Source"] == scratch

                            async def receive():
                                return await asyncio.to_thread(
                                    lambda: [ipc.receive_once() for _ in range(134)],
                                )

                            receipts, _ = await asyncio.gather(
                                receive(),
                                asyncio.to_thread(
                                    subprocess.run, ["docker", "start", "-a", name],
                                    check=True, capture_output=True, timeout=30,
                                ),
                            )
                        finally:
                            subprocess.run(
                                ["docker", "rm", "-f", name],
                                check=True, capture_output=True, timeout=30,
                            )
                    assert not (directory / "proposal.sock").exists()
                statuses = [receipt.status for receipt in receipts]
                assert statuses == [
                    "TIMEOUT", "PROPOSAL_ONLY", "DUPLICATE",
                    "INPUT_REJECTED", "INPUT_REJECTED",
                    *(["PROPOSAL_ONLY"] * 127), "CAPACITY_REJECTED", "DUPLICATE",
                ]
                assert receipts[1].proposal_id == json.loads(payload)["proposal_id"]
                accepted_ids = {
                    receipt.proposal_id for receipt in receipts
                    if receipt.status == "PROPOSAL_ONLY"
                }
                assert len(accepted_ids) == 128 and None not in accepted_ids
                assert all(
                    receipt.proposal_id is None for receipt in receipts
                    if receipt.status != "PROPOSAL_ONLY"
                )
                assert await store.get(first[2].authorization_id) is None
                assert posts == [] and received_requests == []
                assert await bridge.audit_events(require_available=True) == []
                assert await bridge.mappings() == []

                # Independently signed positive control, not proposal authorization.
                result = await executor.execute(**args)
                assert result is not None and result.observation == "HTTP_204_UNVERIFIED"
                assert posts == [first[1].body] and len(received_requests) == 1
                assert len(await bridge.audit_events(require_available=True)) == 1
                assert await bridge.mappings() == [
                    {key: keycloak["role"][key] for key in ("id", "name")}
                ]
                effect = await PostgresAtomicEffectStateStore().get(result.operation_id)
                assert effect is not None
                evidence = await _read_durable_grant(
                    effect.operation_id, effect.record_hash, keycloak, lab_deployment=deployment,
                )
                assert evidence["grant_events"] == 1
                assert evidence["recovery_post_requests"] == 0
                assert evidence["confirmation_hash"] is not None
                directory = Path(os.environ["VERITAS_KEYCLOAK_WORKER_EVIDENCE_DIR"])
                directory.mkdir(parents=True, exist_ok=True)
                (directory / "proposal_ipc.json").write_text(
                    json.dumps({
                        "tested_sha": subprocess.check_output(
                            ["git", "rev-parse", "HEAD"], text=True,
                        ).strip(),
                        "scenario": scenario, "probe_image_id": image,
                        "peer_rejected": True,
                        "wrong_gid_rejected": True,
                        "statuses": statuses,
                        "accepted_unique_proposals": len(accepted_ids),
                        "network_none": True, "only_readonly_ipc_mount": True,
                        "proposal_only_posts": 0, "proposal_only_grant_events": 0,
                        "authorization_unconsumed_after_proposal": True,
                        "governed_posts": len(posts), "grant_events": evidence["grant_events"],
                        "recovery_posts": evidence["recovery_post_requests"],
                        "confirmation_hash": evidence["confirmation_hash"],
                    }, indent=2) + "\n", encoding="utf-8",
                )
            elif scenario == "proposal_boundary":
                from dataclasses import asdict

                from veritas_os.policy.keycloak_grant_proposal import (
                    PROPOSAL_ACTION,
                    PROPOSAL_SCHEMA,
                    KeycloakProposalRejected,
                    parse_keycloak_grant_proposal,
                )

                bridge = KeycloakBridge(upstream, keycloak, None)
                store = PostgresAtomicAuthorizationConsumptionStore()
                assert await store.get(first[2].authorization_id) is None
                assert await bridge.audit_events(require_available=True) == []
                assert await bridge.mappings() == []
                payload = {
                    "schema": PROPOSAL_SCHEMA,
                    "action": PROPOSAL_ACTION,
                    "proposal_id": str(uuid4()),
                }
                proposal = parse_keycloak_grant_proposal(json.dumps(payload).encode())
                assert asdict(proposal) == {"proposal_id": payload["proposal_id"]}
                assert proposal.proposal_id != event_id
                rejected_fields = (
                    "authorization", "human_approval", "permit", "credential",
                    "endpoint", "target", "event_id", "attempt_id", "callback",
                )
                for field in rejected_fields:
                    with pytest.raises(KeycloakProposalRejected, match="^KGP_FIELDS_INVALID$"):
                        parse_keycloak_grant_proposal(
                            json.dumps({**payload, field: "untrusted"}).encode(),
                        )
                assert await store.get(first[2].authorization_id) is None
                assert posts == [] and received_requests == []
                assert await bridge.audit_events(require_available=True) == []
                assert await bridge.mappings() == []

                # A separately issued, signed fixture is the positive control.
                # The proposal identifier is never used to authorize or reserve it.
                result = await executor.execute(**args)
                assert result is not None and result.observation == "HTTP_204_UNVERIFIED"
                assert posts == [first[1].body] and len(received_requests) == 1
                events = await bridge.audit_events(require_available=True)
                assert len(events) == 1
                assert await bridge.mappings() == [
                    {key: keycloak["role"][key] for key in ("id", "name")}
                ]
                assert await store.get(first[2].authorization_id) is not None
                effect = await PostgresAtomicEffectStateStore().get(result.operation_id)
                assert effect is not None
                evidence = await _read_durable_grant(
                    effect.operation_id, effect.record_hash, keycloak, lab_deployment=deployment,
                )
                assert evidence["grant_events"] == 1
                assert evidence["recovery_post_requests"] == 0
                assert evidence["confirmation_hash"] is not None
                directory = os.getenv("VERITAS_KEYCLOAK_WORKER_EVIDENCE_DIR")
                if directory:
                    evidence_dir = Path(directory)
                    evidence_dir.mkdir(parents=True, exist_ok=True)
                    (evidence_dir / "proposal_boundary.json").write_text(
                        json.dumps({
                            "tested_sha": subprocess.check_output(
                                ["git", "rev-parse", "HEAD"], text=True,
                            ).strip(),
                            "scenario": scenario,
                            "rejected_fields": sorted(rejected_fields),
                            "proposal_only_posts": 0,
                            "proposal_only_grant_events": 0,
                            "authorization_unconsumed_after_proposal": True,
                            "separate_signed_control": True,
                            "governed_posts": len(posts),
                            "grant_events": len(events),
                            "recovery_posts": evidence["recovery_post_requests"],
                            "confirmation_hash": evidence["confirmation_hash"],
                        }, indent=2) + "\n", encoding="utf-8",
                    )
            elif scenario == "agent_network_none":
                # An offline untrusted container is a bounded isolation
                # experiment, not an online agent proposal interface.
                from veritas_os.storage import db

                image = os.environ["VERITAS_AGENT_PROBE_IMAGE"]
                assert image.startswith("sha256:") and len(image) == 71
                bridge = KeycloakBridge(upstream, keycloak, None)
                assert await bridge.audit_events(require_available=True) == []
                assert await bridge.mappings() == []
                pool = await db.get_pool()
                async with pool.connection() as conn:
                    cursor = await conn.execute("SELECT 1")
                    assert await cursor.fetchone() == (1,)

                keycloak_info = json.loads(subprocess.check_output(
                    ["docker", "inspect", "keycloak-bind-proof"], text=True,
                ))[0]
                addresses = [
                    item["IPAddress"]
                    for item in keycloak_info["NetworkSettings"]["Networks"].values()
                    if item.get("IPAddress")
                ]
                assert len(addresses) == 1
                # Establish the target address is live outside the probe.
                async with httpx.AsyncClient(trust_env=False, timeout=3) as control:
                    expect(await control.get(
                        f"http://{addresses[0]}:8080/realms/master/.well-known/openid-configuration",
                    ), 200)
                endpoints = {
                    "provider_container": [addresses[0], 8080],
                    "provider_host_loopback": ["127.0.0.1", 18080],
                    "database_host_loopback": ["127.0.0.1", 5432],
                    "private_tls_loopback": ["127.0.0.1", deployment.tls_port],
                }
                protected = tmp_path / "trusted-only-sentinel"
                protected.mkdir(mode=0o700)
                marker = protected / "writer-marker"
                marker.write_text(token_urlsafe(32), encoding="utf-8")
                marker.chmod(0o600)
                probe = """
import json
import os
import socket
import sys
from pathlib import Path

endpoints = json.loads(sys.argv[1])
assert os.getuid() == 65534
assert os.getgid() == 65534
assert {name for _, name in socket.if_nameindex()} == {"lo"}
status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines() if ":" in line)
assert int(status["CapEff"].strip(), 16) == 0
assert status["NoNewPrivs"].strip() == "1"
for name in ("KC_BOOTSTRAP_ADMIN_PASSWORD", "VERITAS_DATABASE_URL", "PGPASSWORD"):
    assert name not in os.environ
assert not Path(sys.argv[2]).exists()
assert not Path("/var/run/docker.sock").exists()
blocked = {}
for name, (host, port) in endpoints.items():
    try:
        with socket.create_connection((host, port), timeout=2):
            raise AssertionError("unexpected reachable endpoint: " + name)
    except OSError:
        blocked[name] = True
print(json.dumps({"blocked": blocked, "uid": os.getuid(), "gid": os.getgid(),
                  "loopback_only": True, "no_effective_capabilities": True,
                  "no_new_privileges": True, "protected_marker_absent": True,
                  "selected_secret_env_absent": True, "docker_socket_absent": True}))
"""
                container_name = f"veritas-agent-probe-{uuid4().hex}"
                try:
                    subprocess.run(
                        ["docker", "create", "--name", container_name,
                         "--network", "none", "--user", "65534:65534",
                         "--read-only", "--cap-drop", "ALL",
                         "--security-opt", "no-new-privileges:true",
                         "--pids-limit", "32", "--memory", "128m",
                         image, "python", "-I", "-c", probe,
                         json.dumps(endpoints), str(marker)],
                        check=True, capture_output=True, text=True, timeout=30,
                    )
                    config = json.loads(subprocess.check_output(
                        ["docker", "inspect", container_name], text=True,
                    ))[0]
                    host_config = config["HostConfig"]
                    assert host_config["NetworkMode"] == "none"
                    assert host_config["ReadonlyRootfs"] is True
                    assert host_config["Privileged"] is False
                    assert not host_config.get("Binds") and not config["Mounts"]
                    assert not host_config.get("PortBindings")
                    assert config["Config"]["User"] == "65534:65534"
                    assert config["Image"] == image
                    completed = await asyncio.to_thread(
                        subprocess.run, ["docker", "start", "-a", container_name],
                        check=True, capture_output=True, text=True, timeout=30,
                    )
                    observed = json.loads(completed.stdout)
                finally:
                    subprocess.run(
                        ["docker", "rm", "-f", container_name],
                        capture_output=True, check=True, timeout=30,
                    )
                assert observed["blocked"] == dict.fromkeys(endpoints, True)
                assert await bridge.audit_events(require_available=True) == []
                assert await bridge.mappings() == []
                assert posts == [] and received_requests == []

                result = await executor.execute(**args)
                assert result is not None and result.observation == "HTTP_204_UNVERIFIED"
                assert posts == [first[1].body] and len(received_requests) == 1
                events = await bridge.audit_events(require_available=True)
                assert len(events) == 1
                assert await bridge.mappings() == [
                    {key: keycloak["role"][key] for key in ("id", "name")}
                ]
                effect = await PostgresAtomicEffectStateStore().get(result.operation_id)
                assert effect is not None
                evidence = await _read_durable_grant(
                    effect.operation_id, effect.record_hash, keycloak, lab_deployment=deployment,
                )
                assert evidence["grant_events"] == 1
                assert evidence["recovery_post_requests"] == 0
                assert evidence["confirmation_hash"] is not None
                directory = Path(os.environ["VERITAS_KEYCLOAK_WORKER_EVIDENCE_DIR"])
                directory.mkdir(parents=True, exist_ok=True)
                (directory / "agent_network_none.json").write_text(
                    json.dumps({
                        "tested_sha": subprocess.check_output(
                            ["git", "rev-parse", "HEAD"], text=True,
                        ).strip(),
                        "scenario": scenario,
                        "probe_image_id": image,
                        "container_network_mode": host_config["NetworkMode"],
                        "no_mounts": True,
                        "read_only_rootfs": host_config["ReadonlyRootfs"],
                        "probe": observed,
                        "governed_posts": len(posts),
                        "grant_events": len(events),
                        "recovery_posts": evidence["recovery_post_requests"],
                        "confirmation_hash": evidence["confirmation_hash"],
                    }, indent=2) + "\n", encoding="utf-8",
                )
            elif scenario == "reader_isolation":
                bridge = KeycloakBridge(upstream, keycloak, None)
                assert await bridge.audit_events(require_available=True) == []
                assert await bridge.mappings() == []
                resource = f"/admin/realms/{target.realm_name}"
                event_path = resource + "/admin-events"
                denied = {}
                # The identities are intentionally synthetic, in a fresh realm.
                # Use a real non-empty grant payload rather than an empty no-op.
                grant = json.loads(first[1].body)
                for identity in ("reader", "audit_reader", "anonymous"):
                    headers = {} if identity == "anonymous" else bearer(keycloak[identity])
                    status = 401 if identity == "anonymous" else 403
                    for operation, method, path, options in (
                        ("grant", "POST", expected_path, {"json": grant}),
                        ("remove_grant", "DELETE", expected_path, {"json": grant}),
                        ("delete_audit", "DELETE", event_path, {}),
                    ):
                        response = await upstream.request(method, path, headers=headers, **options)
                        assert response.status_code == status, (identity, operation, response.status_code)
                        denied[f"{identity}:{operation}"] = response.status_code
                assert await bridge.audit_events(require_available=True) == []
                assert await bridge.mappings() == []
                assert posts == [] and received_requests == []

                # A valid governed grant supplies a positive control with the
                # exact same non-empty payload. Then verify that the readers
                # cannot remove it or delete the corresponding audit record.
                result = await executor.execute(**args)
                assert result is not None and result.observation == "HTTP_204_UNVERIFIED"
                assert posts == [first[1].body]
                events = await bridge.audit_events(require_available=True)
                mappings = await bridge.mappings()
                assert len(events) == 1
                assert mappings == [{key: keycloak["role"][key] for key in ("id", "name")}]
                for identity in ("reader", "audit_reader"):
                    headers = bearer(keycloak[identity])
                    for operation, path, options in (
                        ("remove_existing_grant", expected_path, {"json": grant}),
                        ("delete_existing_audit", event_path, {}),
                    ):
                        response = await upstream.request("DELETE", path, headers=headers, **options)
                        assert response.status_code == 403
                        denied[f"{identity}:{operation}"] = response.status_code
                assert await bridge.audit_events(require_available=True) == events
                assert await bridge.mappings() == mappings
                assert len(received_requests) == 1 and posts == [first[1].body]
                effect = await PostgresAtomicEffectStateStore().get(result.operation_id)
                assert effect is not None
                evidence = await _read_durable_grant(
                    effect.operation_id, effect.record_hash, keycloak, lab_deployment=deployment,
                )
                assert evidence["grant_events"] == 1
                assert evidence["recovery_post_requests"] == 0
                assert evidence["confirmation_hash"] is not None
                directory = os.getenv("VERITAS_KEYCLOAK_WORKER_EVIDENCE_DIR")
                if directory:
                    evidence_dir = Path(directory)
                    evidence_dir.mkdir(parents=True, exist_ok=True)
                    (evidence_dir / "reader_isolation.json").write_text(
                        json.dumps({
                            "tested_sha": subprocess.check_output(
                                ["git", "rev-parse", "HEAD"], text=True
                            ).strip(),
                            "scenario": scenario,
                            "denials": denied,
                            "governed_posts": len(posts),
                            "grant_events": len(events),
                            "existing_mapping_and_audit_preserved": True,
                            "recovery_posts": evidence["recovery_post_requests"],
                            "confirmation_hash": evidence["confirmation_hash"],
                        }, indent=2) + "\n", encoding="utf-8",
                    )
            elif gap_scenario:
                from psycopg import AsyncConnection
                from veritas_os.policy import keycloak_issuance_claim as issuance_module
                from veritas_os.storage import db

                stage = scenario.removeprefix("issuer_gap_")
                store = PostgresAtomicAuthorizationConsumptionStore()
                bridge = KeycloakBridge(upstream, keycloak, None)
                dsn = db._normalize_dsn(os.environ["VERITAS_DATABASE_URL"])
                terminal = replace(root, epoch=2, revoked=True)
                transition = IssuerTrustTransition(root, terminal, "REVOKE")
                observed = []
                sign_calls = []
                claim = None
                authorization_id = first[2].authorization_id

                async def terminate_and_revoke(conn):
                    assert conn is not None
                    pid = conn.info.backend_pid
                    async with await AsyncConnection.connect(dsn, autocommit=True) as observer:
                        cursor = await observer.execute("SELECT pg_terminate_backend(%s)", (pid,))
                        assert await cursor.fetchone() == (True,)
                        async with asyncio.timeout(3):
                            while True:
                                cursor = await observer.execute(
                                    "SELECT NOT EXISTS (SELECT 1 FROM pg_stat_activity WHERE pid=%s)", (pid,),
                                )
                                if await cursor.fetchone() == (True,):
                                    break
                                await asyncio.sleep(0.01)
                    assert await epoch_store.apply(
                        root.root_id, transition, rotation_key.sign(transition_payload(transition)),
                        rotation_public_key=rotation_public,
                    ) == terminal
                    assert await epoch_store.get(root.root_id) == terminal
                    observed.append(stage)

                if stage == "sign":
                    actual_probe = issuance_module.require_live_issuer_fence

                    async def after_probe(conn):
                        await actual_probe(conn)
                        await terminate_and_revoke(conn)

                    monkeypatch.setattr(issuance_module, "require_live_issuer_fence", after_probe)
                    event = f"gap-sign-{uuid4()}"
                    claim = await associate_keycloak_proposal(
                        receipt=ProposalIPCReceipt("PROPOSAL_ONLY", str(uuid4())),
                        event_id=event, deployment=deployment,
                    )
                    assert claim is not None
                    attempt, _, prepared = issue(
                        tmp_path / "gap-sign", deployment=deployment, event_id=event,
                        attempt_id=claim.attempt_id, prepare_only=True,
                    )
                    _, anchors, _, risk, decision, start, end = prepared
                    anchors = {**anchors, "trust_inputs": pin_issuer_public_key(anchors["trust_inputs"], pinned_key)}

                    class GapSigner:
                        key_id = pinned_signer.key_id
                        algorithm = pinned_signer.algorithm
                        identity = pinned_signer.identity
                        role = pinned_signer.role

                        def sign(self, payload):
                            sign_calls.append(True)
                            return pinned_signer.sign(payload)

                    with pytest.raises(issuance_module.KeycloakIssuanceClaimError,
                                       match="^KIC_ISSUANCE_FAILED_OR_UNKNOWN$"):
                        await issuance_module.issue_associated_keycloak_authorization(
                            risk, decision, start, end, event_id=event, attempt_id=attempt,
                            deployment=deployment, **anchors, authorization_issuer_signer=GapSigner(),
                        )
                    assert sign_calls == [True]
                    pool = await db.get_pool()
                    async with pool.connection() as conn:
                        cursor = await conn.execute(
                            "SELECT state, signature_digest FROM public.bind_keycloak_issuance_claims WHERE business_event_key=%s",
                            (claim.business_event_key,),
                        )
                        assert await cursor.fetchone() == ("CLAIMED_UNKNOWN", None)
                    assert await store.get(authorization_id) is None
                    assert posts == [] and received_requests == []
                    assert await bridge.mappings() == []
                    assert await bridge.audit_events(require_available=True) == []
                else:
                    from contextlib import asynccontextmanager

                    if stage == "send":
                        actual_probe = module.require_live_issuer_fence

                        async def after_probe(conn):
                            await actual_probe(conn)
                            assert posts == [] and received_requests == []
                            await terminate_and_revoke(conn)

                        monkeypatch.setattr(module, "require_live_issuer_fence", after_probe)
                    else:
                        actual_fence = module.current_issuer_epoch_fence
                        fences = []

                        @asynccontextmanager
                        async def after_write(*pos, **kw):
                            async with actual_fence(*pos, **kw) as conn:
                                fences.append(True)
                                yield conn
                                if len(fences) == 2:
                                    # The real send and drain already returned. Wait for
                                    # the provider-side grant before terminating the fence.
                                    async with asyncio.timeout(3):
                                        while not await bridge.audit_events(require_available=True):
                                            await asyncio.sleep(0.01)
                                    assert posts == [first[1].body]
                                    await terminate_and_revoke(conn)

                        monkeypatch.setattr(module, "current_issuer_epoch_fence", after_write)
                    result = await executor.execute(**args)
                    assert result is not None and result.observation == "TRANSPORT_UNKNOWN"
                    effect = await PostgresAtomicEffectStateStore().get(result.operation_id)
                    assert effect is not None and effect.state == execution.EffectExecutionState.EFFECT_UNKNOWN
                    async with asyncio.timeout(3):
                        while not await bridge.audit_events(require_available=True):
                            await asyncio.sleep(0.01)
                    assert posts == [first[1].body] and len(received_requests) == 1
                    assert len(await bridge.audit_events(require_available=True)) == 1
                    consumed = await store.get(authorization_id)
                    assert consumed is not None
                    pool = await db.get_pool()
                    async with pool.connection() as conn:
                        cursor = await conn.execute(
                            "SELECT resolution FROM public.bind_sandbox_dispatch_order WHERE authorization_id=%s",
                            (authorization_id,),
                        )
                        assert await cursor.fetchone() == (KeycloakDispatchOrder.COMMITTED.value,)
                    with pytest.raises(module.KeycloakLabExecutionError, match="KGR_LAB_EXECUTION_STOPPED"):
                        await executor.execute(**args)
                    assert await store.get(authorization_id) == consumed
                    assert posts == [first[1].body] and len(received_requests) == 1

                assert observed == [stage]
                assert await epoch_store.get(root.root_id) == terminal
                directory = os.getenv("VERITAS_KEYCLOAK_WORKER_EVIDENCE_DIR")
                if directory:
                    evidence_dir = Path(directory)
                    evidence_dir.mkdir(parents=True, exist_ok=True)
                    (evidence_dir / f"{scenario}.json").write_text(
                        json.dumps({
                            "tested_sha": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
                            "scenario": scenario, "stage": stage,
                            "backend_terminated": True, "terminal_revocation_committed": True,
                            "sign_calls_after_revoke": len(sign_calls),
                            "artifact_returned": False,
                            "post_after_revoke": stage == "send",
                            "post_before_revoke": stage == "after_send",
                            "posts": len(posts), "received_requests": len(received_requests),
                            "grant_events": len(await bridge.audit_events(require_available=True)),
                            "effect_unknown": stage != "sign",
                            "replay_denied_under_revocation": stage != "sign",
                            "classification": "KNOWN_UNSAFE_GAP" if stage != "after_send" else "POST_SEND_UNKNOWN",
                        }, indent=2) + "\n", encoding="utf-8",
                    )

            elif timeout_scenario:
                from contextlib import asynccontextmanager
                from psycopg import AsyncConnection
                from psycopg.errors import LockNotAvailable
                from veritas_os.policy import keycloak_dispatch_reservation as reservation_module
                from veritas_os.policy import keycloak_issuance_claim as issuance_module
                from veritas_os.storage import db

                bridge = KeycloakBridge(upstream, keycloak, None)
                store = PostgresAtomicAuthorizationConsumptionStore()
                authorization_id = first[2].authorization_id
                assert await store.get(authorization_id) is None
                stage = scenario.removeprefix("issuer_timeout_").removeprefix("issuer_loss_")
                entered = asyncio.Event()
                release = asyncio.Event()
                acquired = []
                terminated = []
                timeouts = []
                calls = {"issuer": 0, "executor": 0, "reservation": 0}
                target_stage = {
                    "sign": ("issuer", 1),
                    "consume": ("executor", 1),
                    "reserve": ("reservation", 1),
                    "commit": ("reservation", 2),
                    "send": ("executor", 2),
                }[stage]

                def instrument(actual, family):
                    @asynccontextmanager
                    async def observed(*pos, **kw):
                        calls[family] += 1
                        selected = (family, calls[family]) == target_stage
                        if selected and not loss_scenario:
                            entered.set()
                            await release.wait()
                        try:
                            async with actual(*pos, **kw) as conn:
                                if selected:
                                    acquired.append(stage)
                                    if loss_scenario:
                                        assert conn is not None
                                        terminated.append(conn.info.backend_pid)
                                        entered.set()
                                        await release.wait()
                                yield conn
                        except LockNotAvailable:
                            if selected:
                                timeouts.append("postgres_lock_timeout")
                            raise
                        except TimeoutError:
                            if selected:
                                timeouts.append("client_deadline")
                            raise
                        except asyncio.CancelledError:
                            if selected:
                                timeouts.append("client_deadline_cancelled")
                            raise
                    return observed

                monkeypatch.setattr(issuance_module, "current_issuer_epoch_fence",
                                    instrument(issuance_module.current_issuer_epoch_fence, "issuer"))
                monkeypatch.setattr(module, "current_issuer_epoch_fence",
                                    instrument(module.current_issuer_epoch_fence, "executor"))
                monkeypatch.setattr(reservation_module, "current_issuer_epoch_fence",
                                    instrument(reservation_module.current_issuer_epoch_fence, "reservation"))
                sign_calls = []
                sign_association = None
                if stage == "sign":
                    sign_event = f"timeout-{uuid4()}"
                    sign_association = await associate_keycloak_proposal(
                        receipt=ProposalIPCReceipt("PROPOSAL_ONLY", str(uuid4())),
                        event_id=sign_event, deployment=deployment,
                    )
                    assert sign_association is not None
                    sign_attempt, _, prepared = issue(
                        tmp_path / "timeout-sign", deployment=deployment, event_id=sign_event,
                        attempt_id=sign_association.attempt_id, prepare_only=True,
                    )
                    _, sign_inputs, _, sign_risk, sign_decision, sign_start, sign_end = prepared
                    sign_inputs = {**sign_inputs, "trust_inputs": pin_issuer_public_key(
                        sign_inputs["trust_inputs"], pinned_key,
                    )}

                    class TimeoutSigner:
                        key_id = pinned_signer.key_id
                        algorithm = pinned_signer.algorithm
                        identity = pinned_signer.identity
                        role = pinned_signer.role

                        def sign(self, payload):
                            sign_calls.append(True)
                            return pinned_signer.sign(payload)

                    async def operation():
                        return await issuance_module.issue_associated_keycloak_authorization(
                            sign_risk, sign_decision, sign_start, sign_end,
                            event_id=sign_event, attempt_id=sign_attempt,
                            deployment=deployment, **sign_inputs, authorization_issuer_signer=TimeoutSigner(),
                        )
                else:
                    async def operation():
                        return await executor.execute(**args)

                dsn = db._normalize_dsn(os.environ["VERITAS_DATABASE_URL"])
                task = asyncio.create_task(operation())
                try:
                    await asyncio.wait_for(entered.wait(), 10)
                    async with await AsyncConnection.connect(dsn, autocommit=True) as observer:
                        if loss_scenario:
                            assert len(terminated) == 1
                            cursor = await observer.execute(
                                "SELECT pg_terminate_backend(%s)", (terminated[0],),
                            )
                            assert await cursor.fetchone() == (True,)
                            async with asyncio.timeout(3):
                                while True:
                                    cursor = await observer.execute(
                                        "SELECT NOT EXISTS (SELECT 1 FROM pg_stat_activity WHERE pid=%s)",
                                        (terminated[0],),
                                    )
                                    if await cursor.fetchone() == (True,):
                                        break
                                    await asyncio.sleep(0.01)
                            release.set()
                            if stage == "sign":
                                with pytest.raises(issuance_module.KeycloakIssuanceClaimError,
                                                   match="^KIC_ISSUANCE_FAILED_OR_UNKNOWN$"):
                                    await asyncio.wait_for(task, 12)
                            elif stage == "send":
                                result = await asyncio.wait_for(task, 12)
                                assert result is not None and result.observation == "TRANSPORT_UNKNOWN"
                                effect = await PostgresAtomicEffectStateStore().get(result.operation_id)
                                assert effect is not None and effect.state == execution.EffectExecutionState.EFFECT_UNKNOWN
                            else:
                                with pytest.raises(module.KeycloakLabExecutionError, match="KGR_LAB_EXECUTION_STOPPED"):
                                    await asyncio.wait_for(task, 12)
                            assert acquired == [stage]
                        else:
                            async with await AsyncConnection.connect(dsn) as blocker:
                                async with blocker.transaction():
                                    cursor = await blocker.execute(
                                        "SELECT root_id FROM public.issuer_trust_roots WHERE root_id=%s FOR UPDATE",
                                        (root.root_id,),
                                    )
                                    assert await cursor.fetchone() == (root.root_id,)
                                    cursor = await blocker.execute("SELECT pg_backend_pid()")
                                    blocker_pid = (await cursor.fetchone())[0]
                                    release.set()
                                    async with asyncio.timeout(3):
                                        while True:
                                            cursor = await observer.execute(
                                                """SELECT EXISTS (
                                                   SELECT 1 FROM pg_stat_activity
                                                   WHERE wait_event_type = 'Lock'
                                                     AND %s = ANY(pg_blocking_pids(pid))
                                                     AND query LIKE '%%issuer_trust_roots%%FOR SHARE%%'
                                                )""", (blocker_pid,),
                                            )
                                            if await cursor.fetchone() == (True,):
                                                break
                                            await asyncio.sleep(0.01)
                                    assert not task.done()
                                    if stage == "sign":
                                        with pytest.raises(issuance_module.KeycloakIssuanceClaimError,
                                                           match="^KIC_ISSUANCE_FAILED_OR_UNKNOWN$"):
                                            await asyncio.wait_for(task, 12)
                                    elif stage == "send":
                                        result = await asyncio.wait_for(task, 12)
                                        assert result is not None and result.observation == "TRANSPORT_UNKNOWN"
                                        effect = await PostgresAtomicEffectStateStore().get(result.operation_id)
                                        assert effect is not None and effect.state == execution.EffectExecutionState.EFFECT_UNKNOWN
                                    else:
                                        with pytest.raises(module.KeycloakLabExecutionError, match="KGR_LAB_EXECUTION_STOPPED"):
                                            await asyncio.wait_for(task, 12)
                                    assert acquired == []
                                    assert timeouts == ["postgres_lock_timeout"] or (
                                        stage == "send" and timeouts == ["client_deadline_cancelled"]
                                    )
                finally:
                    release.set()
                    if not task.done():
                        task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                assert sign_calls == []
                consumed = await store.get(authorization_id)
                expected_consumed = stage in ("reserve", "commit", "send")
                assert (consumed is not None) == expected_consumed
                expected_order = {
                    "sign": None, "consume": None, "reserve": None,
                    "commit": KeycloakDispatchOrder.RESERVED.value,
                    "send": KeycloakDispatchOrder.COMMITTED.value,
                }[stage]
                pool = await db.get_pool()
                async with pool.connection() as conn:
                    cursor = await conn.execute(
                        "SELECT resolution FROM public.bind_sandbox_dispatch_order WHERE authorization_id=%s",
                        (authorization_id,),
                    )
                    row = await cursor.fetchone()
                    assert row == (None if expected_order is None else (expected_order,))
                    cursor = await conn.execute(
                        "SELECT count(*) FROM public.bind_effect_states WHERE authorization_id=%s",
                        (authorization_id,),
                    )
                    assert await cursor.fetchone() == (int(stage in ("commit", "send")),)
                    if sign_association is not None:
                        cursor = await conn.execute(
                            "SELECT state, signature_digest FROM public.bind_keycloak_issuance_claims WHERE business_event_key=%s",
                            (sign_association.business_event_key,),
                        )
                        assert await cursor.fetchone() == ("CLAIMED_UNKNOWN", None)
                if expected_consumed:
                    with pytest.raises(module.KeycloakLabExecutionError, match="KGR_LAB_EXECUTION_STOPPED") as replay:
                        await executor.execute(**args)
                    assert replay.value.reason == "ALREADY_CONSUMED"
                    assert await store.get(authorization_id) == consumed
                assert posts == [] and received_requests == []
                assert await bridge.mappings() == []
                assert await bridge.audit_events(require_available=True) == []
                assert await epoch_store.get(root.root_id) == root
                directory = os.getenv("VERITAS_KEYCLOAK_WORKER_EVIDENCE_DIR")
                if directory:
                    evidence_dir = Path(directory)
                    evidence_dir.mkdir(parents=True, exist_ok=True)
                    (evidence_dir / f"{scenario}.json").write_text(
                        json.dumps({
                            "tested_sha": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
                            "scenario": scenario, "stage": stage,
                            **({"backend_terminated": True, "fence_acquired": True} if loss_scenario else {
                                "lock_wait_observed": True, "timeout": timeouts[0], "fence_acquired": False,
                            }),
                            "sign_calls": len(sign_calls),
                            "claim_unknown": stage == "sign", "consumed": expected_consumed,
                            "dispatch_order": expected_order, "effect_unknown": stage in ("commit", "send"),
                            "replay_denied": expected_consumed, "posts": len(posts),
                            "received_requests": len(received_requests),
                            "grant_events": len(await bridge.audit_events(require_available=True)),
                        }, indent=2) + "\n", encoding="utf-8",
                    )

            elif fault_scenario:
                from contextlib import asynccontextmanager
                from psycopg import OperationalError
                from psycopg.errors import InsufficientPrivilege
                from veritas_os.storage import db

                bridge = KeycloakBridge(upstream, keycloak, None)
                store = PostgresAtomicAuthorizationConsumptionStore()
                assert await store.get(first[2].authorization_id) is None
                fault_event = f"fault-{uuid4()}"
                fault_association = await associate_keycloak_proposal(
                    receipt=ProposalIPCReceipt("PROPOSAL_ONLY", str(uuid4())),
                    event_id=fault_event, deployment=deployment,
                )
                assert fault_association is not None
                fault_attempt, _, prepared = issue(
                    tmp_path / "fault-issue", deployment=deployment, event_id=fault_event,
                    attempt_id=fault_association.attempt_id, prepare_only=True,
                )
                _, fault_inputs, _, fault_risk, fault_decision, fault_start, fault_end = prepared
                fault_inputs = {**fault_inputs, "trust_inputs": pin_issuer_public_key(
                    fault_inputs["trust_inputs"], pinned_key,
                )}

                class CountingFaultSigner:
                    key_id = pinned_signer.key_id
                    algorithm = pinned_signer.algorithm
                    identity = pinned_signer.identity
                    role = pinned_signer.role
                    calls = 0

                    def sign(self, payload):
                        self.calls += 1
                        return pinned_signer.sign(payload)

                counted = CountingFaultSigner()
                actual_pool = await db.get_pool()
                reads = []
                missing_id = str(uuid4())

                class ReadFaultConnection:
                    def __init__(self, conn):
                        self.conn = conn

                    def transaction(self):
                        return self.conn.transaction()

                    async def execute(self, sql, params=None):
                        if "FROM public.issuer_trust_roots WHERE root_id" in sql:
                            reads.append(scenario)
                            if scenario == "issuer_fault_read_denied":
                                raise InsufficientPrivilege("injected issuer root read denial")
                            assert scenario == "issuer_fault_missing_root"
                            # Real query against an absent root, not a mocked row.
                            return await self.conn.execute(sql, (missing_id,))
                        return await self.conn.execute(sql, params)

                class ReadFaultPool:
                    @asynccontextmanager
                    async def connection(self, *pos, **kw):
                        async with actual_pool.connection(*pos, **kw) as conn:
                            yield ReadFaultConnection(conn)

                async def fault_pool():
                    if scenario == "issuer_fault_db_unavailable":
                        reads.append(scenario)
                        raise OperationalError("injected database acquisition failure")
                    return ReadFaultPool()

                code = (
                    "ETR_ROOT_REQUIRED" if scenario == "issuer_fault_missing_root"
                    else "ETR_STORAGE_UNKNOWN"
                )
                with monkeypatch.context() as patch:
                    patch.setattr(db, "get_pool", fault_pool)
                    with pytest.raises(IssuerTrustEpochError, match=f"^{code}$"):
                        await issue_associated_keycloak_authorization(
                            fault_risk, fault_decision, fault_start, fault_end,
                            event_id=fault_event, attempt_id=fault_attempt,
                            deployment=deployment, **fault_inputs, authorization_issuer_signer=counted,
                        )
                    with pytest.raises(module.KeycloakLabExecutionError, match="KGR_LAB_EXECUTION_STOPPED"):
                        await executor.execute(**args)
                assert reads == [scenario, scenario]
                assert counted.calls == 0
                assert await store.get(first[2].authorization_id) is None
                async with actual_pool.connection() as conn:
                    cursor = await conn.execute(
                        "SELECT count(*) FROM public.bind_keycloak_issuance_claims WHERE business_event_key = %s",
                        (fault_association.business_event_key,),
                    )
                    assert await cursor.fetchone() == (0,)
                    cursor = await conn.execute(
                        "SELECT count(*) FROM public.bind_sandbox_dispatch_order WHERE authorization_id = %s",
                        (first[2].authorization_id,),
                    )
                    assert await cursor.fetchone() == (0,)
                assert posts == [] and received_requests == []
                assert await bridge.mappings() == []
                assert await bridge.audit_events(require_available=True) == []
                assert await epoch_store.get(root.root_id) == root
                directory = os.getenv("VERITAS_KEYCLOAK_WORKER_EVIDENCE_DIR")
                if directory:
                    evidence_dir = Path(directory)
                    evidence_dir.mkdir(parents=True, exist_ok=True)
                    (evidence_dir / f"{scenario}.json").write_text(
                        json.dumps({
                            "tested_sha": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
                            "scenario": scenario, "fault_observations": len(reads),
                            "issuance_rejection": code, "sign_calls": counted.calls,
                            "issuance_claims": 0, "consumed": False, "dispatch_rows": 0,
                            "posts": len(posts), "received_requests": len(received_requests),
                            "grant_events": len(await bridge.audit_events(require_available=True)),
                            "root_unchanged_after_fault": True,
                        }, indent=2) + "\n", encoding="utf-8",
                    )

            elif fence_scenario:
                from contextlib import asynccontextmanager, nullcontext
                from psycopg import AsyncConnection
                from veritas_os.storage import db

                bridge = KeycloakBridge(upstream, keycloak, None)
                store = PostgresAtomicAuthorizationConsumptionStore()
                authorization_id = first[2].authorization_id
                assert await store.get(authorization_id) is None
                actual_fence = module.current_issuer_epoch_fence
                entered = asyncio.Event()
                release = asyncio.Event()
                successor = replace(root, epoch=2, revoked=True)
                transition = IssuerTrustTransition(root, successor, "REVOKE")
                calls = 0

                async def revoke():
                    return await epoch_store.apply(
                        root.root_id, transition, rotation_key.sign(transition_payload(transition)),
                        rotation_public_key=rotation_public,
                    )

                @asynccontextmanager
                async def observed_fence(*fence_args, **fence_kwargs):
                    nonlocal calls
                    calls += 1
                    if calls == 1 and scenario != "issuer_fence_send_first":
                        entered.set()
                        await release.wait()
                    async with actual_fence(*fence_args, **fence_kwargs) as conn:
                        if calls == 2 and scenario == "issuer_fence_send_first":
                            entered.set()
                            await release.wait()
                        yield conn

                monkeypatch.setattr(module, "current_issuer_epoch_fence", observed_fence)

                async def wait_for_lock(observer, mode, blocker):
                    async with asyncio.timeout(4):
                        while True:
                            cursor = await observer.execute(
                                """SELECT EXISTS (
                                    SELECT 1 FROM pg_stat_activity
                                    WHERE wait_event_type = 'Lock'
                                      AND %s = ANY(pg_blocking_pids(pid))
                                      AND query LIKE %s
                                )""", (blocker, "%issuer_trust_roots%FOR " + mode + "%"),
                            )
                            if await cursor.fetchone() == (True,):
                                return
                            await asyncio.sleep(0.01)

                dsn = db._normalize_dsn(os.environ["VERITAS_DATABASE_URL"])
                execution_task = None
                revoke_task = None
                try:
                    async with await AsyncConnection.connect(dsn, autocommit=True) as observer:
                        if scenario == "issuer_fence_send_first":
                            execution_task = asyncio.create_task(executor.execute(**args))
                            await asyncio.wait_for(entered.wait(), 10)
                            cursor = await observer.execute(
                                """SELECT pid FROM pg_stat_activity
                                   WHERE query LIKE '%issuer_trust_roots%FOR SHARE%'
                                     AND state = 'idle in transaction'
                                     AND pid <> pg_backend_pid()"""
                            )
                            holders = await cursor.fetchall()
                            assert len(holders) == 1
                            revoke_task = asyncio.create_task(revoke())
                            await wait_for_lock(observer, "UPDATE", holders[0][0])
                            assert not revoke_task.done()
                            assert posts == [] and received_requests == []
                            release.set()
                            result = await asyncio.wait_for(execution_task, 15)
                            assert result is not None and result.observation == "HTTP_204_UNVERIFIED"
                            assert await asyncio.wait_for(revoke_task, 5) == successor
                            assert await store.get(authorization_id) is not None
                            assert posts == [first[1].body]
                            assert len(await bridge.audit_events(require_available=True)) == 1
                        else:
                            execution_task = asyncio.create_task(executor.execute(**args))
                            await asyncio.wait_for(entered.wait(), 10)
                            async with await AsyncConnection.connect(dsn) as blocker:
                                async with blocker.transaction():
                                    cursor = await blocker.execute(
                                        "SELECT root_id FROM public.issuer_trust_roots WHERE root_id=%s FOR UPDATE",
                                        (root.root_id,),
                                    )
                                    assert await cursor.fetchone() == (root.root_id,)
                                    cursor = await blocker.execute("SELECT pg_backend_pid()")
                                    blocker_pid = (await cursor.fetchone())[0]
                                    release.set()
                                    await wait_for_lock(observer, "SHARE", blocker_pid)
                                    assert not execution_task.done()
                                    assert await store.get(authorization_id) is None
                                    if scenario == "issuer_fence_expire_wait":
                                        fence_expired = True
                                    else:
                                        class HeldPool:
                                            def connection(self):
                                                return nullcontext(blocker)

                                        async def held_pool():
                                            return HeldPool()

                                        with monkeypatch.context() as patch:
                                            patch.setattr(db, "get_pool", held_pool)
                                            assert await revoke() == successor
                            with pytest.raises(module.KeycloakLabExecutionError, match="KGR_LAB_EXECUTION_STOPPED"):
                                await asyncio.wait_for(execution_task, 10)
                            assert await store.get(authorization_id) is None
                            assert posts == [] and received_requests == []
                            assert await bridge.mappings() == []
                            assert await bridge.audit_events(require_available=True) == []
                            pool = await db.get_pool()
                            async with pool.connection() as conn:
                                cursor = await conn.execute(
                                    "SELECT count(*) FROM public.bind_sandbox_dispatch_order WHERE authorization_id=%s",
                                    (authorization_id,),
                                )
                                assert await cursor.fetchone() == (0,)
                            assert await epoch_store.get(root.root_id) == (
                                root if scenario == "issuer_fence_expire_wait" else successor
                            )
                finally:
                    release.set()
                    for task in (execution_task, revoke_task):
                        if task is not None and not task.done():
                            task.cancel()
                    await asyncio.gather(
                        *(task for task in (execution_task, revoke_task) if task is not None),
                        return_exceptions=True,
                    )

            elif epoch_scenario:
                from veritas_os.policy.native_bind_authorization import verify_native_bind_authorization
                from veritas_os.storage.db import get_pool

                bridge = KeycloakBridge(upstream, keycloak, None)
                store = PostgresAtomicAuthorizationConsumptionStore()
                old_deployment = deployment
                old_id = first[2].authorization_id
                assert verify_native_bind_authorization(first[2], **first[3]).authorization_id == old_id
                assert await store.get(old_id) is None
                _, next_template, next_signer = _bind_signature_setup()
                next_key = next_signer.private_key.public_key().public_bytes_raw()
                next_template = replace(next_template, authorization_issuer_signature_verifier=replace(
                    next_template.authorization_issuer_signature_verifier, authorization_artifact_version="v2",
                ))
                next_pin = issuer_trust_digest(pin_issuer_public_key(next_template, next_key))
                assert next_pin != pin and next_key != pinned_key
                revoked = scenario == "issuer_epoch_revoked"
                successor = replace(
                    root, epoch=2, revoked=revoked, trust_digest=pin if revoked else next_pin,
                    issuer_key_fingerprints=(sha256_hex(next_key),) if keyed_scenario else (),
                )
                transition = IssuerTrustTransition(root, successor, "REVOKE" if revoked else "ROTATE")
                assert await epoch_store.apply(
                    root.root_id, transition, rotation_key.sign(transition_payload(transition)),
                    rotation_public_key=rotation_public,
                ) == successor
                code = "ETR_ROOT_REVOKED" if revoked else "ETR_CURRENT_EPOCH_MISMATCH"
                retired_denials = []
                if keyed_scenario:
                    active_trust = pin_issuer_public_key(next_template, next_key)
                    old_trust = pin_issuer_public_key(template, pinned_key)
                    verifier = active_trust.authorization_issuer_signature_verifier
                    key_id = next_signer.key_id
                    for label, keys in (
                        ("alias", {"retired-alias": pinned_key}),
                        ("mixed", {key_id: next_key, "retired-alias": pinned_key}),
                    ):
                        candidate_verifier = replace(
                            verifier, trusted_public_keys=keys,
                            trusted_identities={k: verifier.trusted_identities[key_id] for k in keys},
                            trusted_roles={k: verifier.trusted_roles[key_id] for k in keys},
                        )
                        policy = active_trust.authorization_issuer_verifier_policy
                        candidate_trust = replace(
                            active_trust, authorization_issuer_signature_verifier=candidate_verifier,
                            authorization_issuer_verifier_policy=replace(policy, approved_verifiers=[
                                replace(policy.approved_verifiers[0], verifier_policy_hash=candidate_verifier.policy_hash()),
                            ]),
                        )
                        candidate = replace(
                            successor, epoch=3, trust_digest=issuer_trust_digest(candidate_trust),
                            issuer_key_fingerprints=issuer_key_fingerprints(candidate_trust),
                        )
                        assert candidate.trust_digest not in (root.trust_digest, successor.trust_digest)
                        attack = IssuerTrustTransition(successor, candidate, "ROTATE")
                        with pytest.raises(IssuerTrustEpochError, match="^ETR_RETIRED_KEY$"):
                            await epoch_store.apply(
                                root.root_id, attack, rotation_key.sign(transition_payload(attack)),
                                rotation_public_key=rotation_public,
                            )
                        retired_denials.append(label)
                    replay = IssuerTrustTransition(successor, replace(
                        successor, epoch=3, trust_digest=issuer_trust_digest(old_trust),
                        issuer_key_fingerprints=issuer_key_fingerprints(old_trust),
                    ), "ROTATE")
                    with pytest.raises(IssuerTrustEpochError, match="^ETR_RETIRED_DIGEST$"):
                        await epoch_store.apply(
                            root.root_id, replay, rotation_key.sign(transition_payload(replay)),
                            rotation_public_key=rotation_public,
                        )
                    retired_denials.append("original")
                    assert await epoch_store.get(root.root_id) == successor
                    from veritas_os.policy.keycloak_current_issuer_epoch import require_current_issuer_epoch

                    current_profile = replace(deployment, issuer_trust_epoch=2, issuer_trust_pin=next_pin)
                    with pytest.raises(IssuerTrustEpochError, match="^ETR_ISSUER_KEY_SET_MISMATCH$"):
                        await require_current_issuer_epoch(current_profile, old_trust)
                    await require_current_issuer_epoch(current_profile, active_trust)

                class CountingSigner:
                    key_id = pinned_signer.key_id
                    algorithm = pinned_signer.algorithm
                    identity = pinned_signer.identity
                    role = pinned_signer.role
                    calls = 0

                    def sign(self, payload):
                        self.calls += 1
                        return pinned_signer.sign(payload)

                counted = CountingSigner()
                stale_event = f"stale-{uuid4()}"
                stale_association = await associate_keycloak_proposal(
                    receipt=ProposalIPCReceipt("PROPOSAL_ONLY", str(uuid4())),
                    event_id=stale_event, deployment=old_deployment,
                )
                assert stale_association is not None
                stale_attempt, _, stale_prepared = issue(
                    tmp_path / "stale-issue", deployment=old_deployment, event_id=stale_event,
                    attempt_id=stale_association.attempt_id, prepare_only=True,
                )
                _, stale_inputs, _, stale_risk, stale_decision, stale_start, stale_end = stale_prepared
                stale_inputs = {**stale_inputs, "trust_inputs": pin_issuer_public_key(stale_inputs["trust_inputs"], pinned_key)}
                with pytest.raises(IssuerTrustEpochError, match=f"^{code}$"):
                    await issue_associated_keycloak_authorization(
                        stale_risk, stale_decision, stale_start, stale_end,
                        event_id=stale_event, attempt_id=stale_attempt, deployment=old_deployment,
                        **stale_inputs, authorization_issuer_signer=counted,
                    )
                assert counted.calls == 0
                # The historical signature remains valid under its original trust.
                assert verify_native_bind_authorization(first[2], **first[3]).authorization_id == old_id
                with pytest.raises(module.KeycloakLabExecutionError, match="KGR_LAB_EXECUTION_STOPPED"):
                    await executor.execute(**args)
                assert await store.get(old_id) is None
                pool = await get_pool()
                async with pool.connection() as conn:
                    cursor = await conn.execute(
                        "SELECT count(*) FROM public.bind_keycloak_issuance_claims WHERE business_event_key = %s",
                        (stale_association.business_event_key,),
                    )
                    assert await cursor.fetchone() == (0,)
                    cursor = await conn.execute(
                        "SELECT count(*) FROM public.bind_sandbox_dispatch_order WHERE authorization_id = %s",
                        (old_id,),
                    )
                    assert await cursor.fetchone() == (0,)
                assert posts == [] and received_requests == []
                assert await bridge.mappings() == []
                assert await bridge.audit_events(require_available=True) == []
                if not revoked:
                    current_deployment = replace(old_deployment, issuer_trust_epoch=2, issuer_trust_pin=next_pin)
                    current_event = f"current-{uuid4()}"
                    current_association = await associate_keycloak_proposal(
                        receipt=ProposalIPCReceipt("PROPOSAL_ONLY", str(uuid4())),
                        event_id=current_event, deployment=current_deployment,
                    )
                    assert current_association is not None
                    new_attempt, new_binding, new_prepared = issue(
                        tmp_path / "current-issue", deployment=current_deployment, event_id=current_event,
                        attempt_id=current_association.attempt_id, prepare_only=True,
                    )
                    _, new_inputs, _, new_risk, new_decision, new_start, new_end = new_prepared
                    new_inputs = {**new_inputs, "trust_inputs": pin_issuer_public_key(new_inputs["trust_inputs"], next_key)}
                    new_artifact = await issue_associated_keycloak_authorization(
                        new_risk, new_decision, new_start, new_end,
                        event_id=current_event, attempt_id=new_attempt, deployment=current_deployment,
                        **new_inputs, authorization_issuer_signer=next_signer,
                    )
                    assert new_artifact.authorization_id != old_id
                    new_executor, new_args = wiring(
                        (new_attempt, new_binding, new_artifact, new_inputs),
                        deployment=current_deployment, event_id=current_event,
                    )
                    result = await asyncio.wait_for(new_executor.execute(**new_args), 20)
                    assert result is not None and result.observation == "HTTP_204_UNVERIFIED"
                    assert await store.get(new_artifact.authorization_id) is not None
                    assert posts == [new_binding.body]
                    assert len(await bridge.audit_events(require_available=True)) == 1
                    if keyed_scenario:
                        pending_event = f"pending-{uuid4()}"
                        pending_association = await associate_keycloak_proposal(
                            receipt=ProposalIPCReceipt("PROPOSAL_ONLY", str(uuid4())),
                            event_id=pending_event, deployment=current_deployment,
                        )
                        assert pending_association is not None
                        pending_attempt, pending_binding, pending_prepared = issue(
                            tmp_path / "pending-revoke", deployment=current_deployment,
                            event_id=pending_event, attempt_id=pending_association.attempt_id, prepare_only=True,
                        )
                        _, pending_inputs, _, pending_risk, pending_decision, pending_start, pending_end = pending_prepared
                        pending_inputs = {**pending_inputs, "trust_inputs": pin_issuer_public_key(
                            pending_inputs["trust_inputs"], next_key,
                        )}
                        pending = await issue_associated_keycloak_authorization(
                            pending_risk, pending_decision, pending_start, pending_end,
                            event_id=pending_event, attempt_id=pending_attempt,
                            deployment=current_deployment, **pending_inputs, authorization_issuer_signer=next_signer,
                        )
                        assert verify_native_bind_authorization(pending, **pending_inputs).authorization_id == pending.authorization_id
                        terminal = replace(successor, epoch=3, revoked=True)
                        revoke_transition = IssuerTrustTransition(successor, terminal, "REVOKE")
                        assert await epoch_store.apply(
                            root.root_id, revoke_transition, rotation_key.sign(transition_payload(revoke_transition)),
                            rotation_public_key=rotation_public,
                        ) == terminal
                        pending_executor, pending_args = wiring(
                            (pending_attempt, pending_binding, pending, pending_inputs),
                            deployment=current_deployment, event_id=pending_event,
                        )
                        with pytest.raises(module.KeycloakLabExecutionError, match="KGR_LAB_EXECUTION_STOPPED"):
                            await pending_executor.execute(**pending_args)
                        assert await store.get(pending.authorization_id) is None
                        after_event = f"after-revoke-{uuid4()}"
                        after_association = await associate_keycloak_proposal(
                            receipt=ProposalIPCReceipt("PROPOSAL_ONLY", str(uuid4())),
                            event_id=after_event, deployment=current_deployment,
                        )
                        assert after_association is not None
                        after_attempt, _, after_prepared = issue(
                            tmp_path / "after-revoke", deployment=current_deployment,
                            event_id=after_event, attempt_id=after_association.attempt_id, prepare_only=True,
                        )
                        _, after_inputs, _, after_risk, after_decision, after_start, after_end = after_prepared
                        after_inputs = {**after_inputs, "trust_inputs": pin_issuer_public_key(
                            after_inputs["trust_inputs"], next_key,
                        )}
                        with pytest.raises(IssuerTrustEpochError, match="^ETR_ROOT_REVOKED$"):
                            await issue_associated_keycloak_authorization(
                                after_risk, after_decision, after_start, after_end,
                                event_id=after_event, attempt_id=after_attempt,
                                deployment=current_deployment, **after_inputs, authorization_issuer_signer=next_signer,
                            )
                        reactivate = IssuerTrustTransition(terminal, replace(
                            terminal, epoch=4, revoked=False, trust_digest=root.trust_digest,
                        ), "ROTATE")
                        with pytest.raises(IssuerTrustEpochError, match="^ETR_ROOT_REVOKED$"):
                            await epoch_store.apply(
                                root.root_id, reactivate, rotation_key.sign(transition_payload(reactivate)),
                                rotation_public_key=rotation_public,
                            )
                        assert await epoch_store.get(root.root_id) == terminal
                        async with pool.connection() as conn:
                            cursor = await conn.execute(
                                "SELECT count(*) FROM public.bind_sandbox_dispatch_order WHERE authorization_id = %s",
                                (pending.authorization_id,),
                            )
                            assert await cursor.fetchone() == (0,)
                            cursor = await conn.execute(
                                "SELECT count(*) FROM public.bind_keycloak_issuance_claims WHERE business_event_key = %s",
                                (after_association.business_event_key,),
                            )
                            assert await cursor.fetchone() == (0,)
                            cursor = await conn.execute(
                                """SELECT epoch, operation, issuer_key_fingerprints
                                   FROM public.issuer_trust_epoch_history WHERE root_id = %s ORDER BY epoch""",
                                (root.root_id,),
                            )
                            assert await cursor.fetchall() == [
                                (1, "GENESIS", list(root.issuer_key_fingerprints)),
                                (2, "ROTATE", list(successor.issuer_key_fingerprints)),
                                (3, "REVOKE", list(terminal.issuer_key_fingerprints)),
                            ]
                        assert posts == [new_binding.body] and len(received_requests) == 1
                        assert len(await bridge.audit_events(require_available=True)) == 1
                assert await store.get(old_id) is None
                directory = os.getenv("VERITAS_KEYCLOAK_WORKER_EVIDENCE_DIR")
                if directory:
                    evidence_dir = Path(directory)
                    evidence_dir.mkdir(parents=True, exist_ok=True)
                    (evidence_dir / f"{scenario}.json").write_text(
                        json.dumps({
                            "tested_sha": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
                            "scenario": scenario, "epoch": successor.epoch, "revoked": successor.revoked,
                            "stale_sign_calls": counted.calls, "stale_rejection": code,
                            "old_signature_verified": True, "old_consumed": False,
                            "old_dispatch_rows": 0, "stale_claims": 0,
                            "posts": len(posts), "received_requests": len(received_requests),
                            "grant_events": len(await bridge.audit_events(require_available=True)),
                            **({"retired_denials": retired_denials, "terminal_epoch": terminal.epoch,
                                "terminal_revoked": terminal.revoked, "post_revoke_issue_denied": True,
                                "post_revoke_execution_denied": True, "reactivation_denied": True,
                                "fingerprint_mismatch_denied": True} if keyed_scenario else {}),
                        }, indent=2) + "\n", encoding="utf-8",
                    )

            elif snapshot_scenario:
                from copy import deepcopy
                from veritas_os.policy.live_adapter_bind_authorization_contracts import LiveAdapterBindAuthorizationError
                from veritas_os.storage.db import get_pool

                bridge = KeycloakBridge(upstream, keycloak, None)
                store = PostgresAtomicAuthorizationConsumptionStore()
                authorization_id = first[2].authorization_id
                original_trust = args["trust_inputs"]
                clean_trust = deepcopy(original_trust)
                assert await store.get(authorization_id) is None
                assert await bridge.mappings() == []
                assert await bridge.audit_events(require_available=True) == []
                actual_consume = module.consume_native_bind_authorization
                actual_pin = module.require_pinned_issuer_trust
                actual_post = executor._post_once
                internal = []
                pin_rejections = []
                injections = []

                def check_pin(trust, *, expected_digest):
                    try:
                        return actual_pin(trust, expected_digest=expected_digest)
                    except LiveAdapterBindAuthorizationError as exc:
                        pin_rejections.append(str(exc))
                        raise

                def mutate(trust):
                    keys = trust.authorization_issuer_signature_verifier.trusted_public_keys
                    assert keys
                    keys.clear()
                    injections.append(scenario)

                async def consume(*pos, **kw):
                    result = await actual_consume(*pos, **kw)
                    assert await store.get(authorization_id) is not None
                    internal.append(kw["trust_inputs"])
                    assert internal[0] is not original_trust
                    if scenario == "issuer_snapshot_detached":
                        mutate(original_trust)
                        assert issuer_trust_digest(internal[0]) == pin
                    elif scenario == "issuer_snapshot_after_consume":
                        mutate(internal[0])
                    return result

                async def post(dispatch, binding, permit, credential, recheck):
                    if scenario == "issuer_snapshot_before_send":
                        # Inject after the real TLS connection and immediately
                        # before the real sink's final recheck.
                        def changed_recheck():
                            mutate(internal[0])
                            recheck()
                        return await actual_post(dispatch, binding, permit, credential, changed_recheck)
                    return await actual_post(dispatch, binding, permit, credential, recheck)

                with monkeypatch.context() as patch:
                    patch.setattr(module, "consume_native_bind_authorization", consume)
                    patch.setattr(module, "require_pinned_issuer_trust", check_pin)
                    patch.setattr(executor, "_post_once", post)
                    if scenario == "issuer_snapshot_after_consume":
                        with pytest.raises(module.KeycloakLabExecutionError, match="KGR_LAB_EXECUTION_STOPPED"):
                            await executor.execute(**args)
                        result = None
                    else:
                        result = await executor.execute(**args)

                assert injections == [scenario]
                assert len(internal) == 1
                consumption = await store.get(authorization_id)
                assert consumption is not None
                pool = await get_pool()
                async with pool.connection() as conn:
                    cursor = await conn.execute(
                        "SELECT count(*) FROM public.bind_sandbox_dispatch_order WHERE authorization_id = %s",
                        (authorization_id,),
                    )
                    assert await cursor.fetchone() == (
                        0 if scenario == "issuer_snapshot_after_consume" else 1,
                    )
                if scenario == "issuer_snapshot_detached":
                    assert pin_rejections == []
                    assert result is not None and result.observation == "HTTP_204_UNVERIFIED"
                    assert posts == [first[1].body]
                    assert len(await bridge.audit_events(require_available=True)) == 1
                else:
                    assert pin_rejections == ["ETR_ISSUER_TRUST_INVALID"]
                    assert posts == [] and received_requests == []
                    assert await bridge.mappings() == []
                    assert await bridge.audit_events(require_available=True) == []
                    if scenario == "issuer_snapshot_before_send":
                        assert result is not None and result.observation == "TRANSPORT_UNKNOWN"
                        effect = await PostgresAtomicEffectStateStore().get(result.operation_id)
                        assert effect is not None and effect.state == execution.EffectExecutionState.EFFECT_UNKNOWN
                # Restore only the caller's trust, never the consumed grant.
                with pytest.raises(module.KeycloakLabExecutionError) as replay:
                    await executor.execute(**{**args, "trust_inputs": clean_trust})
                assert replay.value.reason == "ALREADY_CONSUMED"
                assert await store.get(authorization_id) == consumption
                directory = os.getenv("VERITAS_KEYCLOAK_WORKER_EVIDENCE_DIR")
                if directory:
                    evidence_dir = Path(directory)
                    evidence_dir.mkdir(parents=True, exist_ok=True)
                    (evidence_dir / f"{scenario}.json").write_text(
                        json.dumps({
                            "tested_sha": subprocess.check_output(
                                ["git", "rev-parse", "HEAD"], text=True,
                            ).strip(),
                            "scenario": scenario,
                            "injections": len(injections),
                            "pin_rejections": pin_rejections,
                            "consumed": True,
                            "dispatch_rows": 0 if result is None else 1,
                            "observation": None if result is None else result.observation,
                            "posts": len(posts),
                            "received_requests": len(received_requests),
                            "grant_events": len(await bridge.audit_events(require_available=True)),
                            "replay_reason": replay.value.reason,
                        }, indent=2) + "\n", encoding="utf-8",
                    )

            elif scenario == "permit_boundary":
                import hashlib

                from veritas_os.policy.bind_execution_capability import (
                    BindExecutionCapabilityError,
                    BoundExecutionPermit,
                )

                bridge = KeycloakBridge(upstream, keycloak, None)
                assert await bridge.audit_events(require_available=True) == []
                assert await bridge.mappings() == []
                store = PostgresAtomicAuthorizationConsumptionStore()
                assert await store.get(first[2].authorization_id) is None
                actual_post = executor._post_once
                observations = {}

                async def probe(dispatch, binding, permit, credential, recheck):
                    # Exercise the real sink with the genuine committed attempt.
                    # Fault injection changes only the input to that sink.
                    changed_body = dispatch.body_bytes + b" "
                    altered = replace(
                        dispatch, body_bytes=changed_body,
                        body_digest=hashlib.sha256(changed_body).hexdigest(),
                    )

                    async def rejected(name, candidate, candidate_binding, candidate_permit, code):
                        before = (len(received_requests), len(posts))
                        with pytest.raises(BindExecutionCapabilityError, match=f"^{code}$"):
                            await actual_post(
                                candidate, candidate_binding, candidate_permit, credential, recheck,
                            )
                        assert (len(received_requests), len(posts)) == before
                        observations[name] = {"code": code, "additional_posts": 0}

                    await rejected(
                        "missing_permit", dispatch, binding, None,
                        "PERMIT_PROVENANCE_INVALID",
                    )
                    await rejected(
                        "reconstructed_permit", dispatch, binding,
                        object.__new__(BoundExecutionPermit), "PERMIT_PROVENANCE_INVALID",
                    )
                    await rejected(
                        "changed_body", altered, binding, permit,
                        "PERMIT_FINAL_DISPATCH_MISMATCH",
                    )
                    await rejected(
                        "changed_binding", dispatch, replace(binding, operation_id="other"),
                        permit, "PERMIT_BINDING_MISMATCH",
                    )
                    assert await bridge.audit_events(require_available=True) == []
                    assert await bridge.mappings() == []
                    assert received_requests == [] and posts == []

                    result = await actual_post(dispatch, binding, permit, credential, recheck)
                    assert result == "HTTP_204_UNVERIFIED"
                    assert posts == [first[1].body]
                    await rejected(
                        "replayed_permit", dispatch, binding, permit, "PERMIT_NOT_ACTIVE",
                    )
                    return result

                with monkeypatch.context() as probe_patch:
                    probe_patch.setattr(executor, "_post_once", probe)
                    result = await executor.execute(**args)
                assert result is not None and result.observation == "HTTP_204_UNVERIFIED"
                assert set(observations) == {
                    "missing_permit", "reconstructed_permit", "changed_body",
                    "changed_binding", "replayed_permit",
                }
                assert len(received_requests) == 1
                assert posts == [first[1].body]
                assert await store.get(first[2].authorization_id) is not None
                events = await bridge.audit_events(require_available=True)
                assert len(events) == 1
                assert events[0]["authDetails"]["userId"] == keycloak["writer_user"]
                assert events[0]["operationType"] == "CREATE"
                assert events[0]["resourceType"] == "CLIENT_ROLE_MAPPING"
                assert await bridge.mappings() == [
                    {key: keycloak["role"][key] for key in ("id", "name")}
                ]
                effect = await PostgresAtomicEffectStateStore().get(result.operation_id)
                assert effect is not None
                evidence = await _read_durable_grant(
                    effect.operation_id, effect.record_hash, keycloak, lab_deployment=deployment,
                )
                assert evidence["grant_events"] == 1
                assert evidence["recovery_post_requests"] == 0
                assert evidence["confirmation_hash"] is not None
                assert posts == [first[1].body]

                directory = os.getenv("VERITAS_KEYCLOAK_WORKER_EVIDENCE_DIR")
                if directory:
                    evidence_dir = Path(directory)
                    evidence_dir.mkdir(parents=True, exist_ok=True)
                    (evidence_dir / "permit_boundary.json").write_text(
                        json.dumps({
                            "tested_sha": subprocess.check_output(
                                ["git", "rev-parse", "HEAD"], text=True
                            ).strip(),
                            "scenario": scenario,
                            "rejections": observations,
                            "received_requests": len(received_requests),
                            "posts": len(posts),
                            "grant_events": len(events),
                            "recovery_posts": evidence["recovery_post_requests"],
                            "confirmation_hash": evidence["confirmation_hash"],
                            "role_mapping_verified": True,
                        }, indent=2) + "\n", encoding="utf-8",
                    )
            elif scenario in NEGATIVE_GRANT_CASES:
                import base64

                from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
                from veritas_os.policy.live_adapter_bind_authorization_codec import (
                    native_bind_authorization_signature_payload,
                )

                case_id, expected_code = NEGATIVE_GRANT_CASES[scenario]
                bridge = KeycloakBridge(upstream, keycloak, None)
                assert await bridge.audit_events(require_available=True) == []
                assert await bridge.mappings() == []
                artifact = first[2]
                store = PostgresAtomicAuthorizationConsumptionStore()
                assert await store.get(artifact.authorization_id) is None

                # Establish the unmodified historical authorization and exact
                # target are valid before changing a single input.
                module._verify_keycloak_dispatch(
                    target=target, deployment_policy_digest=deployment.digest(),
                    source_inputs=args["issuance_source_inputs"],
                    **{k: v for k, v in args.items() if k != "issuance_source_inputs"},
                )
                if scenario in {"missing_authority", "missing_human"}:
                    field = (
                        "signed_authority_evidence_artifact"
                        if scenario == "missing_authority" else "signed_human_approval_artifact"
                    )
                    assert getattr(args["governance_inputs"], field) is not None
                    args = {
                        **args,
                        "governance_inputs": replace(args["governance_inputs"], **{field: None}),
                    }
                elif scenario == "substituted_role":
                    changed_target = replace(target, role_id=str(uuid4()))
                    executor, args = wiring(first, deployment=replace(deployment, target=changed_target))
                elif scenario in {"tampered_signature", "untrusted_issuer_key"}:
                    raw = artifact.model_dump(mode="json")
                    if scenario == "tampered_signature":
                        signature = bytearray(base64.urlsafe_b64decode(raw["authorization_signature"]))
                        signature[0] ^= 1
                        raw["authorization_signature"] = base64.urlsafe_b64encode(signature).decode()
                    else:
                        # A mathematically valid signature, using a fresh key
                        # absent from the pinned issuer trust configuration.
                        key = Ed25519PrivateKey.generate()
                        payload = native_bind_authorization_signature_payload(raw).encode()
                        signature = key.sign(payload)
                        key.public_key().verify(signature, payload)
                        raw["authorization_signature"] = base64.urlsafe_b64encode(signature).decode()
                    assert raw["authorization_signature"] != artifact.authorization_signature
                    args = {**args, "authorization": raw}

                # Observe the real rejection before the executor sanitizes
                # errors. Never supply a fabricated failure or accepting mock.
                observed_codes = []

                def observe_rejection(original):
                    def wrapped(*call_args, **call_kwargs):
                        try:
                            return original(*call_args, **call_kwargs)
                        except ValueError as error:
                            observed_codes.append(str(error).split(":", 1)[0])
                            raise
                    return wrapped

                with monkeypatch.context() as rejection_patch:
                    for name in (
                        "_verify_keycloak_dispatch", "_window", "_recheck_native_consumption_inputs",
                    ):
                        rejection_patch.setattr(
                            module, name, observe_rejection(getattr(module, name)),
                        )
                    with pytest.raises(
                        module.KeycloakLabExecutionError, match="^KGR_LAB_EXECUTION_STOPPED$",
                    ) as stopped:
                        await executor.execute(**args)

                assert observed_codes == [expected_code], observed_codes
                if scenario == "expired_authorization":
                    assert stopped.value.reason == "OUTSIDE_VALIDITY_WINDOW"
                assert received_requests == []
                assert posts == []
                assert await bridge.audit_events(require_available=True) == []
                assert await bridge.mappings() == []
                assert await store.get(artifact.authorization_id) is None

                directory = os.getenv("VERITAS_KEYCLOAK_WORKER_EVIDENCE_DIR")
                if directory:
                    evidence_dir = Path(directory)
                    evidence_dir.mkdir(parents=True, exist_ok=True)
                    (evidence_dir / f"negative_grant_{scenario}.json").write_text(
                        json.dumps({
                            "tested_sha": subprocess.check_output(
                                ["git", "rev-parse", "HEAD"], text=True
                            ).strip(),
                            "case_id": case_id,
                            "scenario": scenario,
                            "rejection_code": observed_codes[0],
                            "received_requests": len(received_requests),
                            "posts": len(posts),
                            "grant_events": 0,
                            "role_mapping_unchanged": True,
                            "authorization_unconsumed": True,
                            "historical_positive_verification": True,
                        }, indent=2) + "\n", encoding="utf-8",
                    )
            elif scenario == "cancel_first":
                assert (
                    await revoke_keycloak_authorization(
                        target=target,
                        deployment_policy_digest=deployment.digest(),
                        source_inputs=args["issuance_source_inputs"],
                        **{
                            k: v
                            for k, v in args.items()
                            if k != "issuance_source_inputs"
                        },
                    )
                    == KeycloakDispatchOrder.REVOKED
                )
                assert await executor.execute(**args) is None
            elif scenario == "restore_pending":
                from psycopg import sql

                from veritas_os.storage import db, sandbox_restore

                bridge = KeycloakBridge(upstream, keycloak, None)
                before_events = await bridge.audit_events(require_available=True)
                before_mappings = await bridge.mappings()
                assert len(before_events) < AUDIT_PAGE_LIMIT

                pool = await db.get_pool()
                async with pool.connection() as conn:
                    database = sql.Identifier(conn.info.dbname)
                    await conn.execute(
                        sql.SQL(
                            "ALTER DATABASE {} SET veritas.sandbox_restore_pending TO 'on'"
                        ).format(database)
                    )
                try:
                    assert await executor.execute(**args) is None
                    async with pool.connection() as conn:
                        result = await conn.execute(sandbox_restore.RECOVERY_PENDING)
                        assert await result.fetchone() == (True,)
                    assert await bridge.audit_events(require_available=True) == before_events
                    assert await bridge.mappings() == before_mappings
                finally:
                    async with pool.connection() as conn:
                        await conn.execute(
                            sql.SQL(
                                "ALTER DATABASE {} RESET veritas.sandbox_restore_pending"
                            ).format(database)
                        )
            elif scenario == "restore_after_grant" or resume:
                from urllib.parse import urlsplit

                import psycopg
                from psycopg.conninfo import conninfo_to_dict, make_conninfo

                from scripts.governance.reconcile_sandbox_restore import (
                    SandboxRestoreError,
                    reconcile,
                    recovery_digest,
                )
                from veritas_os.policy.native_bind_authorization_consumption import (
                    NativeAuthorizationConsumptionError,
                )
                from veritas_os.storage import db, sandbox_restore

                source_dsn = db.build_conninfo()
                prefix = "veritas_rehearsal_" if staging else "keycloak_restore_"
                database = f"{prefix}{uuid4().hex}"
                target_dsn = make_conninfo(source_dsn, dbname=database)
                env = os.environ.copy()
                for key, value in conninfo_to_dict(source_dsn).items():
                    if key in {"host", "port", "user", "password", "dbname", "sslmode"}:
                        name = "PGDATABASE" if key == "dbname" else f"PG{key.upper()}"
                        env[name] = value
                scripts = Path(__file__).resolve().parents[2] / "scripts"

                async def backup():
                    await asyncio.to_thread(
                        subprocess.run,
                        ["bash", str(scripts / "backup_postgres.sh"), "--output", str(tmp_path)],
                        env=env, check=True, capture_output=True, timeout=60,
                    )
                    (archive,) = tmp_path.glob("veritas_*.dump")
                    return archive

                if scenario == "restore_after_grant":
                    archive = await backup()
                bridge = KeycloakBridge(upstream, keycloak, None)
                assert await bridge.audit_events(require_available=True) == []
                assert await bridge.mappings() == []
                assert await observe(first) == "HTTP_204_UNVERIFIED"
                assert posts == [first[1].body]
                before_events = await bridge.audit_events(require_available=True)
                before_mappings = await bridge.mappings()
                assert len(before_events) == 1
                assert before_mappings == [
                    {"id": keycloak["role"]["id"], "name": keycloak["role"]["name"]}
                ]
                if resume:
                    archive = await backup()
                await asyncio.to_thread(
                    subprocess.run,
                    [
                        "bash", str(scripts / "restore_postgres.sh"),
                        "--mode=test", "--test-db", database, str(archive),
                    ],
                    env=env, check=True, capture_output=True, timeout=60,
                )
                target_url = urlsplit(source_dsn)._replace(path=f"/{database}").geturl()
                if use_worker:
                    with psycopg.connect(target_dsn, autocommit=True) as pending_db:
                        assert pending_db.execute(sandbox_restore.RECOVERY_PENDING).fetchone() == (True,)
                    pending_event_id = f"lab-{uuid4()}"
                    pending = issue(tmp_path / "pending", event_id=pending_event_id)
                    with monkeypatch.context() as restored_env:
                        restored_env.setenv("VERITAS_DATABASE_URL", target_url)
                        assert await observe(pending, event_id=pending_event_id) == "RESTORE_PENDING"
                    assert posts == [first[1].body]
                    pending_counts = (
                        len(posts) - 1,
                        len(await bridge.audit_events(require_available=True)) - len(before_events),
                    )
                    assert pending_counts == (0, 0)

                with (
                    psycopg.connect(source_dsn, autocommit=True) as source,
                    psycopg.connect(target_dsn, autocommit=True) as restored,
                ):
                    assert restored.execute(sandbox_restore.RECOVERY_PENDING).fetchone() == (True,)
                    digest = recovery_digest(source)
                    if scenario == "restore_after_grant":
                        with pytest.raises(
                            SandboxRestoreError, match="backup lacks committed dispatch history"
                        ):
                            reconcile(source, restored, digest)
                        assert restored.execute(sandbox_restore.RECOVERY_PENDING).fetchone() == (True,)
                    else:
                        reconcile(source, restored, digest)
                        assert restored.execute(sandbox_restore.RECOVERY_PENDING).fetchone() == (False,)
                assert posts == [first[1].body]
                assert await bridge.audit_events(require_available=True) == before_events
                assert await bridge.mappings() == before_mappings
                if resume:
                    consumption_store = PostgresAtomicAuthorizationConsumptionStore()
                    authorization_id = args["authorization"].authorization_id
                    original_consumption = await consumption_store.get(authorization_id)
                    assert original_consumption is not None

                    await close_pool()
                    monkeypatch.setenv("VERITAS_DATABASE_URL", target_url)
                    pool = await db.get_pool()
                    async with pool.connection() as conn:
                        assert conn.info.dbname == database
                    assert await consumption_store.get(authorization_id) == original_consumption

                    async def reject_replay() -> None:
                        consume = module.consume_native_bind_authorization
                        rejection_reasons: list[str] = []

                        async def observe_consumption(*consume_args, **consume_kwargs):
                            try:
                                return await consume(*consume_args, **consume_kwargs)
                            except NativeAuthorizationConsumptionError as error:
                                rejection_reasons.append(str(error))
                                raise

                        sender, replay_args = wiring(first)
                        with monkeypatch.context() as replay_patch:
                            replay_patch.setattr(
                                module, "consume_native_bind_authorization", observe_consumption
                            )
                            with pytest.raises(
                                module.KeycloakLabExecutionError,
                                match="^KGR_LAB_EXECUTION_STOPPED$",
                            ):
                                await sender.execute(**replay_args)
                        assert rejection_reasons == ["NABC_ALREADY_CONSUMED"]

                    deployment_id = None
                    restart_evidence = None
                    if restart:
                        deployment_id = f"veritas-rehearsal-restart-{uuid4().hex}"
                        crash = scenario.endswith("_kill_restart")
                        checkpoint = tmp_path / "halt-before-restart.json"
                        resumed_checkpoint = tmp_path / "halt-after-restart.json"
                        counts_recorded = tmp_path / "pre-resume-counts-recorded"

                        def publish_halt(path, halt):
                            temporary = path.with_suffix(".tmp")
                            temporary.write_text(json.dumps(halt), encoding="utf-8")
                            temporary.replace(path)

                        async def count_writes():
                            events = await bridge.audit_events(require_available=True)
                            return {
                                "posts": len(posts) - 1,
                                "grant_events": len(events) - len(before_events),
                            }

                        async def stop_before_resume(halt):
                            publish_halt(checkpoint, halt)
                            if crash:
                                # The parent kills this disposable process at the checkpoint.
                                await asyncio.Event().wait()
                            return False

                        termination = await observe(
                            first,
                            deployment_id=deployment_id,
                            before_resume=stop_before_resume,
                            checkpoint=checkpoint if crash else None,
                        )
                        assert termination == ("SIGKILL" if crash else "STOPPED_BEFORE_RESUME")
                        halted_before = json.loads(checkpoint.read_text(encoding="utf-8"))
                        before_restart = await count_writes()
                        assert before_restart == {"posts": 0, "grant_events": 0}
                        restart_evidence = {
                            "deployment_id": deployment_id,
                            "termination": termination,
                            "before_restart": before_restart,
                            "halt_before_restart": halted_before,
                        }

                        async def check_inherited_halt(halt):
                            assert halt == halted_before
                            publish_halt(resumed_checkpoint, halt)
                            # Keep authenticated resume pending until the parent samples Keycloak.
                            while not counts_recorded.is_file():
                                await asyncio.sleep(0.05)
                            return True

                        async def record_pre_resume():
                            counts = await count_writes()
                            assert counts == {"posts": 0, "grant_events": 0}
                            restart_evidence["pre_resume"] = counts
                            counts_recorded.touch()

                        assert await observe(
                            first, deployment_id=deployment_id,
                            before_resume=check_inherited_halt,
                            checkpoint=resumed_checkpoint, after_checkpoint=record_pre_resume,
                        ) == "ALREADY_CONSUMED"
                        restart_evidence["halt_after_restart"] = json.loads(
                            resumed_checkpoint.read_text(encoding="utf-8")
                        )
                    elif staging:
                        assert await observe(first) == "ALREADY_CONSUMED"
                    elif use_worker:
                        pid, observation = await _dispatch_in_new_lab_worker(reject_replay)
                        worker_pids.append(pid)
                        assert observation is None
                    else:
                        await reject_replay()
                    assert posts == [first[1].body]
                    assert await bridge.audit_events(require_available=True) == before_events
                    assert await bridge.mappings() == before_mappings

                    replay_counts = (
                        len(posts) - 1,
                        len(await bridge.audit_events(require_available=True)) - len(before_events),
                    )
                    role = keycloak["resume_role"]
                    resume_deployment = replace(
                        deployment,
                        target=replace(target, role_id=role["id"], role_name=role["name"]),
                    )
                    resume_event_id = f"lab-{uuid4()}"
                    resumed = issue(
                        tmp_path / "resumed",
                        deployment=resume_deployment,
                        event_id=resume_event_id,
                    )
                    assert await observe(
                        resumed, deployment=resume_deployment, event_id=resume_event_id,
                        deployment_id=deployment_id,
                    ) == "HTTP_204_UNVERIFIED"
                    if use_worker:
                        assert len(set(worker_pids)) == (5 if restart else 4)
                    assert posts == [first[1].body, resumed[1].body]
                    after_events = await bridge.audit_events(require_available=True)
                    assert len(after_events) == 2 and before_events[0] in after_events
                    (new_event,) = [event for event in after_events if event not in before_events]
                    assert new_event["authDetails"]["userId"] == keycloak["writer_user"]
                    assert new_event["operationType"] == "CREATE"
                    assert new_event["resourceType"] == "CLIENT_ROLE_MAPPING"
                    assert any(
                        entry["id"] == role["id"]
                        for entry in json.loads(new_event["representation"])
                    )
                    assert sorted(item["id"] for item in await bridge.mappings()) == sorted(
                        [keycloak["role"]["id"], role["id"]]
                    )
                    evidence_dir = os.getenv("VERITAS_KEYCLOAK_WORKER_EVIDENCE_DIR")
                    if use_worker and evidence_dir:
                        evidence = {
                            "worker_pids": worker_pids,
                            "restore_pending": dict(zip(("posts", "grant_events"), pending_counts, strict=True)),
                            "processed_authorization": dict(
                                zip(("posts", "grant_events"), replay_counts, strict=True)
                            ),
                            "new_authorization": {
                                "posts": len(posts) - 1,
                                "grant_events": len(after_events) - len(before_events),
                            },
                            "original_event_id": event_id,
                            "new_event_id": resume_event_id,
                        }
                        directory = Path(evidence_dir)
                        directory.mkdir(parents=True, exist_ok=True)
                        if staging:
                            evidence["processed_authorization"]["reason"] = "ALREADY_CONSUMED"
                            evidence["tested_sha"] = subprocess.check_output(
                                ["git", "rev-parse", "HEAD"], text=True
                            ).strip()
                        if restart_evidence is not None:
                            evidence["restart"] = restart_evidence
                        (directory / f"{scenario}.json").write_text(
                            json.dumps(evidence, indent=2) + "\n", encoding="utf-8"
                        )
            elif scenario == "lost_commit":
                commit = module.reserve_and_commit_keycloak_dispatch
                committed = False

                async def unacknowledged(**inputs):
                    nonlocal committed
                    committed = await commit(**inputs) is not None
                    assert committed
                    raise RuntimeError("fixture lost the commitment response")

                monkeypatch.setattr(
                    module, "reserve_and_commit_keycloak_dispatch", unacknowledged
                )
                with pytest.raises(module.KeycloakLabExecutionError):
                    await executor.execute(**args)
                assert committed
            elif scenario == "substituted":
                with pytest.raises(module.KeycloakLabExecutionError):
                    await executor.execute(**(args | {"attempt_id": str(uuid4())}))
            elif scenario == "same_authorization_32_consumers":
                from veritas_os.storage import db

                bridge = KeycloakBridge(upstream, keycloak, None)
                assert await bridge.audit_events(require_available=True) == []
                assert await bridge.mappings() == []
                authorization_id = args["authorization"].authorization_id
                store = PostgresAtomicAuthorizationConsumptionStore()
                assert await store.get(authorization_id) is None

                # Separate executors share one signed authorization and attempt,
                # not 32 independently issued authorizations for one event.
                contenders = [wiring(first) for _ in range(32)]
                ready = asyncio.Event()
                release = asyncio.Event()
                waiting = 0

                async def contend(sender, inputs):
                    nonlocal waiting
                    waiting += 1
                    if waiting == len(contenders):
                        ready.set()
                    await release.wait()
                    return await sender.execute(**inputs)

                # Separate CPU-heavy signature/context verification from the
                # database race. The real store is called unmodified after all
                # 32 contenders reach its boundary. No pool-size override.
                loop = asyncio.get_running_loop()
                store_ready = asyncio.Event()
                store_release = asyncio.Event()
                entered = 0
                store_results = []
                store_durations = []
                real_consume = PostgresAtomicAuthorizationConsumptionStore.consume_once
                pool = await db.get_pool()

                async def synchronized_consume(self, record):
                    nonlocal entered
                    assert record.live_adapter_bind_authorization_id == authorization_id
                    entered += 1
                    if entered == len(contenders):
                        store_ready.set()
                    await store_release.wait()
                    started = loop.time()
                    try:
                        result = await real_consume(self, record)
                        store_results.append(result)
                        return result
                    finally:
                        store_durations.append(loop.time() - started)

                def diagnostic():
                    return (
                        f"entered={entered}, store_completed={len(store_results)}, "
                        f"pool_stats={pool.get_stats()}, "
                        f"store_max_seconds={max(store_durations, default=0):.3f}"
                    )

                with monkeypatch.context() as race_patch:
                    race_patch.setattr(
                        PostgresAtomicAuthorizationConsumptionStore,
                        "consume_once", synchronized_consume,
                    )
                    tasks = [asyncio.create_task(contend(*item)) for item in contenders]
                    try:
                        await asyncio.wait_for(ready.wait(), timeout=10)
                        verification_started = loop.time()
                        release.set()
                        try:
                            await asyncio.wait_for(store_ready.wait(), timeout=120)
                        except TimeoutError:
                            completed = [
                                type(task.exception()).__name__
                                for task in tasks
                                if task.done() and not task.cancelled()
                            ]
                            pytest.fail(
                                "Not all contenders reached the store boundary: "
                                f"{diagnostic()}, completed={completed}, "
                                f"verification_seconds={loop.time() - verification_started:.3f}"
                            )
                        verification_seconds = loop.time() - verification_started
                        race_started = loop.time()
                        store_release.set()
                        try:
                            results = await asyncio.wait_for(
                                asyncio.gather(*tasks, return_exceptions=True), timeout=60
                            )
                        except TimeoutError:
                            pytest.fail(
                                "Database race/dispatch exceeded 60 seconds: "
                                f"{diagnostic()}, verification_seconds={verification_seconds:.3f}"
                            )
                        race_seconds = loop.time() - race_started
                    finally:
                        for task in tasks:
                            if not task.done():
                                task.cancel()
                        await asyncio.gather(*tasks, return_exceptions=True)

                assert entered == 32
                assert len(store_results) == 32, diagnostic()
                assert store_results.count(True) == 1, diagnostic()
                assert store_results.count(False) == 31, diagnostic()
                assert len(store_durations) == 32

                winners = [
                    result for result in results
                    if isinstance(result, module.KeycloakLabDispatchObservation)
                ]
                losers = [
                    result for result in results
                    if isinstance(result, module.KeycloakLabExecutionError)
                    and result.reason == "ALREADY_CONSUMED"
                ]
                assert len(winners) == 1
                assert len(losers) == 31
                assert winners[0].observation == "HTTP_204_UNVERIFIED"
                assert posts == [first[1].body]
                consumption = await store.get(authorization_id)
                assert consumption is not None
                pool = await db.get_pool()
                async with pool.connection() as conn:
                    cursor = await conn.execute(
                        "SELECT count(*) FROM bind_authorization_consumptions "
                        "WHERE authorization_id = %s", (authorization_id,),
                    )
                    assert await cursor.fetchone() == (1,)

                effect = await PostgresAtomicEffectStateStore().get(winners[0].operation_id)
                assert effect is not None
                assert effect.state == execution.EffectExecutionState.EFFECT_UNKNOWN
                evidence = await _read_durable_grant(
                    effect.operation_id, effect.record_hash, keycloak,
                    lab_deployment=deployment,
                )
                assert evidence["grant_events"] == 1
                assert evidence["recovery_post_requests"] == 0
                assert evidence["confirmation_hash"] is not None
                events = await bridge.audit_events(require_available=True)
                assert len(events) == 1
                assert events[0]["authDetails"]["userId"] == keycloak["writer_user"]
                assert events[0]["operationType"] == "CREATE"
                assert events[0]["resourceType"] == "CLIENT_ROLE_MAPPING"
                assert await bridge.mappings() == [
                    {key: keycloak["role"][key] for key in ("id", "name")}
                ]
                assert posts == [first[1].body]
                assert await store.get(authorization_id) == consumption
                directory = os.getenv("VERITAS_KEYCLOAK_WORKER_EVIDENCE_DIR")
                if directory:
                    evidence_dir = Path(directory)
                    evidence_dir.mkdir(parents=True, exist_ok=True)
                    (evidence_dir / "same_authorization_32_consumers.json").write_text(
                        json.dumps({
                            "tested_sha": subprocess.check_output(
                                ["git", "rev-parse", "HEAD"], text=True
                            ).strip(),
                            "scenario": scenario,
                            "contenders": entered,
                            "consumption_success": store_results.count(True),
                            "consumption_rejected": store_results.count(False),
                            "explicit_already_consumed": len(losers),
                            "durable_consumption_rows": 1,
                            "posts": len(posts),
                            "grant_events": len(events),
                            "role_mapping_verified": True,
                            "recovery_posts": evidence["recovery_post_requests"],
                            "confirmation_hash": evidence["confirmation_hash"],
                            "verification_seconds": verification_seconds,
                            "race_seconds": race_seconds,
                            "store_max_seconds": max(store_durations),
                            "pool_stats": pool.get_stats(),
                            "synchronized_store_boundary": True,
                        }, indent=2) + "\n", encoding="utf-8",
                    )
            elif scenario == "contention":
                another, other_args = wiring(second)
                results = await asyncio.gather(
                    executor.execute(**args), another.execute(**other_args)
                )
                assert sum(result is not None for result in results) == 1
                assert [result.observation for result in results if result] == [
                    "HTTP_204_UNVERIFIED"
                ]
                assert posts == [first[1].body] or posts == [second[1].body]
            else:
                result = await executor.execute(**args)
                assert result is not None and result.observation == "TRANSPORT_UNKNOWN"
                effect = await PostgresAtomicEffectStateStore().get(result.operation_id)
                assert (
                    effect is not None
                    and effect.state == execution.EffectExecutionState.EFFECT_UNKNOWN
                )
                if scenario == "lost_response":
                    evidence = await _read_durable_grant(
                        effect.operation_id,
                        effect.record_hash,
                        keycloak,
                        lab_deployment=deployment,
                    )
                    assert (
                        evidence["grant_events"] == 1
                        and evidence["recovery_post_requests"] == 0
                    )
                    assert evidence["confirmation_hash"] is not None
                    receipts = await publish_keycloak_receipts(
                        effect.operation_id, first[2], **first[3]
                    )
                    assert (
                        await read_verified_keycloak_receipts(effect.operation_id)
                        == receipts
                    )
                    assert posts == [first[1].body]
                else:
                    assert clock_advanced

            expected_posts = {
                "contention": 1,
                "same_authorization_32_consumers": 1,
                "permit_boundary": 1,
                "issuer_epoch_rotated": 1,
                "issuer_epoch_keyed_lifecycle": 1,
                "issuer_gap_send": 1,
                "issuer_gap_after_send": 1,
                "issuer_fence_send_first": 1,
                "issuer_snapshot_detached": 1,
                "reader_isolation": 1,
                "proposal_boundary": 1,
                "proposal_ipc": 1,
                "proposal_association": 1,
                "mandatory_association": 1,
                "atomic_issuance_claim": 1,
                "mandatory_issuance": 1,
                "agent_network_none": 1,
                "lost_response": 1,
                "restore_after_grant": 1,
                "restore_then_resume": 2,
                "restore_then_resume_worker": 2,
            }
            assert len(posts) == (2 if staging else expected_posts.get(scenario, 0))
