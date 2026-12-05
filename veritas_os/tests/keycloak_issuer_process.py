"""Trusted disposable CI issuer. Not a production IPC endpoint.

The parent pins the public key before submitting independent synthetic
governance inputs. Only public verification material crosses the boundary.
"""
import asyncio
from dataclasses import dataclass, fields, replace
from datetime import datetime
import json
import os
from pathlib import Path
import sys

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from psycopg.errors import InsufficientPrivilege
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel

from veritas_os.governance.action_contracts import ActionClassContract
from veritas_os.governance.authority_evidence import (
    ApprovedAuthorityEvidenceVerifier, AuthorityEvidenceSignerPolicy,
    AuthorityEvidenceVerifierPolicy, AuthorityRevocationPolicy,
    AuthorityRevocationVerificationResult,
)
from veritas_os.governance.authority_evidence_signing import TrustedEd25519AuthorityVerifier
from veritas_os.governance.human_approval_receipt import (
    ApprovedHumanApprovalVerifier, HumanApprovalSignerPolicy, HumanApprovalVerifierPolicy,
)
from veritas_os.governance.human_approval_receipt_signing import TrustedEd25519HumanApprovalVerifier
from veritas_os.policy.canonical_promotion_live_adapter_dry_run_authority_evidence_linkage import (
    CanonicalPromotionLiveAdapterDryRunAuthorityEvidenceLinkageReviewPacket,
)
from veritas_os.policy.keycloak_issuance_claim import (
    KeycloakIssuanceClaimError, issue_associated_keycloak_authorization,
)
from veritas_os.policy.keycloak_role_grant_binding import KeycloakLabDeployment, KeycloakRoleGrantTarget
from veritas_os.policy.live_adapter_bind_authorization_contracts import (
    LiveAdapterBindAuthorizationError,
    ApprovedBindAuthorizationVerifier, BindAuthorizationSignerPolicy,
    BindAuthorizationTrustInputs, BindAuthorizationVerifierPolicy,
    RealBindAuthorizationGovernanceInputs,
)
from veritas_os.policy.live_adapter_bind_authorization_signing import TrustedEd25519BindAuthorizationVerifier
from veritas_os.policy.native_bind_authorization import NativeAuthorizationSourceInputs, issue_native_bind_authorization, verify_native_bind_authorization
from veritas_os.policy.native_issuer_trust_anchor import issuer_trust_digest
from veritas_os.policy.keycloak_proposal_association import KeycloakProposalAssociationError
from veritas_os.policy.keycloak_role_grant_binding import build_keycloak_role_grant_binding
from veritas_os.policy.promotion_requirement_final_rechecks import PromotionRequirementFinalRecheckPacket
from veritas_os.policy.promotion_requirement_runtime_risk import PromotionRequirementRuntimeRiskPacket
from veritas_os.storage import db

KEY_ID = "bind-authorization-issuer-key"
MAX_INPUT = 8 * 1024 * 1024
_STAGE = "startup"


def mark(stage):
    global _STAGE
    _STAGE = stage

# Explicit closed type registry. No pickle, dynamic imports or arbitrary class
# resolution. Public key bytes are transported only in approved verifier types.
_TYPES = {
    cls.__name__: cls for cls in (
        ActionClassContract, ApprovedAuthorityEvidenceVerifier,
        AuthorityEvidenceSignerPolicy, AuthorityEvidenceVerifierPolicy,
        AuthorityRevocationPolicy, TrustedEd25519AuthorityVerifier,
        ApprovedHumanApprovalVerifier, HumanApprovalSignerPolicy,
        HumanApprovalVerifierPolicy, TrustedEd25519HumanApprovalVerifier,
        ApprovedBindAuthorizationVerifier, BindAuthorizationSignerPolicy,
        BindAuthorizationTrustInputs, BindAuthorizationVerifierPolicy,
        RealBindAuthorizationGovernanceInputs, TrustedEd25519BindAuthorizationVerifier,
        NativeAuthorizationSourceInputs, PromotionRequirementFinalRecheckPacket,
        PromotionRequirementRuntimeRiskPacket,
        CanonicalPromotionLiveAdapterDryRunAuthorityEvidenceLinkageReviewPacket,
        KeycloakLabDeployment, KeycloakRoleGrantTarget,
    )
}


