"""M5b step 7: API + MCP + shell for mutation results and mocks."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from fastapi.testclient import TestClient

from asta.api.app import create_app
from asta.api.config import ApiSettings
from asta.mcp_server import AstaMCPService, create_mcp_server
from asta.models import project_add_command
from asta.mutation.models import MutantRecord, MutationResult
from asta.mutation.storage import record_mutation_result
from asta.ui.shell import SLASH_COMMANDS


def _setup(tmp_path: Path):  # type: ignore[no-untyped-def]
    ws = tmp_path / "ws"
    ws.mkdir()
    proj = tmp_path / "proj"
    (proj / "backend").mkdir(parents=True)
    (proj / "tests").mkdir()
    (proj / "backend" / "app.py").write_text(
        "from fastapi import FastAPI\napp = FastAPI()\n"
        "@app.get('/health')\ndef health():\n    return {'ok': True}\n"
        "def add(a, b):\n    return a + b\n")
    (proj / "tests" / "test_integration.py").write_text(
        "def test_health():\n    assert True\n")
    (proj / "tests" / "test_unit.py").write_text(
        "from backend.app import add\ndef test_add():\n    assert add(2, 3) == 5\n")
    (proj / "pyproject.toml").write_text(
        "[project]\nname='proj'\nversion='0.1'\n"
        "[tool.pytest.ini_options]\nmarkers=['integration']\n")
    project = project_add_command(
        str(proj), workspace_path=ws, confirm_ownership=True)
    # G1 index for mock generation + a stored mutation result + run summary.
    from asta.understand.service import understand_project

    understand_project(ws, project)
    record_mutation_result(ws, project.id, MutationResult(
        run_id="run_m5b_001", capability_id="mutmut_mutation", tool="mutmut",
        mutants=[
            MutantRecord(id="m1", tool="mutmut", file="backend/app.py",
                         line=6, operator="arithmetic", original="a + b",
                         mutated="a - b", status="killed"),
            MutantRecord(id="m2", tool="mutmut", file="backend/app.py",
                         line=6, operator="number", original="1",
                         mutated="2", status="survived",
                         suggested_case_id="TC-009"),
        ]))
    runs_dir = ws / ".asta" / "projects" / project.id / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    (runs_dir / "run_1.json").write_text(json.dumps({
        "run_id": "run_m5b_001", "project_id": project.id,
        "project_name": project.name, "status": "completed",
        "mocks": {"runtime": "builtin", "verified": False,
                  "journal": [{"service": "default", "method": "GET",
                               "path": "/trap", "status": 404,
                               "matched": False, "unstubbed": True}],
                  "unstubbed": [{"path": "/trap"}],
                  "findings": ["Unstubbed mock call: GET /trap"]},
    }))
    app = create_app(ws, settings=ApiSettings(
        workspace_path=ws, jwt_secret="m5b-secret-1234567890-1234567890-ab",
        bootstrap_token="m5b-boot-token-1234", serve_static_dir=None))
    client = TestClient(app)
    tok = client.post("/api/v1/auth/token",
                      json={"bootstrap_token": "m5b-boot-token-1234"}).json()
    headers = {"Authorization": f"Bearer {tok['access_token']}"}
    return client, app, ws, project, headers


def _read_headers(app, project_id: str) -> dict[str, str]:  # type: ignore[no-untyped-def]
    token, _ttl = app.state.token_manager.mint_access_token(
        subject="reader", projects=[project_id], scopes=["read"])
    return {"Authorization": f"Bearer {token}"}


def test_api_mocks_crud_write_scope_and_readonly_never_mutates(
        tmp_path: Path) -> None:
    client, app, _ws, project, headers = _setup(tmp_path)
    base = f"/api/v1/projects/{project.id}/mocks"
    read = _read_headers(app, project.id)

    assert client.get(base).status_code in {401, 403}
    resp = client.get(base, headers=read)
    assert resp.status_code == 200 and resp.json()["count"] == 0
    # Read-only never mutates.
    assert client.post(f"{base}/generate", json={}, headers=read).status_code == 403
    assert client.get(base, headers=read).json()["count"] == 0

    resp = client.post(f"{base}/generate", json={"service": "default"},
                       headers=headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["count"] >= 1
    assert all(s["inferred"] for s in body["stubs"])
    stub_id = body["stubs"][0]["id"]
    assert client.post(
        f"{base}/{stub_id}/approve", headers=read).status_code == 403
    resp = client.post(f"{base}/{stub_id}/edit",
                       json={"response_body": {"ok": True, "token": "sk-secret"}},
                       headers=headers)
    assert resp.status_code == 200 and "sk-secret" not in resp.text
    assert resp.json()["stubs"][0]["status"] == "edited"
    resp = client.post(f"{base}/approve-all", headers=headers)
    assert resp.json()["approved_count"] >= 1
    resp = client.post(f"{base}/{stub_id}/reject", headers=headers)
    assert resp.json()["stubs"][0]["status"] == "rejected"


def test_api_mutation_results_and_run_mocks(tmp_path: Path) -> None:
    client, app, _ws, project, headers = _setup(tmp_path)
    read = _read_headers(app, project.id)
    resp = client.get(f"/api/v1/projects/{project.id}/mutation", headers=read)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["measured"] is True
    assert body["mutation_score"] == 0.5
    assert body["mutation_score_label"] == "50.0%"
    assert body["survivors"][0]["suggested_case_id"] == "TC-009"

    resp = client.get("/api/v1/runs/run_m5b_001/mutation", headers=read)
    assert resp.status_code == 200 and resp.json()["measured"] is True
    resp = client.get("/api/v1/runs/run_m5b_001/mocks", headers=read)
    assert resp.status_code == 200
    assert resp.json()["mocks"]["verified"] is False
    assert "Unstubbed" in resp.json()["mocks"]["findings"][0]
    assert client.get(
        "/api/v1/runs/run_nope/mutation", headers=headers).status_code == 404


def test_api_plan_options_mutation_and_mocks(tmp_path: Path) -> None:
    client, _app, _ws, project, headers = _setup(tmp_path)
    base = f"/api/v1/projects/{project.id}"
    assert client.post(f"{base}/mocks/generate", json={},
                       headers=headers).status_code == 200
    assert client.post(f"{base}/mocks/approve-all",
                       headers=headers).status_code == 200
    resp = client.post(f"{base}/plans", json={
        "scope_types": ["unit", "integration"], "no_ai": True,
        "techniques": ["mutation"], "mutation_paths": ["backend/app.py"],
        "mutation_max_mutants": 50,
        "requires_mocks": ["default"], "mock_expect": ["GET /health"],
    }, headers=headers)
    assert resp.status_code == 201, resp.text
    rev = resp.json()["plan_revision"]
    detail = client.get(f"{base}/plans/{rev}", headers=headers).json()
    provenance = detail.get("provenance") or {}
    assert provenance.get("mutation", {}).get("max_mutants") == 50
    assert provenance.get("mocks", {}).get("requires_mocks") == ["default"]


def test_mcp_readonly_mutation_and_mocks(tmp_path: Path) -> None:
    _client, _app, ws, project, _headers = _setup(tmp_path)
    service = AstaMCPService(ws)
    result = service.mutation_results(project.id)
    assert result["ok"] is True and result["measured"] is True
    assert result["survivors"][0]["id"] == "m2"
    mocks = service.list_mocks(project.id)
    assert mocks["ok"] is True and mocks["count"] == 0

    async def _tools() -> set[str]:
        server = create_mcp_server(ws)
        tools = await server.list_tools()
        return {tool.name for tool in tools}

    names = asyncio.run(_tools())
    assert "asta_mutation_results" in names
    assert "asta_list_mocks" in names
    # No MCP path runs mutation or approves mocks.
    assert not any("approve_mock" in n or "run_mutation" in n for n in names)


def test_shell_mutation_and_mocks_registered() -> None:
    commands = {cmd for cmd, _, _ in SLASH_COMMANDS}
    assert "/mutation" in commands
    assert "/mocks" in commands
