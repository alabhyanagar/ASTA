"""M5c step 1: spec models, capability, selection, plan flags/hash."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from asta.capability import CapabilityRegistry
from asta.cases.models import Selection
from asta.cases.selection import validate_selection
from asta.cli import cli
from asta.planner import PlanCheck, PlanProvenance, compute_plan_content_hash
from asta.protocols.models import (
    AsyncCheckSpec,
    ProtocolCheckSpec,
    aggregate_results,
    finalize_check_result,
    load_async_spec_file,
    load_protocol_spec_file,
    merge_spec_payloads,
    validate_spec_targets,
)


def _graphql(**kw):
    base = {"id": "gql-1", "name": "hello", "protocol": "graphql",
            "target": "/graphql", "query": "{ hello }",
            "assertions": [{"path": "data.hello", "equals": "world"}]}
    return ProtocolCheckSpec.model_validate({**base, **kw})


def test_spec_caps_and_validation() -> None:
    assert _graphql().oracle_authoritative
    assert not _graphql(expected_source="inferred").oracle_authoritative
    assert _graphql(expected_source="inferred", expected_confirmed=True).oracle_authoritative
    with pytest.raises(ValueError, match="timeout cap is 30"):
        ProtocolCheckSpec.model_validate({
            "id": "ws-1", "name": "ws", "protocol": "websocket",
            "target": "/ws", "timeout_seconds": 60})
    with pytest.raises(ValueError, match="exactly one"):
        _graphql(assertions=[{"path": "data.x"}])
    with pytest.raises(ValueError, match="literal secret"):
        _graphql(variables={"password": "hunter2"})
    with pytest.raises(ValueError, match="credential"):
        _graphql(credential_reference="not a ref with spaces and $ecret!")
    with pytest.raises(ValueError, match="embed credentials"):
        _graphql(target="https://user:pass@example.com/graphql")
    with pytest.raises(ValueError, match="external brokers are rejected"):
        AsyncCheckSpec.model_validate({
            "id": "a1", "name": "a",
            "trigger": {"kind": "kafka", "topic": "t", "broker_host": "broker.example.com"},
            "outcome": {"kind": "kafka_topic", "topic": "out"}})


def test_inferred_cannot_pass_or_fail() -> None:
    spec = _graphql(expected_source="inferred")
    ok = [{"name": "x", "passed": True}]
    bad = [{"name": "x", "passed": False}]
    assert finalize_check_result(spec, kind="graphql", assertions=ok,
                                 duration_seconds=0)["status"] == "inconclusive"
    assert finalize_check_result(spec, kind="graphql", assertions=bad,
                                 duration_seconds=0)["status"] == "inconclusive"
    confirmed = _graphql(expected_source="inferred", expected_confirmed=True)
    assert finalize_check_result(confirmed, kind="graphql", assertions=ok,
                                 duration_seconds=0)["status"] == "passed"
    agg = aggregate_results([
        finalize_check_result(spec, kind="graphql", assertions=ok, duration_seconds=0)])
    assert agg["raw_outcome"] == "inconclusive"
    assert agg["tests_executed"] == 0


def test_spec_file_loading_hash_bound(tmp_path: Path) -> None:
    (tmp_path / "proto.json").write_text(json.dumps({"checks": [
        {"id": "g1", "name": "g", "protocol": "graphql", "target": "/graphql",
         "query": "{ hello }"}]}))
    payload = load_protocol_spec_file(Path("proto.json"), source_root=tmp_path)
    assert payload["file"] == "proto.json" and len(payload["sha256"]) == 64
    merged = merge_spec_payloads([payload], kind="protocol")
    assert merged["checks"][0]["id"] == "g1"
    with pytest.raises(ValueError, match="inside the project"):
        load_protocol_spec_file(Path("../outside.json"), source_root=tmp_path)
    (tmp_path / "async.yaml").write_text(
        "checks:\n  - id: a1\n    name: job\n    trigger: {kind: http, target: /jobs}\n"
        "    outcome: {kind: redis_key, key: 'job:1'}\n")
    async_payload = load_async_spec_file(Path("async.yaml"), source_root=tmp_path)
    assert async_payload["checks"][0]["outcome"]["kind"] == "redis_key"


def test_target_allowlist_and_sidecar_rejection() -> None:
    payload = {"checks": [{"id": "g1", "target": "https://api.example.com/graphql"}]}
    validate_spec_targets(payload, kind="protocol",
                          allowed_targets=["https://api.example.com"], sidecar_mode=False)
    with pytest.raises(ValueError, match="not in the approved"):
        validate_spec_targets(payload, kind="protocol",
                              allowed_targets=["https://other.example.com"],
                              sidecar_mode=False)
    with pytest.raises(ValueError, match="external"):
        validate_spec_targets(payload, kind="protocol",
                              allowed_targets=["http://sidecar:8000"], sidecar_mode=True)
    prod = {"checks": [{"id": "g1", "target": "https://api.prod.example.com/graphql"}]}
    with pytest.raises(ValueError, match="production"):
        validate_spec_targets(prod, kind="protocol",
                              allowed_targets=["https://api.prod.example.com"],
                              sidecar_mode=False)


def test_capabilities_and_selection() -> None:
    registry = CapabilityRegistry()
    for cap_id in ("graphql_api", "websocket_api", "soap_api", "grpc_api", "async_worker"):
        assert registry.get(cap_id) is not None, cap_id
    validate_selection(Selection(types=["api"], techniques=["protocol"]))
    validate_selection(Selection(types=["integration"], techniques=["async"]))
    with pytest.raises(ValueError, match="protocol.*cannot design"):
        validate_selection(Selection(types=["unit"], techniques=["protocol"]))
    with pytest.raises(ValueError, match="async.*cannot design"):
        validate_selection(Selection(types=["api"], techniques=["async"]))


def test_plan_hash_covers_specs() -> None:
    check = PlanCheck(key="k", title="t", description="d",
                      capability_id="graphql_api", test_type="api")
    base = PlanProvenance(generated_at="2027-01-01T00:00:00Z", scope_types=["api"])
    h0 = compute_plan_content_hash([check], base)
    with_spec = PlanProvenance(
        generated_at="2027-01-01T00:00:00Z", scope_types=["api"],
        protocol={"checks": [{"id": "g1", "timeout_seconds": 30,
                              "credential_reference": "env:TOKEN"}]})
    h1 = compute_plan_content_hash([check], with_spec)
    changed = PlanProvenance(
        generated_at="2027-01-01T00:00:00Z", scope_types=["api"],
        protocol={"checks": [{"id": "g1", "timeout_seconds": 31,
                              "credential_reference": "env:TOKEN"}]})
    assert h0 != h1
    assert h1 != compute_plan_content_hash([check], changed)


def test_plan_cli_protocol_spec(tmp_path: Path, monkeypatch) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    (project / "pyproject.toml").write_text(
        '[project]\nname = "proj"\nversion = "0.1.0"\n')
    (project / "app.py").write_text("def hello():\n    return 'world'\n")
    (project / "proto.json").write_text(json.dumps({"checks": [
        {"id": "g1", "name": "gql hello", "protocol": "graphql",
         "target": "/graphql", "query": "{ hello }",
         "assertions": [{"path": "data.hello", "equals": "world"}]}]}))
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    result = runner.invoke(cli, ["project", "add", str(project), "--confirm-ownership"])
    assert result.exit_code == 0, result.output
    result = runner.invoke(cli, [
        "plan", str(project), "--types", "api",
        "--protocol-check", "proto.json",
        "--sidecar", "--start-cmd", "python app.py", "--sidecar-port", "8000",
        "--json",
    ])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output[result.output.index("{"):]).get("data") or {}
    assert data["protocol_checks"] == ["g1"]
    assert "graphql_api" in data["included_checks"]
    # External target in sidecar mode is rejected at plan time.
    (project / "bad.json").write_text(json.dumps({"checks": [
        {"id": "g2", "name": "bad", "protocol": "graphql",
         "target": "https://api.example.com/graphql", "query": "{ hello }"}]}))
    result = runner.invoke(cli, [
        "plan", str(project), "--types", "api",
        "--protocol-check", "bad.json",
        "--sidecar", "--start-cmd", "python app.py", "--sidecar-port", "8000",
    ])
    assert result.exit_code != 0
    assert "external" in result.output
