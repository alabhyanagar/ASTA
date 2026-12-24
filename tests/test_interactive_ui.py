"""Tests for ASTA interactive CLI UI shell (`asta ui` and live REPL behavior)."""

from __future__ import annotations

import hashlib
import io
from pathlib import Path

from click.testing import CliRunner
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from rich.console import Console

from asta import __version__
from asta.cli import cli
from asta.evaluator import AttemptEvaluation, AttemptStatus
from asta.ui.shell import AstaInteractiveShell, AstaSlashCompleter
from asta.worker.runner import WorkerRunner


def _make_sample_project(root: Path, name: str = "uiapp") -> Path:
    repo = root / name
    (repo / "tests" / "unit").mkdir(parents=True)
    (repo / "pyproject.toml").write_text(
        f'[project]\nname="{name}"\nversion="0.1.0"\ndependencies=["pytest>=8.0"]\n',
        encoding="utf-8",
    )
    (repo / "app.py").write_text("def double(n: int) -> int:\n    return n * 2\n", encoding="utf-8")
    (repo / "tests" / "unit" / "test_double.py").write_text(
        "from app import double\ndef test_double():\n    assert double(3) == 6\n",
        encoding="utf-8",
    )
    return repo


def _stub_worker(monkeypatch) -> None:
    def _ready(self, run_id: str):
        return True, "ok", {"image": "asta-worker:1.0", "digest": "sha256:ui"}

    def _prep(self, project, checks, source_path, progress_cb=None):
        return {}

    def _attempt(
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
        attempt_id = f"att_{hashlib.sha256(f'{run_id}:{check_id}'.encode()).hexdigest()[:12]}"
        self.state_machine.engine.create_attempt(attempt_id, check_id, attempt_num, worker_id)
        self.state_machine.engine.complete_attempt(
            attempt_id=attempt_id,
            state=AttemptStatus.PASSED.value,
            exit_code=0,
            stdout="1 passed",
            stderr="",
            duration_seconds=1,
            evidence_hash=hashlib.sha256(attempt_id.encode()).hexdigest(),
        )
        ev = AttemptEvaluation(
            status=AttemptStatus.PASSED,
            expectation_source="test_exit_code",
            reason="Passed in interactive test stub",
            evidence_verified=True,
            authoritative_oracle=True,
        )
        return (
            ev,
            {
                "attempt_id": attempt_id,
                "attempt_number": attempt_num,
                "status": AttemptStatus.PASSED.value,
                "exit_code": 0,
                "duration_seconds": 1.0,
                "reason": ev.reason,
                "artifacts": {},
            },
            {"attempt_id": attempt_id, "cleanup_ok": True},
        )

    monkeypatch.setattr(WorkerRunner, "_check_docker_worker_ready", _ready)
    monkeypatch.setattr(WorkerRunner, "_prepare_environments", _prep)
    monkeypatch.setattr(WorkerRunner, "_execute_single_attempt", _attempt)


def test_bare_asta_non_tty_still_prints_help() -> None:
    runner = CliRunner()
    res = runner.invoke(cli, [])
    assert res.exit_code == 0, res.output
    assert "Usage:" in res.output
    assert "ui" in res.output


def test_interactive_shell_header_help_pickers_run_and_diff(tmp_path: Path, monkeypatch) -> None:
    workspace = tmp_path / "ws_ui"
    workspace.mkdir()
    proj_one = _make_sample_project(tmp_path, "proj_one")
    proj_two = _make_sample_project(tmp_path, "proj_two")
    monkeypatch.chdir(workspace)
    _stub_worker(monkeypatch)

    cli_runner = CliRunner()
    for p in (proj_one, proj_two):
        assert (
            cli_runner.invoke(
                cli,
                ["project", "add", str(p), "--types", "unit", "--confirm-ownership", "--json"],
            ).exit_code
            == 0
        )

    assert (
        cli_runner.invoke(
            cli, ["plan", str(proj_two), "--types", "unit", "--name", "smoke-v1", "--json"]
        ).exit_code
        == 0
    )
    assert (
        cli_runner.invoke(cli, ["approve", str(proj_two), "--confirm-all", "--json"]).exit_code
        == 0
    )
    assert (
        cli_runner.invoke(
            cli, ["plan", str(proj_two), "--types", "unit", "--name", "smoke-v2", "--json"]
        ).exit_code
        == 0
    )

    scripted_inputs = iter(
        [
            "/help",
            "/unknown-cmd",
            "/projects",
            "2",  # Switch active project to proj_two
            "/plans",
            "1",  # Switch back to approved smoke-v1 plan
            "/run",
            "run-one",  # Interactive optional run name prompt
            "/run --name run-two",  # Explicit flag skips prompt
            "/runs",
            "/diff",
            "1",
            "2",
            "project list --json",
            "run unit and api tests",
            "/exit",
        ]
    )
    out = io.StringIO()
    console = Console(file=out, force_terminal=False, no_color=True, width=140)
    shell = AstaInteractiveShell(
        workspace_path=workspace,
        console=console,
        read_line=lambda _prompt: next(scripted_inputs),
        confirm_fn=lambda _q, _d: False,
    )
    rc = shell.run()
    assert rc == 0

    rendered = out.getvalue()
    assert f"ASTA Interactive Shell v{__version__}" in rendered
    assert "ASTA Interactive Commands" in rendered
    assert "Unknown slash command '/unknown-cmd'" in rendered
    assert "Active project: proj_two" in rendered
    assert "Selected Plan Revision 1 (smoke-v1)" in rendered
    assert "Run Name: run-one" in rendered
    assert "Run Name: run-two" in rendered
    assert "Run Comparison:" in rendered
    assert '"command": "project.list"' in rendered
    assert "NL Scope Proposal" in rendered


def test_slash_completer_suggests_commands_plans_and_runs(tmp_path: Path, monkeypatch) -> None:
    workspace = tmp_path / "ws_comp"
    workspace.mkdir()
    repo = _make_sample_project(tmp_path, "comp_app")
    monkeypatch.chdir(workspace)
    _stub_worker(monkeypatch)

    runner = CliRunner()
    assert (
        runner.invoke(
            cli, ["project", "add", str(repo), "--types", "unit", "--confirm-ownership", "--json"]
        ).exit_code
        == 0
    )
    assert (
        runner.invoke(
            cli, ["plan", str(repo), "--types", "unit", "--name", "baseline-plan", "--json"]
        ).exit_code
        == 0
    )
    assert runner.invoke(cli, ["approve", str(repo), "--confirm-all", "--json"]).exit_code == 0
    assert (
        runner.invoke(cli, ["run", str(repo), "--name", "alpha-run", "--json"]).exit_code == 0
    )

    shell = AstaInteractiveShell(
        workspace_path=workspace,
        console=Console(file=io.StringIO(), force_terminal=False, no_color=True),
    )
    completer = AstaSlashCompleter(shell)

    slash_cmds = [c.text for c in completer.get_completions(Document("/pl"), CompleteEvent())]
    assert "/plan" in slash_cmds
    assert "/plans" in slash_cmds

    plan_args = [c.text for c in completer.get_completions(Document("/plan base"), CompleteEvent())]
    assert "baseline-plan" in plan_args

    diff_args = [c.text for c in completer.get_completions(Document("/diff al"), CompleteEvent())]
    assert "alpha-run" in diff_args


def test_shell_windows_tokens_approve_and_inspect_options(tmp_path: Path, monkeypatch) -> None:
    import os

    from asta.models import Project
    from asta.ui.shell import _split_shell_tokens

    real_os_name = os.name
    monkeypatch.setattr(os, "name", "nt")
    tokens = _split_shell_tokens(r"/add D:\Alabhya\ASTA\polycalc --types unit")
    assert tokens == ["/add", r"D:\Alabhya\ASTA\polycalc", "--types", "unit"]
    quoted = _split_shell_tokens(r"/add 'D:\Alabhya\My App' --confirm-ownership")
    assert quoted == ["/add", r"D:\Alabhya\My App", "--confirm-ownership"]
    # Restore before exercising the CLI: a leaked os.name="nt" breaks
    # pathlib on POSIX hosts (this test previously only passed on Windows).
    monkeypatch.setattr(os, "name", real_os_name)

    workspace = tmp_path / "ws_ux"
    workspace.mkdir()
    repo = _make_sample_project(tmp_path, "ux_app")
    monkeypatch.chdir(workspace)
    runner = CliRunner()
    assert (
        runner.invoke(
            cli, ["project", "add", str(repo), "--types", "unit", "--confirm-ownership", "--json"]
        ).exit_code
        == 0
    )
    assert (
        runner.invoke(
            cli, ["plan", str(repo), "--types", "unit", "--name", "unit-test-plan-1", "--json"]
        ).exit_code
        == 0
    )
    assert (
        runner.invoke(
            cli,
            [
                "project",
                "add",
                "http://127.0.0.1:3000",
                "--black-box",
                "--confirm-ownership",
                "--types",
                "ui",
                "--json",
            ],
        ).exit_code
        == 0
    )

    out = io.StringIO()
    shell = AstaInteractiveShell(
        workspace_path=workspace,
        console=Console(file=out, force_terminal=False, no_color=True),
    )
    shell.active_project_id = Project.load(str(repo), workspace).id
    # Approve active project's named plan via positional shorthand
    injected_approve = shell._inject_project_if_missing("approve", ["unit-test-plan-1", "--confirm-all"])
    assert injected_approve[0] == "approve"
    assert "--plan" in injected_approve
    assert "unit-test-plan-1" in injected_approve

    # `--max-pages 15` must not fool positional path detection on /inspect
    shell.active_project_id = Project.load("http://127.0.0.1:3000", workspace).id
    injected_inspect = shell._inject_project_if_missing("inspect", ["--crawl", "--max-pages", "15"])
    assert injected_inspect[:2] == ["inspect", "http://127.0.0.1:3000"]

    # Unregistered loopback alias URL fails cleanly with port hint, not "directory does not exist"
    bad_inspect = runner.invoke(cli, ["inspect", "http://localhost:3000", "--crawl"])
    assert bad_inspect.exit_code != 0
    assert "not registered" in bad_inspect.output
    assert "http://127.0.0.1:3000" in bad_inspect.output


def test_shell_boolean_flags_and_cross_project_report_run_id(tmp_path: Path, monkeypatch) -> None:
    from asta.models import Project

    workspace = tmp_path / "ws_shell_opts"
    workspace.mkdir()
    repo = _make_sample_project(tmp_path, "shell_opts_app")
    monkeypatch.chdir(workspace)
    runner = CliRunner()
    assert (
        runner.invoke(
            cli, ["project", "add", str(repo), "--types", "unit", "--confirm-ownership", "--json"]
        ).exit_code
        == 0
    )

    out = io.StringIO()
    shell = AstaInteractiveShell(
        workspace_path=workspace,
        console=Console(file=out, force_terminal=False, no_color=True),
    )
    proj = Project.load(str(repo), workspace)
    assert proj is not None
    shell.active_project_id = proj.id

    # Boolean flags on /run and /rerun must NOT swallow the project path position
    injected_run = shell._inject_project_if_missing(
        "run", ["--fail-fast", "--keep-artifacts-on-fail"]
    )
    assert injected_run == ["run", str(Path(proj.source_path)), "--fail-fast", "--keep-artifacts-on-fail"]

    injected_rerun = shell._inject_project_if_missing("rerun", ["--fail-fast"])
    assert injected_rerun == ["rerun", str(Path(proj.source_path)), "--fail-fast"]

    # `/add <path>` must remain plain without bogus --name consuming tokens
    from asta.ui.shell import _VALUE_OPTIONS

    assert "--name" not in _VALUE_OPTIONS["add"]

    # `/report --run-id <other>` must NOT force active project so cross-project lookups work
    injected_report = shell._inject_project_if_missing(
        "report", ["--run-id", "other-project-run", "--format", "html"]
    )
    assert injected_report == ["report", "--run-id", "other-project-run", "--format", "html"]


def test_wave3_shell_diff_runs_and_rich_escaping(tmp_path: Path) -> None:
    """Wave 3.5: /diff filters --project, /runs forwards --json, Rich brackets escaped, /init & /mcp listed."""
    from asta.models import Project
    from asta.ui.shell import SLASH_COMMANDS, AstaInteractiveShell

    cmds = {c for c, _, _ in SLASH_COMMANDS}
    assert {"/init", "/mcp"} <= cmds

    ws = tmp_path / "ws"
    ws.mkdir()
    repo = tmp_path / "proj"
    repo.mkdir()
    proj = Project.create(str(repo), ws, scope_types=["unit"], name="demo")
    proj.ownership_confirmed = True
    proj.save(ws)

    invoked: list[list[str]] = []
    shell = AstaInteractiveShell(workspace_path=ws)
    shell.active_project_id = proj.id
    shell._invoke_cli = lambda argv: invoked.append(list(argv)) or 0  # type: ignore[method-assign]

    shell._handle_diff(["--project", "p1", "run_a", "run_b", "--json"])
    assert invoked[-1] == ["diff", "run_a", "run_b", "--project", "p1", "--json"]

    shell._handle_runs(["--json"])
    assert invoked[-1] == ["status", str(Path(proj.source_path)), "--list", "--json"]

    # Rich markup in unknown slash command doesn't crash parser
    shell.process_input("/[red]bad")

