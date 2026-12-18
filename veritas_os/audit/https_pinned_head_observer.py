"""Opt-in HTTPS acquisition of the exact independently pinned TrustLog head.

The transport is read-only. It neither discovers nor advances trust pins,
authenticates a UTC provider, or changes the live verifier.
"""
from __future__ import annotations

import http.client
import re
import ssl
import time
from collections.abc import Callable
from dataclasses import dataclass

from veritas_os.audit.custody_tls_access import CustodyClientIdentity
from veritas_os.audit.freshness_bound_snapshot import (
    MAX_RECEIPT_BYTES,
    _digest,
    _identifier,
    _number,
    _require_current,
    _verify_head,
)
from veritas_os.audit.observed_ledger_linkage import HeadObservation

HEAD_PATH = "/v1/trustlog/snapshot-head/latest"
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


class HttpsHeadError(ValueError):
    """No authenticated pinned-head observation can be returned."""


@dataclass(frozen=True)
class HttpsPinnedHeadObserver:
    """Deployment-controlled adapter for the composed snapshot verifier.

    All fields, including the CA and clock callback, are trusted operator
    configuration. Never derive them from ledger rows, HTTP input or a
    receipt. Exact head/sequence pins are mandatory and never advanced.
    """

    hostname: str
    port: int
    ca_pem: str
    trusted_custody_key: bytes
    expected_head_sha256: str
    expected_sequence: int
    deployment_id: str
    ledger_id: str
    observe_utc_interval: Callable[[], tuple[int, int]]
    max_snapshot_age_seconds: int
    max_clock_uncertainty_seconds: int
    timeout_seconds: float = 5.0
    client_identity: CustodyClientIdentity | None = None

    def _validate(self) -> None:
        if (
            type(self.hostname) is not str or not 0 < len(self.hostname) <= 253
            or any(not _LABEL.fullmatch(label) for label in self.hostname.split("."))
            or not _number(self.port, 1, 65535)
            or type(self.ca_pem) is not str or not 0 < len(self.ca_pem) <= 65536
            or type(self.trusted_custody_key) is not bytes
            or len(self.trusted_custody_key) != 32
            or not _digest(self.expected_head_sha256)
            or not _number(self.expected_sequence, 1)
            or not _identifier(self.deployment_id) or not _identifier(self.ledger_id)
            or not callable(self.observe_utc_interval)
            or not _number(self.max_snapshot_age_seconds, 1)
            or not _number(self.max_clock_uncertainty_seconds)
            or type(self.timeout_seconds) not in (int, float)
            or not 0.1 <= self.timeout_seconds <= 10
            or (self.client_identity is not None
                and type(self.client_identity) is not CustodyClientIdentity)
        ):
            raise HttpsHeadError("independent_https_configuration_required")

    def _fetch(self) -> bytes:
        # Explicit CA only, no ambient root fallback or environment proxy.
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.hostname_checks_common_name = False
        context.load_verify_locations(cadata=self.ca_pem)
        if self.client_identity is not None:
            self.client_identity.configure(context)
        connection = http.client.HTTPSConnection(
            self.hostname, self.port, context=context, timeout=self.timeout_seconds,
        )
        try:
            if self.client_identity is not None:
                connection.connect()
                self.client_identity.require_server(connection.sock)
            connection.request(
                "GET", HEAD_PATH,
                headers={
                    "Accept": "application/json", "Connection": "close",
                    "Cache-Control": "no-cache, no-store",
                },
            )
            with connection.getresponse() as response:
                if response.status != 200:
                    raise HttpsHeadError("head_http_not_ok")
                if response.getheader("Content-Type", "").strip().lower() != "application/json":
                    raise HttpsHeadError("head_content_type")
                if response.getheader("Content-Encoding") is not None:
                    raise HttpsHeadError("head_encoding_unsupported")
                if response.getheader("Transfer-Encoding") is not None:
                    raise HttpsHeadError("head_transfer_unsupported")
                lengths = response.headers.get_all("Content-Length") or []
                if (
                    len(lengths) != 1 or not re.fullmatch(r"[1-9][0-9]{0,4}", lengths[0])
                    or int(lengths[0]) > MAX_RECEIPT_BYTES
                ):
                    raise HttpsHeadError("head_size_invalid")
                size = int(lengths[0])
                raw = response.read(size)
                if len(raw) != size:
                    raise HttpsHeadError("head_body_incomplete")
                return raw
        finally:
            connection.close()

    def __call__(self) -> HeadObservation:
        self._validate()
        started = time.monotonic()
        try:
            receipt = self._fetch()
        except (OSError, ValueError, http.client.HTTPException) as exc:
            if isinstance(exc, HttpsHeadError):
                raise
            raise HttpsHeadError("head_transport_unavailable") from None

        payload = _verify_head(
            receipt, trusted_public_key=self.trusted_custody_key,
            expected_head_sha256=self.expected_head_sha256,
            expected_sequence=self.expected_sequence,
            deployment_id=self.deployment_id, ledger_id=self.ledger_id,
        )
        # Obtain time only from independently supplied policy, after receipt
        # authentication; never trust a server Date header or a local fallback.
        try:
            interval = self.observe_utc_interval()
        except Exception:  # noqa: BLE001 -- no fallback on observer failure
            raise HttpsHeadError("clock_observation_unavailable") from None
        if type(interval) is not tuple or len(interval) != 2:
            raise HttpsHeadError("clock_observation_invalid")
        _require_current(
            payload, earliest_utc=interval[0], latest_utc=interval[1],
            max_snapshot_age_seconds=self.max_snapshot_age_seconds,
            max_clock_uncertainty_seconds=self.max_clock_uncertainty_seconds,
        )
        # Socket timeouts are per operation; this additional elapsed check
        # refuses late results, but is not a hard DNS/callback deadline.
        elapsed = time.monotonic() - started
        if not 0 <= elapsed <= self.timeout_seconds:
            raise HttpsHeadError("head_observation_elapsed_exceeded")
        return HeadObservation(
            receipt, self.expected_head_sha256, self.expected_sequence,
            interval[0], interval[1],
        )
