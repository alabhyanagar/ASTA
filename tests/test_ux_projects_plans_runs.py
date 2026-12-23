"""Tests for ASTA v1.3.1 CLI UX improvements: project list, multi-plan selection, named runs, and sta removal."""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import tomllib
from pathlib import Path

from click.testing import CliRunner

from asta.cli import cli
from asta.evaluator import AttemptEvaluation, AttemptStatus
from asta.mcp_server import AstaMCPService, create_mcp_server
from asta.worker.runner import WorkerRunner


def _make_python_repo(root: Path, name: str = "demoapp") -> Path:
    repo = root / name
    (repo / "tests" / "unit").mkdir(parents=True)
    (repo / "tests" / "integration").mkdir(parents=True)
    (repo / "pyproject.toml").write_text(
        f'[project]\nname="{name}"\nversion="0.1.0"\ndependencies=["pytest>=8.0"]\n',
        encoding="utf-8",
    )
    (repo / "app.py").write_text(
        "def add(a: int, b: int) -> int:\n    return a + b\n",
        encoding="utf-8",
    )
    (repo / "tests" / "unit" / "test_unit.py").write_text(
        "from app import add\ndef test_add():\n    assert add(1, 2) == 3\n",
        encoding="utf-8",
    )
    (repo / "tests" / "integration" / "test_int.py").write_text(
        "def test_integration_flow():\n    assert True\n",
        encoding="utf-8",
    )
    return repo


def _stub_fast_worker(monkeypatch, *, pass_status: bool = True) -> None:
    """Stub container creation inside WorkerRunner while exercising real preflight, SQLite, and reporting."""

    def _ready(self, run_id: str):
        return True, "ok", {"image": "asta-worker:1.0", "digest": "sha256:stub"}

    def _prep_envs(self, project, checks, source_path, progress_cb=None):
        return {}

    def _single_attempt(
        self,
        *,
        run_id: str,
        worker_id: str,
        check_id: str,
        attempt_num: int,
        plan_check,
        source_path: Path,
        image_prov: dict,
        explicit_timeout_assertion: bool,
        cancel_check,
        **kwargs,
    ):
        attempt_id = f"att_{hashlib.sha256(f'{run_id}:{check_id}:{attempt_num}'.encode()).hexdigest()[:12]}"
        self.state_machine.engine.create_attempt(attempt_id, check_id, attempt_num, worker_id)
        status = AttemptStatus.PASSED if pass_status else AttemptStatus.FAILED
        self.state_machine.engine.complete_attempt(
            attempt_id=attempt_id,
            state=status.value,
            exit_code=0 if pass_status else 1,
            stdout="1 passed" if pass_status else "1 failed",
            stderr="",
            duration_seconds=1,
            evidence_hash=hashlib.sha256(attempt_id.encode()).hexdigest(),
            error_message=None if pass_status else "Assertion failed",
        )
        ev = AttemptEvaluation(
            status=status,
            expectation_source="test_exit_code",
            reason="Passed in test worker" if pass_status else "Failed in test worker",
            evidence_verified=True,
            authoritative_oracle=True,
        )
        record = {
            "attempt_id": attempt_id,
            "attempt_number": attempt_num,
            "status": status.value,
            "exit_code": 0 if pass_status else 1,
            "duration_seconds": 1.0,
            "reason": ev.reason,
            "artifacts": {},
        }
        cleanup = {"attempt_id": attempt_id, "cleanup_ok": True}
        return ev, record, cleanup

    monkeypatch.setattr(WorkerRunner, "_check_docker_worker_ready", _ready)
    monkeypatch.setattr(WorkerRunner, "_prepare_environments", _prep_envs)
    monkeypatch.setattr(WorkerRunner, "_execute_single_attempt", _single_attempt)


