"""FastAPI contract, IF-API-002 no-side-effect validation, SSE, and launcher tests (M4b)."""

from __future__ import annotations

import ast
import json
import threading
import time
from pathlib import Path
from unittest.mock import patch

from click.testing import CliRunner
from fastapi.testclient import TestClient

from asta.api.app import create_app
from asta.api.config import ApiSettings
from asta.cli import cli
from asta.models import Project, project_add_command
from asta.state_machine import RunState, RunStateMachine


def _setup_app(tmp_path: Path) -> tuple[TestClient, Path, dict[str, str]]:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    app = create_app(
        ws,
        settings=ApiSettings(
            workspace_path=ws,
            jwt_secret="k" * 48,
            bootstrap_token="contract-boot-token-1234",
            sse_poll_interval_seconds=0.05,
            serve_static_dir=None,
        ),
    )
    client = TestClient(app)
    tok = client.post("/api/v1/auth/token", json={"bootstrap_token": "contract-boot-token-1234"}).json()
    headers = {"Authorization": f"Bearer {tok['access_token']}"}
    return client, ws, headers


def _make_python_project(tmp_path: Path) -> Path:
    proj_dir = tmp_path / "sample_py"
    (proj_dir / "tests").mkdir(parents=True)
    (proj_dir / "pyproject.toml").write_text(
        '[project]\nname="sample"\nversion="0.1.0"\n\n[tool.pytest.ini_options]\ntestpaths = ["tests"]\n',
        encoding="utf-8",
    )
    (proj_dir / "tests" / "test_ok.py").write_text("def test_ok():\n    assert 1 + 1 == 2\n", encoding="utf-8")
    return proj_dir


def test_openapi_schema_and_health_endpoint(tmp_path: Path) -> None:
    client, _ws, _headers = _setup_app(tmp_path)
    health = client.get("/api/v1/health")
    assert health.status_code == 200
    body = health.json()
    assert body["status"] == "ok"
    assert body["active_run"] is False
    assert str(tmp_path) not in json.dumps(body)

    schema = client.get("/openapi.json").json()
    paths = set(schema["paths"].keys())
    for expected in (
        "/api/v1/auth/token",
        "/api/v1/auth/refresh",
        "/api/v1/projects",
        "/api/v1/projects/{project_id}/inspections",
        "/api/v1/projects/{project_id}/plans",
        "/api/v1/projects/{project_id}/plans/{selector}/approvals",
        "/api/v1/projects/{project_id}/runs",
        "/api/v1/runs/{run_id}/events",
        "/api/v1/runs/{run_id}/cancel",
        "/api/v1/runs/{run_id}/rerun",
        "/api/v1/diff",
        "/api/v1/runs/{run_id}/bug-cards",
        "/api/v1/artifacts/{artifact_id}",
        "/api/v1/artifacts/{artifact_id}/trace",
    ):
        assert expected in paths, f"Missing OpenAPI route: {expected}"


def test_if_api_002_invalid_payloads_create_no_side_effects(tmp_path: Path) -> None:
    client, ws, headers = _setup_app(tmp_path)

    # Black-box without ownership confirmation -> 422, zero projects created.
    r1 = client.post(
        "/api/v1/projects",
        headers=headers,
        json={"path_or_url": "https://example.test", "black_box": True, "confirm_ownership": False, "scope_types": ["ui"]},
    )
    assert r1.status_code == 422
    assert "error" in r1.json()
    assert Project.list_all(ws) == []

    # Extra unknown field rejected by strict Pydantic model -> 422.
    r2 = client.post(
        "/api/v1/projects",
        headers=headers,
        json={"path_or_url": "https://example.test", "unknown_field": 1},
    )
    assert r2.status_code == 422
    assert r2.json()["error"]["code"] == "validation_error"
    assert r2.json()["error"]["details"]

    # Register valid local project, generate plan, verify invalid approval hash and max_workers.
    proj_dir = _make_python_project(tmp_path)
    created = client.post(
        "/api/v1/projects",
        headers=headers,
        json={
            "path_or_url": str(proj_dir),
            "scope_types": ["unit"],
            "risk_approval": "high",
            "confirm_ownership": True,
        },
    )
    assert created.status_code == 201
    proj_id = created.json()["id"]

    plan_resp = client.post(
        f"/api/v1/projects/{proj_id}/plans",
        headers=headers,
        json={"scope_types": ["unit"], "no_ai": True},
    )
    assert plan_resp.status_code == 201
    plan_rev = plan_resp.json()["plan_revision"]
    content_hash = plan_resp.json()["content_hash"]

    # Wrong hash -> 409.
    bad_hash = client.post(
        f"/api/v1/projects/{proj_id}/plans/{plan_rev}/approvals",
        headers=headers,
        json={"content_hash": "deadbeef", "confirm_all": True},
    )
    assert bad_hash.status_code == 409
    assert bad_hash.json()["error"]["code"] == "stale_plan_hash"

    # Unapproved run -> 409, zero run rows.
    unapproved = client.post(
        f"/api/v1/projects/{proj_id}/runs",
        headers=headers,
        json={"plan_selector": str(plan_rev)},
    )
    assert unapproved.status_code == 409
    assert Project.get_runs(ws) == []

    # Valid approval.
    ok_apr = client.post(
        f"/api/v1/projects/{proj_id}/plans/{plan_rev}/approvals",
        headers=headers,
        json={"content_hash": content_hash, "confirm_all": True},
    )
    assert ok_apr.status_code == 200

    # Invalid max_workers (0, 17, bool) -> 422 with zero runs created.
    for bad_mw in (0, 17, True):
        bad_run = client.post(
            f"/api/v1/projects/{proj_id}/runs",
            headers=headers,
            json={"plan_selector": str(plan_rev), "max_workers": bad_mw},
        )
        assert bad_run.status_code == 422
    assert Project.get_runs(ws) == []