class FixtureRevocationChecker:
    """Same explicitly synthetic offline fixture used by the parent."""
    def check(self, authority_evidence_id, *, now):
        del authority_evidence_id
        return AuthorityRevocationVerificationResult(
            checked=True, revoked=False, checked_at=now.isoformat(),
            source_identity="bind-authorization-test-revocation",
            source_version="v1", source_hash="a" * 64, reason="not_revoked",
        )


def encode(value):
    if value is None or type(value) in (str, int, bool, float):
        return value
    if type(value) is datetime:
        return {"@": "datetime", "v": value.isoformat()}
    if type(value) is bytes:
        assert len(value) == 32
        return {"@": "public_key", "v": value.hex()}
    if type(value) is list:
        return [encode(item) for item in value]
    if type(value) is tuple:
        return {"@": "tuple", "v": [encode(item) for item in value]}
    if type(value) is dict:
        assert all(type(key) is str for key in value)
        return {"@": "mapping", "v": {key: encode(item) for key, item in value.items()}}
    cls = type(value)
    if cls is FixtureRevocationChecker:
        return {"@": "fixture_revocation", "v": None}
    if _TYPES.get(cls.__name__) is not cls:
        raise ValueError("unsupported public anchor type: " + cls.__name__)
    if isinstance(value, BaseModel):
        return {"@": cls.__name__, "v": value.model_dump(mode="json")}
    return {"@": cls.__name__, "v": {f.name: encode(getattr(value, f.name)) for f in fields(value)}}


def decode(value):
    if value is None or type(value) in (str, int, bool, float):
        return value
    if type(value) is list:
        return [decode(item) for item in value]
    assert type(value) is dict and set(value) == {"@", "v"}
    tag, data = value["@"], value["v"]
    if tag == "datetime":
        return datetime.fromisoformat(data)
    if tag == "public_key":
        result = bytes.fromhex(data)
        assert len(result) == 32
        return result
    if tag == "tuple":
        return tuple(decode(item) for item in data)
    if tag == "mapping":
        return {key: decode(item) for key, item in data.items()}
    if tag == "fixture_revocation":
        assert data is None
        return FixtureRevocationChecker()
    cls = _TYPES[tag]
    if issubclass(cls, BaseModel):
        return cls.model_validate(data)
    return cls(**{key: decode(item) for key, item in data.items()})


def pin_issuer_public_key(trust, public_key):
    assert len(public_key) == 32
    verifier = replace(
        trust.authorization_issuer_signature_verifier,
        trusted_public_keys={KEY_ID: public_key},
    )
    policy = trust.authorization_issuer_verifier_policy
    assert len(policy.approved_verifiers) == 1
    policy = replace(policy, approved_verifiers=[
        replace(policy.approved_verifiers[0], verifier_policy_hash=verifier.policy_hash()),
    ])
    return replace(
        trust, authorization_issuer_signature_verifier=verifier,
        authorization_issuer_verifier_policy=policy,
    )


@dataclass
class LocalSigner:
    private_key: Ed25519PrivateKey
    key_id: str = KEY_ID
    identity: str = "service:bind-authorization-issuer"
    role: str = "bind-authorization-issuer"
    algorithm: str = "Ed25519"
    calls: int = 0

    def sign(self, payload):
        self.calls += 1
        return self.private_key.sign(payload)


DENIALS = {
    "associate": "UPDATE public.bind_keycloak_proposal_associations SET association_digest=association_digest",
    "consume": "INSERT INTO public.bind_authorization_consumptions SELECT * FROM public.bind_authorization_consumptions",
    "reserve": "INSERT INTO public.bind_sandbox_dispatch_order SELECT * FROM public.bind_sandbox_dispatch_order",
    "confirm": "SELECT * FROM public.confirm_keycloak_effect(NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL)",
    "receipt": "SELECT public.archive_keycloak_receipt_bundle(NULL,NULL,NULL,NULL,NULL,NULL)",
}