def test_sta_alias_removed_from_docs_and_cli() -> None:
    root = Path(__file__).resolve().parent.parent
    pyproject_data = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject_data["project"]["scripts"] == {"asta": "asta.cli:cli"}
    assert pyproject_data["project"]["version"] == "2.0.0"

    user_guide = (root / "docs" / "reference" / "CLI_USER_GUIDE.md").read_text(encoding="utf-8")
    cmd_ref = (root / "docs" / "reference" / "ASTA_ALL_COMMANDS_REFERENCE.txt").read_text(encoding="utf-8")
    assert "v2.0.0" in user_guide
    assert "v2.0.0" in cmd_ref
    assert "asta fix" in user_guide
    assert "asta fix" in cmd_ref
    assert "alias: `sta`" not in user_guide
    assert "alias: sta" not in cmd_ref
    assert "asta project list" in user_guide
    assert "asta project list" in cmd_ref


def test_project_list_command_empty_filters_and_json(tmp_path: Path, monkeypatch) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    monkeypatch.chdir(workspace)
    runner = CliRunner()

    empty_res = runner.invoke(cli, ["project", "list"])
    assert empty_res.exit_code == 0, empty_res.output
    assert "No ASTA projects found" in empty_res.output

    app_a = _make_python_repo(tmp_path, "alpha")
    app_b = _make_python_repo(tmp_path, "beta")

    assert (
        runner.invoke(
            cli,
            ["project", "add", str(app_a), "--types", "unit", "--confirm-ownership", "--json"],
        ).exit_code
        == 0
    )
    assert (
        runner.invoke(
            cli,
            ["project", "add", str(app_b), "--types", "unit,integration", "--confirm-ownership", "--json"],
        ).exit_code
        == 0
    )
    assert (
        runner.invoke(
            cli,
            [
                "project",
                "add",
                "https://staging.example.com",
                "--black-box",
                "--types",
                "api",
                "--confirm-ownership",
                "--json",
            ],
        ).exit_code
        == 0
    )
    assert runner.invoke(cli, ["project", "archive", str(app_b), "--json"]).exit_code == 0

    all_res = runner.invoke(cli, ["project", "list"])
    assert all_res.exit_code == 0, all_res.output
    assert "alpha" in all_res.output
    assert "beta" in all_res.output
    assert "staging.example.com" in all_res.output

    json_active = runner.invoke(cli, ["project", "list", "--status", "active", "--json"])
    assert json_active.exit_code == 0, json_active.output
    payload_active = json.loads(json_active.stdout)
    assert payload_active["command"] == "project.list"
    assert payload_active["data"]["count"] == 2
    assert {p["name"] for p in payload_active["data"]["projects"]} == {"alpha", "staging.example.com"}

    json_archived = runner.invoke(cli, ["project", "list", "--status", "archived", "--json"])
    assert json_archived.exit_code == 0, json_archived.output
    payload_archived = json.loads(json_archived.stdout)
    assert payload_archived["data"]["count"] == 1
    assert payload_archived["data"]["projects"][0]["name"] == "beta"


