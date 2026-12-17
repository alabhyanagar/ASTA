"""Tests for M2c ASTA-223 Phase 2 MCP Server (IF-MCP-001)."""

from __future__ import annotations

import asyncio
from pathlib import Path

from click.testing import CliRunner

from apps.mcp.server import create_mcp_server as apps_create_mcp_server
from asta.cli import cli
from asta.mcp_server import AstaMCPService, create_mcp_server
from asta.models import project_add_command


def test_mcp_server_registers_all_core_tools(tmp_path: Path) -> None:
    """Official MCP v2 server registers inspect, plan, approve, run, status, cancel, report, diff."""
    server = create_mcp_server(tmp_path)
    assert apps_create_mcp_server is create_mcp_server

    tools = asyncio.run(server.list_tools())
    names = {t.name for t in tools}
    assert {
        "asta_inspect",
        "asta_plan",
        "asta_approve",
        "asta_run",
        "asta_status",
        "asta_cancel",
        "asta_report",
        "asta_diff",
    }.issubset(names)


def test_mcp_service_enforces_approval_and_delegates_to_core_engine(tmp_path: Path) -> None:
    """MCP interface shares core planner/approval binding rules and never bypasses confirmation."""
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "pyproject.toml").write_text(
        '[project]\nname="mcpdemo"\nversion="0.1.0"\ndependencies=["pytest>=8.0"]\n[tool.pytest.ini_options]\ntestpaths=["tests"]\n',
        encoding="utf-8",
    )
    (repo / "app.py").write_text("def add(x: int, y: int) -> int:\n    return x + y\n", encoding="utf-8")
    (repo / "tests" / "test_app.py").write_text("from app import add\ndef test_add():\n    assert add(1, 2) == 3\n", encoding="utf-8")

    ws = tmp_path / "ws"
    ws.mkdir()
    project_add_command(str(repo), scope_types=["unit"], workspace_path=ws, confirm_ownership=True)

    svc = AstaMCPService(workspace_path=ws)

    insp = svc.inspect(str(repo), include_context=True)
    assert insp["ok"] is True
    assert insp["context_bundle"]["modules"]

    # NL scope without confirm_nl_scope refuses cleanly
    nl_blocked = svc.plan(str(repo), nl_request="run unit tests", confirm_nl_scope=False)
    assert nl_blocked["ok"] is False
    assert nl_blocked["status"] == "confirmation_required"

    # Explicit scope plan
    plan_res = svc.plan(str(repo), scope_types=["unit"])
    assert plan_res["ok"] is True
    plan_hash = plan_res["content_hash"]

    # Run before approval fails closed via preflight
    unapproved_run = svc.run(str(repo), types=["unit"])
    assert unapproved_run["ok"] is False
    assert unapproved_run["status"] == "preflight_failed"

    # Approve without confirm_human_approval refuses and directs to CLI
    no_confirm = svc.approve(str(repo), plan_hash, confirm_human_approval=False)
    assert no_confirm["ok"] is False
    assert no_confirm["status"] == "confirmation_required"
    assert "asta approve" in no_confirm["cli_command"]

    # Wrong plan hash rejected
    stale = svc.approve(str(repo), "0" * 64, confirm_human_approval=True)
    assert stale["ok"] is False
    assert stale["status"] == "stale_plan"

    # Confirmed approval with matching plan_hash succeeds
    approved = svc.approve(str(repo), plan_hash, confirm_human_approval=True)
    assert approved["ok"] is True

    status_res = svc.status(str(repo))
    assert status_res["ok"] is True
    assert status_res["status"] == "no_runs"


def test_mcp_cli_help_available() -> None:
    """`asta mcp --help` exposes `serve` subcommand."""
    res = CliRunner().invoke(cli, ["mcp", "--help"])
    assert res.exit_code == 0
    assert "serve" in res.output


