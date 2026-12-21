"""Actual public objects and real certificate staging; no remote proof."""
from dataclasses import replace
from hashlib import sha256

import pytest

from scripts.validation import trustlog_cross_host_preflight_v1 as preflight
from scripts.validation import trustlog_measured_public_config_v1 as binding
from veritas_os.tests.test_trustlog_cross_host_preflight import plan  # noqa: F401
from veritas_os.tests.test_authenticated_revocation_enforcement import status_case  # noqa: F401
from veritas_os.tests.test_epoch_bound_operational_snapshot import epoch_case  # noqa: F401
from veritas_os.tests.test_operational_snapshot_verification import profile  # noqa: F401
from veritas_os.tests.test_custody_head_https_service import settings  # noqa: F401
from veritas_os.tests.test_custody_mtls_access import identities  # noqa: F401
from veritas_os.tests.test_https_pinned_head_observer import case as https_case, tls_material  # noqa: F401
from veritas_os.tests.test_signed_clock_observation import sample  # noqa: F401


def digest(raw):
    return sha256(raw).hexdigest()


@pytest.fixture
def config(plan, profile, settings, status_case, identities):
    args, *_ = profile
    server, ca, _ = settings
    context, source, _ = status_case
    access, approved, _, _ = identities
    status, _ = source()
    common = {"epoch_context": context, "status_source": status,
              "trusted_witness_key": args["trusted_witness_key"]}
    verifier = args | common | {"ca_pem": ca, "client_identity": approved}
    custody = server | common | {"client_access": access}
    scope = args["custody_scope"]
    pin = args["expected_pin"]
    anchor = context.anchor
    plan.update(deployment_id=scope.deployment_id, ledger_id=scope.ledger_id,
                sequence=pin.sequence, epoch=anchor.expected_epoch)
    plan["key_sha256"] = {name: digest(key) for name, key in (
        ("root", anchor.root_public_key), ("custody", scope.public_key),
        ("witness", args["trusted_witness_key"]), ("clock", args["clock_policy"].public_key),
        ("status", status.policy.public_key))}
    plan["pins"] = {
        "receipt_sha256": pin.receipt_sha256, "transition_sha256": pin.transition_sha256,
        "genesis_sha256": anchor.genesis_sha256, "epoch_sha256": anchor.expected_sha256,
        "clock_policy_sha256": args["clock_policy"].identity(),
        "status_policy_sha256": status.policy.identity(),
        "server_leaf_sha256": approved.server_leaf_sha256,
        "client_leaf_sha256": access.allowed_client_sha256[0],
        "server_ca_sha256": digest(ca.encode("ascii")),
        "client_ca_sha256": digest(access.client_ca_pem.encode("ascii")),
    }
    raw = preflight.canonical_plan(plan)
    return raw, digest(raw), {"verifier": verifier, "custody": custody}


@pytest.mark.parametrize("role", ["verifier", "custody"])
def test_real_bound_tls_copy(config, role):
    raw, pin, configs = config
    args = configs[role]
    with binding.bound_configuration(raw, pin, role, args) as bound:
        if role == "verifier":
            old, new = args["client_identity"], bound["client_identity"]
            original = (old.cert_path, old.key_path)
            copies = (new.cert_path, new.key_path)
        else:
            original = (args["cert_path"], args["tls_key_path"])
            copies = (bound["cert_path"], bound["tls_key_path"])
        assert all(a != b and a.read_bytes() == b.read_bytes()
                   for a, b in zip(original, copies))
        assert all(p.stat().st_mode & 0o777 == 0o600 for p in copies)
    assert all(not p.exists() for p in copies)


@pytest.mark.parametrize("field", ["root", "custody", "witness", "clock", "status",
                                    "sequence", "receipt_sha256", "transition_sha256",
                                    "genesis_sha256", "epoch_sha256", "clock_policy_sha256",
                                    "status_policy_sha256", "server_leaf_sha256",
                                    "server_ca_sha256", "hostname"])
def test_actual_configuration_substitution(config, field):
    raw, pin, configs = config
    args = dict(configs["verifier"])
    context = args["epoch_context"]
    anchor = context.anchor
    if field == "root":
        args["epoch_context"] = replace(context, anchor=replace(anchor, root_public_key=b"x"*32))
    elif field == "custody":
        args["custody_scope"] = replace(args["custody_scope"], public_key=b"x"*32)
    elif field == "witness":
        args["trusted_witness_key"] = b"x"*32
    elif field == "clock":
        args["clock_policy"] = replace(args["clock_policy"], public_key=b"x"*32)
    elif field == "status":
        source = args["status_source"]
        args["status_source"] = replace(source, policy=replace(source.policy, public_key=b"x"*32))
    elif field == "sequence":
        args["expected_pin"] = replace(args["expected_pin"], sequence=3)
    elif field in ("receipt_sha256", "transition_sha256"):
        args["expected_pin"] = replace(args["expected_pin"], **{field: "f"*64})
    elif field in ("genesis_sha256", "epoch_sha256"):
        attr = "genesis_sha256" if field == "genesis_sha256" else "expected_sha256"
        args["epoch_context"] = replace(context, anchor=replace(anchor, **{attr: "f"*64}))
    elif field == "clock_policy_sha256":
        args["clock_policy"] = replace(args["clock_policy"], provider_id="changed")
    elif field == "status_policy_sha256":
        source = args["status_source"]
        args["status_source"] = replace(source, policy=replace(source.policy, provider_id="changed"))
    elif field == "server_leaf_sha256":
        args["client_identity"] = replace(args["client_identity"], server_leaf_sha256="f"*64)
    elif field == "server_ca_sha256":
        args["ca_pem"] += "\n"
    else:
        args["hostname"] = "other.invalid"
    with pytest.raises(preflight.PlanError, match="public_config_mismatch:" + field):
        binding.require_configuration(raw, pin, "verifier", args)