def test_multi_plan_create_list_select_and_approve_preserved(tmp_path: Path, monkeypatch) -> None:
    workspace = tmp_path / "ws_plans"
    workspace.mkdir()
    repo = _make_python_repo(tmp_path, "planproj")
    monkeypatch.chdir(workspace)
    _stub_fast_worker(monkeypatch, pass_status=True)
    runner = CliRunner()

    assert (
        runner.invoke(
            cli,
            ["project", "add", str(repo), "--types", "unit,integration", "--confirm-ownership", "--json"],
        ).exit_code
        == 0
    )

    # Reject purely numeric or duplicate plan names cleanly
    bad_num = runner.invoke(cli, ["plan", str(repo), "--types", "unit", "--name", "123", "--json"])
    assert bad_num.exit_code == 2

    p1 = runner.invoke(cli, ["plan", str(repo), "--types", "unit", "--name", "unit-fast", "--json"])
    assert p1.exit_code == 0, p1.output
    p1_data = json.loads(p1.stdout)["data"]
    assert p1_data["plan_revision"] == 1
    assert p1_data["plan_name"] == "unit-fast"

    assert runner.invoke(cli, ["approve", str(repo), "--confirm-all", "--json"]).exit_code == 0

    dup = runner.invoke(cli, ["plan", str(repo), "--types", "unit", "--name", "unit-fast", "--json"])
    assert dup.exit_code == 2

    p2 = runner.invoke(
        cli,
        ["plan", str(repo), "--types", "unit,integration", "--name", "full-suite", "--json"],
    )
    assert p2.exit_code == 0, p2.output
    p2_data = json.loads(p2.stdout)["data"]
    assert p2_data["plan_revision"] == 2
    assert p2_data["plan_name"] == "full-suite"

    # Listing shows rev 1 still approved while rev 2 is active and pending
    list_res = runner.invoke(cli, ["plan", str(repo), "--list", "--json"])
    assert list_res.exit_code == 0, list_res.output
    plans = json.loads(list_res.stdout)["data"]["plans"]
    assert len(plans) == 2
    assert plans[0]["plan_name"] == "unit-fast"
    assert plans[0]["approval_status"] == "approved"
    assert plans[0]["active"] is False
    assert plans[1]["plan_name"] == "full-suite"
    assert plans[1]["approval_status"] == "pending"
    assert plans[1]["active"] is True

    # Approve rev 2 via --plan full-suite or select rev 1 back
    sel = runner.invoke(cli, ["plan", str(repo), "--select", "unit-fast", "--json"])
    assert sel.exit_code == 0, sel.output
    sel_data = json.loads(sel.stdout)["data"]
    assert sel_data["plan_revision"] == 1
    assert sel_data["approved"] is True

    # Creating a new plan while active=rev 1 gets rev 3 without overwriting plan_2.json
    p3 = runner.invoke(cli, ["plan", str(repo), "--types", "unit", "--name", "third-rev", "--json"])
    assert p3.exit_code == 0, p3.output
    assert json.loads(p3.stdout)["data"]["plan_revision"] == 3

    # Run targeting earlier approved rev 1 with --plan unit-fast works without re-approving
    run_rev1 = runner.invoke(
        cli, ["run", str(repo), "--plan", "unit-fast", "--name", "fast-baseline", "--json"]
    )
    assert run_rev1.exit_code == 0, run_rev1.output
    run_payload = json.loads(run_rev1.stdout)["data"]
    assert run_payload["plan_revision"] == 1
    assert run_payload["run_name"] == "fast-baseline"
    assert run_payload["scope_types"] == ["unit"]

    # Approve plan 2 directly without switching active selection, then run --plan full-suite
    app2 = runner.invoke(
        cli, ["approve", str(repo), "--plan", "full-suite", "--confirm-all", "--json"]
    )
    assert app2.exit_code == 0, app2.output
    run_rev2 = runner.invoke(
        cli, ["run", str(repo), "--plan", "full-suite", "--name", "full-pr", "--json"]
    )
    assert run_rev2.exit_code == 0, run_rev2.output
    assert json.loads(run_rev2.stdout)["data"]["plan_revision"] == 2


