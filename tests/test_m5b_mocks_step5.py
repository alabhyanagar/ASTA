"""M5b step 5: mock stub model/storage/generation + CLI review/approve."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from asta.cli import cli
from asta.context_extractor import RouteContract, SchemaContract
from asta.mocks.generation import (
    load_openapi,
    merge_generated,
    schema_example,
    stubs_from_index,
    stubs_from_openapi,
)
from asta.mocks.models import MockStub, env_var_for_service, path_matches
from asta.mocks.storage import load_mocks, save_mocks
from asta.understand.models import CodeIndex, IndexedFile


def _index() -> CodeIndex:
    return CodeIndex(project_id="p1", files=[IndexedFile(
        path="backend/app.py", language="python",
        routes=[
            RouteContract(method="GET", path="/health", handler="health",
                          framework="fastapi", source_file="backend/app.py"),
            RouteContract(method="POST", path="/calculate", handler="calc",
                          framework="fastapi", source_file="backend/app.py",
                          response_schema="CalcResult"),
            RouteContract(method="GET", path="/items/<int:item_id>",
                          handler="item", framework="flask",
                          source_file="backend/app.py"),
        ],
        schemas=[SchemaContract(
            name="CalcResult", kind="pydantic", source_file="backend/app.py",
            fields=[{"name": "result", "type": "float"},
                    {"name": "api_key", "type": "str"}],
        )],
    )])


def test_generation_from_g1_routes_deterministic_inferred_redacted() -> None:
    payloads = stubs_from_index(_index(), service="payments")
    assert [(p["method"], p["path_pattern"]) for p in payloads] == [
        ("GET", "/health"), ("GET", "/items/{item_id}"), ("POST", "/calculate"),
    ]
    assert payloads == stubs_from_index(_index(), service="payments")
    bundle = merge_generated(None, payloads, project_id="p1")
    assert [s.id for s in bundle.stubs] == ["MOCK-001", "MOCK-002", "MOCK-003"]
    assert all(s.status == "proposed" and s.inferred for s in bundle.stubs)
    calc = bundle.stubs[-1]
    assert calc.response_status == 201
    assert calc.response_body["result"] == 1.0
    # Secret-shaped field is redacted before storage, and flagged.
    assert calc.response_body["api_key"] == "[REDACTED]"
    assert calc.redactions
    assert env_var_for_service("payments-api") == "ASTA_MOCK_PAYMENTS_API_URL"


def test_external_or_production_paths_rejected() -> None:
    for bad in ("https://api.example.com/pay", "//evil.example.com/x",
                "relative", "/ok?token=1", "/../etc"):
        with pytest.raises(ValueError):
            MockStub(id="MOCK-001", name="x", path_pattern=bad)
    with pytest.raises(ValueError):
        MockStub(id="MOCK-001", name="x", path_pattern="/ok", method="FETCH")
    assert path_matches("/items/{id}", "/items/42")
    assert not path_matches("/items/{id}", "/items/42/extra")
    assert path_matches("/files/*", "/files/a/b")


def test_openapi_generation_examples_and_schema_shapes(tmp_path: Path) -> None:
    spec = {
        "openapi": "3.0.0",
        "paths": {
            "/charge": {"post": {
                "operationId": "chargeCard",
                "responses": {"201": {"content": {"application/json": {
                    "schema": {"$ref": "#/components/schemas/Charge"}}}}},
            }},
            "/ping": {"get": {"responses": {"200": {"content": {
                "application/json": {"example": {"pong": True}}}}}}},
        },
        "components": {"schemas": {"Charge": {
            "type": "object",
            "properties": {"id": {"type": "string", "format": "uuid"},
                           "amount": {"type": "number"}},
        }}},
    }
    (tmp_path / "openapi.json").write_text(json.dumps(spec))
    loaded = load_openapi(tmp_path, "openapi.json")
    payloads = stubs_from_openapi(loaded, service="default")
    by_path = {p["path_pattern"]: p for p in payloads}
    assert by_path["/ping"]["response_body"] == {"pong": True}
    assert by_path["/ping"]["inferred"] is False
    assert by_path["/charge"]["response_status"] == 201
    assert by_path["/charge"]["inferred"] is True
    assert by_path["/charge"]["response_body"]["amount"] == 1.0
    assert schema_example({"type": "array", "items": {"type": "integer"}}, {}) == [1]
    with pytest.raises(ValueError, match="inside the project"):
        load_openapi(tmp_path, "../outside.json")
    bad = dict(spec, paths={"/x": {"get": {"responses": {
        "200": {"content": {"application/json": {
            "schema": {"$ref": "https://evil.example.com/x.json"}}}}}}}})
    (tmp_path / "bad.json").write_text(json.dumps(bad))
    with pytest.raises(ValueError, match="Remote"):
        load_openapi(tmp_path, "bad.json")


def test_regeneration_preserves_user_decisions_and_storage(tmp_path: Path) -> None:
    bundle = merge_generated(
        None, stubs_from_index(_index(), service="default"), project_id="p1")
    bundle.stubs[0].status = "approved"
    bundle.stubs[1].status = "rejected"
    again = merge_generated(
        bundle, stubs_from_index(_index(), service="default"), project_id="p1")
    assert len(again.stubs) == 3
    assert again.stubs[0].status == "approved"
    assert again.stubs[1].status == "rejected"
    assert "0 new proposed" in (again.notice or "")
    save_mocks(tmp_path, "p1", again)
    loaded = load_mocks(tmp_path, "p1")
    assert loaded is not None and loaded.approved()[0].id == "MOCK-001"
    assert (tmp_path / ".asta/projects/p1/mocks/mocks.json").is_file()
    assert loaded.approved_hash() == again.approved_hash()


def _project(tmp_path: Path, monkeypatch) -> Path:  # type: ignore[no-untyped-def]
    proj = tmp_path / "proj"
    (proj / "backend").mkdir(parents=True)
    (proj / "backend" / "app.py").write_text(
        "from fastapi import FastAPI\napp = FastAPI()\n"
        "@app.get('/health')\ndef health():\n    return {'ok': True}\n"
        "@app.post('/calculate')\ndef calculate():\n    return {'result': 1}\n"
    )
    (proj / "pyproject.toml").write_text("[project]\nname='proj'\nversion='0.1'\n")
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    result = runner.invoke(
        cli, ["project", "add", str(proj), "--confirm-ownership"])
    assert result.exit_code == 0, result.output
    result = runner.invoke(cli, ["understand", str(proj), "--no-ai"])
    assert result.exit_code == 0, result.output
    return proj


def test_mocks_cli_flow(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    proj = _project(tmp_path, monkeypatch)
    runner = CliRunner()
    result = runner.invoke(cli, ["mocks", "generate", str(proj), "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)["data"]
    assert data["count"] >= 2 and data["approved_count"] == 0
    assert all(s["inferred"] for s in data["stubs"])
    assert not (proj / ".asta").exists()

    result = runner.invoke(cli, ["mocks", "list", str(proj)])
    assert result.exit_code == 0 and "MOCK-001" in result.output
    result = runner.invoke(cli, ["mocks", "show", str(proj), "MOCK-001"])
    assert result.exit_code == 0 and '"path_pattern"' in result.output

    result = runner.invoke(
        cli, ["mocks", "edit", str(proj), "MOCK-001",
              "--body-json", '{"ok": true, "token": "sk-live-secret"}'])
    assert result.exit_code == 0, result.output
    assert "sk-live-secret" not in result.output
    result = runner.invoke(cli, ["mocks", "show", str(proj), "MOCK-001", "--json"])
    stub = json.loads(result.output)["data"]["stub"]
    assert stub["status"] == "edited" and stub["inferred"] is False
    assert stub["response_body"]["token"] == "[REDACTED]"

    result = runner.invoke(cli, ["mocks", "approve", str(proj), "--all"])
    assert result.exit_code == 0, result.output
    result = runner.invoke(cli, ["mocks", "reject", str(proj), "MOCK-002"])
    assert result.exit_code == 0
    result = runner.invoke(cli, ["mocks", "approve", str(proj), "MOCK-999"])
    assert result.exit_code == 2 and "not found" in result.output
    result = runner.invoke(cli, ["mocks", "--help"])
    assert result.exit_code == 0 and "generate" in result.output
