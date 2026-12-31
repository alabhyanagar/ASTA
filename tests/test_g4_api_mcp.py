"""G4 step 7: API + MCP surfaces for per-case reports and defects.

API: run case rows, defect list/detail, user-only close/severity.
Write-scope GETs sync defects idempotently (CLI parity); a read-only
token never mutates. MCP: ``asta_list_defects`` / ``asta_case_report``
are read-only — no create/close/severity/retest path exists there.
"""

from __future__ import annotations

import asyncio
import copy
import json
import shutil
from pathlib import Path

from fastapi.testclient import TestClient

import asta.mcp_server
from asta.api.app import create_app
from asta.api.config import ApiSettings
from asta.mcp_server import AstaMCPService, create_mcp_server
from asta.models import project_add_command
from tests.test_g4_case_report import CANARY, _fixture

REPO = Path(__file__).resolve().parents[1]
FIXTURE = REPO / "ASTA_Smoke_Fixtures" / "projects" / "passing_python"
RUN_ID = "run_g4_001"


def _setup(tmp_path: Path):  # type: ignore[no-untyped-def]
    ws = tmp_path / "ws"
    ws.mkdir()
    proj_dir = tmp_path / "proj"
    shutil.copytree(FIXTURE, proj_dir,
                    ignore=shutil.ignore_patterns("__pycache__"))
    project = project_add_command(
        str(proj_dir), workspace_path=ws, confirm_ownership=True)
    _, summary, _project = _fixture()
    summary = copy.deepcopy(summary)
    summary["project_id"] = project.id
    summary["project_name"] = project.name
    runs_dir = ws / ".asta" / "projects" / project.id / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    (runs_dir / "run_1.json").write_text(
        json.dumps(summary), encoding="utf-8")
    app = create_app(
        ws,
        settings=ApiSettings(
            workspace_path=ws,
            jwt_secret="g4-test-jwt-secret-0123456789abcdef",
            bootstrap_token="g4-boot-token-1234",
            serve_static_dir=None,
        ),
    )
    client = TestClient(app)
    tok = client.post(
        "/api/v1/auth/token", json={"bootstrap_token": "g4-boot-token-1234"}
    ).json()
    headers = {"Authorization": f"Bearer {tok['access_token']}"}
    return client, app, ws, project, headers


def _read_headers(app, project_id: str) -> dict[str, str]:  # type: ignore[no-untyped-def]
    token, _ttl = app.state.token_manager.mint_access_token(
        subject="reader", projects=[project_id], scopes=["read"])
    return {"Authorization": f"Bearer {token}"}


def test_api_run_cases_rows_counts_and_defect_links(tmp_path: Path) -> None:
    client, _app, _ws, project, headers = _setup(tmp_path)
    base = f"/api/v1/projects/{project.id}"

    assert client.get(f"{base}/runs/{RUN_ID}/cases").status_code in {401, 403}
    assert client.get(
        f"{base}/runs/run_nope/cases", headers=headers).status_code == 404
    assert client.get(
        "/api/v1/projects/proj_nope/defects",
        headers=headers).status_code == 404

    resp = client.get(f"{base}/runs/{RUN_ID}/cases", headers=headers)
    assert resp.status_code == 200, resp.text
    assert CANARY not in resp.text
    body = resp.json()
    assert body["run_id"] == RUN_ID
    assert body["counts"]["total"] == 7
    assert body["counts"]["passed"] == 1
    assert body["counts"]["failed"] == 1
    assert body["counts"]["pending"] == 1
    rows = {r["case_id"]: r for r in body["cases"]}
    assert len(rows) == 7
    # Weak/inferred passed case is flagged, never presented as confirmed.
    assert rows["TC-001"]["verdict"] == "passed"
    assert rows["TC-001"]["weak_assertions"] is True
    # Pending/declined case appears with its reason.
    assert rows["TC-003"]["verdict"] == "pending"
    assert rows["TC-003"]["reason"]
    # Expected vs actual from stored data; defect linked after sync.
    assert rows["TC-005"]["expected_result"] == "result == 5"
    assert rows["TC-005"]["actual"].startswith("assert 4 == 5")
    assert rows["TC-005"]["defect_id"] == "DEF-002"
    assert rows["TC-007"]["verdict"] == "error"
    assert rows["TC-007"]["defect_id"] == "DEF-001"
    assert rows["TC-001"]["defect_id"] is None


