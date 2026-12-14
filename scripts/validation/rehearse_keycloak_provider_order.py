"""Exercise provider-local revocation ordering in a disposable Keycloak database."""

from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from http.client import HTTPSConnection, RemoteDisconnected
import json
import os
import signal
from pathlib import Path
from secrets import token_hex
from select import select
import socket
import sqlite3
import ssl
import subprocess
import sys
import time
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
import psycopg
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.errors import InsufficientPrivilege

from keycloak_rehearsal_native_grant import verify_fixture_grant
from rehearse_keycloak_recovery_approver import (
    check_client_isolation,
    check_record_isolation,
    recovery_client_command,
    request_as_client,
    signal_issuer,
    start_approver,
)
from rehearse_keycloak_reservation_recovery import (
    initialize,
    mark_pending,
    recovery_record as reservation_recovery_record,
    release_recovery,
    snapshot_digest,
)
from verify_keycloak_fixture_receipt import ReceiptContext, receipt_statement
from veritas_os.policy.keycloak_role_grant_binding import KeycloakRoleGrantTarget
from veritas_os.policy.native_bind_authorization import NativeBindAuthorizationArtifact

_CERTIFICATE_BOUND_TOKENS = "tls.client.certificate.bound.access.tokens"
_ORIGIN = "https://keycloak.example.invalid:18443"
_BEFORE_INSERT_GATE = 962071
_AFTER_INSERT_GATE = 962072
_SCHEMA = f"""
CREATE TABLE etr07_order_fixture (
    user_id varchar(36) NOT NULL,
    role_id varchar(36) NOT NULL,
    revoked boolean NOT NULL DEFAULT false,
    native_required boolean NOT NULL DEFAULT false,
    provider_verify boolean NOT NULL DEFAULT false,
    dedicated_endpoint_required boolean NOT NULL DEFAULT false,
    authorization_artifact text,
    operation_id uuid NOT NULL UNIQUE,
    authorization_id text,
    authorization_hash text,
    PRIMARY KEY (user_id, role_id)
);
CREATE TABLE etr07_native_provider_pin (
    operation_id uuid PRIMARY KEY,
    public_key bytea NOT NULL,
    endpoint text NOT NULL,
    reference text NOT NULL
);
CREATE TABLE etr07_native_consumption (
    authorization_id text PRIMARY KEY,
    authorization_hash text NOT NULL,
    operation_id uuid NOT NULL UNIQUE
);
CREATE TABLE etr07_effect_receipt (
    operation_id uuid PRIMARY KEY,
    user_id varchar(36) NOT NULL,
    role_id varchar(36) NOT NULL,
    authorization_id text,
    authorization_hash text,
    UNIQUE (user_id, role_id)
);
CREATE FUNCTION etr07_check_role_insert() RETURNS trigger LANGUAGE plpgsql
    SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    admission etr07_order_fixture%ROWTYPE;
    pin etr07_native_provider_pin%ROWTYPE;
    verdict text;
    request_artifact text := NULLIF(current_setting('veritas.fixture_native_authorization', true), '');
BEGIN
    SELECT * INTO admission
        FROM etr07_order_fixture
        WHERE user_id = NEW.user_id AND role_id = NEW.role_id
        FOR SHARE;
    IF request_artifact IS NOT NULL AND (NOT FOUND OR NOT admission.dedicated_endpoint_required) THEN
        RAISE EXCEPTION 'ETR07_FIXTURE_DEDICATED_ADMISSION_REQUIRED' USING ERRCODE = '42501';
    END IF;
    IF FOUND THEN
        IF admission.dedicated_endpoint_required AND (
            request_artifact IS NULL OR NOT admission.native_required OR NOT admission.provider_verify
        ) THEN
            RAISE EXCEPTION 'ETR07_FIXTURE_DEDICATED_ENDPOINT_REQUIRED' USING ERRCODE = '42501';
        END IF;
        IF admission.revoked THEN
            RAISE EXCEPTION 'ETR07_FIXTURE_REVOKED' USING ERRCODE = '42501';
        END IF;
        -- The rehearsal can pause the insert after the row lock is held.
        PERFORM pg_advisory_xact_lock({_BEFORE_INSERT_GATE});
        IF admission.native_required THEN
            IF admission.authorization_id IS NULL OR admission.authorization_hash IS NULL THEN
                RAISE EXCEPTION 'ETR07_FIXTURE_NATIVE_REQUIRED' USING ERRCODE = '42501';
            END IF;
            IF admission.provider_verify THEN
                SELECT * INTO pin FROM etr07_native_provider_pin
                    WHERE operation_id = admission.operation_id FOR SHARE;
                IF NOT FOUND OR COALESCE(request_artifact, admission.authorization_artifact) IS NULL THEN
                    RAISE EXCEPTION 'ETR07_FIXTURE_PROVIDER_PIN_REQUIRED' USING ERRCODE = '42501';
                END IF;
                verdict := etr07_verify_provider_signature(
                    COALESCE(request_artifact, admission.authorization_artifact), pin.public_key, admission.authorization_id,
                    admission.authorization_hash, pin.endpoint, pin.reference, clock_timestamp()::text
                );
                IF verdict IS DISTINCT FROM 'VERIFIED' THEN
                    RAISE EXCEPTION 'ETR07_FIXTURE_PROVIDER_%', verdict USING ERRCODE = '42501';
                END IF;
            END IF;
            INSERT INTO etr07_native_consumption (authorization_id, authorization_hash, operation_id)
                VALUES (admission.authorization_id, admission.authorization_hash, admission.operation_id)
                ON CONFLICT DO NOTHING;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'ETR07_FIXTURE_ALREADY_CONSUMED' USING ERRCODE = '42501';
            END IF;
        END IF;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER etr07_role_insert BEFORE INSERT ON user_role_mapping
    FOR EACH ROW EXECUTE FUNCTION etr07_check_role_insert();
CREATE FUNCTION etr07_record_effect_receipt() RETURNS trigger LANGUAGE plpgsql
    SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    INSERT INTO etr07_effect_receipt (operation_id, user_id, role_id, authorization_id, authorization_hash)
        SELECT operation_id, user_id, role_id, authorization_id, authorization_hash FROM etr07_order_fixture
        WHERE user_id = NEW.user_id AND role_id = NEW.role_id;
    IF FOUND THEN
        -- Pause only after the mapping and receipt exist in this uncommitted transaction.
        PERFORM pg_advisory_xact_lock({_AFTER_INSERT_GATE});
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER etr07_after_role_insert AFTER INSERT ON user_role_mapping
    FOR EACH ROW EXECUTE FUNCTION etr07_record_effect_receipt();
-- Prevent the runtime role from altering the trigger on the real mapping table.
ALTER TABLE public.user_role_mapping OWNER TO keycloak_fixture;
GRANT SELECT, INSERT, DELETE ON public.user_role_mapping TO keycloak_runtime;
REVOKE CREATE ON SCHEMA public FROM keycloak_runtime;
REVOKE ALL ON FUNCTION public.etr07_check_role_insert() FROM PUBLIC;
REVOKE ALL ON FUNCTION public.etr07_record_effect_receipt() FROM PUBLIC;
REVOKE ALL ON FUNCTION public.etr07_verify_provider_signature(text, bytea, text, text, text, text, text) FROM PUBLIC;
"""


def check_runtime_trust_permissions(
    conn: psycopg.Connection, operation_id: UUID, user_id: str, role_id: str,
) -> None:
    """Prove that the effective Keycloak role cannot mutate its trust configuration."""
    pin_query = """
        SELECT public_key, endpoint, reference FROM public.etr07_native_provider_pin WHERE operation_id = %s
    """
    pinned = conn.execute(pin_query, (operation_id,)).fetchone()
    assert pinned is not None
    cases = (
        ("UPDATE public.etr07_native_provider_pin SET public_key = %s WHERE operation_id = %s",
         (bytes(32), operation_id)),
        ("UPDATE public.etr07_native_provider_pin SET endpoint = %s, reference = %s WHERE operation_id = %s",
         ("https://untrusted.example.invalid", "untrusted", operation_id)),
        ("INSERT INTO public.etr07_native_provider_pin (operation_id, public_key, endpoint, reference) "
         "VALUES (%s, %s, %s, %s)", (uuid4(), *pinned)),
        ("DELETE FROM public.etr07_native_provider_pin WHERE operation_id = %s", (operation_id,)),
        ("UPDATE public.etr07_order_fixture SET provider_verify = false WHERE operation_id = %s", (operation_id,)),
        ("ALTER TABLE public.user_role_mapping DISABLE TRIGGER etr07_role_insert", ()),
    )
    for query, arguments in cases:
        try:
            with conn.transaction():
                conn.execute("SET LOCAL ROLE keycloak_runtime")
                assert conn.execute("SELECT current_user").fetchone() == ("keycloak_runtime",)
                conn.execute(query, arguments)
                raise AssertionError("runtime role unexpectedly changed protected provider configuration")
        except InsufficientPrivilege:
            continue
    assert conn.execute(pin_query, (operation_id,)).fetchone() == pinned
    assert mapping_count(conn, user_id, role_id) == 0
    assert receipt_count(conn, operation_id, user_id, role_id) == 0
    assert read_consumption(conn, operation_id) is None


def install_provider_verifier(conn: psycopg.Connection) -> None:
    """Load the reviewed fixture script into the disposable PostgreSQL provider."""
    source = Path(__file__).with_name("keycloak_provider_native_signature.py").read_text(encoding="utf-8")
    body = source + """
return verify_provider_signature(
    artifact_json, public_key, expected_id, expected_hash, expected_endpoint, expected_reference, provider_now
)
"""
    conn.execute("CREATE EXTENSION plpython3u")
    conn.execute(sql.SQL("""
        CREATE FUNCTION etr07_verify_provider_signature(
            artifact_json text, public_key bytea, expected_id text, expected_hash text,
            expected_endpoint text, expected_reference text, provider_now text
        ) RETURNS text LANGUAGE plpython3u STRICT AS {}
    """).format(sql.Literal(body)))


def wait_for_blocker(conn: psycopg.Connection, blocker_pid: int, waiter_pid: int | None = None) -> int:
    """Wait for PostgreSQL to report a blocked backend, without guessing from sleep."""
    until = time.monotonic() + 12
    while time.monotonic() < until:
        row = conn.execute(
            """SELECT pid FROM pg_stat_activity
               WHERE %s = ANY(pg_blocking_pids(pid))
                 AND (%s::integer IS NULL OR pid = %s)
               LIMIT 1""",
            (blocker_pid, waiter_pid, waiter_pid),
        ).fetchone()
        if row is not None:
            return row[0]
        time.sleep(0.05)
    raise AssertionError("expected PostgreSQL lock contention was not observed")


def revoke(conn: psycopg.Connection, user_id: str, role_id: str) -> None:
    """Commit one test revocation using the same row the role trigger locks."""
    conn.execute("SET LOCAL lock_timeout = '8s'")
    updated = conn.execute(
        "UPDATE etr07_order_fixture SET revoked = true WHERE user_id = %s AND role_id = %s AND NOT revoked",
        (user_id, role_id),
    )
    if updated.rowcount != 1:
        raise AssertionError("expected exactly one fixture revocation")
    conn.commit()


