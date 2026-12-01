"""Unit and integration tests for M1b planning, selector de-duplication, and approval binding."""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from asta.adapters.manifest import AdapterRegistry
from asta.cli import cli
from asta.models import Project
from asta.recommendation import ApprovalBinding
from asta.worker.runner import (
    BlockedExecutionError,
    PreflightError,
    WorkerRunner,
    validate_approval_and_execution_bindings,
)
from asta.worker.subprocess_sandbox import SubprocessSandbox


def _make_python_tree(
    root: Path,
    *,
    with_unit_dir: bool = True,
    with_integration_dir: bool = True,
    flat_tests: bool = False,
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\nrequires-python = ">=3.12"\n'
        '[project.optional-dependencies]\ntest = ["pytest>=8.0"]\n'
        '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n',
        encoding="utf-8",
    )
    (root / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    tests_dir = root / "tests"
    tests_dir.mkdir(exist_ok=True)

    if flat_tests:
        (tests_dir / "test_integration.py").write_text("def test_ok():\n    assert 1 == 1\n", encoding="utf-8")
        return root

    if with_unit_dir:
        unit_dir = tests_dir / "unit"
        unit_dir.mkdir(exist_ok=True)
        (unit_dir / "test_math.py").write_text("def test_add():\n    assert 1 + 1 == 2\n", encoding="utf-8")
    else:
        (tests_dir / "test_root_unit.py").write_text("def test_root():\n    assert True\n", encoding="utf-8")

    if with_integration_dir:
        int_dir = tests_dir / "integration"
        int_dir.mkdir(exist_ok=True)
        (int_dir / "test_flow.py").write_text("def test_flow():\n    assert 2 + 2 == 4\n", encoding="utf-8")
    return root


class TestDuplicatePytestAvoidance:
    def test_disjoint_unit_and_integration_directories(self, tmp_path: Path, monkeypatch):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        proj_dir = _make_python_tree(tmp_path / "proj_disjoint", with_unit_dir=True, with_integration_dir=True)
        monkeypatch.chdir(workspace)
        runner = CliRunner()

        assert runner.invoke(cli, ["project", "add", str(proj_dir), "--types", "unit,integration"], input="y\n").exit_code == 0
        assert runner.invoke(cli, ["plan", str(proj_dir)]).exit_code == 0

        project = Project.load(str(proj_dir.resolve()), workspace)
        plan = project.get_current_plan(workspace)
        assert plan is not None
        by_cap = {c.capability_id: c for c in plan.checks}
        assert by_cap["pytest_unit"].state == "included"
        assert by_cap["pytest_unit"].execution_spec["selectors"] == ["tests/unit"]
        assert by_cap["pytest_unit"].execution_spec["ignore_paths"] == []

        assert by_cap["pytest_integration"].state == "included"
        assert by_cap["pytest_integration"].execution_spec["selectors"] == ["tests/integration"]
        assert by_cap["pytest_integration"].execution_spec["ignore_paths"] == []

    def test_root_tests_plus_integration_uses_ignore_path(self, tmp_path: Path, monkeypatch):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        proj_dir = _make_python_tree(tmp_path / "proj_mixed", with_unit_dir=False, with_integration_dir=True)
        monkeypatch.chdir(workspace)
        runner = CliRunner()

        assert runner.invoke(cli, ["project", "add", str(proj_dir), "--types", "unit,integration"], input="y\n").exit_code == 0
        assert runner.invoke(cli, ["plan", str(proj_dir)]).exit_code == 0

        project = Project.load(str(proj_dir.resolve()), workspace)
        plan = project.get_current_plan(workspace)
        by_cap = {c.capability_id: c for c in plan.checks}
        assert by_cap["pytest_unit"].state == "included"
        assert by_cap["pytest_unit"].execution_spec["selectors"] == ["tests"]
        assert by_cap["pytest_unit"].execution_spec["ignore_paths"] == ["tests/integration"]
        assert "--ignore=tests/integration" in by_cap["pytest_unit"].execution_spec["command_argv"]
        assert by_cap["pytest_integration"].execution_spec["selectors"] == ["tests/integration"]

    def test_flat_unseparable_suite_represented_once_and_integration_unsupported(self, tmp_path: Path, monkeypatch):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        proj_dir = _make_python_tree(tmp_path / "proj_flat", flat_tests=True)
        monkeypatch.chdir(workspace)
        runner = CliRunner()

        assert runner.invoke(cli, ["project", "add", str(proj_dir), "--types", "unit,integration"], input="y\n").exit_code == 0
        assert runner.invoke(cli, ["plan", str(proj_dir)]).exit_code == 0

        project = Project.load(str(proj_dir.resolve()), workspace)
        plan = project.get_current_plan(workspace)
        by_cap = {c.capability_id: c for c in plan.checks}
        assert by_cap["pytest_unit"].state == "included"
        assert by_cap["pytest_unit"].execution_spec["selectors"] == ["tests"]
        assert by_cap["pytest_integration"].state == "unsupported"
        assert "duplicate execution" in by_cap["pytest_integration"].reason.lower()


class TestApprovalBindingAndFailClosedExecutionGate:
    def test_legacy_m1a_binding_and_stale_plan_rejected_before_worker(self, tmp_path: Path, monkeypatch):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        proj_dir = _make_python_tree(tmp_path / "proj_app")
        monkeypatch.chdir(workspace)
        runner = CliRunner()

        assert runner.invoke(cli, ["project", "add", str(proj_dir), "--types", "unit,integration"], input="y\n").exit_code == 0
        assert runner.invoke(cli, ["plan", str(proj_dir)]).exit_code == 0
        assert runner.invoke(cli, ["approve", str(proj_dir), "--confirm-all"]).exit_code == 0

        project = Project.load(str(proj_dir.resolve()), workspace)
        plan = project.get_current_plan(workspace)
        registry = AdapterRegistry()

        # Legacy M1a style binding lacking execution_bindings & source_path must be rejected
        legacy_binding = ApprovalBinding(
            binding_id="bind_legacy_rev5",
            plan_content_hash=plan.content_hash,
            plan_revision=plan.plan_revision,
            project_name=project.name,
            scope_types=list(plan.scope_types),
            risk_approval=project.scope.risk_approval,
            policy_version="1.0",
            approved_checks=[c.capability_id for c in plan.get_included_checks()],
            approved_by="user",
            approved_at="2026-11-30T00:00:00Z",
            valid=True,
            source_path="",
            execution_bindings={},
        )
        with pytest.raises(PreflightError, match="stale M1a|lacks M1b|execution|mismatch"):
            validate_approval_and_execution_bindings(
                project=project,
                plan=plan,
                binding=legacy_binding,
                selected_types=["unit"],
                adapter_registry=registry,
            )

        # Regenerating plan invalidates prior approval binding
        plan2_res = runner.invoke(cli, ["plan", str(proj_dir), "--types", "unit"])
        assert plan2_res.exit_code == 0
        run_res = runner.invoke(cli, ["run", str(proj_dir)])
        assert run_res.exit_code != 0
        assert "Approval missing" in run_res.output or "invalidated" in run_res.output

    def test_never_falls_back_to_subprocess_sandbox_when_docker_unavailable(self, tmp_path: Path, monkeypatch):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        proj_dir = _make_python_tree(tmp_path / "proj_nobackup")
        monkeypatch.chdir(workspace)
        runner = CliRunner()

        assert runner.invoke(cli, ["project", "add", str(proj_dir), "--types", "unit"], input="y\n").exit_code == 0
        assert runner.invoke(cli, ["plan", str(proj_dir)]).exit_code == 0
        assert runner.invoke(cli, ["approve", str(proj_dir), "--confirm-all"]).exit_code == 0

        subprocess_called = []
        monkeypatch.setattr(
            SubprocessSandbox,
            "execute",
            lambda *a, **kw: subprocess_called.append((a, kw)),
        )

        # Point to nonexistent worker image so Docker availability check returns False
        worker_runner = WorkerRunner(workspace, worker_image="asta-nonexistent-worker:999")
        project = Project.load(str(proj_dir.resolve()), workspace)
        with pytest.raises(BlockedExecutionError, match="Docker worker unavailable"):
            worker_runner.execute_run(project=project, selected_types=["unit"])

        assert subprocess_called == []
        runs = Project.get_runs(workspace)
        assert len(runs) == 1
        assert runs[0]["status"] == "blocked"
        assert runs[0]["worker_started"] is False