@pytest.mark.parametrize("field", ["client_leaf_sha256", "client_ca_sha256"])
def test_custody_access_substitution(config, field):
    raw, pin, configs = config
    args = dict(configs["custody"])
    access = args["client_access"]
    args["client_access"] = (replace(access, allowed_client_sha256=("f"*64,))
                             if field == "client_leaf_sha256"
                             else replace(access, client_ca_pem=access.client_ca_pem + "\n"))
    with pytest.raises(preflight.PlanError, match="public_config_mismatch:" + field):
        binding.require_configuration(raw, pin, "custody", args)


@pytest.mark.parametrize("role", ["verifier", "custody"])
def test_wrong_local_certificate_refused(config, identities, role):
    raw, pin, configs = config
    args = dict(configs[role])
    _, _, unlisted, _ = identities
    if role == "verifier":
        args["client_identity"] = replace(args["client_identity"], cert_path=unlisted.cert_path)
        field = "client_leaf_sha256"
    else:
        args["cert_path"] = unlisted.cert_path
        field = "server_leaf_sha256"
    with pytest.raises(preflight.PlanError, match="public_config_mismatch:" + field):
        with binding.bound_configuration(raw, pin, role, args):
            pytest.fail("wrong leaf admitted")


@pytest.mark.parametrize("role", ["verifier", "custody"])
def test_wrong_key_refused(config, identities, role):
    raw, pin, configs = config
    args = dict(configs[role])
    _, _, unlisted, _ = identities
    if role == "verifier":
        args["client_identity"] = replace(args["client_identity"], key_path=unlisted.key_path)
    else:
        args["tls_key_path"] = unlisted.key_path
    with pytest.raises(preflight.PlanError, match="public_config_tls_unavailable"):
        with binding.bound_configuration(raw, pin, role, args):
            pytest.fail("wrong key admitted")


@pytest.mark.parametrize("fault", ["mode", "replacement", "mutation", "exception"])
def test_staged_tls_rechecked(config, fault):
    raw, pin, configs = config
    with pytest.raises(preflight.PlanError, match="tls_identity_copy_permissions_invalid|public_config_tls_staged_changed"):
        with binding.bound_configuration(raw, pin, "custody", configs["custody"]) as args:
            path = args["cert_path"]
            if fault == "mode":
                path.chmod(0o644)
            elif fault == "replacement":
                other = path.with_name("replacement")
                other.write_bytes(path.read_bytes())
                other.chmod(0o600)
                other.replace(path)
            else:
                path.write_bytes(b"changed")
                if fault == "exception":
                    raise RuntimeError("controlled failure")
    assert not path.exists()


def test_cleanup_refusal(config, monkeypatch):
    raw, pin, configs = config
    retained = []
    class FailedCleanup(binding.TemporaryDirectory):
        def __exit__(self, *exc):
            retained.append(self)
    monkeypatch.setattr(binding, "TemporaryDirectory", FailedCleanup)
    try:
        with pytest.raises(preflight.PlanError, match="public_config_cleanup_incomplete"):
            with binding.bound_configuration(raw, pin, "custody", configs["custody"]):
                pass
        assert len(retained) == 1
    finally:
        for directory in retained:
            directory.cleanup()


@pytest.mark.parametrize("field", ["deployment_id", "ledger_id", "epoch"])
def test_scope_and_epoch_substitution(config, field):
    raw, pin, configs = config
    args = dict(configs["custody"])
    if field == "epoch":
        context = args["epoch_context"]
        args["epoch_context"] = replace(context, anchor=replace(context.anchor, expected_epoch=2))
    else:
        args["scope"] = replace(args["scope"], **{field: "changed"})
    with pytest.raises(preflight.PlanError, match="public_config_mismatch:" + field):
        binding.require_configuration(raw, pin, "custody", args)


@pytest.mark.parametrize("fault", ["multiple", "invalid", "trailing", "invalid_der"])
def test_invalid_leaf_refused(config, fault):
    _, _, configs = config
    raw = configs["custody"]["cert_path"].read_bytes()
    if fault == "multiple":
        raw += raw
    elif fault == "invalid":
        raw = b"not a certificate"
    elif fault == "trailing":
        raw += b"unexpected"
    else:
        raw = b"-----BEGIN CERTIFICATE-----\nYWJj\n-----END CERTIFICATE-----\n"
    with pytest.raises(preflight.PlanError, match="public_config_certificate_invalid"):
        binding._leaf(raw)
