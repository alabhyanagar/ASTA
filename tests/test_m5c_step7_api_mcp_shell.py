"""M5c step 7: API + MCP + shell protocol/async (read-only results)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from fastapi.testclient import TestClient

from asta.api.app import create_app
from asta.api.config import ApiSettings
from asta.mcp_server import AstaMCPService, create_mcp_server
from asta.models import project_add_command
from asta.protocols.reporting import build_protocol_async_summary
from asta.ui.shell import SLASH_COMMANDS


def _setup(tmp_path: Path):  # type: ignore[no-untyped-def]
    ws = tmp_path / "ws"
    ws.mkdir()
    proj = tmp_path / "proj"
    (proj / "backend").mkdir(parents=True)
    (proj / "specs").mkdir()
    (proj / "backend" / "app.py").write_text(
        "from fastapi import FastAPI\napp = FastAPI()\n"
        "@app.websocket('/ws/echo')\nasync def ws_echo(ws):\n"
        "    await ws.accept()\n"
        "@app.post('/graphql')\ndef graphql():\n    return {}\n")
    (proj / "specs" / "protocol.json").write_text(json.dumps({"checks": [{
        "id": "g1", "protocol": "graphql", "name": "hello",
        "query": "{ hello }",
        "assertions": [{"path": "data.hello", "equals": "world"}],
    }]}))
    (proj / "specs" / "async.json").write_text(json.dumps({"checks": [{
        "id": "a1", "name": "job",
        "trigger": {"kind": "http", "target": "/jobs", "method": "POST"},
        "outcome": {"kind": "redis_key", "key": "job:1", "equals": "done"},
        "timeout_seconds": 10,
    }]}))
    (proj / "pyproject.toml").write_text(
        "[project]\nname='proj'\nversion='0.1'\n")
    project = project_add_command(
        str(proj), workspace_path=ws, confirm_ownership=True)
    from asta.understand.service import understand_project

    understand_project(ws, project)
    summary = build_protocol_async_summary(
        [{"id": "g1", "name": "hello", "kind": "graphql", "status": "passed",
          "assertions": [], "evidence": {}}],
        [{"id": "a1", "name": "job", "kind": "async", "status": "passed",
          "assertions": [], "evidence": {},
          "polling": {"attempts": 3, "elapsed_seconds": 1.0,
                      "timeout_seconds": 10, "poll_interval_ms": 500,
                      "last_observed": "done", "last_error": None}}],
    )
    runs_dir = ws / ".asta" / "projects" / project.id / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    (runs_dir / "run_1.json").write_text(json.dumps({
        "run_id": "run_m5c_001", "project_id": project.id,
        "project_name": project.name, "status": "completed",
        "protocol_async": summary,
    }))
    app = create_app(ws, settings=ApiSettings(
        workspace_path=ws, jwt_secret='test-secret-1234567890-abcdefghij',
        bootstrap_token='m5c-boot-token-1234'))
    client = TestClient(app)
    tok = client.post("/api/v1/auth/token",
                      json={"bootstrap_token": "m5c-boot-token-1234"}).json()
    headers = {"Authorization": f"Bearer {tok['access_token']}"}
    return client, app, ws, project, headers


def _read_headers(app, project_id: str) -> dict[str, str]:  # type: ignore[no-untyped-def]
    token, _ttl = app.state.token_manager.mint_access_token(
        subject="reader", projects=[project_id], scopes=["read"])
    return {"Authorization": f"Bearer {token}"}


def test_api_protocol_async_readonly(tmp_path: Path) -> None:
    client, app, _ws, project, _headers = _setup(tmp_path)
    read = _read_headers(app, project.id)
    base = f"/api/v1/projects/{project.id}"
    assert client.get(f"{base}/protocol").status_code in {401, 403}
    resp = client.get(f"{base}/protocol", headers=read)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["measured"] is True
    assert body["summary_lines"] == ["Protocols: graphql 1/1"]
    assert body["discovery"]["total"] >= 1
    resp = client.get(f"{base}/async", headers=read)
    assert resp.status_code == 200
    assert resp.json()["async"]["passed"] == 1
    resp = client.get("/api/v1/runs/run_m5c_001/protocol", headers=read)
    assert resp.status_code == 200 and resp.json()["measured"] is True
    resp = client.get("/api/v1/runs/run_m5c_001/async", headers=read)
    assert resp.status_code == 200 and resp.json()["measured"] is True
    assert client.get(
        "/api/v1/runs/run_nope/protocol", headers=read).status_code == 404
    # Project detail carries discovery evidence.
    resp = client.get(base, headers=read)
    assert resp.status_code == 200
    assert resp.json()["protocol_async_discovery"]["total"] >= 1
    # Read-only cannot create plans.
    resp = client.post(f"{base}/plans", json={
        "scope_types": ["api"], "no_ai": True,
        "protocol_checks": ["specs/protocol.json"],
    }, headers=read)
    assert resp.status_code == 403


def test_api_plan_protocol_async_specs(tmp_path: Path) -> None:
    client, _app, _ws, project, headers = _setup(tmp_path)
    base = f"/api/v1/projects/{project.id}"
    resp = client.post(f"{base}/plans", json={
        "scope_types": ["api", "integration"], "no_ai": True,
        "target_url": "http://127.0.0.1:8000",
        "protocol_checks": ["specs/protocol.json"],
        "async_checks": ["specs/async.json"],
        "service_sidecars": ["redis"],
    }, headers=headers)
    assert resp.status_code == 201, resp.text
    rev = resp.json()["plan_revision"]
    detail = client.get(f"{base}/plans/{rev}", headers=headers).json()
    provenance = detail.get("provenance") or {}
    assert provenance["protocol"]["checks"][0]["id"] == "g1"
    assert provenance["async_checks"]["checks"][0]["id"] == "a1"
    # Spec outside project is rejected.
    resp = client.post(f"{base}/plans", json={
        "scope_types": ["api"], "no_ai": True,
        "protocol_checks": ["../outside.json"],
    }, headers=headers)
    assert resp.status_code in {403, 422}


def test_mcp_readonly_protocol_async(tmp_path: Path) -> None:
    _client, _app, ws, project, _headers = _setup(tmp_path)
    service = AstaMCPService(ws)
    result = service.protocol_results(project.id)
    assert result["ok"] and result["measured"] is True
    result = service.async_results(project.id, run_id="run_m5c_001")
    assert result["ok"] and result["async"]["total"] == 1
    # Technique without spec is a clear error, never execution.
    result = service.plan(project.id, scope_types=["api"],
                          techniques=["protocol"], no_ai=True)
    assert result["ok"] is False and "protocol_checks" in result["error"]

    server = create_mcp_server(ws)
    tools = asyncio.run(server.list_tools())
    names = {tool.name for tool in tools}
    assert "asta_protocol_results" in names
    assert "asta_async_results" in names


def test_shell_commands_registered() -> None:
    commands = {cmd for cmd, _hint, _desc in SLASH_COMMANDS}
    assert "/protocol" in commands
    assert "/async" in commands