def test_named_runs_sqlite_migration_status_list_diff_and_report(tmp_path: Path, monkeypatch) -> None:
    workspace = tmp_path / "ws_runs"
    workspace.mkdir()
    # Pre-seed an older SQLite DB without run_name column to verify idempotent ALTER TABLE migration
    db_dir = workspace / ".asta"
    db_dir.mkdir(parents=True)
    with sqlite3.connect(db_dir / "asta.db") as conn:
        conn.execute(
            """
            CREATE TABLE run_state_machine (
                run_id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL,
                plan_revision INTEGER NOT NULL,
                content_hash TEXT NOT NULL,
                state TEXT NOT NULL,
                scope_types_json TEXT NOT NULL,
                risk_approval TEXT NOT NULL,
                checks_total INTEGER DEFAULT 0,
                checks_completed INTEGER DEFAULT 0,
                checks_failed INTEGER DEFAULT 0,
                checks_blocked INTEGER DEFAULT 0,
                checks_unsupported INTEGER DEFAULT 0,
                started_at TEXT,
                completed_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                worker_id TEXT,
                metadata_json TEXT,
                partial_reason TEXT
            )
            """
        )

    repo_a = _make_python_repo(tmp_path, "service_a")
    repo_b = _make_python_repo(tmp_path, "service_b")
    monkeypatch.chdir(workspace)
    runner = CliRunner()

    for repo in (repo_a, repo_b):
        assert (
            runner.invoke(
                cli,
                ["project", "add", str(repo), "--types", "unit", "--confirm-ownership", "--json"],
            ).exit_code
            == 0
        )
        assert runner.invoke(cli, ["plan", str(repo), "--types", "unit", "--json"]).exit_code == 0
        assert runner.invoke(cli, ["approve", str(repo), "--confirm-all", "--json"]).exit_code == 0

    _stub_fast_worker(monkeypatch, pass_status=False)
    r1 = runner.invoke(cli, ["run", str(repo_a), "--name", "baseline", "--json"])
    assert r1.exit_code == 1, r1.output  # expected check failure exit 1
    r1_data = json.loads(r1.stdout)["data"]
    assert r1_data["run_name"] == "baseline"

    # Duplicate name within same project must be rejected with exit code 2
    _stub_fast_worker(monkeypatch, pass_status=True)
    dup = runner.invoke(cli, ["run", str(repo_a), "--name", "baseline", "--json"])
    assert dup.exit_code == 2

    # Second run on repo_a succeeds (Pass)
    r2 = runner.invoke(cli, ["run", str(repo_a), "--name", "after-fix", "--json"])
    assert r2.exit_code == 0, r2.output
    assert json.loads(r2.stdout)["data"]["run_name"] == "after-fix"

    # Same run_name "baseline" on a different project (repo_b) is permitted
    r3 = runner.invoke(cli, ["run", str(repo_b), "--name", "baseline", "--json"])
    assert r3.exit_code == 0, r3.output

    # Verify SQLite column migrated and recorded run_name
    with sqlite3.connect(db_dir / "asta.db") as conn:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(run_state_machine)").fetchall()}
        assert "run_name" in cols
        row = conn.execute(
            "SELECT run_name FROM run_state_machine WHERE run_id = ?", (r1_data["run_id"],)
        ).fetchone()
        assert row is not None and row[0] == "baseline"

    # `asta status --list` lists runs cleanly with Run Name & Run ID
    status_list = runner.invoke(cli, ["status", str(repo_a), "--list"])
    assert status_list.exit_code == 0, status_list.output
    assert "baseline" in status_list.output
    assert "after-fix" in status_list.output
    assert r1_data["run_id"] in status_list.output

    status_list_json = runner.invoke(cli, ["status", "--list", "--json"])
    assert status_list_json.exit_code == 0
    assert json.loads(status_list_json.stdout)["data"]["count"] == 3

    # `asta diff` without --project detects ambiguous shared run_name across repo_a and repo_b
    ambig = runner.invoke(cli, ["diff", "baseline", "after-fix", "--json"])
    assert ambig.exit_code == 2
    assert json.loads(ambig.stdout)["error"]["code"] == "ambiguous_run_reference"

    # Disambiguated with --project resolves run names cleanly and shows fix
    diff_ok = runner.invoke(
        cli, ["diff", "baseline", "after-fix", "--project", str(repo_a), "--json"]
    )
    assert diff_ok.exit_code == 0, diff_ok.output
    diff_data = json.loads(diff_ok.stdout)["data"]
    assert len(diff_data["fixes"]) == 1

    # `asta report --run-id` accepts run_name with --project disambiguation
    rep_ok = runner.invoke(
        cli,
        ["report", str(repo_a), "--run-id", "baseline", "--format", "json", "--json"],
    )
    assert rep_ok.exit_code == 0, rep_ok.output
    assert json.loads(rep_ok.stdout)["data"]["run_id"] == r1_data["run_id"]

    # `asta status --run-id` resolves run_name / run_id across JSON and non-JSON modes
    st_ok = runner.invoke(cli, ["status", str(repo_a), "--run-id", "baseline", "--json"])
    assert st_ok.exit_code == 0, st_ok.output
    assert json.loads(st_ok.stdout)["data"]["run_id"] == r1_data["run_id"]

    st_miss = runner.invoke(cli, ["status", str(repo_a), "--run-id", "does-not-exist"])
    assert st_miss.exit_code == 2
    assert "not found" in st_miss.output.lower()

    # `asta cancel --run-id` on completed run or unknown run fails cleanly with visible non-JSON message
    cn_done = runner.invoke(cli, ["cancel", str(repo_a), "--run-id", "baseline"])
    assert cn_done.exit_code == 2
    assert "already" in cn_done.output.lower()

    cn_miss = runner.invoke(cli, ["cancel", str(repo_a), "--run-id", "nope"])
    assert cn_miss.exit_code == 2
    assert "not found" in cn_miss.output.lower()

    # `asta init --format json|yaml` emits schema-v1 compatible configs (max_workers == 1)
    import jsonschema
    import yaml

    from asta.schema import ASTA_TOML_SCHEMA

    init_json = runner.invoke(
        cli, ["init", str(repo_a), "--format", "json", "--output", str(workspace / "out.json"), "--json"]
    )
    assert init_json.exit_code == 0, init_json.output
    parsed_json = json.loads((workspace / "out.json").read_text(encoding="utf-8"))
    jsonschema.validate(instance=parsed_json, schema=ASTA_TOML_SCHEMA)
    assert parsed_json["execution"]["max_workers"] == 1

    init_yaml = runner.invoke(
        cli, ["init", str(repo_a), "--format", "yaml", "--output", str(workspace / "out.yaml"), "--json"]
    )
    assert init_yaml.exit_code == 0, init_yaml.output
    parsed_yaml = yaml.safe_load((workspace / "out.yaml").read_text(encoding="utf-8"))
    jsonschema.validate(instance=parsed_yaml, schema=ASTA_TOML_SCHEMA)
    assert parsed_yaml["execution"]["max_workers"] == 1


