"""G2 step 6: API routes + MCP tools for test cases."""

from __future__ import annotations

import shutil
from pathlib import Path

from fastapi.testclient import TestClient

from asta.api.app import create_app
from asta.api.config import ApiSettings
from asta.mcp_server import AstaMCPService
from asta.models import project_add_command
from asta.understand.service import approve_all_use_cases, understand_project

REPO = Path(__file__).resolve().parents[1]
FIXTURE = REPO / "ASTA_Smoke_Fixtures" / "projects" / "passing_python"


def _setup(tmp_path: Path):  # type: ignore[no-untyped-def]
    ws = tmp_path / "ws"
    ws.mkdir()
    proj_dir = tmp_path / "proj"
    shutil.copytree(FIXTURE, proj_dir, ignore=shutil.ignore_patterns("__pycache__"))
    project = project_add_command(
        str(proj_dir), workspace_path=ws, confirm_ownership=True
    )
    understand_project(ws, project)
    approve_all_use_cases(ws, project.id)
    app = create_app(
        ws,
        settings=ApiSettings(
            workspace_path=ws,
            jwt_secret="g2-test-secret-0123456789abcdef0123456789",  # noqa: S106 - test only
            bootstrap_token="g2-boot-token-1234",  # noqa: S106 - test only
            serve_static_dir=None,
        ),
    )
    client = TestClient(app)
    tok = client.post(
        "/api/v1/auth/token", json={"bootstrap_token": "g2-boot-token-1234"}
    ).json()
    headers = {"Authorization": f"Bearer {tok['access_token']}"}
    return client, ws, project, headers


def test_api_generate_list_approve(tmp_path: Path) -> None:
    client, _ws, project, headers = _setup(tmp_path)
    base = f"/api/v1/projects/{project.id}"
    resp = client.get(f"{base}/cases", headers=headers)
    assert resp.status_code == 200 and resp.json()["count"] == 0

    resp = client.post(f"{base}/cases/generate", json={}, headers=headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["count"] > 0 and body["project_name"] == project.name

    resp = client.post(f"{base}/cases/TC-001/approve", json={}, headers=headers)
    assert resp.status_code == 200 and resp.json()["approved_count"] == 1

    resp = client.post(f"{base}/cases/TC-999/approve", json={}, headers=headers)
    assert resp.status_code == 404
    assert client.get(f"{base}/cases").status_code in {401, 403}

    resp = client.post(
        f"{base}/cases/generate",
        json={"types": ["accessibility"], "techniques": ["boundary"]},
        headers=headers,
    )
    assert resp.status_code == 422


def test_mcp_generate_and_list_cases(tmp_path: Path) -> None:
    _client, ws, project, _headers = _setup(tmp_path)
    service = AstaMCPService(workspace_path=ws)
    result = service.generate_cases(project.id)
    assert result["ok"] is True and result["count"] > 0
    listed = service.list_cases(project.id)
    assert listed["ok"] is True and listed["count"] == result["count"]
    assert service.list_cases("proj_nope")["ok"] is False
