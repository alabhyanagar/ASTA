#!/usr/bin/env python3
"""
Focused regression tests for ASTA CLI command wiring, approval imports,
and workspace-path propagation.
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
from pathlib import Path

from click.testing import CliRunner

import asta
from apps.cli import main as cli_app_main
from asta.cli import cli, main
from asta.models import Project


def _create_sample_python_project(root: Path) -> Path:
    project_dir = root / "sample_project"
    project_dir.mkdir(parents=True, exist_ok=True)
    (project_dir / "pyproject.toml").write_text(
        '[project]\nname = "sample-project"\nversion = "0.1.0"\n'
        'dependencies = ["pytest>=8.2.0"]\n',
        encoding="utf-8",
    )
    tests_dir = project_dir / "tests"
    tests_dir.mkdir()
    (tests_dir / "test_sample.py").write_text(
        "def test_ok():\n    assert 1 + 1 == 2\n",
        encoding="utf-8",
    )
    return project_dir


class TestCLIWiringAndImports:
    """Verify top-level Click command registration and module imports."""

    def test_api_worker_import_does_not_require_host_docker_sdk(self):
        repo_root = Path(__file__).resolve().parent.parent
        script = """
import importlib.abc
import sys

class BlockDockerSdk(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "docker" or fullname.startswith("docker."):
            raise ModuleNotFoundError("Docker SDK intentionally unavailable")
        return None

sys.meta_path.insert(0, BlockDockerSdk())
import asta.worker.api_worker
assert "asta.cli" not in sys.modules
"""
        subprocess.run(
            [sys.executable, "-c", script],
            cwd=repo_root,
            check=True,
            capture_output=True,
            text=True,
        )

    def test_top_level_help_lists_documented_commands(self):
        runner = CliRunner()
        result = runner.invoke(cli, ["--help"])

        assert result.exit_code == 0
        expected_commands = {
            "project",
            "inspect",
            "plan",
            "approve",
            "run",
            "status",
            "cancel",
            "rerun",
            "report",
        }
        assert expected_commands.issubset(set(cli.commands.keys()))
        assert "sta" not in cli.commands
        for cmd in expected_commands:
            assert cmd in result.output

    def test_project_group_preserves_add_subcommand(self):
        runner = CliRunner()
        result = runner.invoke(cli, ["project", "--help"])

        assert result.exit_code == 0
        assert "add" in result.output
        assert "add" in cli.commands["project"].commands

    def test_apps_cli_entrypoint_exposes_cli_and_main(self):
        assert cli_app_main.cli is cli
        assert cli_app_main.main is main
        assert asta.cli.cli is cli

    def test_no_stale_asta_approval_imports(self):
        repo_root = Path(__file__).resolve().parent.parent
        checked_files = [
            repo_root / "asta" / "cli.py",
            repo_root / "asta" / "recommendation.py",
            *sorted((repo_root / "asta" / "commands").glob("*.py")),
        ]
        for file_path in checked_files:
            tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    assert node.module != "asta.approval", f"Stale import in {file_path}"
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        assert alias.name != "asta.approval", f"Stale import in {file_path}"

    def test_commands_approve_imports_from_recommendation(self):
        from asta.commands import approve as approve_cmd_mod
        from asta.recommendation import approve_command

        assert approve_cmd_mod.approve_command is approve_command


class TestCLIWorkspacePathPropagation:
    """Verify CLI handlers resolve and pass workspace_path explicitly."""

    def test_workspace_path_passed_to_project_load_and_get_runs(self, tmp_path, monkeypatch):
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        sample = _create_sample_python_project(tmp_path)
        monkeypatch.chdir(workspace)

        load_calls = []
        runs_calls = []

        orig_load = Project.load
        orig_get_runs = Project.get_runs

        def spy_load(cls, source_path, workspace_path):
            load_calls.append((source_path, workspace_path))
            return orig_load(source_path, workspace_path)

        def spy_get_runs(workspace_path):
            runs_calls.append(workspace_path)
            return orig_get_runs(workspace_path)

        monkeypatch.setattr(Project, "load", classmethod(spy_load))
        monkeypatch.setattr(Project, "get_runs", staticmethod(spy_get_runs))

        runner = CliRunner()

        add_res = runner.invoke(cli, ["project", "add", str(sample), "--types", "unit"], input="y\n")
        assert add_res.exit_code == 0, add_res.output
        assert "Project created: sample_project" in add_res.output

        load_calls.clear()
        plan_res = runner.invoke(cli, ["plan", str(sample)])
        assert plan_res.exit_code == 0, plan_res.output
        assert load_calls == [(str(sample.resolve()), workspace)]
        saved_project = Project.load(str(sample.resolve()), workspace)
        assert saved_project is not None
        saved_plan = saved_project.get_current_plan(workspace)
        assert saved_plan is not None
        assert saved_plan.plan_revision == 1
        assert len(saved_plan.get_included_checks()) == 1

        load_calls.clear()
        approve_res = runner.invoke(cli, ["approve", str(sample), "--show-plan"])
        assert approve_res.exit_code == 0, approve_res.output
        assert "Plan shown without prompting for approval (--show-plan)." in approve_res.output
        assert load_calls == [(str(sample.resolve()), workspace)]

        load_calls.clear()
        run_res = runner.invoke(cli, ["run", str(sample), "--types", "unit"])
        assert run_res.exit_code != 0, run_res.output
        assert "Approval missing" in run_res.output
        assert "no run record was created" in run_res.output
        assert load_calls == [(str(sample.resolve()), workspace)]

        load_calls.clear()
        runs_calls.clear()
        rerun_res = runner.invoke(cli, ["rerun", str(sample)])
        assert rerun_res.exit_code == 2, rerun_res.output
        assert load_calls == [(str(sample.resolve()), workspace)]
        assert runs_calls == [workspace]

        runs_calls.clear()
        status_res = runner.invoke(cli, ["status"])
        assert status_res.exit_code == 2, status_res.output
        assert runs_calls == [workspace]

        runs_calls.clear()
        cancel_res = runner.invoke(cli, ["cancel"])
        assert cancel_res.exit_code == 2, cancel_res.output
        assert runs_calls == [workspace]

        runs_calls.clear()
        report_res = runner.invoke(cli, ["report"])
        assert report_res.exit_code == 2, report_res.output
        assert runs_calls == [workspace]

    def test_end_to_end_cli_with_relative_paths_and_recorded_run(self, tmp_path, monkeypatch):
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        sample = _create_sample_python_project(workspace)
        monkeypatch.chdir(workspace)

        runner = CliRunner()

        # Add using relative path
        add_res = runner.invoke(cli, ["project", "add", "sample_project", "--types", "unit"], input="y\n")
        assert add_res.exit_code == 0, add_res.output

        inspect_res = runner.invoke(cli, ["inspect", "sample_project"])
        assert inspect_res.exit_code == 0, inspect_res.output
        assert "Detected type: python" in inspect_res.output

        plan_res = runner.invoke(cli, ["plan", "sample_project"])
        assert plan_res.exit_code == 0, plan_res.output
        assert "Project: sample_project" in plan_res.output

        approve_res = runner.invoke(cli, ["approve", "sample_project", "--confirm-all"])
        assert approve_res.exit_code == 0, approve_res.output
        assert "Approved " in approve_res.output
        # Bindings must be written inside workspace/.asta, not target source
        assert (workspace / ".asta" / "recommendations" / "approval_bindings.json").exists()
        assert not (sample / ".asta").exists()

        # Seed a mock run record in the isolated workspace to verify run-reading commands
        project = Project.load(str(sample.resolve()), workspace)
        assert project is not None
        runs_dir = project.get_runs_dir(workspace)
        runs_dir.mkdir(parents=True, exist_ok=True)
        (runs_dir / "run_1.json").write_text(
            json.dumps(
                {
                    "run_id": "run_test_001",
                    "status": "completed",
                    "started": "2026-11-25T12:00:00Z",
                    "completed": "2026-11-25T12:00:05Z",
                    "checks_total": 1,
                    "passed_count": 1,
                    "failed_count": 0,
                    "blocked_count": 0,
                    "unsupported_count": 0,
                }
            ),
            encoding="utf-8",
        )

        status_res = runner.invoke(cli, ["status"])
        assert status_res.exit_code == 0, status_res.output
        assert "run_test_001" in status_res.output

        cancel_res = runner.invoke(cli, ["cancel"])
        assert cancel_res.exit_code == 2, cancel_res.output
        assert "No active run to cancel" in cancel_res.output
        assert "already 'completed'" in cancel_res.output

        from asta.worker.runner import RunExecutionSummary, WorkerRunner

        rerun_calls = []

        def fake_rerun(self, *, project, selected_types, prior_run_id=None, progress_cb=None, flake_check=False):
            rerun_calls.append((project.id, list(selected_types), prior_run_id, flake_check))
            return RunExecutionSummary(
                run_id="run_test_002",
                project_id=project.id,
                project_name=project.name,
                plan_revision=1,
                content_hash="abc123",
                binding_id="bind_test",
                status="completed",
                verdict="Passed in tested scope",
                quality_disposition="Accepted",
                started_at="2026-11-25T12:01:00Z",
                completed_at="2026-11-25T12:01:02Z",
                scope_types=list(selected_types),
                checks_total=1,
                passed_count=1,
                failed_count=0,
                flaky_count=0,
                skipped_count=0,
                blocked_count=0,
                unsupported_count=0,
                inconclusive_count=0,
                error_count=0,
                source_hash_before="hash1",
                source_hash_after="hash1",
                source_unchanged=True,
                worker_started=True,
                cleanup={"cleanup_ok": True},
                unmeasured={"coverage": "not measured", "mutation_score": "not measured"},
                checks=[],
                exit_code=0,
            )

        monkeypatch.setattr(WorkerRunner, "rerun_project", fake_rerun)
        rerun_res = runner.invoke(cli, ["rerun", "sample_project"])
        assert rerun_res.exit_code == 0, rerun_res.output
        assert "Project: sample_project" in rerun_res.output
        assert "Prior run ID: run_test_001" in rerun_res.output
        assert rerun_calls == [(project.id, ["unit"], "run_test_001", False)]

        # Also test flake_check mode
        rerun_calls.clear()
        rerun_res = runner.invoke(cli, ["rerun", "sample_project", "--flake-check"])
        assert rerun_res.exit_code == 0, rerun_res.output
        assert "Flake check" in rerun_res.output
        assert rerun_calls == [(project.id, ["unit"], "run_test_001", True)]

        report_res = runner.invoke(cli, ["report"])
        assert report_res.exit_code == 0, report_res.output
        assert "run_test_001" in report_res.output

    def test_approve_with_included_checks_persists_binding_and_preserves_source(self, tmp_path, monkeypatch):
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        sample = _create_sample_python_project(tmp_path)
        monkeypatch.chdir(workspace)

        runner = CliRunner()
        add_res = runner.invoke(cli, ["project", "add", str(sample), "--types", "unit"], input="y\n")
        assert add_res.exit_code == 0, add_res.output

        project = Project.load(str(sample.resolve()), workspace)
        assert project is not None
        project.scope.types = ["unit"]
        project.save(workspace)

        plan_res = runner.invoke(cli, ["plan", str(sample)])
        assert plan_res.exit_code == 0, plan_res.output

        show_res = runner.invoke(cli, ["approve", str(sample), "--show-plan"])
        assert show_res.exit_code == 0, show_res.output
        assert "Included checks: 1" in show_res.output
        assert not (workspace / ".asta" / "recommendations" / "approval_bindings.json").exists()

        from asta.audit import AuditEventType, AuditLogger
        audit = AuditLogger(workspace / ".asta" / "asta.db")
        assert not any(
            event["event_type"] == AuditEventType.PLAN_APPROVED.value
            for event in audit.query_events(limit=20)
        )
        confirm_res = runner.invoke(cli, ["approve", str(sample), "--confirm-all"])
        assert confirm_res.exit_code == 0, confirm_res.output
        assert "Approved 1 check(s)" in confirm_res.output
        assert any(
            event["event_type"] == AuditEventType.PLAN_APPROVED.value
            for event in audit.query_events(limit=20)
        )

        reloaded = Project.load(str(sample.resolve()), workspace)
        assert reloaded is not None
        assert reloaded.checks_included == ["pytest_unit"]
        assert not (sample / ".asta").exists()

    def test_unregistered_project_handled_without_crash(self, tmp_path, monkeypatch):
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        sample = _create_sample_python_project(tmp_path)
        monkeypatch.chdir(workspace)

        runner = CliRunner()
        for args in (
            ["plan", str(sample)],
            ["approve", str(sample), "--show-plan"],
            ["run", str(sample)],
            ["rerun", str(sample)],
        ):
            res = runner.invoke(cli, args)
            assert res.exit_code == 2, f"{args}: {res.output}"
            assert "Project not found. Run 'asta project add' first." in res.output

    def test_cli_help_and_guidance_use_asta_prefix_without_stale_sta_hints(self, tmp_path, monkeypatch):
        stale_sta_re = re.compile(r"(?<![a-zA-Z0-9_-])sta\s+")
        runner = CliRunner()

        for args in (
            ["--help"],
            ["project", "--help"],
            ["project", "add", "--help"],
            ["project", "update", "--help"],
            ["project", "archive", "--help"],
            ["project", "delete", "--help"],
            ["inspect", "--help"],
            ["plan", "--help"],
            ["approve", "--help"],
            ["run", "--help"],
            ["status", "--help"],
            ["cancel", "--help"],
            ["rerun", "--help"],
            ["report", "--help"],
        ):
            res = runner.invoke(cli, args)
            assert res.exit_code == 0, f"{args}: {res.output}"
            assert not stale_sta_re.search(res.output), f"Stale 'sta' hint in {args}: {res.output}"

        workspace = tmp_path / "workspace"
        workspace.mkdir()
        sample = _create_sample_python_project(tmp_path)
        monkeypatch.chdir(workspace)

        status_empty = runner.invoke(cli, ["status"])
        assert status_empty.exit_code == 2
        assert "asta project add" in status_empty.output
        assert "asta plan" in status_empty.output
        assert not stale_sta_re.search(status_empty.output)

        report_empty = runner.invoke(cli, ["report"])
        assert report_empty.exit_code == 2
        assert "asta project add" in report_empty.output
        assert "asta run" in report_empty.output
        assert "asta status" in report_empty.output
        assert not stale_sta_re.search(report_empty.output)

        cancel_empty = runner.invoke(cli, ["cancel"])
        assert cancel_empty.exit_code == 2
        assert "asta status" in cancel_empty.output
        assert not stale_sta_re.search(cancel_empty.output)

        add_res = runner.invoke(cli, ["project", "add", str(sample), "--types", "unit"], input="y\n")
        assert add_res.exit_code == 0

        run_res = runner.invoke(cli, ["run", str(sample)])
        assert run_res.exit_code != 0
        assert "No saved plan found" in run_res.output
        assert not stale_sta_re.search(run_res.output)

        rerun_empty = runner.invoke(cli, ["rerun", str(sample)])
        assert rerun_empty.exit_code == 2
        assert "asta plan" in rerun_empty.output
        assert not stale_sta_re.search(rerun_empty.output)

    def test_sta_console_alias_preserved_in_pyproject(self):
        import tomllib

        pyproject = Path(__file__).resolve().parent.parent / "pyproject.toml"
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        scripts = data["project"]["scripts"]
        assert scripts["asta"] == "asta.cli:cli"
        assert scripts["sta"] == "asta.cli:cli"




class TestProjectScopeSelection:
    def test_project_add_and_plan_persist_explicit_scope_and_revisions(self, tmp_path, monkeypatch):
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        sample = _create_sample_python_project(tmp_path)
        integration_dir = sample / "tests" / "integration"
        integration_dir.mkdir()
        (integration_dir / "test_checkout.py").write_text(
            "def test_checkout_flow():\n    assert True\n", encoding="utf-8"
        )
        monkeypatch.chdir(workspace)
        runner = CliRunner()

        add_res = runner.invoke(
            cli,
            ["project", "add", str(sample), "--types", "unit,integration"],
            input="y\n",
        )
        assert add_res.exit_code == 0, add_res.output
        project = Project.load(str(sample.resolve()), workspace)
        assert project is not None
        assert project.scope.types == ["unit", "integration"]

        first = runner.invoke(cli, ["plan", str(sample)])
        assert first.exit_code == 0, first.output
        assert "Scope Types: unit, integration" in first.output
        project = Project.load(str(sample.resolve()), workspace)
        plan_one = project.get_current_plan(workspace)
        assert plan_one is not None
        assert any(
            check.capability_id == "pytest_unit" and check.state == "included"
            for check in plan_one.checks
        )
        assert any(
            check.capability_id == "pytest_integration" and check.state == "included"
            for check in plan_one.checks
        )
        assert plan_one.plan_revision == 1

        second = runner.invoke(cli, ["plan", str(sample), "--types", "unit"])
        assert second.exit_code == 0, second.output
        project = Project.load(str(sample.resolve()), workspace)
        assert project.scope.types == ["unit"]
        plan_two = project.get_current_plan(workspace)
        assert plan_two is not None
        assert plan_two.plan_revision == 2
        assert plan_two.scope_types == ["unit"]

    def test_plan_refuses_empty_scope_instead_of_presenting_empty_plan(self, tmp_path, monkeypatch):
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        sample = _create_sample_python_project(tmp_path)
        monkeypatch.chdir(workspace)
        runner = CliRunner()

        add_res = runner.invoke(cli, ["project", "add", str(sample)], input="y\n")
        assert add_res.exit_code == 0, add_res.output

        plan_res = runner.invoke(cli, ["plan", str(sample)])
        assert plan_res.exit_code == 2
        assert "No test scope is selected" in plan_res.output
        project = Project.load(str(sample.resolve()), workspace)
        assert project.get_current_plan(workspace) is None
