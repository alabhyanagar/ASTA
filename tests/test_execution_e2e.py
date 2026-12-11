"""End-to-end M1b CLI execution tests against real Docker workers (no mocks on run flow).

Requires Linux Docker daemon and locally built `asta-worker:1.0`.
Preserves `ASTA_Smoke_Fixtures` unmodified.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import CliRunner

from asta.audit import AuditEventType, AuditFacade
from asta.cli import cli
from asta.models import Project
from asta.persistence import PersistenceManager
from asta.state_machine import CheckState, RunStateMachine
from asta.worker.docker_sandbox import DockerSandbox
from asta.worker.runner import compute_source_tree_hash

# Smoke fixture paths - relative to project root
SMOKE_PASSING = Path(__file__).parent.parent / "ASTA_Smoke_Fixtures" / "projects" / "passing_python"
SMOKE_FAILING = Path(__file__).parent.parent / "ASTA_Smoke_Fixtures" / "projects" / "controlled_failure_python"


@pytest.fixture(scope="module")
def require_live_docker_e2e(tmp_path_factory: pytest.TempPathFactory) -> None:
    assert SMOKE_PASSING.is_dir(), f"Missing smoke fixture: {SMOKE_PASSING}"
    assert SMOKE_FAILING.is_dir(), f"Missing smoke fixture: {SMOKE_FAILING}"
    art = tmp_path_factory.mktemp("e2e_docker_probe")
    sb = DockerSandbox(image="asta-worker:1.0", artifact_dir=art, pull_policy="never")
    try:
        available = sb.is_available
    finally:
        sb.cleanup()
    if not available:
        pytest.skip(
            "Docker E2E not run: start the Linux Docker daemon and build 'asta-worker:1.0'. "
            "M1b execution remains unverified until this vertical slice passes."
        )


def _create_temp_python_project(root: Path, *, unit_body: str, integration_body: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "pyproject.toml").write_text(
        '[project]\nname = "e2e_demo"\nversion = "0.1.0"\nrequires-python = ">=3.12"\n'
        '[project.optional-dependencies]\ntest = ["pytest>=8.0"]\n'
        '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n',
        encoding="utf-8",
    )
    (root / "app.py").write_text("def val():\n    return 1\n", encoding="utf-8")
    (root / "tests" / "unit").mkdir(parents=True, exist_ok=True)
    (root / "tests" / "integration").mkdir(parents=True, exist_ok=True)
    (root / "tests" / "unit" / "test_u.py").write_text(unit_body, encoding="utf-8")
    (root / "tests" / "integration" / "test_i.py").write_text(integration_body, encoding="utf-8")
    return root


@pytest.mark.usefixtures("require_live_docker_e2e")
class TestM1bEndToEndCLI:
    def test_passing_smoke_fixture_full_cli_journey(self, tmp_path: Path, monkeypatch):
        workspace = tmp_path / "ws_passing"
        workspace.mkdir()
        monkeypatch.chdir(workspace)
        runner = CliRunner()

        source_hash_before = compute_source_tree_hash(SMOKE_PASSING)
        had_asta_before = (SMOKE_PASSING / ".asta").exists()
        asta_mtime_before = (
            (SMOKE_PASSING / ".asta").stat().st_mtime if had_asta_before else None
        )

        add_res = runner.invoke(cli, ["project", "add", str(SMOKE_PASSING), "--types", "unit,integration"], input="y\n")
        assert add_res.exit_code == 0, add_res.output

        inspect_res = runner.invoke(cli, ["inspect", str(SMOKE_PASSING)])
        assert inspect_res.exit_code == 0, inspect_res.output

        plan_res = runner.invoke(cli, ["plan", str(SMOKE_PASSING)])
        assert plan_res.exit_code == 0, plan_res.output

        approve_res = runner.invoke(cli, ["approve", str(SMOKE_PASSING), "--confirm-all"])
        assert approve_res.exit_code == 0, approve_res.output

        run_res = runner.invoke(cli, ["run", str(SMOKE_PASSING)])
        assert run_res.exit_code == 0, run_res.output
        assert "Overall Verdict: Passed in tested scope" in run_res.output
        assert "Quality Disposition: Accepted" in run_res.output
        assert "pytest_unit: Passed" in run_res.output
        assert "pytest_integration: Passed" in run_res.output
        assert "Source Unchanged: True" in run_res.output
        assert "Cleanup Verified: True" in run_res.output
        # Coverage is measured by pytest-cov in the worker (ASTA-210).
        assert "Coverage:" in run_res.output and "% line" in run_res.output

        # Source fixture must never be modified or receive new workspace files
        assert compute_source_tree_hash(SMOKE_PASSING) == source_hash_before
        if had_asta_before:
            assert (SMOKE_PASSING / ".asta").stat().st_mtime == asta_mtime_before
        else:
            assert not (SMOKE_PASSING / ".asta").exists()

        project = Project.load(str(SMOKE_PASSING.resolve()), workspace)
        assert project is not None
        runs_dir = project.get_runs_dir(workspace)
        run_json = json.loads((runs_dir / "run_1.json").read_text(encoding="utf-8"))
        assert run_json["status"] == "completed"
        assert run_json["verdict"] == "Passed in tested scope"
        assert run_json["quality_disposition"] == "Accepted"
        assert run_json["source_unchanged"] is True
        assert run_json["cleanup"]["cleanup_ok"] is True
        assert run_json["unmeasured"] == {"mutation_score": "not measured"}
        assert run_json["coverage"]["tool"] == "pytest-cov"
        assert 0.0 < run_json["coverage"]["line_rate"] <= 1.0

        by_cap = {c["capability_id"]: c for c in run_json["checks"]}
        unit_out = by_cap["pytest_unit"]["attempts"][0]["adapter_output"]
        int_out = by_cap["pytest_integration"]["attempts"][0]["adapter_output"]
        assert unit_out["tests_executed"] == 5
        assert unit_out["passed_count"] == 5
        assert int_out["tests_executed"] == 2
        assert int_out["passed_count"] == 2

        # Verify SQLite artifacts & SHA-256 hashes + audit events
        pm = PersistenceManager(workspace)
        for att_id in (
            by_cap["pytest_unit"]["attempts"][0]["attempt_id"],
            by_cap["pytest_integration"]["attempts"][0]["attempt_id"],
        ):
            refs = by_cap["pytest_unit" if att_id == by_cap["pytest_unit"]["attempts"][0]["attempt_id"] else "pytest_integration"]["attempts"][0]["artifacts"]
            assert {"stdout", "stderr", "junit_xml", "worker_meta"}.issubset(refs.keys())
            for art_ref in refs.values():
                assert pm.artifact_manager.verify_artifact_integrity(art_ref["artifact_id"]) is True

        audit = AuditFacade(pm.db_path)
        run_id = run_json["run_id"]
        assert len(audit.logger.query_events(entity_type="run", entity_id=run_id)) >= 2
        assert len(audit.logger.query_events(event_type=AuditEventType.ARTIFACT_CREATED)) >= 6

        status_res = runner.invoke(cli, ["status"])
        assert status_res.exit_code == 0, status_res.output
        assert run_id in status_res.output
        assert "Passed in tested scope" in status_res.output

        report_res = runner.invoke(cli, ["report"])
        assert report_res.exit_code == 0, report_res.output
        assert run_id in report_res.output
        assert "not measured" in report_res.output

    def test_controlled_failure_smoke_fixture_copy_cli_journey(self, tmp_path: Path, monkeypatch):
        workspace = tmp_path / "ws_failing"
        workspace.mkdir()
        failing_copy = tmp_path / "controlled_failure_python"
        shutil.copytree(SMOKE_FAILING, failing_copy)
        monkeypatch.chdir(workspace)
        runner = CliRunner()

        source_hash_before = compute_source_tree_hash(failing_copy)

        assert runner.invoke(cli, ["project", "add", str(failing_copy), "--types", "unit,integration"], input="y\n").exit_code == 0
        assert runner.invoke(cli, ["plan", str(failing_copy)]).exit_code == 0
        assert runner.invoke(cli, ["approve", str(failing_copy), "--confirm-all"]).exit_code == 0

        run_res = runner.invoke(cli, ["run", str(failing_copy)])
        assert run_res.exit_code == 1, run_res.output
        assert "Overall Verdict: Failures found" in run_res.output
        assert "Quality Disposition: Rejected" in run_res.output
        assert "pytest_unit: Failed" in run_res.output
        assert "pytest_integration: Passed" in run_res.output
        assert "Source Unchanged: True" in run_res.output
        assert compute_source_tree_hash(failing_copy) == source_hash_before

        project = Project.load(str(failing_copy.resolve()), workspace)
        run_json = json.loads((project.get_runs_dir(workspace) / "run_1.json").read_text(encoding="utf-8"))
        by_cap = {c["capability_id"]: c for c in run_json["checks"]}
        unit_out = by_cap["pytest_unit"]["attempts"][0]["adapter_output"]
        assert unit_out["passed_count"] == 4
        assert unit_out["failed_count"] == 1
        failed_names = [c["name"] for c in unit_out["cases"] if c["outcome"] == "failed"]
        assert failed_names == ["test_ten_percent_discount"]

    def test_missing_prerequisite_and_stale_plan_block_without_worker(self, tmp_path: Path, monkeypatch):
        workspace = tmp_path / "ws_blocked"
        workspace.mkdir()
        proj = _create_temp_python_project(
            tmp_path / "proj_block",
            unit_body="def test_u():\n    assert True\n",
            integration_body="def test_i():\n    assert True\n",
        )
        monkeypatch.chdir(workspace)
        runner = CliRunner()

        assert runner.invoke(cli, ["project", "add", str(proj), "--types", "unit,integration"], input="y\n").exit_code == 0
        assert runner.invoke(cli, ["plan", str(proj)]).exit_code == 0
        assert runner.invoke(cli, ["approve", str(proj), "--confirm-all"]).exit_code == 0

        # Remove tests/unit directory AFTER approval -> prerequisite check must block before worker starts
        shutil.rmtree(proj / "tests" / "unit")
        run_res = runner.invoke(cli, ["run", str(proj)])
        assert run_res.exit_code != 0
        assert "Execution blocked (no worker started)" in run_res.output
        runs = Project.get_runs(workspace)
        assert len(runs) == 1
        assert runs[0]["status"] == "blocked"
        assert runs[0]["worker_started"] is False

        # Re-plan with integration only without approving -> preflight must block before creating run
        assert runner.invoke(cli, ["plan", str(proj), "--types", "integration"]).exit_code == 0
        run2_res = runner.invoke(cli, ["run", str(proj)])
        assert run2_res.exit_code != 0
        assert "Approval missing" in run2_res.output or "invalidated" in run2_res.output
        assert len(Project.get_runs(workspace)) == 1

    def test_active_run_cancellation_via_cli_subprocess_and_cleanup(self, tmp_path: Path, monkeypatch):
        workspace = tmp_path / "ws_cancel"
        workspace.mkdir()
        proj = _create_temp_python_project(
            tmp_path / "proj_cancel",
            unit_body="import time\ndef test_slow():\n    time.sleep(20)\n    assert True\n",
            integration_body="def test_fast():\n    assert True\n",
        )
        monkeypatch.chdir(workspace)
        runner = CliRunner()

        assert runner.invoke(cli, ["project", "add", str(proj), "--types", "unit,integration"], input="y\n").exit_code == 0
        assert runner.invoke(cli, ["plan", str(proj)]).exit_code == 0
        assert runner.invoke(cli, ["approve", str(proj), "--confirm-all"]).exit_code == 0

        repo_root = Path(__file__).resolve().parents[1]
        child_env = os.environ.copy()
        child_env["PYTHONPATH"] = os.pathsep.join(
            filter(None, (str(repo_root), child_env.get("PYTHONPATH")))
        )
        no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        def _run_cli(name: str, args: list[str], timeout: float = 30.0) -> tuple[int, str]:
            output_path = tmp_path / f"{name}.log"
            with output_path.open("w", encoding="utf-8") as output_file:
                completed = subprocess.run(
                    [sys.executable, "-m", "asta.cli", *args],
                    cwd=workspace,
                    env=child_env,
                    stdout=output_file,
                    stderr=subprocess.STDOUT,
                    timeout=timeout,
                    creationflags=no_window,
                    check=False,
                )
            return completed.returncode, output_path.read_text(encoding="utf-8")

        run_log_path = tmp_path / "active_run.log"
        with run_log_path.open("w", encoding="utf-8") as run_log:
            run_process = subprocess.Popen(
                [sys.executable, "-m", "asta.cli", "run", str(proj)],
                cwd=workspace,
                env=child_env,
                stdout=run_log,
                stderr=subprocess.STDOUT,
                creationflags=no_window,
            )

        db_path = workspace / ".asta" / "asta.db"
        run_id = None
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            if run_process.poll() is not None:
                pytest.fail(
                    "Run process exited before reaching the running state: "
                    + run_log_path.read_text(encoding="utf-8")
                )
            if db_path.exists():
                try:
                    with closing(sqlite3.connect(db_path)) as conn:
                        conn.row_factory = sqlite3.Row
                        row = conn.execute(
                            "SELECT run_id, state FROM run_state_machine ORDER BY rowid DESC LIMIT 1"
                        ).fetchone()
                        if row and row["state"] == "running":
                            run_id = row["run_id"]
                            break
                except sqlite3.Error:
                    pass
            time.sleep(0.15)

        assert run_id is not None, "Active run did not reach 'running' state in time"
        time.sleep(0.5)
        cancel_code, cancel_output = _run_cli("cancel", ["cancel"], timeout=25.0)
        assert cancel_code == 0, cancel_output
        assert f"Cancelling run: {run_id}" in cancel_output
        assert "Cleanup verified: True" in cancel_output

        try:
            run_exit_code = run_process.wait(timeout=15.0)
        except subprocess.TimeoutExpired:
            run_process.kill()
            run_process.wait(timeout=5.0)
            pytest.fail("Cancelled run process did not exit: " + run_log_path.read_text(encoding="utf-8"))
        assert run_exit_code == 3, run_log_path.read_text(encoding="utf-8")
        run_output = run_log_path.read_text(encoding="utf-8")
        assert "Status: cancelled" in run_output
        run_summary = next(run for run in Project.get_runs(workspace) if run["run_id"] == run_id)
        assert run_summary["cleanup"]["cleanup_ok"] is True
        assert all(attempt["cleanup_ok"] for attempt in run_summary["cleanup"]["attempts"])

        sm = RunStateMachine(db_path)
        run_row = sm.get_run_status(run_id)
        assert run_row is not None
        assert run_row["state"] == "cancelled"
        checks = {item["capability_id"]: item for item in sm.engine.get_checks_for_run(run_id)}
        assert checks["pytest_integration"]["state"] == CheckState.SKIPPED.value

        cancel2_code, cancel2_output = _run_cli("cancel_again", ["cancel"])
        assert cancel2_code == 2
        assert "No active run to cancel" in cancel2_output

        # Immediately prove cancellation leaves the CLI able to plan and execute a new run.
        plan_code, plan_output = _run_cli(
            "fresh_plan", ["plan", str(proj), "--types", "unit,integration"]
        )
        assert plan_code == 0, plan_output
        approval_code, approval_output = _run_cli(
            "fresh_approval", ["approve", str(proj), "--confirm-all"]
        )
        assert approval_code == 0, approval_output
        fresh_run_code, fresh_run_output = _run_cli("fresh_run", ["run", str(proj)], timeout=45.0)
        assert fresh_run_code == 0, fresh_run_output
        assert "Overall Verdict: Passed in tested scope" in fresh_run_output

    def test_rerun_completed_and_paused_checkpoint_flaky_history(self, tmp_path: Path, monkeypatch):
        workspace = tmp_path / "ws_rerun"
        workspace.mkdir()
        proj_dir = _create_temp_python_project(
            tmp_path / "proj_rerun",
            unit_body="def test_u():\n    assert 1 + 1 == 2\n",
            integration_body="def test_i():\n    assert 2 + 2 == 4\n",
        )
        monkeypatch.chdir(workspace)
        runner = CliRunner()

        assert runner.invoke(cli, ["project", "add", str(proj_dir), "--types", "unit,integration"], input="y\n").exit_code == 0
        assert runner.invoke(cli, ["plan", str(proj_dir)]).exit_code == 0
        assert runner.invoke(cli, ["approve", str(proj_dir), "--confirm-all"]).exit_code == 0

        # Part A: completed run followed by clean rerun preserves run_1.json & creates run_2.json
        assert runner.invoke(cli, ["run", str(proj_dir)]).exit_code == 0
        rerun_res = runner.invoke(cli, ["rerun", str(proj_dir)])
        assert rerun_res.exit_code == 0, rerun_res.output

        project = Project.load(str(proj_dir.resolve()), workspace)
        runs_dir = project.get_runs_dir(workspace)
        r1 = json.loads((runs_dir / "run_1.json").read_text(encoding="utf-8"))
        r2 = json.loads((runs_dir / "run_2.json").read_text(encoding="utf-8"))
        assert r1["run_id"] != r2["run_id"]
        assert r2["prior_run_id"] == r1["run_id"]

        # Part B: Simulate paused checkpoint after Attempt 1 failure; resume via `asta rerun` -> Flaky
        pm = PersistenceManager(workspace)
        sm = RunStateMachine(pm.db_path)
        plan = project.get_current_plan(workspace)
        paused_run_id = "run_paused_flaky_01"
        chk_u = "chk_flaky_u"
        chk_i = "chk_flaky_i"
        assert sm.start_run(
            paused_run_id,
            project.id,
            plan.plan_revision,
            plan.content_hash,
            ["unit", "integration"],
            project.scope.risk_approval,
            [
                {"check_id": chk_u, "check_key": "pytest_unit", "capability_id": "pytest_unit"},
                {"check_id": chk_i, "check_key": "pytest_integration", "capability_id": "pytest_integration"},
            ],
        )
        assert sm.start_worker(paused_run_id, "w_prev")[0]
        assert sm.start_checks(paused_run_id, "w_prev")
        assert sm.engine.transition_check(chk_u, CheckState.RUNNING, actor="w_prev")[0]
        art = pm.artifact_manager.store_artifact("att_prior_fail_1", "stdout", b"1 failed", redaction_state="checked_clean")
        assert sm.engine.create_attempt("att_prior_fail_1", chk_u, 1, "w_prev")
        assert sm.engine.complete_attempt(
            "att_prior_fail_1", "Failed", 1, "1 failed", "", 1, art["content_hash"], "Attempt 1 failed"
        )
        assert sm.engine.transition_check(chk_u, CheckState.FAILED, actor="w_prev")[0]
        assert sm.rerun_check(chk_u, "w_prev")[0]

        # Simulate exited worker pid so recover_interrupted_workers transitions run to PAUSED
        with closing(sqlite3.connect(pm.db_path)) as conn:
            conn.execute("UPDATE active_worker SET pid = ? WHERE worker_id = ?", (999999, "w_prev"))
            conn.commit()
        recovered = sm.engine.recover_interrupted_workers()
        assert paused_run_id in recovered

        # Seed run_3.json pointing to paused_run_id so CLI project run selector finds it latest
        (runs_dir / "run_3.json").write_text(
            json.dumps({"run_id": paused_run_id, "project_id": project.id, "status": "paused"}),
            encoding="utf-8",
        )

        resume_res = runner.invoke(cli, ["rerun", str(proj_dir)])
        assert resume_res.exit_code == 2, resume_res.output
        assert "Overall Verdict: Unreliable results" in resume_res.output
        assert "Quality Disposition: Needs review" in resume_res.output

        attempts = sm.engine.get_attempts_for_check(chk_u)
        assert len(attempts) == 2
        assert attempts[0]["state"] == "Failed"
        assert attempts[1]["state"] == "Passed"
