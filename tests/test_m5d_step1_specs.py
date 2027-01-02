import json

import pytest

from asta.m5d.models import (
    load_m5d_spec_file,
    parse_check,
    validate_m5d_targets,
)


def test_load_caps_rejected():
    with pytest.raises(ValueError):
        parse_check("load", {"id": "l1", "name": "x", "users": 51})
    with pytest.raises(ValueError):
        parse_check("load", {"id": "l1", "name": "x", "rps": 201})
    with pytest.raises(ValueError):
        parse_check("load", {"id": "l1", "name": "x", "duration_seconds": 121})


def test_secret_literal_rejected_and_ref_ok():
    with pytest.raises(ValueError):
        parse_check("authz", {"id": "a1", "name": "x", "password": "hunter2",
                              "personas": [{"name": "anon"}],
                              "resources": [{"target": "/x", "expect": {"anon": "deny"}}]})
    c = parse_check("load", {"id": "l1", "name": "x",
                             "credential_reference": "env:ASTA_TOKEN"})
    assert c.oracle_authoritative


def test_inferred_cannot_pass():
    c = parse_check("load", {"id": "l1", "name": "x", "expected_source": "inferred"})
    assert not c.oracle_authoritative


def test_external_target_rejected():
    manifest = {"checks": [{"id": "l1", "target": "https://api.example.com/"}]}
    with pytest.raises(ValueError, match="sandbox|external"):
        validate_m5d_targets(manifest, kind="load", sidecar_mode=True)
    with pytest.raises(ValueError, match="sidecar"):
        validate_m5d_targets({"checks": []}, kind="authz", sidecar_mode=False)


def test_zap_requires_active_gate():
    with pytest.raises(ValueError, match="active_security"):
        parse_check("zap", {"id": "z1", "name": "x", "kind": "zap"})
    parse_check("zap", {"id": "z1", "name": "x", "kind": "zap",
                        "active_security_approved": True})


def test_spec_file_hash_bound(tmp_path):
    spec = tmp_path / "load.json"
    spec.write_text(json.dumps({"checks": [{"id": "l1", "name": "x", "users": 5}]}))
    payload = load_m5d_spec_file(spec, kind="load", source_root=tmp_path)
    assert payload["files"][0]["sha256"]
    assert payload["checks"][0]["users"] == 5


def test_capabilities_registered():
    from asta.capability import CapabilityRegistry

    reg = CapabilityRegistry()
    for cap in ("db_migration", "authz_matrix", "load_performance",
                "dast_passive", "dast_zap", "iac_config"):
        assert reg.get(cap) is not None, cap
    assert reg.get("load_performance").risk_level == "high"
