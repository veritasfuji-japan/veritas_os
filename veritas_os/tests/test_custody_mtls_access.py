"""Actual TLS client authentication and independent exact certificate pins."""
from __future__ import annotations

from dataclasses import replace
import http.client
import ssl
import subprocess

import pytest

from veritas_os.audit import custody_head_https_service as service
from veritas_os.audit import operational_snapshot_verification as op
from veritas_os.audit.custody_tls_access import CustodyClientAccess, CustodyClientIdentity, CustodyTLSAccessError
from veritas_os.audit.https_pinned_head_observer import HEAD_PATH
from veritas_os.audit.observed_ledger_linkage import SourceObservationError
from veritas_os.security.hash import sha256_hex
from veritas_os.tests.test_authenticated_revocation_enforcement import status_case, _server_args
from veritas_os.tests.test_custody_head_https_service import settings, _running
from veritas_os.tests.test_epoch_bound_operational_snapshot import epoch_case
from veritas_os.tests.test_https_pinned_head_observer import case as https_case, tls_material
from veritas_os.tests.test_operational_snapshot_verification import profile
from veritas_os.tests.test_signed_clock_observation import sample


def _digest_cert(path):
    return sha256_hex(ssl.PEM_cert_to_DER_cert(path.read_text()))


@pytest.fixture
def identities(tmp_path, tls_material):
    _, server_cert, _ = tls_material
    folder = tmp_path / "clients"
    folder.mkdir()

    def run(*args):
        subprocess.run(["openssl", *args], check=True, capture_output=True)

    def ca(name):
        cert, key = folder / (name + ".pem"), folder / (name + ".key")
        run("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
            "-keyout", str(key), "-out", str(cert), "-subj", "/CN=" + name)
        return cert, key

    trusted, trusted_key = ca("client-ca")
    other, other_key = ca("other-ca")
    extension = folder / "client-ext.cnf"
    extension.write_text("extendedKeyUsage=clientAuth\n")

    def client(name, issuer, issuer_key):
        cert, key, csr = (folder / (name + ext) for ext in (".pem", ".key", ".csr"))
        run("req", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key),
            "-out", str(csr), "-subj", "/CN=" + name)
        run("x509", "-req", "-days", "1", "-in", str(csr), "-CA", str(issuer),
            "-CAkey", str(issuer_key), "-CAcreateserial", "-out", str(cert),
            "-extfile", str(extension))
        return CustodyClientIdentity(cert, key, _digest_cert(server_cert))

    approved = client("approved", trusted, trusted_key)
    unlisted = client("unlisted", trusted, trusted_key)
    untrusted = client("untrusted", other, other_key)
    access = CustodyClientAccess(trusted.read_text(), (_digest_cert(approved.cert_path),))
    return access, approved, unlisted, untrusted


def _request(port, ca, identity, *, headers=None):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cadata=ca)
    if identity is not None:
        identity.configure(context)
    conn = http.client.HTTPSConnection("localhost", port, context=context, timeout=5)
    try:
        conn.request("GET", HEAD_PATH, headers=headers or {})
        with conn.getresponse() as result:
            return result.status, result.read()
    finally:
        conn.close()


def test_full_authenticated_status_mtls_profile(profile, settings, status_case, identities):
    args, _, _, _, calls, _ = profile
    context, source, _ = status_case
    config, ca, server_calls = _server_args(profile, settings, status_case)
    access, approved, _, _ = identities
    client_source, client_calls = source()
    with _running(config | {"client_access": access}) as port:
        report = op.verify_operational_snapshot(**(args | {
            "port": port, "ca_pem": ca, "epoch_context": context,
            "status_source": client_source, "client_identity": approved,
        }))
    assert report["profile"] == op.MTLS_PROFILE
    assert report["bounded_snapshot_checks_ok"]
    assert report["fresh_active_status_assertions_matched_twice"]
    assert report["server_leaf_pin_matched_twice"]
    assert report["server_leaf_sha256"] == approved.server_leaf_sha256
    assert report["client_certificate_configured"] is True
    assert report["mutual_tls_peer_enforcement_verified"] is False
    assert "configured_client_certificate_used" not in report
    assert not report["remote_client_access_enforcement_verified"]
    assert not report["execution_authority"]
    assert len(calls) == len(server_calls) == len(client_calls) == 2


@pytest.mark.parametrize("scenario", ["missing", "unlisted", "untrusted", "spoofed_header"])
def test_unapproved_tls_peer_cannot_consume_observation_budget(
    profile, settings, status_case, identities, scenario,
):
    _, receipt, *_ = profile
    config, ca, calls = _server_args(profile, settings, status_case)
    access, approved, unlisted, untrusted = identities
    identity = {"missing": None, "unlisted": unlisted, "untrusted": untrusted,
                "spoofed_header": None}[scenario]
    headers = {"X-Client-Cert-SHA256": access.allowed_client_sha256[0]} if scenario == "spoofed_header" else {}
    with _running(config | {"client_access": access, "max_observations": 1}) as port:
        with pytest.raises((OSError, http.client.HTTPException)):
            _request(port, ca, identity, headers=headers)
        assert not calls
        assert _request(port, ca, approved) == (200, receipt)
        assert _request(port, ca, approved)[0] == 503
    assert len(calls) == 1