def test_async_run_launch_conflict_and_sse_terminal_event(tmp_path: Path) -> None:
    client, ws, headers = _setup_app(tmp_path)
    proj_dir = _make_python_project(tmp_path)
    proj = project_add_command(
        str(proj_dir),
        scope_types=["unit"],
        risk_approval="high",
        confirm_ownership=True,
        workspace_path=ws,
    )
    assert isinstance(proj, Project)

    plan_resp = client.post(
        f"/api/v1/projects/{proj.id}/plans",
        headers=headers,
        json={"scope_types": ["unit"], "no_ai": True},
    )
    assert plan_resp.status_code == 201
    rev = plan_resp.json()["plan_revision"]
    chash = plan_resp.json()["content_hash"]
    assert client.post(
        f"/api/v1/projects/{proj.id}/plans/{rev}/approvals",
        headers=headers,
        json={"content_hash": chash, "confirm_all": True},
    ).status_code == 200

    started_evt = threading.Event()
    release_evt = threading.Event()

    def _fake_execute_run(self, **kwargs):  # type: ignore[no-untyped-def]
        rid = kwargs["run_id"]
        db_path = ws / ".asta" / "asta.db"
        sm = RunStateMachine(db_path).engine
        sm.create_run(
            run_id=rid,
            project_id=proj.id,
            plan_revision=rev,
            content_hash=chash,
            scope_types=["unit"],
            risk_approval="high",
            checks_total=1,
        )
        ok1, msg1 = sm.transition_run(rid, RunState.INITIALIZING, worker_id="worker_test01")
        assert ok1, msg1
        ok2, msg2 = sm.transition_run(rid, RunState.RUNNING, worker_id="worker_test01")
        assert ok2, msg2
        started_evt.set()
        release_evt.wait(timeout=5)
        ok3, msg3 = sm.transition_run(rid, RunState.COMPLETED, worker_id="worker_test01")
        assert ok3, msg3

    with patch("asta.worker.runner.WorkerRunner.execute_run", new=_fake_execute_run):
        first = client.post(
            f"/api/v1/projects/{proj.id}/runs",
            headers=headers,
            json={"plan_selector": str(rev), "max_workers": 2},
        )
        assert first.status_code == 202
        run_id = first.json()["run_id"]
        assert started_evt.wait(timeout=3)

        # Second concurrent run launch must fail cleanly with 409 Conflict.
        second = client.post(
            f"/api/v1/projects/{proj.id}/runs",
            headers=headers,
            json={"plan_selector": str(rev), "max_workers": 1},
        )
        assert second.status_code == 409
        assert second.json()["error"]["code"] == "run_in_progress"

        release_evt.set()
        # Wait briefly for fake run to finish and verify SSE emits run_finished.
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and client.app.state.run_manager.is_busy():
            time.sleep(0.05)

        with client.stream("GET", f"/api/v1/runs/{run_id}/events", headers=headers) as sse:
            assert sse.status_code == 200
            raw = "".join(sse.iter_text())
        assert "event: run_state" in raw
        assert "event: run_finished" in raw
        assert '"state": "completed"' in raw