def test_mcp_lifecycle_init_suggest_draft_status_and_plan_parity(
    tmp_path: Path, monkeypatch
) -> None:
    """MCP tools cover real project lifecycle, safe init/suggest/draft, status run_id, and plan parity."""
    import json

    cwd_dir = tmp_path / "cwd_guard"
    cwd_dir.mkdir()
    monkeypatch.chdir(cwd_dir)

    repo = tmp_path / "demo_repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "pyproject.toml").write_text(
        '[project]\nname="mcpdemo2"\nversion="0.1.0"\ndependencies=["pytest>=8.0"]\n'
        '[tool.pytest.ini_options]\ntestpaths=["tests"]\n',
        encoding="utf-8",
    )
    (repo / "app.py").write_text("def mul(a: int, b: int) -> int:\n    return a * b\n", encoding="utf-8")
    (repo / "tests" / "test_app.py").write_text(
        "from app import mul\ndef test_mul():\n    assert mul(2, 3) == 6\n", encoding="utf-8"
    )

    ws = tmp_path / "ws_parity"
    ws.mkdir()
    server = create_mcp_server(ws)

    def _call(name: str, args: dict) -> dict:
        res = asyncio.run(server.call_tool(name, args))
        assert res.is_error is False
        assert res.structured_content is not None
        return dict(res.structured_content)

    # 1. Init does not write stray literal "-" file in CWD and supports toml/json/yaml
    for fmt in ("toml", "json", "yaml"):
        init_res = _call("asta_init", {"path": str(repo), "output_format": fmt})
        assert init_res["ok"] is True
        assert init_res["format"] == fmt
        assert init_res["output_path"] is None
        assert init_res["content"].strip()
    assert not (cwd_dir / "-").exists()
    assert not (repo / "-").exists()

    # 2. Unregistered http URL returns clean not_found instead of directory error
    unreg = _call("asta_inspect", {"path_or_url": "http://127.0.0.1:49999"})
    assert unreg["ok"] is False
    assert unreg["status"] == "not_found"

    # 3. Real project lifecycle: add -> list -> update -> plan -> approve -> archive -> delete
    added = _call(
        "asta_project_add",
        {
            "path_or_url": str(repo),
            "scope_types": ["unit"],
            "confirm_ownership": True,
        },
    )
    assert added["ok"] is True
    proj_id = added["project_id"]

    listed = _call("asta_project_list", {})
    assert listed["ok"] is True
    assert any(p["id"] == proj_id for p in listed["projects"])

    # Create invalid asta.toml temporarily and confirm asta_plan returns clean invalid_config
    bad_toml = repo / "asta.toml"
    bad_toml.write_text("schema_version = 999\n", encoding="utf-8")
    bad_plan = _call("asta_plan", {"path_or_url": str(repo), "scope_types": ["unit"]})
    assert bad_plan["ok"] is False
    assert bad_plan["status"] == "invalid_config"
    bad_toml.unlink()

    # Plan with M2 parity options (risk_approval, sidecar, service_sidecars, shard)
    plan_res = _call(
        "asta_plan",
        {
            "path_or_url": str(repo),
            "scope_types": ["unit"],
            "plan_name": "mcp-parity-plan",
            "risk_approval": "medium",
            "sidecar": True,
            "start_cmd": "uvicorn app:app --host 0.0.0.0 --port 8000",
            "service_sidecars": ["redis"],
        },
    )
    assert plan_res["ok"] is True
    assert plan_res["plan_name"] == "mcp-parity-plan"

    approved = _call(
        "asta_approve",
        {
            "path_or_url": str(repo),
            "plan_hash": plan_res["content_hash"],
            "confirm_human_approval": True,
        },
    )
    assert approved["ok"] is True

    # Seed a persisted run summary & report directory to verify asta_status(list_runs/run_id) and cleanup
    run_id = "run_mcp_seed_1"
    runs_dir = ws / ".asta" / "projects" / proj_id / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    (runs_dir / f"{run_id}.json").write_text(
        json.dumps(
            {
                "run_id": run_id,
                "run_name": "seeded-run",
                "project_id": proj_id,
                "project_name": added["project_name"],
                "status": "completed",
                "verdict": "Passed in tested scope",
                "quality_disposition": "Accepted",
                "plan_revision": 1,
                "plan_name": "mcp-parity-plan",
                "checks_total": 1,
                "passed_count": 1,
                "failed_count": 0,
                "blocked_count": 0,
            }
        ),
        encoding="utf-8",
    )
    rep_dir = ws / "reports" / run_id
    rep_dir.mkdir(parents=True, exist_ok=True)
    (rep_dir / "report.json").write_text("{}", encoding="utf-8")

    st_list = _call("asta_status", {"path_or_url": str(repo), "list_runs": True})
    assert st_list["ok"] is True and len(st_list["runs"]) == 1
    st_one = _call("asta_status", {"path_or_url": str(repo), "run_id": "seeded-run"})
    assert st_one["ok"] is True and st_one["run_id"] == run_id

    # Archive blocks update, unarchive restores
    archived = _call("asta_project_archive", {"path_or_url": str(repo)})
    assert archived["ok"] is True
    updated = _call(
        "asta_project_update",
        {"path_or_url": str(repo), "status": "active", "scope_types": ["unit", "integration"]},
    )
    assert updated["ok"] is True

    # Delete removes project dir, reports dir, and removes project from asta_project_list without touching repo
    deleted = _call("asta_project_delete", {"path_or_url": str(repo)})
    assert deleted["ok"] is True
    assert not (ws / ".asta" / "projects" / proj_id).exists()
    assert not rep_dir.exists()
    listed_after = _call("asta_project_list", {})
    assert not any(p["id"] == proj_id for p in listed_after["projects"])
    assert (repo / "app.py").exists()

    # 4. Suggest & draft on black-box crawled project use page_contexts and default to .asta/projects/<id>/drafts
    bb = _call(
        "asta_project_add",
        {
            "path_or_url": "http://127.0.0.1:4555",
            "black_box": True,
            "confirm_ownership": True,
            "scope_types": ["ui", "accessibility"],
        },
    )
    assert bb["ok"] is True
    bb_id = bb["project_id"]
    ctx_dir = ws / ".asta" / "projects" / bb_id / "context"
    ctx_dir.mkdir(parents=True, exist_ok=True)
    (ctx_dir / "page_contexts.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "pages": [
                    {
                        "url": "http://127.0.0.1:4555/",
                        "title": "Calculator",
                        "links": [],
                        "forms": [{"action": "/calc", "method": "post", "inputs": [{"name": "expr", "type": "text"}]}],
                        "buttons": [{"text": "Compute"}],
                        "headings": ["PolyCalc"],
                        "status_code": 200,
                        "console_errors": [],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    sug = _call("asta_suggest", {"path_or_url": "http://127.0.0.1:4555"})
    assert sug["ok"] is True and sug["intake_mode"] == "black_box"

    dft = _call("asta_draft", {"path_or_url": "http://127.0.0.1:4555"})
    assert dft["ok"] is True
    assert dft["page_contexts_count"] == 1
    assert Path(dft["output_dir"]).resolve() == (ws / ".asta" / "projects" / bb_id / "drafts").resolve()
    assert (Path(dft["output_dir"]) / "tests" / "e2e" / "crawled_web.spec.ts").exists()