def test_wrong_server_leaf_pin_refuses_before_get(profile, settings, status_case, identities):
    args, *_ = profile
    context, source, _ = status_case
    config, ca, calls = _server_args(profile, settings, status_case)
    access, approved, _, _ = identities
    client_source, client_calls = source()
    bad = replace(approved, server_leaf_sha256="0" * 64)
    with _running(config | {"client_access": access}) as port:
        with pytest.raises(SourceObservationError, match="head_observation_unavailable"):
            op.verify_operational_snapshot(**(args | {
                "port": port, "ca_pem": ca, "epoch_context": context,
                "status_source": client_source, "client_identity": bad,
            }))
        assert not calls and not client_calls


def test_authenticated_client_still_refused_after_revocation(profile, settings, status_case, identities):
    _, receipt, *_ = profile
    config, ca, calls = _server_args(profile, settings, status_case, "revoked")
    access, approved, _, _ = identities
    with _running(config | {"client_access": access}) as port:
        assert _request(port, ca, approved) == (200, receipt)
        assert _request(port, ca, approved) == (503, b'{"error":"head_unavailable"}')
    assert len(calls) == 2


def test_mtls_service_requires_status_profile(settings, identities):
    config, _, calls = settings
    access, *_ = identities
    with pytest.raises(service.CustodyServiceError, match="custody_client_access_configuration_invalid"):
        with service.open_loopback_custody_service(**(config | {"client_access": access})):
            pytest.fail("unexpected listener")
    assert not calls


def test_mtls_verifier_requires_status_profile(profile, identities):
    args, *_ = profile
    _, approved, *_ = identities
    with pytest.raises(op.OperationalVerificationError, match="operational_client_identity_invalid"):
        op.verify_operational_snapshot(**(args | {"client_identity": approved}))


@pytest.mark.parametrize("scenario", ["empty", "duplicate", "invalid", "too_many", "bad_ca"])
def test_invalid_access_policy(identities, scenario):
    access, *_ = identities
    updates = {
        "empty": {"allowed_client_sha256": ()},
        "duplicate": {"allowed_client_sha256": access.allowed_client_sha256 * 2},
        "invalid": {"allowed_client_sha256": ("not-a-hash",)},
        "too_many": {"allowed_client_sha256": tuple(f"{i:064x}" for i in range(65))},
        "bad_ca": {"client_ca_pem": ""},
    }[scenario]
    with pytest.raises(CustodyTLSAccessError, match="custody_client_access_invalid"):
        replace(access, **updates)


@pytest.mark.parametrize("scenario", ["relative", "same_path", "invalid_pin"])
def test_invalid_client_identity(identities, scenario):
    _, approved, *_ = identities
    updates = {"relative": {"cert_path": approved.cert_path.relative_to(approved.cert_path.parent)},
               "same_path": {"key_path": approved.cert_path},
               "invalid_pin": {"server_leaf_sha256": "bad"}}[scenario]
    with pytest.raises(CustodyTLSAccessError, match="custody_client_identity_invalid"):
        replace(approved, **updates)


def test_no_automatic_retry_without_client_identity(profile, settings, status_case, identities):
    args, *_ = profile
    context, source, _ = status_case
    config, ca, calls = _server_args(profile, settings, status_case)
    access, *_ = identities
    client_source, client_calls = source()
    with _running(config | {"client_access": access}) as port:
        with pytest.raises(SourceObservationError, match="head_observation_unavailable"):
            op.verify_operational_snapshot(**(args | {
                "port": port, "ca_pem": ca, "epoch_context": context,
                "status_source": client_source,
            }))
        assert not calls and not client_calls


def test_server_without_client_auth_does_not_prove_mutual_tls(
    profile, settings, status_case, identities,
):
    args, receipt, _, _, clock_calls, _ = profile
    context, source, _ = status_case
    config, ca, server_calls = _server_args(profile, settings, status_case)
    _, approved, _, _ = identities
    client_source, client_calls = source()
    # Deliberately use the status-only service: TLS authenticates the server,
    # but the service neither requests nor authorizes a client certificate.
    assert "client_access" not in config
    with _running(config | {"max_observations": 3}) as port:
        assert _request(port, ca, None) == (200, receipt)
        report = op.verify_operational_snapshot(**(args | {
            "port": port, "ca_pem": ca, "epoch_context": context,
            "status_source": client_source, "client_identity": approved,
        }))
    assert report["profile"] == op.MTLS_PROFILE
    assert report["bounded_snapshot_checks_ok"]
    assert report["fresh_active_status_assertions_matched_twice"]
    assert report["server_leaf_pin_matched_twice"]
    assert report["server_leaf_sha256"] == approved.server_leaf_sha256
    assert report["client_certificate_configured"] is True
    assert report["mutual_tls_peer_enforcement_verified"] is False
    assert report["remote_client_access_enforcement_verified"] is False
    assert report["remote_service_status_enforcement_verified"] is False
    assert "configured_client_certificate_used" not in report
    assert report["execution_authority"] is False
    assert len(server_calls) == 3
    assert len(clock_calls) == len(client_calls) == 2