def test_api_defects_list_detail_close_severity(tmp_path: Path) -> None:
    client, app, _ws, project, headers = _setup(tmp_path)
    base = f"/api/v1/projects/{project.id}"

    resp = client.get(f"{base}/defects", headers=headers)
    assert resp.status_code == 200, resp.text
    assert CANARY not in resp.text
    body = resp.json()
    assert body["count"] == 2
    assert [d["id"] for d in body["defects"]] == ["DEF-001", "DEF-002"]
    assert "DEF-001" in body["index_markdown"]
    failed = body["defects"][1]
    assert failed["case_id"] == "TC-005"
    assert failed["severity_suggestion"] == "high"
    assert failed["severity_confirmed"] is None
    assert failed["effective_severity"] == "high"
    assert failed["status"] == "open"
    assert "# DEF-002" in failed["markdown"]
    assert "Steps to reproduce" in failed["markdown"]

    # Status filter + validation.
    resp = client.get(f"{base}/defects?status=open", headers=headers)
    assert resp.json()["count"] == 2
    resp = client.get(f"{base}/defects?status=closed", headers=headers)
    assert resp.json()["count"] == 0
    assert client.get(
        f"{base}/defects?status=bogus", headers=headers).status_code == 422

    resp = client.get(f"{base}/defects/DEF-002", headers=headers)
    assert resp.status_code == 200
    assert resp.json()["defect"]["expected"] == "result == 5"
    assert client.get(
        f"{base}/defects/DEF-999", headers=headers).status_code == 404

    # Severity confirmation is a user override; suggestion is preserved.
    resp = client.post(
        f"{base}/defects/DEF-002/severity",
        json={"severity": "low"}, headers=headers)
    assert resp.status_code == 200, resp.text
    defect = resp.json()["defect"]
    assert defect["severity_confirmed"] == "low"
    assert defect["severity_suggestion"] == "high"
    assert defect["effective_severity"] == "low"
    assert client.post(
        f"{base}/defects/DEF-002/severity",
        json={"severity": "blocker"}, headers=headers).status_code == 422
    assert client.post(
        f"{base}/defects/DEF-999/severity",
        json={"severity": "low"}, headers=headers).status_code == 404

    # Read-only token can read but never close/confirm.
    read_headers = _read_headers(app, project.id)
    assert client.get(
        f"{base}/defects", headers=read_headers).status_code == 200
    assert client.post(
        f"{base}/defects/DEF-002/close",
        json={}, headers=read_headers).status_code == 403
    assert client.post(
        f"{base}/defects/DEF-002/severity",
        json={"severity": "low"}, headers=read_headers).status_code == 403

    # Close is explicit and idempotent.
    resp = client.post(f"{base}/defects/DEF-002/close", json={}, headers=headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["defect"]["status"] == "closed"
    resp = client.post(f"{base}/defects/DEF-002/close", json={}, headers=headers)
    assert resp.status_code == 200
    assert resp.json()["defect"]["status"] == "closed"
    resp = client.get(f"{base}/defects?status=closed", headers=headers)
    assert [d["id"] for d in resp.json()["defects"]] == ["DEF-002"]


def test_api_read_only_get_never_creates_defects(tmp_path: Path) -> None:
    client, app, ws, project, headers = _setup(tmp_path)
    base = f"/api/v1/projects/{project.id}"
    defects_file = (
        ws / ".asta" / "projects" / project.id / "defects" / "defects.json")

    read_headers = _read_headers(app, project.id)
    resp = client.get(f"{base}/defects", headers=read_headers)
    assert resp.status_code == 200
    assert resp.json()["count"] == 0
    assert resp.json()["notice"]
    resp = client.get(f"{base}/runs/{RUN_ID}/cases", headers=read_headers)
    assert resp.status_code == 200
    assert resp.json()["counts"]["total"] == 7
    assert not defects_file.exists()

    # A write-scope caller syncs deterministically (CLI parity).
    resp = client.get(f"{base}/defects", headers=headers)
    assert resp.json()["count"] == 2
    assert defects_file.is_file()


def test_mcp_list_defects_and_case_report_read_only(tmp_path: Path) -> None:
    _client, _app, ws, project, _headers = _setup(tmp_path)
    service = AstaMCPService(workspace_path=ws)
    defects_file = (
        ws / ".asta" / "projects" / project.id / "defects" / "defects.json")

    # Case report is read-only and complete before any defect sync.
    report = service.case_report(project.id)
    assert report["ok"] is True
    assert report["run_id"] == RUN_ID
    assert report["counts"]["total"] == 7
    rows = {r["case_id"]: r for r in report["cases"]}
    assert rows["TC-005"]["actual"].startswith("assert 4 == 5")
    assert rows["TC-005"]["defect_id"] is None
    assert CANARY not in json.dumps(report)
    assert service.case_report(project.id, run_id="run_nope")["ok"] is False
    assert service.case_report("proj_nope")["ok"] is False

    listed = service.list_defects(project.id)
    assert listed["ok"] is True and listed["count"] == 0
    assert "read-only" in listed["notice"]
    assert not defects_file.exists()
    assert service.list_defects(project.id, status="bogus")["ok"] is False
    assert service.list_defects("proj_nope")["ok"] is False

    # After a report is generated (a write operation), defects exist
    # and both read tools surface them with links.
    generated = service.report(project.id, run_id=RUN_ID, no_ai=True)
    assert generated["ok"] is True, generated
    listed = service.list_defects(project.id)
    assert listed["count"] == 2
    assert listed["defects"][0]["markdown"].startswith("# DEF-001")
    assert service.list_defects(project.id, status="open")["count"] == 2
    report = service.case_report(project.id, run_id=RUN_ID)
    rows = {r["case_id"]: r for r in report["cases"]}
    assert rows["TC-005"]["defect_id"] == "DEF-002"

    # No MCP path can close, re-severity, or retest a defect.
    assert not hasattr(service, "close_defect")
    assert not hasattr(service, "set_defect_severity")
    assert not hasattr(service, "retest")
    source = Path(asta.mcp_server.__file__).read_text(encoding="utf-8")
    assert "asta_close_defect" not in source
    assert "asta_retest" not in source


def test_mcp_tool_listing_and_call(tmp_path: Path) -> None:
    _client, _app, ws, project, headers = _setup(tmp_path)
    # Sync defects through the API first (write-scope surface).
    client = _client
    resp = client.get(
        f"/api/v1/projects/{project.id}/defects", headers=headers)
    assert resp.json()["count"] == 2

    server = create_mcp_server(ws)
    tools = asyncio.run(server.list_tools())
    names = {t.name for t in tools}
    assert {"asta_list_defects", "asta_case_report"} <= names

    def _call(name: str, args: dict) -> dict:
        res = asyncio.run(server.call_tool(name, args))
        assert res.is_error is False
        assert res.structured_content is not None
        return dict(res.structured_content)

    listed = _call("asta_list_defects", {"path_or_url": project.id})
    assert listed["ok"] is True and listed["count"] == 2
    report = _call(
        "asta_case_report",
        {"path_or_url": project.id, "run_id": RUN_ID})
    assert report["ok"] is True and report["counts"]["total"] == 7