async def run(payload, signer):
    assert set(payload) == {"password", "event_id", "attempt_id", "deployment",
                            "anchors", "risk", "decision", "begin", "end"}
    mark("decode_anchors")
    anchors = decode(payload["anchors"])
    mark("pin_check")
    trust = anchors["trust_inputs"]
    assert trust.authorization_issuer_signature_verifier.trusted_public_keys == {
        KEY_ID: signer.private_key.public_key().public_bytes_raw(),
    }
    mark("decode_risk")
    risk = decode(payload["risk"])
    begin = datetime.fromisoformat(payload["begin"])
    end = datetime.fromisoformat(payload["end"])
    mark("deployment")
    deployment = decode(payload["deployment"])
    assert deployment.require_proposal_association and deployment.require_issuance_claim
    mark("database_pool")
    async with AsyncConnectionPool(
        conninfo="", kwargs={
            "host": os.environ["PGHOST"], "port": os.environ["PGPORT"],
            "dbname": os.environ["PGDATABASE"], "user": os.environ["PGUSER"],
            "password": payload["password"], "connect_timeout": 5,
        }, min_size=1, max_size=2, open=False,
    ) as pool:
        mark("database_identity")
        async with pool.connection() as conn:
            cursor = await conn.execute(
                "SELECT session_user, current_user, rolsuper, rolcreaterole, "
                "rolcreatedb, rolreplication, rolbypassrls FROM pg_catalog.pg_roles "
                "WHERE rolname=current_user"
            )
            assert await cursor.fetchone() == (
                os.environ["PGUSER"], os.environ["PGUSER"], False, False, False, False, False,
            )

        async def restricted_pool():
            return pool

        original = db.get_pool
        db.get_pool = restricted_pool
        try:
            async def issue(*, config=deployment, selected_trust=trust, selected_signer=signer):
                return await issue_associated_keycloak_authorization(
                    risk, payload["decision"], begin, end,
                    event_id=payload["event_id"],
                    attempt_id=payload["attempt_id"], deployment=config,
                    **{**anchors, "trust_inputs": selected_trust}, authorization_issuer_signer=selected_signer,
                )

            mark("preflight_source")
            from veritas_os.policy.native_bind_authorization import _verified_source, _approved_issuer_binding

            _verified_source(risk, anchors["source_inputs"], anchors["governance_inputs"])
            mark("preflight_issuer")
            _approved_issuer_binding(signer, trust, anchors["governance_inputs"].verification_now)
            mark("trust_negative")
            assert deployment.issuer_trust_pin == issuer_trust_digest(trust)
            alternate = LocalSigner(Ed25519PrivateKey.generate())
            alternate_trust = pin_issuer_public_key(
                trust, alternate.private_key.public_key().public_bytes_raw(),
            )
            alternate_pin = issuer_trust_digest(alternate_trust)
            assert alternate_pin != deployment.issuer_trust_pin
            wrong_pin = "0" * 64 if deployment.issuer_trust_pin != "0" * 64 else "1" * 64
            binding = build_keycloak_role_grant_binding(
                target=deployment.target, event_id=payload["event_id"],
                attempt_id=payload["attempt_id"], deployment_policy_digest=deployment.digest(),
            )
            variants = (
                ("alternate_key_and_policy", deployment, alternate_trust, alternate,
                 LiveAdapterBindAuthorizationError, "ETR_ISSUER_PIN_MISMATCH"),
                ("pin_changed", replace(deployment, issuer_trust_pin=wrong_pin), trust, signer,
                 LiveAdapterBindAuthorizationError, "ETR_ISSUER_PIN_MISMATCH"),
                ("pin_removed", replace(deployment, issuer_trust_pin=None), trust, signer,
                 KeycloakProposalAssociationError, "KPA_ASSOCIATION_MISMATCH"),
                ("pin_and_trust_replaced", replace(deployment, issuer_trust_pin=alternate_pin),
                 alternate_trust, alternate, KeycloakProposalAssociationError, "KPA_ASSOCIATION_MISMATCH"),
            )
            trust_denials = {}
            for label, config, selected_trust, selected_signer, error, code in variants:
                try:
                    await issue(config=config, selected_trust=selected_trust, selected_signer=selected_signer)
                except error as exc:
                    assert str(exc) == code
                else:
                    raise RuntimeError("issuer trust substitution accepted")
                assert signer.calls == alternate.calls == 0
                async with pool.connection() as conn:
                    cursor = await conn.execute(
                        "SELECT count(*) FROM public.bind_keycloak_issuance_claims WHERE business_event_key = %s",
                        (binding.business_event_key,),
                    )
                    assert await cursor.fetchone() == (0,)
                trust_denials[label] = code
            # Native signing alone is not a durable Keycloak issuance.
            alternate_artifact = issue_native_bind_authorization(
                risk, payload["decision"], begin, end,
                **{**anchors, "trust_inputs": alternate_trust},
                authorization_issuer_signer=alternate,
            )
            assert alternate.calls == 1 and signer.calls == 0
            assert verify_native_bind_authorization(
                alternate_artifact, **{**anchors, "trust_inputs": alternate_trust},
            ) == alternate_artifact
            print(json.dumps({
                "issuer_trust_denials": trust_denials, "governed_sign_calls": signer.calls,
                "alternate_artifact": alternate_artifact.model_dump(mode="json"),
                "alternate_public_key": alternate.private_key.public_key().public_bytes_raw().hex(),
            }), flush=True)
            assert await asyncio.wait_for(asyncio.to_thread(sys.stdin.readline, 16), 30) == "continue\n"

            mark("issue")
            artifact = await issue()
            assert signer.calls == 1
            mark("duplicate")
            try:
                await issue()
            except KeycloakIssuanceClaimError as exc:
                assert str(exc) == "KIC_CLAIM_REJECTED"
            else:
                raise RuntimeError("duplicate issue unexpectedly succeeded")
            assert signer.calls == 1
            denials = []
            for label, statement in DENIALS.items():
                mark("denial_" + label)
                try:
                    async with pool.connection() as conn:
                        await conn.execute(statement)
                except InsufficientPrivilege as exc:
                    assert exc.sqlstate == "42501"
                    denials.append(label)
                else:
                    raise RuntimeError("issuer privilege probe unexpectedly succeeded")
        finally:
            db.get_pool = original
    mark("report")
    return {
        "artifact": artifact.model_dump(mode="json"),
        "issuer_trust_denials": trust_denials,
        "sign_calls": signer.calls, "duplicate_rejected": True, "denials": denials,
        "pid_namespace": os.readlink("/proc/self/ns/pid"),
        "mount_namespace": os.readlink("/proc/self/ns/mnt"),
        "network_namespace": os.readlink("/proc/self/ns/net"),
    }