def mapping_count(conn: psycopg.Connection, user_id: str, role_id: str) -> int:
    """Observe committed direct mappings on an independent connection."""
    return conn.execute(
        "SELECT count(*) FROM user_role_mapping WHERE user_id = %s AND role_id = %s",
        (user_id, role_id),
    ).fetchone()[0]


def receipt_count(conn: psycopg.Connection, operation_id: UUID, user_id: str, role_id: str) -> int:
    """Observe only receipts bound to this fixture operation and mapping."""
    return conn.execute(
        """SELECT count(*) FROM etr07_effect_receipt
           WHERE operation_id = %s AND user_id = %s AND role_id = %s""",
        (operation_id, user_id, role_id),
    ).fetchone()[0]


def read_consumption(conn: psycopg.Connection, operation_id: UUID) -> tuple[str, str] | None:
    """Read the committed consumption associated with the exact fixture operation."""
    return conn.execute(
        """SELECT authorization_id, authorization_hash FROM etr07_native_consumption
           WHERE operation_id = %s""",
        (operation_id,),
    ).fetchone()


def terminate_fixture_backend(conn: psycopg.Connection, provider_pid: int, blocker_pid: int) -> None:
    """End only the disposable Keycloak backend observed waiting on the test lock."""
    result = conn.execute(
        """SELECT pg_terminate_backend(pid, 5000)
           FROM pg_stat_activity
           WHERE pid = %s AND datname = current_database() AND usename = 'keycloak_runtime'
             AND application_name = 'etr07-keycloak-fixture'
             AND %s = ANY(pg_blocking_pids(pid))""",
        (provider_pid, blocker_pid),
    ).fetchone()
    if result != (True,):
        raise AssertionError("disposable Keycloak backend did not terminate")


def fixture_client(origin: str, tls: ssl.SSLContext, **options) -> httpx.Client:
    """Use the pinned fixture origin and verify its certificate before dispatch."""
    if origin != _ORIGIN:
        raise ValueError("fixture requires its fixed HTTPS origin")
    return httpx.Client(base_url=origin, verify=tls, timeout=25, trust_env=False, **options)


def check_tls_rejections(
    endpoint: str, body: bytes, headers: dict[str, str], tls: ssl.SSLContext, tls_dir: Path,
) -> None:
    """Fail before HTTP dispatch for an untrusted certificate or wrong server name."""
    try:
        with fixture_client(_ORIGIN.replace("https://", "http://", 1), tls):
            raise AssertionError("plaintext fixture client was created")
    except ValueError as exc:
        assert str(exc) == "fixture requires its fixed HTTPS origin"

    system_trust = ssl.create_default_context()
    system_trust.load_cert_chain(tls_dir / "client.pem", tls_dir / "client.key")
    fixture_address = urlsplit(_ORIGIN)
    proxy_ip = socket.gethostbyname(fixture_address.hostname)
    for origin, verifier, expected_verification in (
        (_ORIGIN, system_trust, "unable to get local issuer certificate"),
        (f"https://{proxy_ip}:{fixture_address.port}", tls, "ip address mismatch"),
    ):
        with httpx.Client(verify=verifier, timeout=5, trust_env=False) as untrusted:
            try:
                untrusted.post(origin + endpoint, content=body, headers=headers)
            except httpx.ConnectError as exc:
                # HTTPX may preserve the OpenSSL reason only in its error message.
                detail = str(exc).lower()
                assert "certificate_verify_failed" in detail, detail
                assert expected_verification in detail, detail
            else:
                raise AssertionError("fixture accepted an invalid TLS identity")


def check_client_certificate_rejections(tls_dir: Path) -> None:
    """Check client certificate rejection before sending any HTTP request."""
    origin = urlsplit(_ORIGIN)
    for certificate in ("client", None, "untrusted-client", "expired-client"):
        context = ssl.create_default_context(cafile=tls_dir / "ca.pem")
        # TLS 1.2 completes client authentication before wrap_socket returns.
        context.minimum_version = context.maximum_version = ssl.TLSVersion.TLSv1_2
        if certificate is not None:
            context.load_cert_chain(tls_dir / f"{certificate}.pem", tls_dir / f"{certificate}.key")
        with socket.create_connection((origin.hostname, origin.port), timeout=5) as wire:
            try:
                with context.wrap_socket(wire, server_hostname=origin.hostname):
                    assert certificate == "client", f"Keycloak accepted client certificate case {certificate}"
            except ssl.SSLError as exc:
                assert certificate != "client", "Keycloak refused the valid client certificate"
                assert exc.reason in {
                    "SSLV3_ALERT_BAD_CERTIFICATE", "SSLV3_ALERT_CERTIFICATE_EXPIRED",
                    "SSLV3_ALERT_CERTIFICATE_UNKNOWN", "SSLV3_ALERT_HANDSHAKE_FAILURE",
                    "TLSV1_ALERT_UNKNOWN_CA", "TLSV13_ALERT_CERTIFICATE_REQUIRED",
                }, exc
                print(f"Keycloak rejected client certificate case {certificate or 'missing'}: {exc.reason}")


class FixtureResponseLost(httpx.ReadError):
    """A successful provider response withheld from the rehearsal caller."""


def send_with_response_loss(
    endpoint: str, body: bytes, headers: dict[str, str], tls: ssl.SSLContext,
) -> int:
    """Send the real request once and withhold its response at the caller boundary."""
    sent = 0
    with httpx.HTTPTransport(verify=tls, retries=0, trust_env=False) as wire:
        def withhold_response(request: httpx.Request) -> httpx.Response:
            nonlocal sent
            sent += 1
            response = wire.handle_request(request)
            try:
                if response.status_code != 204:
                    raise AssertionError("expected the real Keycloak response to be HTTP 204")
            finally:
                response.close()
            raise FixtureResponseLost("fixture withheld the successful response", request=request)

        with fixture_client(_ORIGIN, tls, transport=httpx.MockTransport(withhold_response)) as caller:
            try:
                caller.post(endpoint, headers=headers, content=body)
            except FixtureResponseLost:
                if sent != 1:
                    raise AssertionError("expected exactly one role assignment request") from None
                return sent
    raise AssertionError("caller unexpectedly received a response")


def provision_execution_clients(admin: httpx.Client, root: str) -> dict[str, str]:
    """Create confidential fixture callers with an optional execution audience."""
    created_scope = admin.post(f"{root}/client-scopes", json={
        "name": "etr07-execution-audience",
        "protocol": "openid-connect",
        "protocolMappers": [{
            "name": "execution audience",
            "protocol": "openid-connect",
            "protocolMapper": "oidc-audience-mapper",
            "config": {"included.custom.audience": "etr07-execution", "access.token.claim": "true"},
        }],
    }).raise_for_status()
    scope_id = created_scope.headers["Location"].rsplit("/", 1)[-1]
    credentials = {}
    for name in ("etr07-executor", "etr07-other-executor"):
        secret = token_hex(32)
        created_client = admin.post(f"{root}/clients", json={
            "clientId": name,
            "protocol": "openid-connect",
            "enabled": True,
            "publicClient": False,
            "secret": secret,
            "clientAuthenticatorType": "client-secret",
            "serviceAccountsEnabled": True,
            "standardFlowEnabled": False,
            "directAccessGrantsEnabled": False,
            "attributes": {"access.token.lifespan": "12", _CERTIFICATE_BOUND_TOKENS: "true"},
        }).raise_for_status()
        client_id = created_client.headers["Location"].rsplit("/", 1)[-1]
        admin.put(f"{root}/clients/{client_id}/optional-client-scopes/{scope_id}").raise_for_status()
        credentials[name] = secret
    return credentials


def service_headers(
    client: httpx.Client, realm: str, client_id: str, secret: str, *, correct_audience: bool = True,
) -> tuple[dict[str, str], int]:
    """Obtain a real service-account token without carrying the fixture admin credential."""
    data = {"grant_type": "client_credentials", "client_id": client_id, "client_secret": secret}
    if correct_audience:
        data["scope"] = "etr07-execution-audience"
    token = client.post(
        f"/realms/{realm}/protocol/openid-connect/token", data=data,
    ).raise_for_status().json()
    return {
        "Authorization": f"Bearer {token['access_token']}",
        "Content-Type": "application/json",
    }, token["expires_in"]


def unbound_service_headers(
    admin: httpx.Client, oauth: httpx.Client, root: str, realm: str, client_id: str, secret: str,
) -> dict[str, str]:
    """Issue one unbound token for the same service account as a negative control."""
    clients = admin.get(f"{root}/clients", params={"clientId": client_id}).raise_for_status().json()
    assert len(clients) == 1 and clients[0]["clientId"] == client_id
    path = f"{root}/clients/{clients[0]['id']}"
    attributes = admin.get(path).raise_for_status().json()["attributes"]
    assert attributes[_CERTIFICATE_BOUND_TOKENS] == "true"
    admin.put(path, json={"attributes": {**attributes, _CERTIFICATE_BOUND_TOKENS: "false"}}).raise_for_status()
    try:
        headers, _ = service_headers(oauth, realm, client_id, secret)
        return headers
    finally:
        admin.put(path, json={"attributes": attributes}).raise_for_status()


def admin_auth_hook(oauth: httpx.Client, password: str) -> Callable[[httpx.Request], None]:
    """Refresh the fixture admin token before dispatching a request."""
    authorization = ""
    refresh_at = 0.0

    def attach_token(request: httpx.Request) -> None:
        nonlocal authorization, refresh_at
        now = time.monotonic()
        if not authorization or now >= refresh_at:
            token = oauth.post("/realms/master/protocol/openid-connect/token", data={
                "grant_type": "password", "client_id": "admin-cli", "username": "fixture-admin",
                "password": password,
            }).raise_for_status().json()
            lifetime = token["expires_in"]
            if lifetime <= 0:
                raise ValueError("Keycloak issued an expired fixture admin token")
            authorization = f"Bearer {token['access_token']}"
            refresh_at = now + lifetime - min(10, lifetime / 2)
        request.headers["Authorization"] = authorization

    return attach_token


def publish_fixture_file(source: Path, destination: Path) -> None:
    staged = destination.with_suffix(".pending")
    staged.write_bytes(source.read_bytes())
    staged.replace(destination)


@contextmanager
def start_approval_authority(directory: Path, recovery_record: Path):
    script = Path(__file__).with_name("rehearse_crl_approval_authority.py")
    with subprocess.Popen([sys.executable, str(script), str(directory), str(recovery_record)]) as process:
        try:
            deadline = time.monotonic() + 10
            while True:
                if process.poll() is not None or time.monotonic() >= deadline:
                    raise AssertionError("Independent CRL approval authority did not start")
                try:
                    with socket.create_connection(("127.0.0.1", 18444), timeout=0.25):
                        break
                except ConnectionRefusedError:
                    time.sleep(0.1)
            yield process
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=5)


def wait_for_discovery(client: httpx.Client, realm: str) -> None:
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        try:
            if client.get(f"/realms/{realm}/.well-known/openid-configuration", timeout=2).status_code == 200:
                return
        except httpx.TransportError:
            pass
        time.sleep(1)
    raise AssertionError("Keycloak did not become available through the proxy")


