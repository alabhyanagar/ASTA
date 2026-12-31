"""G3 step 7: API routes + MCP tools for generated tests.

API generation is deterministic; apply requires an explicit confirm
payload bound to the reviewed content hash. MCP exposes list/generate
only — never apply.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

import asta.mcp_server
from asta.api.app import create_app
from asta.api.config import ApiSettings
from asta.cases.models import CaseStep, TestCaseBundle
from asta.cases.storage import save_cases
from asta.mcp_server import AstaMCPService
from asta.models import project_add_command
from asta.understand.storage import save_index
from tests.test_g3_concretize import _case, _index

REPO = Path(__file__).resolve().parents[1]
FIXTURE = REPO / "ASTA_Smoke_Fixtures" / "projects" / "passing_python"


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, check=True,
    )
    return proc.stdout.strip()


def _setup(tmp_path: Path):  # type: ignore[no-untyped-def]
    ws = tmp_path / "ws"
    ws.mkdir()
    proj_dir = tmp_path / "proj"
    shutil.copytree(FIXTURE, proj_dir, ignore=shutil.ignore_patterns("__pycache__"))
    project = project_add_command(
        str(proj_dir), workspace_path=ws, confirm_ownership=True
    )
    cases = [
        _case(),
        _case(
            id="TC-003", title="Perform Calculation: division by zero",
            technique="error_guessing",
            steps=[CaseStep(action="Divide by zero",
                            input="operation=divide, b=0")],
            expected_result="Clear error, no crash"),
        _case(id="TC-004", type="ui", title="Perform Calculation: ui"),
    ]
    save_cases(ws, project.id, TestCaseBundle(project_id=project.id, cases=cases))
    save_index(ws, project.id, _index())
    _git(proj_dir, "init", "-b", "main")
    _git(proj_dir, "config", "user.email", "test@example.com")
    _git(proj_dir, "config", "user.name", "ASTA Test")
    _git(proj_dir, "add", "-A")
    _git(proj_dir, "commit", "-m", "baseline")
    app = create_app(
        ws,
        settings=ApiSettings(
            workspace_path=ws,
            jwt_secret="g3-test-secret-0123456789abcdef0123456789",
            bootstrap_token="g3-boot-token-1234",
            serve_static_dir=None,
        ),
    )
    client = TestClient(app)
    tok = client.post(
        "/api/v1/auth/token", json={"bootstrap_token": "g3-boot-token-1234"}
    ).json()
    headers = {"Authorization": f"Bearer {tok['access_token']}"}
    return client, ws, project, proj_dir, headers


def test_api_generate_list_diff_approve_apply(tmp_path: Path) -> None:
    client, _ws, project, proj_dir, headers = _setup(tmp_path)
    base = f"/api/v1/projects/{project.id}"

    resp = client.get(f"{base}/codegen", headers=headers)
    assert resp.status_code == 200 and resp.json()["count"] == 0
    assert client.get(f"{base}/codegen/diff", headers=headers).status_code == 404
    assert client.get(f"{base}/codegen").status_code in {401, 403}

    resp = client.post(f"{base}/codegen/generate", json={}, headers=headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["mode"] == "deterministic"
    assert body["count"] == 2 and body["weak_count"] == 2
    assert body["declined"] and body["declined"][0]["case_id"] == "TC-004"
    assert body["tests"][0]["node_id"].startswith("backend/tests/generated/")
    assert body["content_hash"] and body["approved_hash"] is None
    # Generation never touches the target repo.
    assert not (proj_dir / "backend").exists()

    resp = client.get(f"{base}/codegen/diff", headers=headers)
    assert resp.status_code == 200, resp.text
    diff_body = resp.json()
    assert "+++ b/backend/tests/generated/" in diff_body["diff"]
    assert diff_body["content_hash"] == body["content_hash"]
    assert "proposed" in diff_body["diff_label"]

    resp = client.post(f"{base}/codegen/TC-001/approve", json={}, headers=headers)
    assert resp.status_code == 200 and resp.json()["approved_count"] == 1
    assert resp.json()["approved_hash"] == body["content_hash"]
    resp = client.post(f"{base}/codegen/TC-999/approve", json={}, headers=headers)
    assert resp.status_code == 404
    resp = client.post(f"{base}/codegen/TC-003/reject", json={}, headers=headers)
    assert resp.status_code == 200
    rejected = {t["case_id"]: t["status"] for t in resp.json()["tests"]}
    assert rejected["TC-003"] == "rejected"
    # Rejected stays rejected under approve-all.
    resp = client.post(f"{base}/codegen/approve-all", json={}, headers=headers)
    assert resp.status_code == 200 and resp.json()["approved_count"] == 1
    content_hash = resp.json()["content_hash"]

    # Apply refuses without the explicit confirm payload / exact hash.
    resp = client.post(f"{base}/codegen/apply", json={}, headers=headers)
    assert resp.status_code == 422
    resp = client.post(
        f"{base}/codegen/apply",
        json={"confirm": False, "content_hash": content_hash}, headers=headers)
    assert resp.status_code == 422
    resp = client.post(
        f"{base}/codegen/apply",
        json={"confirm": True, "content_hash": "0" * 64}, headers=headers)
    assert resp.status_code == 409
    assert _git(proj_dir, "branch", "--list", "asta/*") == ""

    resp = client.post(
        f"{base}/codegen/apply",
        json={"confirm": True, "content_hash": content_hash}, headers=headers)
    assert resp.status_code == 200, resp.text
    applied = resp.json()
    assert applied["apply"]["branch"].startswith("asta/generated-tests-")
    assert applied["applied_branch"] == applied["apply"]["branch"]
    assert applied["applied_commit"] == applied["apply"]["commit"]
    # Original branch restored; generated files live on the new branch only.
    assert _git(proj_dir, "branch", "--show-current") == "main"
    assert not (proj_dir / "backend").exists()


def test_mcp_generate_and_list_generated_never_apply(tmp_path: Path) -> None:
    _client, ws, project, proj_dir, _headers = _setup(tmp_path)
    service = AstaMCPService(workspace_path=ws)
    listed = service.list_generated(project.id)
    assert listed["ok"] is True and listed["count"] == 0

    result = service.generate_code(project.id)
    assert result["ok"] is True and result["count"] == 2
    assert result["mode"] == "deterministic"
    listed = service.list_generated(project.id)
    assert listed["ok"] is True and listed["count"] == 2
    assert "+++ b/backend/tests/generated/" in listed["diff"]
    assert service.list_generated("proj_nope")["ok"] is False
    assert service.generate_code("proj_nope")["ok"] is False
    # Generation via MCP never writes into the target repo...
    assert not (proj_dir / "backend").exists()
    # ...and there is no MCP apply path at all.
    assert not hasattr(service, "apply_code")
    assert not hasattr(service, "apply_generated")
    source = Path(asta.mcp_server.__file__).read_text(encoding="utf-8")
    assert "asta_apply" not in source
    assert "def asta_list_generated" in source
    assert "def asta_generate_code" in source