def test_mcp_multi_plan_tools_and_params(tmp_path: Path) -> None:
    workspace = tmp_path / "ws_mcp"
    workspace.mkdir()
    repo = _make_python_repo(tmp_path, "mcpproj")
    from asta.models import project_add_command

    project_add_command(str(repo), scope_types=["unit"], workspace_path=workspace, confirm_ownership=True)
    server = create_mcp_server(workspace)
    tool_names = {t.name for t in asyncio.run(server.list_tools())}
    assert {"asta_list_plans", "asta_select_plan"}.issubset(tool_names)

    svc = AstaMCPService(workspace_path=workspace)
    p1 = svc.plan(str(repo), scope_types=["unit"], plan_name="unit-plan")
    assert p1["ok"] and p1["plan_name"] == "unit-plan"
    p2 = svc.plan(str(repo), scope_types=["unit", "integration"], plan_name="full-plan")
    assert p2["ok"] and p2["plan_revision"] == 2

    listed = svc.list_plans(str(repo))
    assert listed["ok"] and listed["count"] == 2

    switched = svc.select_plan(str(repo), "unit-plan")
    assert switched["ok"] and switched["plan_revision"] == 1

    app = svc.approve(
        str(repo),
        p1["content_hash"],
        confirm_human_approval=True,
        plan_selector="unit-plan",
    )
    assert app["ok"] is True