def main():
    try:
        assert os.getuid() == os.getgid() == 65534
        assert not Path("/var/run/docker.sock").exists()
        assert not Path("/run/writer-token").exists()
        assert not Path("/run/read-tokens").exists()
        for name in ("PGPASSWORD", "VERITAS_DATABASE_URL", "KC_BOOTSTRAP_ADMIN_PASSWORD",
                     "KEYCLOAK_WRITER_TOKEN", "KEYCLOAK_READER_TOKEN", "ISSUER_SIGNING_KEY"):
            assert name not in os.environ
        status = dict(
            line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines()
            if ":" in line
        )
        assert int(status["CapEff"].strip(), 16) == 0
        assert status["NoNewPrivs"].strip() == "1"
        print(json.dumps({"ready": "issuer"}), flush=True)
        assert sys.stdin.readline(16) == "begin\n"
        signer = LocalSigner(Ed25519PrivateKey.generate())
        print(json.dumps({"public_key": signer.private_key.public_key().public_bytes_raw().hex()}), flush=True)
        mark("stdin")
        raw = sys.stdin.readline(MAX_INPUT + 1)
        assert 0 < len(raw) <= MAX_INPUT and raw.endswith("\n")
        print(json.dumps(asyncio.run(run(json.loads(raw), signer))), flush=True)
        assert sys.stdin.readline(16) == "finish\n"
        print(json.dumps({"finished": "issuer"}), flush=True)
    except Exception as exc:
        # Only fixed stage labels, exception class and source line numbers.
        # Never emit exception messages, locals, payload or connection strings.
        frames = []
        tb = exc.__traceback__
        while tb is not None:
            frames.append({
                "file": Path(tb.tb_frame.f_code.co_filename).name,
                "line": tb.tb_lineno,
            })
            tb = tb.tb_next
        # Only exact, source-defined error identifiers may cross the boundary.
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
        code = str(exc) if type(exc).__module__.startswith("veritas_os.") else ""
        print(json.dumps({
            "code": code if code in allowed_codes else "UNCLASSIFIED",
            "error": "isolated_issuer_failed",
            "stage": _STAGE,
            "exception_type": type(exc).__name__,
            "frames": frames,
        }), flush=True)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