@contextmanager
def block_proxy_response(wire: socket.socket):
    """Drop only return packets for the fixture's established proxy connection."""
    client_ip, client_port = wire.getsockname()
    proxy_ip, proxy_port = wire.getpeername()
    rule = [
        "-p", "tcp", "-s", proxy_ip, "--sport", str(proxy_port),
        "-d", client_ip, "--dport", str(client_port), "-j", "DROP",
    ]
    subprocess.run(["sudo", "iptables", "-w", "5", "-I", "OUTPUT", "1", *rule], check=True, timeout=8)
    try:
        yield
    finally:
        subprocess.run(["sudo", "iptables", "-w", "5", "-D", "OUTPUT", *rule], check=True, timeout=8)


def reconcile_proxy_effect(
    reader: psycopg.Connection, operation_id: UUID, user_id: str, role_id: str,
    expected: tuple[str, str],
) -> str:
    try:
        reader.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        assert reader.execute("SHOW transaction_read_only").fetchone() == ("on",)
        receipt = reader.execute(
            """SELECT authorization_id, authorization_hash FROM etr07_effect_receipt
               WHERE operation_id = %s AND user_id = %s AND role_id = %s""",
            (operation_id, user_id, role_id),
        ).fetchone()
        if receipt == expected and read_consumption(reader, operation_id) == expected and (
            mapping_count(reader, user_id, role_id) == 1
        ):
            return "VERIFIED"
    except (psycopg.InterfaceError, psycopg.OperationalError):
        pass
    return "UNKNOWN"


def dump_reservations(container: str) -> bytes:
    """Capture the fixture table using the disposable service's own pg_dump."""
    return subprocess.run(
        ["docker", "exec", container, "pg_dump", "-U", "dispatch_fixture", "-d", "dispatch_fixture",
         "--data-only", "--table=public.fixture_dispatch_reservation"],
        capture_output=True, check=True, timeout=15,
    ).stdout


def back_up_fixture_cluster(container: str, destination: Path, database_user: str) -> None:
    """Capture a physical base backup and its streamed WAL from the fixture."""
    with destination.open("xb") as archive:
        subprocess.run(
            ["docker", "exec", container, "sh", "-ec", """
                work=$(mktemp -d)
                trap 'rm -rf "$work"' EXIT
                pg_basebackup -U "$1" --checkpoint=fast --wal-method=stream \
                    --pgdata="$work/cluster"
                test -f "$work/cluster/backup_label"
                pg_verifybackup "$work/cluster" >&2
                tar -C "$work/cluster" -cf - .
            """, "sh", database_user],
            stdout=archive, check=True, timeout=90,
        )


def wait_for_fixture_cluster(dsn: str, container: str) -> None:
    """Wait for the disposable fixture to accept writes after startup."""
    deadline = time.monotonic() + 35
    while True:
        try:
            with psycopg.connect(dsn, connect_timeout=2) as store:
                assert store.execute("SELECT pg_is_in_recovery()").fetchone() == (False,)
            break
        except psycopg.OperationalError:
            if time.monotonic() >= deadline:
                subprocess.run(["docker", "logs", "--tail", "80", container], check=False, timeout=10)
                raise
            time.sleep(0.2)


def restart_fixture_cluster(container: str, dsn: str) -> None:
    """Return a fixture endpoint to its original service."""
    subprocess.run(["docker", "start", container], check=True, timeout=30)
    wait_for_fixture_cluster(dsn, container)


@contextmanager
def restored_fixture_cluster(
    container: str, dsn: str, archive: Path, *, image: str | None = None,
) -> Iterator[str]:
    """Serve a physical fixture restore from a fresh volume."""
    config = conninfo_to_dict(dsn)
    endpoint = tuple(config.get(field, "5432" if field == "port" else "") for field in ("host", "port", "dbname", "user"))
    if endpoint not in {
        ("127.0.0.1", "5433", "dispatch_fixture", "dispatch_fixture"),
        ("127.0.0.1", "5432", "keycloak_fixture", "keycloak_fixture"),
    } or "hostaddr" in config or os.environ.get("PGHOSTADDR"):
        raise ValueError("physical restore requires a disposable PostgreSQL endpoint")
    if image is None:
        image = subprocess.check_output(
            ["docker", "inspect", "--format", "{{.Image}}", container], text=True, timeout=10,
        ).strip()
    volume = subprocess.check_output(["docker", "volume", "create"], text=True, timeout=15).strip()
    replica = f"etr07-restored-postgres-{uuid4().hex}"
    mount = f"{volume}:/var/lib/postgresql/data"
    with ExitStack() as cleanup:
        cleanup.callback(subprocess.run, ["docker", "volume", "rm", volume], check=True, timeout=20)
        with archive.open("rb") as source:
            subprocess.run(
                ["docker", "run", "--rm", "-i", "--volume", mount, "--entrypoint", "sh", image, "-ec", """
                    tar -xpf - -C /var/lib/postgresql/data
                    test -f /var/lib/postgresql/data/backup_label
                    chown -R postgres:postgres /var/lib/postgresql/data
                    chmod 0700 /var/lib/postgresql/data
                """],
                stdin=source, check=True, timeout=90,
            )
        subprocess.run(["docker", "stop", container], check=True, timeout=30)
        cleanup.callback(restart_fixture_cluster, container, dsn)
        cleanup.callback(
            subprocess.run, ["docker", "rm", "--force", replica], capture_output=True, timeout=30,
        )
        subprocess.run(
            ["docker", "run", "--detach", "--name", replica, "--volume", mount,
             "--publish", f"127.0.0.1:{endpoint[1]}:5432", image,
             "postgres", "-c", "listen_addresses=*", "-c", "port=5432"],
            check=True, timeout=30,
        )
        wait_for_fixture_cluster(dsn, replica)
        yield replica


@contextmanager
def restored_keycloak_database(
    container: str, dsn: str, archive: Path, image: str, oauth: httpx.Client, realm: str,
) -> Iterator[None]:
    """Run Keycloak against the restored provider volume and undo the switch on exit."""
    subprocess.run(["docker", "stop", "etr07-keycloak"], check=True, timeout=45)
    try:
        with restored_fixture_cluster(container, dsn, archive, image=image):
            try:
                subprocess.run(["docker", "start", "etr07-keycloak"], check=True, timeout=45)
                wait_for_discovery(oauth, realm)
                yield
            finally:
                subprocess.run(["docker", "stop", "etr07-keycloak"], check=True, timeout=45)
    finally:
        subprocess.run(["docker", "start", "etr07-keycloak"], check=True, timeout=45)


def restore_reservations(dsn: str, snapshot: bytes) -> None:
    """Apply the actual PostgreSQL dump under the unprivileged recovery role."""
    config = conninfo_to_dict(dsn)
    if (config.get("host"), config.get("port"), config.get("dbname"), config.get("user")) != (
        "127.0.0.1", "5433", "dispatch_fixture", "dispatch_restore_fixture",
    ) or "hostaddr" in config:
        raise ValueError("restore requires the disposable reservation database and restore role")
    subprocess.run(
        recovery_client_command(
            "psql", "--dbname", dsn, "-X", "-v", "ON_ERROR_STOP=1",
            "--single-transaction", "-f", "-",
        ),
        input=b"TRUNCATE TABLE public.fixture_dispatch_reservation;\n" + snapshot,
        check=True, timeout=20,
    )


def run_reserved_caller(command: list[str], request: str) -> list[dict]:
    """Read the caller's dispatch count and any provider HTTP response."""
    result = subprocess.run(command, input=request, text=True, capture_output=True, check=True, timeout=20)
    return [json.loads(line) for line in result.stdout.splitlines()]