def test_serve_cli_refuses_non_loopback_without_flag_and_apps_api_exports_app(tmp_path: Path, monkeypatch) -> None:
    runner = CliRunner()
    res = runner.invoke(cli, ["serve", "--host", "0.0.0.0"])
    assert res.exit_code != 0
    assert "non-loopback" in res.output.lower()

    monkeypatch.setenv("ASTA_WORKSPACE", str(tmp_path / "env_ws"))
    monkeypatch.setenv("ASTA_API_JWT_SECRET", "z" * 40)
    monkeypatch.setenv("ASTA_API_BOOTSTRAP_TOKEN", "env-boot-token-123456")
    import importlib

    import apps.api.app as apps_api_mod

    importlib.reload(apps_api_mod)
    client = TestClient(apps_api_mod.app)
    assert client.get("/api/v1/health").status_code == 200


def test_worker_and_reporting_do_not_import_api_stack() -> None:
    forbidden = {"fastapi", "starlette", "uvicorn", "jwt", "sse_starlette"}
    for path in (Path("asta/worker/runner.py"), Path("asta/reporting.py"), Path("asta/trace_viewer.py"), Path("asta/__init__.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in forbidden, f"{path} imports {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in forbidden, f"{path} imports {node.module}"
                assert not node.module.startswith("asta.api"), f"{path} imports {node.module}"


def test_plan_detail_partial_approval_spec_traversal_cancel_and_diff_none(tmp_path: Path) -> None:
    from asta.commands.diff import _get_check_duration

    client, ws, headers = _setup_app(tmp_path)
    proj_dir = _make_python_project(tmp_path)
    (proj_dir / "tests" / "test_integration.py").write_text(
        "import pytest\n\n@pytest.mark.integration\ndef test_int():\n    assert True\n",
        encoding="utf-8",
    )
    created = client.post(
        "/api/v1/projects",
        headers=headers,
        json={
            "path_or_url": str(proj_dir),
            "scope_types": ["unit", "integration"],
            "risk_approval": "high",
            "confirm_ownership": True,
        },
    )
    assert created.status_code == 201
    proj_id = created.json()["id"]

    # Path traversal in spec_files must return 403.
    trav = client.post(
        f"/api/v1/projects/{proj_id}/inspections",
        headers=headers,
        json={"spec_files": ["../outside.md"], "no_ai": True},
    )
    assert trav.status_code == 403

    # GET /plans/{rev} returns explicit check buckets.
    plan_resp = client.post(
        f"/api/v1/projects/{proj_id}/plans",
        headers=headers,
        json={"scope_types": ["unit", "integration"], "no_ai": True},
    )
    assert plan_resp.status_code == 201
    rev = plan_resp.json()["plan_revision"]
    chash = plan_resp.json()["content_hash"]
    detail = client.get(f"/api/v1/projects/{proj_id}/plans/{rev}", headers=headers)
    assert detail.status_code == 200
    dbody = detail.json()
    for bucket in ("included_checks", "excluded_checks", "blocked_checks", "unsupported_checks"):
        assert bucket in dbody and isinstance(dbody[bucket], list)
    assert len(dbody["included_checks"]) >= 1

    # Partial approval with approved_check_ids approves only selected check(s).
    first_key = dbody["included_checks"][0]["key"]
    partial = client.post(
        f"/api/v1/projects/{proj_id}/plans/{rev}/approvals",
        headers=headers,
        json={"content_hash": chash, "confirm_all": False, "approved_check_ids": [first_key]},
    )
    assert partial.status_code == 200

    # POST /runs/{run_id}/cancel forwards exact run_id to AstaMCPService.cancel.
    sm = RunStateMachine(ws / ".asta" / "asta.db").engine
    sm.create_run(
        run_id="run_cancel_exact_1",
        project_id=proj_id,
        plan_revision=rev,
        content_hash=chash,
        scope_types=["unit"],
        risk_approval="high",
        checks_total=1,
    )
    assert sm.transition_run("run_cancel_exact_1", RunState.INITIALIZING, worker_id="w1")[0]
    assert sm.transition_run("run_cancel_exact_1", RunState.RUNNING, worker_id="w1")[0]
    captured: dict[str, object] = {}

    def _fake_cancel(self, project_id_arg, *, run_id=None):  # type: ignore[no-untyped-def]
        captured["project_id"] = project_id_arg
        captured["run_id"] = run_id
        return {"ok": True, "status": "cancelled", "run_id": run_id}

    with patch("asta.mcp_server.AstaMCPService.cancel", new=_fake_cancel):
        cres = client.post("/api/v1/runs/run_cancel_exact_1/cancel", headers=headers)
    assert cres.status_code == 200
    assert captured == {"project_id": proj_id, "run_id": "run_cancel_exact_1"}

    # Diff duration helper must handle None and bool safely.
    assert _get_check_duration({"attempts": [{"duration_seconds": None}]}) == 0.0
    assert _get_check_duration({"attempts": [{"duration_seconds": True}]}) == 0.0
    assert _get_check_duration({"attempts": [{"duration_seconds": 2.5}]}) == 2.5
