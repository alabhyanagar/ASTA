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