def run() -> None:
    """Exercise ordering and response/session loss in the disposable rehearsal."""
    dsn = os.environ["ETR07_FIXTURE_DSN"]
    config = conninfo_to_dict(dsn)
    if (config.get("host"), config.get("dbname"), config.get("user")) != (
        "127.0.0.1", "keycloak_fixture", "keycloak_fixture",
    ) or "hostaddr" in config or os.environ.get("PGHOSTADDR"):
        raise ValueError("rehearsal requires the loopback Keycloak fixture database")
    realm = f"etr07-{uuid4().hex}"
    realm_id = str(uuid4())
    tls_dir = Path(os.environ["ETR07_TLS_DIR"])
    authority_dir = Path(os.environ["ETR07_CRL_AUTHORITY_DIR"])
    recovery_record = Path(os.environ["ETR07_CRL_RECOVERY_RECORD"])
    tls = ssl.create_default_context(cafile=tls_dir / "ca.pem")
    tls.load_cert_chain(tls_dir / "client.pem", tls_dir / "client.key")
    with (
        ExitStack() as authority_processes,
        fixture_client(_ORIGIN, tls) as oauth,
        fixture_client(_ORIGIN, tls, event_hooks={
            "request": [admin_auth_hook(oauth, os.environ["KC_BOOTSTRAP_ADMIN_PASSWORD"])],
        }) as client,
        psycopg.connect(dsn, autocommit=True) as observer,
        psycopg.connect(dsn) as control,
        psycopg.connect(dsn) as revoker,
        ThreadPoolExecutor(max_workers=2) as pool,
    ):
        authority = authority_processes.enter_context(start_approval_authority(authority_dir, recovery_record))
        client.post("/admin/realms", json={"id": realm_id, "realm": realm, "enabled": True}).raise_for_status()
        root = f"/admin/realms/{realm}"
        client.post(f"{root}/clients", json={"clientId": "etr07-client", "enabled": True}).raise_for_status()
        client_id = client.get(f"{root}/clients", params={"clientId": "etr07-client"}).raise_for_status().json()[0]["id"]
        role_path = f"{root}/clients/{client_id}/roles"
        client.post(role_path, json={"name": "etr07-role"}).raise_for_status()
        role = client.get(f"{role_path}/etr07-role").raise_for_status().json()
        role_id = role["id"]
        credentials = provision_execution_clients(client, root)
        executor_client = "etr07-executor"
        executor_secret = credentials[executor_client]
        expired_headers, expires_in = service_headers(oauth, realm, executor_client, executor_secret)
        assert 0 < expires_in <= 12
        expiry_check_at = time.monotonic() + expires_in + 2
        install_provider_verifier(observer)
        observer.execute(_SCHEMA)

        evidence = {}
        loss_gates = {
            "session_loss_before_insert": _BEFORE_INSERT_GATE,
            "session_loss_after_insert": _AFTER_INSERT_GATE,
        }
        signature_denials = {
            "tampered_native_signature": "INVALID_SIGNATURE",
            "different_signed_target": "BINDING_MISMATCH",
            "expired_native_signature": "OUTSIDE_WINDOW",
        }
        proxy_loss_cases = ("proxy_loss_before_commit", "proxy_loss_after_commit")
        caller_restart_cases = ("caller_restart_without_commit", "caller_restart_after_commit")
        in_flight_recovery_cases = ("recovery_after_dispatch_abort", "recovery_after_dispatch_commit")
        shared_reservation_case = "shared_reservation_after_local_loss"
        shared_restore_case = "shared_reservation_after_store_restore"
        store_dsn = os.environ["ETR07_SHARED_RESERVATION_DSN"]
        store_container = os.environ["ETR07_RESERVATION_CONTAINER_ID"]
        provider_container = os.environ["ETR07_PROVIDER_CONTAINER_ID"]
        restore_dsn = os.environ["ETR07_RESERVATION_RESTORE_DSN"]
        record_path = Path(os.environ["ETR07_RESERVATION_RECOVERY_RECORD"])
        checkpoint_path = Path(os.environ["ETR07_RESERVATION_CHECKPOINT"])
        dedicated_success_cases = (
            "dedicated_concurrent", "post_commit_response_loss", *proxy_loss_cases, *caller_restart_cases,
            *in_flight_recovery_cases, shared_reservation_case, shared_restore_case,
        )
        native_cases = ("session_loss_after_insert", *dedicated_success_cases, "missing_provider_pin", *signature_denials)
        denial_cases = (
            "missing_native_admission", "duplicate_native_admission", "missing_provider_pin", *signature_denials,
        )
        dedicated_cases = (*dedicated_success_cases, "missing_provider_pin", *signature_denials)
        committed_authorization: NativeBindAuthorizationArtifact | None = None
        for order in (
            "revocation_first", "mutation_first", *loss_gates,
            *dedicated_success_cases, *denial_cases,
        ):
            created = client.post(f"{root}/users", json={"username": order, "enabled": True}).raise_for_status()
            user_id = created.headers["Location"].rsplit("/", 1)[-1]
            endpoint = f"{root}/users/{user_id}/role-mappings/clients/{client_id}"
            dedicated = f"/realms/{realm}/veritas-fixture-execution/users/{user_id}/roles/{role_id}"
            operation_id = uuid4()
            observer.execute(
                """INSERT INTO etr07_order_fixture (user_id, role_id, operation_id, native_required)
                   VALUES (%s, %s, %s, %s)""",
                (user_id, role_id, operation_id, order in (*native_cases, *denial_cases)),
            )
            assert mapping_count(observer, user_id, role_id) == 0
            assert receipt_count(observer, operation_id, user_id, role_id) == 0
            if order == "post_commit_response_loss":
                time.sleep(max(0, expiry_check_at - time.monotonic()))
            authorization = None
            post_arguments = {"json": [role]}
            if order == shared_reservation_case:
                physical_backups = Path(authority_processes.enter_context(TemporaryDirectory()))
                older_cluster = physical_backups / "before-dispatch.tar"
                latest_cluster = physical_backups / "after-dispatch.tar"
                older_provider = physical_backups / "provider-before-dispatch.tar"
                latest_provider = physical_backups / "provider-after-dispatch.tar"
                back_up_fixture_cluster(store_container, older_cluster, "dispatch_fixture")
                back_up_fixture_cluster(provider_container, older_provider, "keycloak_fixture")
            if order in native_cases:
                target = KeycloakRoleGrantTarget(
                    origin="https://keycloak.example.invalid",
                    realm_name=realm, realm_id=realm_id,
                    user_id=str(uuid4()) if order == "different_signed_target" else user_id,
                    client_id=client_id,
                    role_id=role_id, role_name=role["name"],
                )
                with TemporaryDirectory() as capture:
                    authorization, binding, pinned_key = verify_fixture_grant(Path(capture), target)
                artifact = authorization.model_dump(mode="json")
                expected_endpoint = target.origin + endpoint
                if order == "tampered_native_signature":
                    signature = artifact["authorization_signature"]
                    artifact["authorization_signature"] = ("A" if signature[0] != "A" else "B") + signature[1:]
                if order != "missing_provider_pin":
                    observer.execute(
                        """INSERT INTO etr07_native_provider_pin (operation_id, public_key, endpoint, reference)
                           VALUES (%s, %s, %s, %s)""",
                        (operation_id, pinned_key, expected_endpoint, binding.reference),
                    )
                artifact_json = json.dumps(artifact)
                observer.execute(
                    """UPDATE etr07_order_fixture
                       SET authorization_id = %s, authorization_hash = %s, authorization_artifact = %s,
                           provider_verify = true, dedicated_endpoint_required = %s
                       WHERE operation_id = %s""",
                    (authorization.authorization_id, authorization.authorization_hash,
                     None if order in dedicated_cases else artifact_json,
                     order in dedicated_cases, operation_id),
                )
                if order == "expired_native_signature":
                    valid_until = datetime.fromisoformat(authorization.valid_until)
                    time.sleep(max(0, (valid_until - datetime.now(UTC)).total_seconds()) + 0.2)
                if order in signature_denials:
                    verdict = observer.execute(
                        """SELECT etr07_verify_provider_signature(%s, %s, %s, %s, %s, %s, clock_timestamp()::text)""",
                        (artifact_json, pinned_key, authorization.authorization_id, authorization.authorization_hash,
                         expected_endpoint, binding.reference),
                    ).fetchone()
                    assert verdict == (signature_denials[order],)
                else:
                    assert binding.endpoint_url == expected_endpoint
                    post_arguments = {"headers": {"Content-Type": "application/json"}, "content": binding.body}

            if order in denial_cases:
                if order == "duplicate_native_admission":
                    assert committed_authorization is not None
                    # Reintroduce a consumed identity at a different fixture operation.
                    observer.execute(
                        """UPDATE etr07_order_fixture SET authorization_id = %s, authorization_hash = %s
                           WHERE operation_id = %s""",
                        (committed_authorization.authorization_id, committed_authorization.authorization_hash,
                         operation_id),
                    )
                if order in dedicated_cases:
                    execution_headers, _ = service_headers(oauth, realm, executor_client, executor_secret)
                    rejection = oauth.post(dedicated, headers=execution_headers, content=artifact_json)
                else:
                    rejection = client.post(endpoint, json=[role])
                assert 400 <= rejection.status_code < 600
                assert mapping_count(observer, user_id, role_id) == 0
                assert receipt_count(observer, operation_id, user_id, role_id) == 0
                assert read_consumption(observer, operation_id) is None
                evidence[order] = {
                    "committed_role_mappings": 0,
                    "committed_effect_receipts": 0,
                    "committed_native_consumptions": 0,
                }
                if order in signature_denials:
                    evidence[order]["provider_verdict"] = signature_denials[order]
                continue

            if order == "revocation_first":
                control.execute(
                    "UPDATE etr07_order_fixture SET revoked = true WHERE user_id = %s AND role_id = %s",
                    (user_id, role_id),
                )
                effect = pool.submit(client.post, endpoint, json=[role])
                try:
                    wait_for_blocker(observer, control.info.backend_pid)
                finally:
                    control.commit()
                assert 400 <= effect.result(timeout=28).status_code < 600
                expected = 0
            elif order == "mutation_first":
                control.execute("SELECT pg_advisory_xact_lock(%s)", (_BEFORE_INSERT_GATE,))
                effect = pool.submit(client.post, endpoint, json=[role])
                try:
                    provider_pid = wait_for_blocker(observer, control.info.backend_pid)
                    revocation = pool.submit(revoke, revoker, user_id, role_id)
                    wait_for_blocker(observer, provider_pid, revoker.info.backend_pid)
                    assert mapping_count(observer, user_id, role_id) == 0
                finally:
                    control.commit()
                assert effect.result(timeout=28).status_code == 204
                revocation.result(timeout=15)
                expected = 1
            elif order in proxy_loss_cases:
                assert authorization is not None
                commit_before_cut = order == "proxy_loss_after_commit"
                execution_headers, _ = service_headers(oauth, realm, executor_client, executor_secret)
                origin = urlsplit(_ORIGIN)
                executor = HTTPSConnection(origin.hostname, origin.port, context=tls, timeout=25)
                try:
                    executor.connect()
                    wire = executor.sock
                    assert wire is not None
                    control.execute("SELECT pg_advisory_xact_lock(%s)", (_AFTER_INSERT_GATE,))
                    executor.request("POST", dedicated, body=artifact_json.encode("utf-8"), headers=execution_headers)
                    effect = pool.submit(executor.getresponse)
                    blocker_pid = control.info.backend_pid
                    provider_pid = wait_for_blocker(observer, blocker_pid)
                    assert receipt_count(observer, operation_id, user_id, role_id) == 0
                    with block_proxy_response(wire):
                        if commit_before_cut:
                            control.commit()
                            deadline = time.monotonic() + 8
                            while receipt_count(observer, operation_id, user_id, role_id) == 0:
                                assert time.monotonic() < deadline, "provider commit was not observed"
                                time.sleep(0.05)
                        else:
                            # A TCP disconnect alone does not roll back the provider transaction.
                            terminate_fixture_backend(observer, provider_pid, blocker_pid)
                        assert not effect.done(), "caller finished before the proxy connection was cut"
                        wire.shutdown(socket.SHUT_RDWR)
                        try:
                            response = effect.result(timeout=12)
                        except (RemoteDisconnected, BrokenPipeError, ConnectionResetError, ssl.SSLEOFError) as exc:
                            print(f"{order}: response read failed after socket shutdown ({type(exc).__name__})")
                        else:
                            response.close()
                            raise AssertionError(f"{order}: caller received HTTP {response.status}")
                finally:
                    executor.close()
                    control.commit()

                unavailable = psycopg.connect(dsn)
                unavailable.close()
                expected_identity = (authorization.authorization_id, authorization.authorization_hash)
                assert reconcile_proxy_effect(unavailable, operation_id, user_id, role_id, expected_identity) == "UNKNOWN"
                with psycopg.connect(dsn) as reader:
                    verdict = reconcile_proxy_effect(reader, operation_id, user_id, role_id, expected_identity)
                assert verdict == ("VERIFIED" if commit_before_cut else "UNKNOWN")
                expected = int(commit_before_cut)
                assert mapping_count(observer, user_id, role_id) == expected
                assert receipt_count(observer, operation_id, user_id, role_id) == expected
                consumed_authorization = (authorization.authorization_id, authorization.authorization_hash)
                assert read_consumption(observer, operation_id) == (consumed_authorization if commit_before_cut else None)
                evidence[order] = {
                    "tcp_response_lost": True,
                    "provider_commit_observed_before_cut": commit_before_cut,
                    "provider_session_aborted_before_commit": not commit_before_cut,
                    "role_assignment_requests": 1,
                    "observation_with_unavailable_reader": "UNKNOWN",
                    "reconciliation": verdict,
                    "reconciliation_read_only": True,
                    "committed_role_mappings": expected,
                    "committed_effect_receipts": expected,
                    "committed_native_consumptions": expected,
                }
                print(f"HAProxy connection cut: {order}, one request, {expected} committed grants, {verdict}")
                continue
            elif order in (*caller_restart_cases, *in_flight_recovery_cases):
                assert authorization is not None
                recovery_during_request = order in in_flight_recovery_cases
                commit_before_crash = order in ("caller_restart_after_commit", "recovery_after_dispatch_commit")
                execution_headers, _ = service_headers(oauth, realm, executor_client, executor_secret)
                dispatch = {
                    "operation_id": str(operation_id), "user_id": user_id, "role_id": role_id, "realm": realm,
                    "authorization_id": authorization.authorization_id, "authorization_hash": authorization.authorization_hash,
                    "body": artifact_json, "headers": execution_headers,
                }
                with TemporaryDirectory() as caller_state, ExitStack() as recovery_resources:
                    directory = Path(caller_state)
                    script = Path(__file__).with_name("rehearse_keycloak_crash_caller.py")
                    command = [sys.executable, str(script), str(directory / "dispatch.sqlite3")]
                    caller_env = dict(os.environ)
                    expected_identity = (authorization.authorization_id, authorization.authorization_hash)
                    if recovery_during_request:
                        with psycopg.connect(store_dsn) as reservations:
                            assert reservations.execute(
                                "SELECT count(*) FROM fixture_dispatch_reservation",
                            ).fetchone() == (0,)
                        baseline = dump_reservations(store_container)
                        # These cases use disposable journals and run before the
                        # shared-restore case. Restore the empty fixture on exit.
                        recovery_resources.callback(restore_reservations, restore_dsn, baseline)
                        flight_record = directory / "recovery.sqlite3"
                        flight_checkpoint = directory / "checkpoint.sqlite3"
                        signer_dir = Path(recovery_resources.enter_context(TemporaryDirectory()))
                        signer_address = signer_dir / "approver.sock"
                        expected_snapshot = snapshot_digest([(
                            realm, str(operation_id), user_id, role_id, *expected_identity,
                        )])
                        scope = f"{realm}/{store_container}/{operation_id}"
                        _, pinned_key, _ = recovery_resources.enter_context(
                            start_approver(signer_address, scope, expected_snapshot, expected_snapshot),
                        )
                        initialize(flight_record, flight_checkpoint, scope, pinned_key)
                        caller_env["ETR07_RESERVATION_RECOVERY_RECORD"] = str(flight_record)
                        caller_env["ETR07_RESERVATION_CHECKPOINT"] = str(flight_checkpoint)
                        command.append("--require-shared-reservation")
                        dispatch["headers"], _ = service_headers(oauth, realm, executor_client, executor_secret)
                    control.execute("SELECT pg_advisory_xact_lock(%s)", (_AFTER_INSERT_GATE,))
                    with subprocess.Popen(
                        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=caller_env,
                    ) as caller:
                        try:
                            assert caller.stdin is not None and caller.stdout is not None
                            caller.stdin.write(json.dumps(dispatch) + "\n")
                            caller.stdin.flush()
                            blocker_pid = control.info.backend_pid
                            provider_pid = wait_for_blocker(observer, blocker_pid)
                            assert select([caller.stdout], [], [], 3)[0], "caller did not report a dispatch"
                            assert json.loads(caller.stdout.readline()) == {"dispatches": 1, "observation": "SENT"}
                            if recovery_during_request:
                                request = mark_pending(flight_record, flight_checkpoint)
                                assert request.snapshot_digest == expected_snapshot
                                assert receipt_count(observer, operation_id, user_id, role_id) == 0
                                with psycopg.connect(dsn) as reader:
                                    assert reconcile_proxy_effect(
                                        reader, operation_id, user_id, role_id, expected_identity,
                                    ) == "UNKNOWN"
                            if commit_before_crash:
                                control.commit()
                                deadline = time.monotonic() + 8
                                while receipt_count(observer, operation_id, user_id, role_id) == 0:
                                    assert time.monotonic() < deadline, "provider commit was not observed"
                                    time.sleep(0.05)
                            else:
                                terminate_fixture_backend(observer, provider_pid, blocker_pid)
                            assert caller.poll() is None, "caller exited before the crash"
                        finally:
                            if caller.poll() is None:
                                caller.kill()
                            caller.wait(timeout=5)
                            control.commit()
                    assert caller.returncode == -signal.SIGKILL

                    dispatch["headers"], _ = service_headers(oauth, realm, executor_client, executor_secret)
                    repeated = json.dumps(dispatch) + "\n"
                    with socket.socket() as unavailable_listener:
                        unavailable_listener.bind(("127.0.0.1", 0))
                        unavailable_dsn = make_conninfo(dsn, port=unavailable_listener.getsockname()[1])
                        unavailable = subprocess.run(
                            command, input=repeated, text=True, capture_output=True, check=True, timeout=10,
                            env={**caller_env, "ETR07_FIXTURE_DSN": unavailable_dsn},
                        )
                    assert json.loads(unavailable.stdout) == {"dispatches": 0, "observation": "UNKNOWN"}
                    restored = subprocess.run(
                        command, input=repeated, text=True, capture_output=True, check=True, timeout=10,
                        env=caller_env,
                    )
                    expected_observation = "VERIFIED" if commit_before_crash else "UNKNOWN"
                    assert json.loads(restored.stdout) == {"dispatches": 0, "observation": expected_observation}
                    if recovery_during_request:
                        fresh = json.dumps(dispatch | {"operation_id": str(uuid4())}) + "\n"
                        blocked = subprocess.run(
                            command, input=fresh, text=True, capture_output=True, check=True, timeout=10,
                            env=caller_env,
                        )
                        assert json.loads(blocked.stdout) == {"dispatches": 0, "observation": "UNKNOWN"}
                        release_approval = request_as_client(signer_address, request)
                        assert release_approval is not None
                        assert release_recovery(store_dsn, flight_record, flight_checkpoint, release_approval)
                        reopened = subprocess.run(
                            command, input=repeated, text=True, capture_output=True, check=True, timeout=10,
                            env=caller_env,
                        )
                        assert json.loads(reopened.stdout) == {"dispatches": 0, "observation": expected_observation}

                expected = int(commit_before_crash)
                assert mapping_count(observer, user_id, role_id) == expected
                assert receipt_count(observer, operation_id, user_id, role_id) == expected
                consumed_authorization = (authorization.authorization_id, authorization.authorization_hash)
                assert read_consumption(observer, operation_id) == (consumed_authorization if commit_before_crash else None)
                evidence[order] = {
                    "caller_killed_before_reading_response": True,
                    "initial_dispatches": 1,
                    "dispatches_after_restart": 0,
                    "observation_with_unavailable_reader": "UNKNOWN",
                    "reconciliation": expected_observation,
                    "committed_role_mappings": expected,
                    "committed_effect_receipts": expected,
                    "committed_native_consumptions": expected,
                }
                if recovery_during_request:
                    evidence[order].update({
                        "recovery_pending_before_provider_outcome": True,
                        "observation_before_provider_outcome": "UNKNOWN",
                        "dispatches_from_new_reservation_while_pending": 0,
                        "dispatches_after_signed_release": 0,
                        "reconciliation_after_signed_release": expected_observation,
                    })
                    print(f"In-flight recovery: {order}, zero resends while pending and after release, {expected_observation}")
                print(f"Restarted Keycloak caller: {order}, zero resends, {expected} committed grants, {expected_observation}")
                continue
            elif order == shared_reservation_case:
                assert authorization is not None
                old_reservations = dump_reservations(store_container)
                execution_headers, _ = service_headers(oauth, realm, executor_client, executor_secret)
                dispatch = {
                    "operation_id": str(operation_id), "user_id": user_id, "role_id": role_id, "realm": realm,
                    "authorization_id": authorization.authorization_id, "authorization_hash": authorization.authorization_hash,
                    "body": artifact_json, "headers": execution_headers,
                }
                issuer_directory = Path(authority_processes.enter_context(TemporaryDirectory()))
                issuer_address = issuer_directory / "approver.sock"
                prior_reservation = (
                    realm, str(operation_id), user_id, role_id,
                    authorization.authorization_id, authorization.authorization_hash,
                )
                paused_identity = {
                    "operation_id": str(uuid4()), "user_id": str(uuid4()), "role_id": role_id,
                    "authorization_id": str(uuid4()), "authorization_hash": "1" * 64,
                }
                expected_snapshot = snapshot_digest([prior_reservation])
                paused_snapshot = snapshot_digest([prior_reservation, (realm, *paused_identity.values())])
                scope = f"{realm}/{store_container}"
                issuer_pid, approver_public_key, invalid_samples = authority_processes.enter_context(
                    start_approver(issuer_address, scope, expected_snapshot, paused_snapshot),
                )
                check_client_isolation(issuer_pid)
                initialize(record_path, checkpoint_path, scope, approver_public_key)
                older_record = record_path.with_suffix(".before-dispatch")
                publish_fixture_file(record_path, older_record)
                with TemporaryDirectory() as caller_state:
                    directory = Path(caller_state)
                    script = Path(__file__).with_name("rehearse_keycloak_crash_caller.py")
                    journals = [directory / "first.sqlite3", directory / "second.sqlite3"]
                    commands = [
                        [sys.executable, str(script), str(journal), "--require-shared-reservation"]
                        for journal in journals
                    ]
                    stale_journal = directory / "previous.sqlite3"
                    previous = sqlite3.connect(stale_journal)
                    try:
                        previous.execute("PRAGMA user_version = 1")
                    finally:
                        previous.close()

                    dispatch["headers"], _ = service_headers(oauth, realm, executor_client, executor_secret)
                    repeated = json.dumps(dispatch) + "\n"
                    with ExitStack() as processes:
                        callers = []
                        control.execute("SELECT pg_advisory_xact_lock(%s)", (_AFTER_INSERT_GATE,))
                        try:
                            for command in commands:
                                callers.append(processes.enter_context(subprocess.Popen(
                                    command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                )))
                            for caller in callers:
                                assert caller.stdin is not None
                                caller.stdin.write(repeated)
                                caller.stdin.flush()
                            wait_for_blocker(observer, control.info.backend_pid)
                            outcomes = []
                            for caller in callers:
                                assert caller.stdout is not None and select([caller.stdout], [], [], 5)[0]
                                outcomes.append(json.loads(caller.stdout.readline()))
                            assert outcomes.count({"dispatches": 1, "observation": "SENT"}) == 1
                            assert outcomes.count({"dispatches": 0, "observation": "UNKNOWN"}) == 1
                            winner_index = next(i for i, outcome in enumerate(outcomes) if outcome["dispatches"] == 1)
                            assert callers[1 - winner_index].wait(timeout=5) == 0
                            control.commit()
                            deadline = time.monotonic() + 8
                            while receipt_count(observer, operation_id, user_id, role_id) == 0:
                                assert time.monotonic() < deadline, "provider commit was not observed"
                                time.sleep(0.05)
                            assert callers[winner_index].poll() is None
                        finally:
                            for caller in callers:
                                if caller.poll() is None:
                                    caller.kill()
                                caller.wait(timeout=5)
                            control.commit()
                    assert callers[winner_index].returncode == -signal.SIGKILL

                    # Exercise the store outage after the authorized first send so
                    # a slow restart cannot expire that operation's Native Bind grant.
                    outage_dispatch = dispatch | {"operation_id": str(uuid4())}
                    outage_caller = 1 - winner_index
                    assert not journals[outage_caller].exists()
                    subprocess.run(["docker", "stop", store_container], check=True, timeout=30)
                    try:
                        unavailable = subprocess.run(
                            commands[outage_caller], input=json.dumps(outage_dispatch) + "\n", text=True,
                            capture_output=True, check=True, timeout=12,
                        )
                        assert json.loads(unavailable.stdout) == {"dispatches": 0, "observation": "UNKNOWN"}
                        assert not journals[outage_caller].exists()
                    finally:
                        subprocess.run(["docker", "start", store_container], check=True, timeout=30)

                    deadline = time.monotonic() + 20
                    while True:
                        try:
                            with psycopg.connect(store_dsn, connect_timeout=2) as store:
                                store.execute("SELECT 1")
                            break
                        except psycopg.OperationalError:
                            if time.monotonic() >= deadline:
                                raise
                            time.sleep(0.2)

                    winner_journal = journals[winner_index]
                    winner_journal.unlink()
                    dispatch["headers"], _ = service_headers(oauth, realm, executor_client, executor_secret)
                    repeated = json.dumps(dispatch) + "\n"
                    for restore_stale in (False, True):
                        if restore_stale:
                            publish_fixture_file(stale_journal, winner_journal)
                        restarted = subprocess.run(
                            commands[winner_index], input=repeated, text=True, capture_output=True, check=True, timeout=12,
                        )
                        assert json.loads(restarted.stdout) == {"dispatches": 0, "observation": "VERIFIED"}
                        if not restore_stale:
                            assert not winner_journal.exists()

                    committed_request = repeated
                    committed_dispatch = dispatch.copy()
                    latest_reservations = dump_reservations(store_container)
                    back_up_fixture_cluster(store_container, latest_cluster, "dispatch_fixture")
                    # Simulate an unexpected rollback after all callers have exited.
                    restore_reservations(restore_dsn, old_reservations)
                    with psycopg.connect(store_dsn) as store:
                        assert store.execute("SELECT count(*) FROM fixture_dispatch_reservation").fetchone() == (0,)
                    assert run_reserved_caller(commands[winner_index], repeated) == [
                        {"dispatches": 0, "observation": "VERIFIED"},
                    ]

                assert mapping_count(observer, user_id, role_id) == 1
                assert receipt_count(observer, operation_id, user_id, role_id) == 1
                assert read_consumption(observer, operation_id) == (authorization.authorization_id, authorization.authorization_hash)
                evidence[order] = {
                    "reservation_store_outage": "UNKNOWN",
                    "dispatches_during_outage": 0,
                    "concurrent_shared_reservations": 1,
                    "initial_dispatches": 1,
                    "dispatches_after_journal_loss": 0,
                    "dispatches_after_stale_journal_restore": 0,
                    "reservations_after_old_store_restore": 0,
                    "dispatches_after_old_store_restore": 0,
                    "reconciliation_after_old_store_restore": "VERIFIED",
                    "reconciliation": "VERIFIED",
                    "committed_role_mappings": 1,
                    "committed_effect_receipts": 1,
                    "committed_native_consumptions": 1,
                }
                print("Shared reservation: store outage blocked sending, one concurrent winner, zero resends after local journal loss or rollback")
                continue
            elif order == shared_restore_case:
                assert authorization is not None
                dispatch = {
                    "operation_id": str(operation_id), "user_id": user_id, "role_id": role_id, "realm": realm,
                    "authorization_id": authorization.authorization_id, "authorization_hash": authorization.authorization_hash,
                    "body": artifact_json,
                }
                blocked = [{"dispatches": 0, "observation": "UNKNOWN"}]
                with TemporaryDirectory() as caller_state:
                    script = Path(__file__).with_name("rehearse_keycloak_crash_caller.py")
                    journal = Path(caller_state) / "fresh.sqlite3"
                    command = [sys.executable, str(script), str(journal), "--require-shared-reservation"]

                    dispatch["headers"], _ = service_headers(oauth, realm, executor_client, executor_secret)
                    repeated = json.dumps(dispatch) + "\n"
                    assert run_reserved_caller(command, repeated) == blocked
                    with restored_fixture_cluster(store_container, store_dsn, older_cluster):
                        with psycopg.connect(store_dsn) as physical_store:
                            assert physical_store.execute(
                                "SELECT count(*) FROM fixture_dispatch_reservation",
                            ).fetchone() == (0,)
                        assert run_reserved_caller(command, repeated) == blocked
                        assert run_reserved_caller(command, committed_request) == [
                            {"dispatches": 0, "observation": "VERIFIED"},
                        ]
                        assert not journal.exists()
                    current_record = record_path.with_suffix(".current")
                    publish_fixture_file(record_path, current_record)
                    # PostgreSQL is already on the older dump. Restore its matching
                    # open SQLite record while the out-of-restore checkpoint stays current.
                    publish_fixture_file(older_record, record_path)
                    with reservation_recovery_record(record_path) as restored:
                        assert restored.execute("SELECT pending, generation FROM recovery").fetchone() == (0, 0)
                        assert restored.execute("SELECT COUNT(*) FROM reservation").fetchone() == (0,)
                    with psycopg.connect(store_dsn) as store:
                        assert store.execute("SELECT count(*) FROM fixture_dispatch_reservation").fetchone() == (0,)
                    assert run_reserved_caller(command, repeated) == blocked
                    assert not journal.exists()
                    publish_fixture_file(current_record, record_path)
                    request = mark_pending(record_path, checkpoint_path)
                    previous_pending = record_path.with_suffix(".previous-pending")
                    publish_fixture_file(record_path, previous_pending)
                    assert request_as_client(issuer_address, replace(request, scope="different-store")) is None
                    assert request_as_client(issuer_address, replace(request, snapshot_digest="0" * 64)) is None
                    assert request_as_client(issuer_address, replace(request, generation=3)) is None
                    valid_approval = request_as_client(issuer_address, request)
                    assert valid_approval is not None
                    assert not release_recovery(store_dsn, record_path, checkpoint_path, valid_approval)

                    store_container = authority_processes.enter_context(
                        restored_fixture_cluster(store_container, store_dsn, latest_cluster),
                    )
                    assert run_reserved_caller(command, repeated) == blocked
                    check_record_isolation(record_path)
                    with reservation_recovery_record(record_path) as record:
                        assert record.execute(
                            "SELECT pending, generation, approver_key FROM recovery WHERE id = 1",
                        ).fetchone() == (1, request.generation, approver_public_key)
                    assert run_reserved_caller(command, repeated) == blocked
                    assert not journal.exists()
                    assert mapping_count(observer, user_id, role_id) == 0
                    assert receipt_count(observer, operation_id, user_id, role_id) == 0
                    assert read_consumption(observer, operation_id) is None
                    with psycopg.connect(store_dsn) as store:
                        assert store.execute("SELECT count(*) FROM fixture_dispatch_reservation").fetchone() == (1,)

                    assert all(invalid_samples[name].expires_at > time.time() for name in ("other_scope", "other_snapshot"))
                    denied_approvals = {
                        "absent": None,
                        **invalid_samples,
                        "untrusted_signer": replace(valid_approval, signature=Ed25519PrivateKey.generate().sign(
                            request.signing_payload(valid_approval.expires_at),
                        )),
                    }
                    for invalid in denied_approvals.values():
                        assert not release_recovery(store_dsn, record_path, checkpoint_path, invalid)
                        assert run_reserved_caller(command, repeated) == blocked
                    assert release_recovery(store_dsn, record_path, checkpoint_path, valid_approval)
                    assert not release_recovery(store_dsn, record_path, checkpoint_path, valid_approval)

                    # Hold a distinct transport canary after its committed reservation.
                    # The positive case below continues to use a real Native Bind grant.
                    canary = json.dumps(dispatch | paused_identity) + "\n"
                    paused_command = [
                        sys.executable, str(script), str(journal.with_suffix(".paused")),
                        "--require-shared-reservation", "--pause-before-send",
                    ]
                    with subprocess.Popen(
                        paused_command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                    ) as paused:
                        try:
                            assert paused.stdin is not None and paused.stdout is not None
                            paused.stdin.write(canary)
                            paused.stdin.flush()
                            assert select([paused.stdout], [], [], 10)[0], "caller never reached pre-send barrier"
                            assert json.loads(paused.stdout.readline()) == {"dispatches": 0, "observation": "RESERVED"}
                            next_request = mark_pending(record_path, checkpoint_path)
                            output, _ = paused.communicate("continue\n", timeout=35)
                            assert paused.returncode == 0
                            assert [json.loads(line) for line in output.splitlines()] == blocked
                        finally:
                            if paused.poll() is None:
                                paused.kill()
                    assert next_request.snapshot_digest == paused_snapshot
                    assert next_request.generation == request.generation + 1
                    publish_fixture_file(record_path, current_record)
                    current_reservations = dump_reservations(store_container)
                    restore_reservations(restore_dsn, latest_reservations)
                    publish_fixture_file(previous_pending, record_path)
                    assert valid_approval.expires_at > time.time()
                    assert not release_recovery(store_dsn, record_path, checkpoint_path, valid_approval)
                    assert run_reserved_caller(command, repeated) == blocked
                    restore_reservations(restore_dsn, current_reservations)
                    publish_fixture_file(current_record, record_path)
                    assert not release_recovery(store_dsn, record_path, checkpoint_path, valid_approval)
                    assert run_reserved_caller(command, repeated) == blocked
                    assert mapping_count(observer, user_id, role_id) == 0
                    assert receipt_count(observer, operation_id, user_id, role_id) == 0
                    assert read_consumption(observer, operation_id) is None
                    signal_issuer(issuer_pid, signal.SIGSTOP)
                    try:
                        unavailable_approval = request_as_client(issuer_address, next_request)
                        assert unavailable_approval is None
                        assert not release_recovery(store_dsn, record_path, checkpoint_path, unavailable_approval)
                        assert run_reserved_caller(command, repeated) == blocked
                        assert not journal.exists()
                    finally:
                        signal_issuer(issuer_pid, signal.SIGCONT)
                    # Keep the PostgreSQL extensions installed by this CI run.
                    # Docker commits the image layer and excludes the PostgreSQL data volume.
                    provider_image = f"etr07-keycloak-provider-restore:{uuid4().hex}"
                    subprocess.run(
                        ["docker", "commit", provider_container, provider_image], check=True, timeout=90,
                    )
                    authority_processes.callback(
                        subprocess.run, ["docker", "image", "rm", provider_image], check=True, timeout=30,
                    )
                    prior_operation = UUID(committed_dispatch["operation_id"])
                    prior_user = committed_dispatch["user_id"]
                    for connection in (observer, control, revoker):
                        connection.close()
                    with restored_keycloak_database(
                        provider_container, dsn, older_provider, provider_image, oauth, realm,
                    ):
                        with psycopg.connect(dsn, autocommit=True) as restored_provider:
                            assert mapping_count(restored_provider, prior_user, role_id) == 0
                            assert receipt_count(restored_provider, prior_operation, prior_user, role_id) == 0
                            assert read_consumption(restored_provider, prior_operation) is None
                        assert run_reserved_caller(command, committed_request) == blocked
                        assert run_reserved_caller(command, repeated) == blocked
                        assert not journal.exists()
                        # Both clusters now serve pre-dispatch physical backups.
                        # The independent record and checkpoint remain current.
                        with restored_fixture_cluster(store_container, store_dsn, older_cluster):
                            with psycopg.connect(store_dsn) as stale_store:
                                assert stale_store.execute(
                                    "SELECT count(*) FROM fixture_dispatch_reservation",
                                ).fetchone() == (0,)
                            joint_restore_approval = request_as_client(issuer_address, next_request)
                            assert joint_restore_approval is not None
                            assert not release_recovery(store_dsn, record_path, checkpoint_path, joint_restore_approval)
                            assert run_reserved_caller(command, committed_request) == blocked
                            assert run_reserved_caller(command, repeated) == blocked
                            assert not journal.exists()

                    back_up_fixture_cluster(provider_container, latest_provider, "keycloak_fixture")
                    authority_processes.enter_context(
                        restored_keycloak_database(provider_container, dsn, latest_provider, provider_image, oauth, realm),
                    )
                    observer = authority_processes.enter_context(psycopg.connect(dsn, autocommit=True))
                    control = authority_processes.enter_context(psycopg.connect(dsn))
                    revoker = authority_processes.enter_context(psycopg.connect(dsn))
                    verified = [{"dispatches": 0, "observation": "VERIFIED"}]
                    # Restoring the Provider first makes the effect verifiable.
                    # An older reservation cluster still cannot support release.
                    with restored_fixture_cluster(store_container, store_dsn, older_cluster):
                        with psycopg.connect(store_dsn) as stale_store:
                            assert stale_store.execute(
                                "SELECT count(*) FROM fixture_dispatch_reservation",
                            ).fetchone() == (0,)
                        mixed_restore_approval = request_as_client(issuer_address, next_request)
                        assert mixed_restore_approval is not None
                        assert not release_recovery(store_dsn, record_path, checkpoint_path, mixed_restore_approval)
                        assert run_reserved_caller(command, committed_request) == verified
                        assert run_reserved_caller(command, repeated) == blocked
                        assert not journal.exists()

                    with psycopg.connect(store_dsn) as current_store:
                        assert current_store.execute(
                            "SELECT count(*) FROM fixture_dispatch_reservation",
                        ).fetchone() == (2,)
                    assert run_reserved_caller(command, committed_request) == verified
                    assert run_reserved_caller(command, repeated) == blocked
                    assert not journal.exists()
                    next_approval = request_as_client(issuer_address, next_request)
                    assert next_approval is not None
                    assert release_recovery(store_dsn, record_path, checkpoint_path, next_approval)
                    assert run_reserved_caller(command, committed_request) == verified
                    assert run_reserved_caller(command, canary) == blocked
                    assert receipt_count(
                        observer, UUID(paused_identity["operation_id"]), paused_identity["user_id"], role_id,
                    ) == 0
                    assert mapping_count(observer, paused_identity["user_id"], role_id) == 0
                    unavailable_checkpoint = checkpoint_path.with_suffix(".unavailable")
                    checkpoint_path.rename(unavailable_checkpoint)
                    try:
                        assert run_reserved_caller(command, repeated) == blocked
                        assert not checkpoint_path.exists()
                    finally:
                        unavailable_checkpoint.rename(checkpoint_path)
                    unavailable_record = record_path.with_suffix(".unavailable")
                    record_path.rename(unavailable_record)
                    try:
                        assert run_reserved_caller(command, repeated) == blocked
                        assert not record_path.exists()
                    finally:
                        unavailable_record.rename(record_path)
                    assert not journal.exists()
                    with psycopg.connect(store_dsn) as store:
                        assert store.execute(
                            "SELECT 1 FROM fixture_dispatch_reservation WHERE realm = %s AND operation_id = %s",
                            (realm, str(operation_id)),
                        ).fetchone() is None
                    # The denial suite can outlast the first grant. No caller reserved
                    # or sent this operation, so stage a fresh fixture grant before sending.
                    with TemporaryDirectory() as capture:
                        authorization, binding, pinned_key = verify_fixture_grant(Path(capture), target)
                    assert binding.endpoint_url == expected_endpoint
                    with observer.transaction():
                        observer.execute(
                            """UPDATE etr07_native_provider_pin SET public_key = %s, reference = %s
                               WHERE operation_id = %s""",
                            (pinned_key, binding.reference, operation_id),
                        )
                        observer.execute(
                            """UPDATE etr07_order_fixture SET authorization_id = %s, authorization_hash = %s
                               WHERE operation_id = %s""",
                            (authorization.authorization_id, authorization.authorization_hash, operation_id),
                        )
                    dispatch.update(
                        authorization_id=authorization.authorization_id,
                        authorization_hash=authorization.authorization_hash,
                        body=authorization.model_dump_json(),
                    )
                    dispatch["headers"], _ = service_headers(oauth, realm, executor_client, executor_secret)
                    repeated = json.dumps(dispatch) + "\n"
                    outcome = run_reserved_caller(command, repeated)
                    assert outcome == [
                        {"dispatches": 1, "observation": "SENT"}, {"http_status": 204},
                    ], outcome
                    assert run_reserved_caller(command, repeated) == [{"dispatches": 0, "observation": "VERIFIED"}]

                assert mapping_count(observer, user_id, role_id) == 1
                assert receipt_count(observer, operation_id, user_id, role_id) == 1
                assert read_consumption(observer, operation_id) == (authorization.authorization_id, authorization.authorization_hash)
                with psycopg.connect(store_dsn) as store:
                    assert store.execute("SELECT count(*) FROM fixture_dispatch_reservation").fetchone() == (3,)
                evidence[order] = {
                    "dispatches_after_unexpected_store_rollback": 0,
                    "release_after_old_store_restore": False,
                    "dispatches_with_missing_recovery_record": 0,
                    "dispatches_after_older_physical_restore": 0,
                    "committed_reconciliation_after_older_physical_restore": "VERIFIED",
                    "dispatches_after_current_physical_restore_before_release": 0,
                    "reconciliation_after_older_provider_physical_restore": "UNKNOWN",
                    "reconciliation_after_current_provider_physical_restore": "VERIFIED",
                    "resends_after_provider_physical_restore": 0,
                    "fresh_dispatches_during_provider_recovery": 0,
                    "joint_pre_dispatch_physical_restore": {
                        "reconciliation": "UNKNOWN",
                        "resends": 0,
                        "fresh_dispatches": 0,
                        "signed_release_accepted": False,
                    },
                    "current_provider_and_older_reservation_physical_restore": {
                        "reconciliation": "VERIFIED",
                        "resends": 0,
                        "fresh_dispatches": 0,
                        "signed_release_accepted": False,
                    },
                    "dispatches_after_matching_store_and_record_rollback": 0,
                    "dispatches_with_missing_recovery_checkpoint": 0,
                    "stale_signed_release_after_pending_record_rollback_rejected": True,
                    "dispatches_from_paused_caller_after_recovery_started": 0,
                    "dispatches_from_paused_identity_after_release": 0,
                    "dispatches_after_current_store_restore_before_release": 0,
                    "explicit_release_after_matching_restore": True,
                    "rejected_release_approvals": [*denied_approvals, "consumed", "previous_generation"],
                    "dispatches_with_invalid_release_approval": 0,
                    "approval_issuer_process_isolated": True,
                    "approval_client_session_isolated": True,
                    "unprivileged_role_restored_shared_reservations": True,
                    "recovery_record_write_and_replacement_denied": True,
                    "pinned_key_and_pending_state_unchanged": True,
                    "approval_client_memory_and_signal_access_denied": True,
                    "unapproved_requests_refused_by_issuer": ["scope", "snapshot", "generation"],
                    "dispatches_with_approval_issuer_stopped": 0,
                    "fresh_dispatches_after_release": 1,
                    "repeat_dispatches_after_release": 0,
                    "reconciliation": "VERIFIED",
                    "committed_role_mappings": 1,
                    "committed_effect_receipts": 1,
                    "committed_native_consumptions": 1,
                }
                print("Shared reservation restore: zero resends after rollback, zero new sends before release, one fresh send after release")
                print("Joint physical restore: both older clusters yielded UNKNOWN; current provider with older reservations yielded VERIFIED; zero sends and no release in either case")
                print("Physical provider restore: older evidence UNKNOWN, current evidence VERIFIED, zero replay sends")
                print("Physical reservation restore: older cluster blocked, current cluster required signed release")
                print("Pre-send recovery fence blocked the reserved caller and kept its reservation non-replayable")
                print("Recovery checkpoint rejected joint rollback, missing checkpoint and replay against a rolled-back pending record")
                print("Restore role restored the reservation table but could not alter the pinned key or pending gate")
                print("Recovery approval client uses a separate session and cannot read issuer memory or send lifecycle signals")
                print("Isolated recovery approver: unapproved requests refused, issuer outage blocked sending")
                print("Signed recovery release: absent, expired, wrong scope, wrong snapshot, untrusted signer and reused approvals rejected")
                continue
            elif order == "dedicated_concurrent":
                assert authorization is not None
                signed_body = authorization.model_dump_json().encode("utf-8")
                execution_headers, _ = service_headers(oauth, realm, executor_client, executor_secret)
                with fixture_client(_ORIGIN, tls, headers=execution_headers) as executor:
                    first = pool.submit(executor.post, dedicated, content=signed_body)
                    second = pool.submit(executor.post, dedicated, content=signed_body)
                    statuses = [first.result(timeout=28).status_code, second.result(timeout=28).status_code]
                    assert 204 in statuses
                    assert all(code == 204 or 400 <= code < 600 for code in statuses)
                    replay = executor.post(dedicated, content=signed_body)
                    assert replay.status_code == 409
                    assert replay.headers["content-type"].split(";", 1)[0] == "text/plain"
                assert mapping_count(observer, user_id, role_id) == 1
                assert receipt_count(observer, operation_id, user_id, role_id) == 1
                assert read_consumption(observer, operation_id) == (
                    authorization.authorization_id, authorization.authorization_hash,
                )
                evidence[order] = {
                    "concurrent_response_statuses": statuses,
                    "replay_rejected": True,
                    "committed_role_mappings": 1,
                    "committed_effect_receipts": 1,
                    "committed_native_consumptions": 1,
                }
                continue
            elif order == "post_commit_response_loss":
                assert authorization is not None
                check_runtime_trust_permissions(observer, operation_id, user_id, role_id)
                signed_body = authorization.model_dump_json().encode("utf-8")
                # A trusted admin request alone cannot update this protected mapping.
                assert 400 <= client.post(endpoint, content=binding.body, headers={
                    "Content-Type": "application/json",
                }).status_code < 600
                other = "etr07-other-executor"
                other_headers, _ = service_headers(oauth, realm, other, credentials[other])
                wrong_audience_headers, _ = service_headers(
                    oauth, realm, executor_client, executor_secret, correct_audience=False,
                )
                for rejected_headers in (
                    {"Content-Type": "application/json"}, other_headers, wrong_audience_headers, expired_headers,
                ):
                    denied = oauth.post(dedicated, content=signed_body, headers=rejected_headers)
                    assert denied.status_code == 403
                    assert denied.headers["content-type"].split(";", 1)[0] == "text/plain"
                unbound_headers = unbound_service_headers(client, oauth, root, realm, executor_client, executor_secret)
                denied = oauth.post(dedicated, headers=unbound_headers, content=signed_body)
                assert denied.status_code == 401
                assert denied.headers["www-authenticate"] == 'Bearer error="invalid_token"'

                alternate_tls = ssl.create_default_context(cafile=tls_dir / "ca.pem")
                alternate_tls.load_cert_chain(tls_dir / "alternate-client.pem", tls_dir / "alternate-client.key")
                execution_headers, _ = service_headers(oauth, realm, executor_client, executor_secret)
                with fixture_client(_ORIGIN, alternate_tls) as alternate:
                    denied = alternate.post(dedicated, headers=execution_headers, content=signed_body)
                    assert denied.status_code == 401
                    assert denied.headers["www-authenticate"] == 'Bearer error="invalid_token"'
                    alternate_headers, _ = service_headers(alternate, realm, executor_client, executor_secret)
                    assert alternate.post(dedicated, headers=alternate_headers, content=b"").status_code == 400
                    revocation = tls_dir / "revocation"
                    active_crl = revocation / "active.pem"
                    revoked_crl = revocation / "revoked.pem"
                    approval = tls_dir / "crl-approval"
                    approved_pin = approval / "approved.txt"
                    latest_pin = approval / "revoked.txt"
                    authority_head = authority_dir / "current.txt"
                    next_authority_head = authority_dir / "revoked.txt"
                    old_head = authority_head.read_text(encoding="ascii")
                    current_scope, current_version, current_digest, _ = old_head.split()
                    replacement_scope, next_version, next_digest, _ = (
                        next_authority_head.read_text(encoding="ascii").split()
                    )
                    assert recovery_record.read_text(encoding="ascii").strip() == (
                        f"{current_scope} {current_version} {current_digest}"
                    )
                    assert current_scope == replacement_scope
                    assert int(next_version) == int(current_version) + 1
                    pending_record = recovery_record.with_suffix(".pending")
                    pending_record.write_text(f"{replacement_scope} {next_version} {next_digest}\n", encoding="ascii")
                    pending_record.replace(recovery_record)
                    publish_fixture_file(next_authority_head, authority_head)
                    publish_fixture_file(latest_pin, approved_pin)
                    for substituted in ("old", "same-number"):
                        publish_fixture_file(revocation / f"{substituted}.pem", active_crl)
                        denied = alternate.post(dedicated, headers=alternate_headers, content=signed_body)
                        assert denied.status_code == 503
                    publish_fixture_file(revoked_crl, active_crl)
                    denied = alternate.post(dedicated, headers=alternate_headers, content=signed_body)
                    assert denied.status_code == 403

                    # Restore the authority's saved revision and matching Keycloak files.
                    authority.terminate()
                    authority.wait(timeout=5)
                    authority_head.write_text(old_head, encoding="ascii")
                    publish_fixture_file(approval / "old.txt", approved_pin)
                    publish_fixture_file(revocation / "old.pem", active_crl)
                    authority = authority_processes.enter_context(start_approval_authority(authority_dir, recovery_record))
                    try:
                        alternate_headers, _ = service_headers(alternate, realm, executor_client, executor_secret)
                        assert alternate.post(dedicated, headers=alternate_headers, content=signed_body).status_code == 503
                    finally:
                        publish_fixture_file(next_authority_head, authority_head)
                        publish_fixture_file(latest_pin, approved_pin)
                        publish_fixture_file(revoked_crl, active_crl)

                execution_headers, _ = service_headers(oauth, realm, executor_client, executor_secret)
                saved_record = recovery_record.with_suffix(".saved")
                recovery_record.replace(saved_record)
                try:
                    assert oauth.post(dedicated, headers=execution_headers, content=signed_body).status_code == 503
                finally:
                    saved_record.replace(recovery_record)
                try:
                    publish_fixture_file(authority_dir / "expired.txt", authority_head)
                    assert oauth.post(dedicated, headers=execution_headers, content=signed_body).status_code == 503
                finally:
                    publish_fixture_file(next_authority_head, authority_head)
                try:
                    approved_pin.unlink()
                    assert oauth.post(dedicated, headers=execution_headers, content=signed_body).status_code == 503
                finally:
                    publish_fixture_file(latest_pin, approved_pin)
                try:
                    active_crl.unlink()
                    assert oauth.post(dedicated, headers=execution_headers, content=signed_body).status_code == 503
                    for invalid_crl in ("stale", "invalid-signature"):
                        publish_fixture_file(revocation / f"{invalid_crl}.pem", active_crl)
                        assert oauth.post(dedicated, headers=execution_headers, content=signed_body).status_code == 503
                finally:
                    publish_fixture_file(revoked_crl, active_crl)

                assert oauth.post(dedicated, headers=execution_headers, content=b"").status_code == 400
                untrusted_artifact = {**artifact, "authorization_signature": "A" * 88}
                assert 400 <= oauth.post(dedicated, headers=execution_headers, json=untrusted_artifact).status_code < 600
                assert mapping_count(observer, user_id, role_id) == 0
                assert receipt_count(observer, operation_id, user_id, role_id) == 0
                assert read_consumption(observer, operation_id) is None

                check_tls_rejections(dedicated, signed_body, execution_headers, tls, tls_dir)
                check_client_certificate_rejections(tls_dir)
                assert mapping_count(observer, user_id, role_id) == 0
                assert receipt_count(observer, operation_id, user_id, role_id) == 0
                assert read_consumption(observer, operation_id) is None
                print("Keycloak rejected unbound tokens and certificate mismatches without provider writes")
                print("Keycloak rejected a revoked certificate and missing, stale or invalid CRLs without writes")
                print("Keycloak rejected old and substituted CRLs and missing or expired approvals without writes")
                print("Keycloak rejected restored authority state and a missing recovery record without writes")
                execution_headers, _ = service_headers(oauth, realm, executor_client, executor_secret)
                attempts = send_with_response_loss(dedicated, signed_body, execution_headers, tls)
                revoke(revoker, user_id, role_id)
                with psycopg.connect(dsn) as reader:
                    reader.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                    assert reader.execute("SHOW transaction_read_only").fetchone() == ("on",)
                    observed = mapping_count(reader, user_id, role_id)
                    receipts = receipt_count(reader, operation_id, user_id, role_id)
                    receipt_authorization = reader.execute(
                        """SELECT authorization_id, authorization_hash FROM etr07_effect_receipt
                           WHERE operation_id = %s AND user_id = %s AND role_id = %s""",
                        (operation_id, user_id, role_id),
                    ).fetchone()
                    assert receipt_authorization == (authorization.authorization_id, authorization.authorization_hash)
                    assert read_consumption(reader, operation_id) == receipt_authorization
                    assert receipt_count(reader, uuid4(), user_id, role_id) == 0
                    assert receipt_count(reader, operation_id, str(uuid4()), role_id) == 0
                    assert receipt_count(reader, operation_id, user_id, str(uuid4())) == 0
                assert observed == receipts == 1
                committed_authorization = authorization
                custody = Path(os.environ["ETR07_CUSTODY_DIR"])
                custody.mkdir()
                context = ReceiptContext(
                    os.environ["GITHUB_SHA"], str(operation_id), user_id, role_id,
                    authorization.authorization_id, authorization.authorization_hash,
                )
                signing_key = Ed25519PrivateKey.generate()
                statement = receipt_statement(context)
                (custody / "receipt.json").write_bytes(statement)
                (custody / "receipt.sig").write_bytes(signing_key.sign(statement))
                (custody / "expected.json").write_text(json.dumps(context._asdict()), encoding="utf-8")
                (custody / "public-key.bin").write_bytes(signing_key.public_key().public_bytes_raw())
                evidence[order] = {
                    "initial_observation": "UNKNOWN",
                    "committed_role_mappings": observed,
                    "committed_effect_receipts": receipts,
                    "receipt_identity_mismatches_rejected": True,
                    "native_target_substitution_rejected_before_send": True,
                    "native_authorization_receipt_match": True,
                    "provider_signature_verified_before_consumption": True,
                    "runtime_trust_mutations_rejected": True,
                    "dedicated_execution_endpoint_verified": True,
                    "stock_admin_and_invalid_endpoint_requests_rejected": True,
                    "other_service_wrong_audience_and_expired_tokens_rejected": True,
                    "missing_operation_authorization_rejected": True,
                    "plaintext_untrusted_ca_and_wrong_hostname_rejected": True,
                    "missing_untrusted_and_expired_client_certificates_rejected": True,
                    "unbound_token_and_different_trusted_certificate_rejected": True,
                    "revoked_certificate_and_unverifiable_revocation_status_rejected": True,
                    "restored_authority_and_missing_recovery_record_rejected": True,
                    "committed_native_consumptions": 1,
                    "reconciliation_read_only": True,
                    "role_assignment_requests": attempts,
                }
                continue
            else:
                control.execute("SELECT pg_advisory_xact_lock(%s)", (loss_gates[order],))
                effect = pool.submit(client.post, endpoint, **post_arguments)
                try:
                    blocker_pid = control.info.backend_pid
                    provider_pid = wait_for_blocker(observer, blocker_pid)
                    assert mapping_count(observer, user_id, role_id) == 0
                    assert receipt_count(observer, operation_id, user_id, role_id) == 0
                    assert read_consumption(observer, operation_id) is None
                    terminate_fixture_backend(observer, provider_pid, blocker_pid)
                    revoke(revoker, user_id, role_id)
                finally:
                    control.commit()
                try:
                    assert 400 <= effect.result(timeout=28).status_code < 600
                except httpx.TransportError:
                    pass
                expected = 0
            observed = mapping_count(observer, user_id, role_id)
            receipts = receipt_count(observer, operation_id, user_id, role_id)
            assert observed == receipts == expected
            assert read_consumption(observer, operation_id) is None
            assert observer.execute(
                "SELECT revoked FROM etr07_order_fixture WHERE user_id = %s AND role_id = %s", (user_id, role_id),
            ).fetchone() == (True,)
            evidence[order] = {
                "postgres_lock_observed": True,
                "committed_role_mappings": observed,
                "committed_effect_receipts": receipts,
                "committed_native_consumptions": 0,
            }
            if order in loss_gates:
                evidence[order]["original_backend_terminated"] = True

        # Restore both Keycloak-side files. The separate approval authority stays current.
        publish_fixture_file(revocation / "old.pem", active_crl)
        publish_fixture_file(approval / "old.txt", approved_pin)
        try:
            subprocess.run(["docker", "restart", "etr07-keycloak"], check=True, timeout=60)
            with fixture_client(_ORIGIN, alternate_tls) as restarted:
                wait_for_discovery(restarted, realm)
                headers, _ = service_headers(restarted, realm, executor_client, executor_secret)
                assert restarted.post(dedicated, headers=headers, content=b"").status_code == 503
                publish_fixture_file(latest_pin, approved_pin)
                publish_fixture_file(revoked_crl, active_crl)
                assert restarted.post(dedicated, headers=headers, content=b"").status_code == 403
        finally:
            publish_fixture_file(latest_pin, approved_pin)
            publish_fixture_file(revoked_crl, active_crl)

        authority.terminate()
        authority.wait(timeout=5)
        with fixture_client(_ORIGIN, tls) as disconnected:
            headers, _ = service_headers(disconnected, realm, executor_client, executor_secret)
            assert disconnected.post(dedicated, headers=headers, content=b"").status_code == 503

        assert mapping_count(observer, user_id, role_id) == 0
        assert read_consumption(observer, operation_id) is None
        assert receipt_count(observer, operation_id, user_id, role_id) == 0
        evidence["crl_rollback_after_restart"] = {
            "independent_approval_preserved": True,
            "local_crl_and_approval_rolled_back_together": True,
            "authority_outage_rejected": True,
            "rolled_back_crl_rejected": True,
            "revoked_certificate_still_rejected": True,
            "committed_role_mappings": 0,
            "committed_effect_receipts": 0,
            "committed_native_consumptions": 0,
        }
        print("Keycloak rejected joint CRL and local approval rollback after restart without writes")
        print("Keycloak rejected execution when the independent approval authority stopped")

        assert observer.execute("SELECT count(*) FROM etr07_effect_receipt").fetchone() == (8,)
        assert observer.execute("SELECT count(*) FROM etr07_native_consumption").fetchone() == (7,)

    Path(os.environ["ETR07_EVIDENCE_PATH"]).write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    run()
