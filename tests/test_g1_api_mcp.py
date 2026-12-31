"""G1 step 7: API routes + MCP tools for use cases."""

from __future__ import annotations

import shutil
from pathlib import Path

from fastapi.testclient import TestClient

from asta.api.app import create_app
from asta.api.config import ApiSettings
from asta.mcp_server import AstaMCPService
from asta.models import project_add_command

REPO = Path(__file__).resolve().parents[1]
FIXTURE = REPO / "ASTA_Smoke_Fixtures" / "projects" / "passing_python"


def _setup(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    proj_dir = tmp_path / "proj"
    shutil.copytree(FIXTURE, proj_dir, ignore=shutil.ignore_patterns("__pycache__"))
    project = project_add_command(
        str(proj_dir), workspace_path=ws, confirm_ownership=True
    )
    app = create_app(
        ws,
        settings=ApiSettings(
            workspace_path=ws,
            jwt_secret="g1-test-jwt-secret-0123456789abcdef",
            bootstrap_token="g1-boot-token-1234",
            serve_static_dir=None,
        ),
    )
    client = TestClient(app)
    tok = client.post(
        "/api/v1/auth/token", json={"bootstrap_token": "g1-boot-token-1234"}
    ).json()
    headers = {"Authorization": f"Bearer {tok['access_token']}"}
    return client, ws, project, headers


def test_api_understand_list_approve(tmp_path: Path) -> None:
    client, _ws, project, headers = _setup(tmp_path)
    base = f"/api/v1/projects/{project.id}"
    resp = client.get(f"{base}/usecases", headers=headers)
    assert resp.status_code == 200
    assert resp.json()["count"] == 0

    resp = client.post(f"{base}/understand", json={}, headers=headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["count"] > 0
    assert body["project_name"] == project.name
    assert body["index"]["files_indexed"] > 0

    resp = client.post(f"{base}/usecases/UC-001/approve", json={}, headers=headers)
    assert resp.status_code == 200
    assert resp.json()["approved_count"] == 1

    resp = client.post(f"{base}/usecases/UC-999/approve", json={}, headers=headers)
    assert resp.status_code == 404

    # Unauthenticated is rejected.
    assert client.get(f"{base}/usecases").status_code in {401, 403}


def test_mcp_understand_and_list(tmp_path: Path) -> None:
    _client, ws, project, _headers = _setup(tmp_path)
    service = AstaMCPService(workspace_path=ws)
    result = service.understand(project.id, no_ai=True)
    assert result["ok"] is True
    assert result["count"] > 0
    listed = service.list_use_cases(project.id)
    assert listed["ok"] is True
    assert listed["count"] == result["count"]
    assert service.list_use_cases("proj_nope")["ok"] is False
