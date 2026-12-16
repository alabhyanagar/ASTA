"""Comprehensive M1d-1 verification tests for closure of ASTA M1 code, CLI, state, and packaging."""

from __future__ import annotations

import json
import sqlite3
import tomllib
from importlib import metadata
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

from asta.audit import AuditEventType, AuditLogger
from asta.cli import cli
from asta.evaluator import (
    AttemptStatus,
    CheckEvaluation,
    DeterministicEvaluator,
    OverallVerdict,
    QualityDisposition,
    analyze_executed_pytest_assertions,
)
from asta.models import Project, classify_intake_source
from asta.persistence import PersistenceManager
from asta.recommendation import RecommendationReviewWorkflow
from asta.reporting import ReportComposer
from asta.state_machine import CheckState, RunState, RunStateMachine
from asta.worker.docker_sandbox import DockerSandbox
from asta.worker.runner import RunExecutionSummary, WorkerRunner, compute_source_tree_hash
from asta.worker.sandbox import ExecutionResult


def _create_python_project(
    root: Path,
    name: str = "sample_m1d1",
    *,
    unit_code: str = "def test_unit_ok():\n    assert 2 + 2 == 4\n",
    integration_code: str | None = None,
) -> Path:
    proj = root / name
    (proj / "tests" / "unit").mkdir(parents=True, exist_ok=True)
    (proj / "pyproject.toml").write_text(
        (
            f'[project]\nname = "{name}"\nversion = "0.1.0"\n'
            'dependencies = ["pytest>=8.0"]\n\n'
            '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n'
        ),
        encoding="utf-8",
    )
    (proj / "app.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    (proj / "tests" / "unit" / "test_unit.py").write_text(unit_code, encoding="utf-8")
    if integration_code is not None:
        (proj / "tests" / "integration").mkdir(parents=True, exist_ok=True)
        (proj / "tests" / "integration" / "test_int.py").write_text(
            integration_code, encoding="utf-8"
        )
    return proj


def _parse_single_json(stdout: str) -> dict:
    stripped = stdout.strip()
    assert stripped, "Expected non-empty JSON stdout"
    lines = [line for line in stripped.splitlines() if line.strip()]
    assert len(lines) == 1, f"Expected a single JSON line without banners, got:\n{stdout}"
    payload = json.loads(lines[0])
    assert set(payload.keys()) == {
        "schema_version",
        "command",
        "status",
        "exit_code",
        "data",
        "error",
    }
    return payload


def _install_fake_docker_runner(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    junit_cases_by_selector: dict[str, str],
    fail_selectors: set[str] | None = None,
) -> list[list[str]]:
    captured_argvs: list[list[str]] = []
    fail_selectors = fail_selectors or set()
    fake_outputs_root = tmp_path / "_fake_sandbox_outputs"
    fake_outputs_root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(
        WorkerRunner,
        "_check_docker_worker_ready",
        lambda self, run_id: (
            True,
            "Fake Docker worker ready",
            {"image": "asta-worker:1.0", "digest": "sha256:test"},
        ),
    )

    def fake_prepare(self, req):
        out_dir = fake_outputs_root / f"attempt_{len(captured_argvs)}"
        out_dir.mkdir(parents=True, exist_ok=True)
        self._fake_dir = out_dir
        self._last_cleanup = {
            "cleanup_ok": True,
            "removed_containers": ["fake-ctr"],
            "removed_networks": [],
            "errors": [],
        }

    def fake_execute(self, req):
        captured_argvs.append(list(req.command))
        is_failed = any(sel in req.command for sel in fail_selectors)
        selector = next(
            (s for s in junit_cases_by_selector if s in " ".join(req.command)),
            next(iter(junit_cases_by_selector)),
        )
        xml = junit_cases_by_selector[selector]
        out_dir = self._fake_dir
        (out_dir / "junit.xml").write_text(xml, encoding="utf-8")
        (out_dir / "worker_meta.json").write_text(
            json.dumps({"exit_code": 1 if is_failed else 0, "worker_pid": 123}),
            encoding="utf-8",
        )
        return ExecutionResult(
            exit_code=1 if is_failed else 0,
            stdout="ok" if not is_failed else "1 failed",
            stderr="",
            timed_out=False,
            killed=False,
            duration_seconds=0.05,
            resource_usage={},
            artifacts=["junit.xml", "worker_meta.json"],
            cancelled=False,
        )

    def fake_read_output(self, rel_path: str, max_bytes: int | None = None) -> bytes:
        target = self._fake_dir / rel_path
        if not target.is_file():
            raise ValueError(f"Output file not present: {rel_path}")
        return target.read_bytes()

    monkeypatch.setattr(DockerSandbox, "prepare", fake_prepare)
    monkeypatch.setattr(DockerSandbox, "execute", fake_execute)
    monkeypatch.setattr(DockerSandbox, "read_output_file", fake_read_output)
    monkeypatch.setattr(DockerSandbox, "cleanup", lambda self: None)
    monkeypatch.setattr(
        DockerSandbox,
        "last_cleanup_report",
        property(
            lambda self: getattr(
                self,
                "_last_cleanup",
                {"cleanup_ok": True, "removed_containers": [], "removed_networks": [], "errors": []},
            )
        ),
    )
    return captured_argvs


# ==============================================================================
# Part A: Packaging & Schema Cleanup
# ==============================================================================


def test_packaging_declares_host_docker_only_and_cleans_legacy_persistence_schema():
    repo_root = Path(__file__).resolve().parent.parent
    pyproject = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    deps = pyproject["project"]["dependencies"]
    assert any(d.lower().startswith("docker") for d in deps), deps
    assert sum(1 for d in deps if d.lower().startswith("keyring")) == 1

    reqs = (repo_root / "requirements.txt").read_text(encoding="utf-8")
    assert any(line.strip().lower().startswith("docker") for line in reqs.splitlines())

    meta_reqs = [r.lower() for r in (metadata.requires("asta") or [])]
    assert any(r.startswith("docker") for r in meta_reqs), meta_reqs
    assert any(r.startswith("keyring") for r in meta_reqs), meta_reqs

    dockerfile = (repo_root / "asta" / "worker" / "Dockerfile").read_text(encoding="utf-8").lower()
    assert "docker" not in dockerfile

    import asta.persistence as persistence_mod

    assert not hasattr(persistence_mod, "REPORT_JSON_SCHEMA")
    assert not hasattr(persistence_mod, "REPORT_SCHEMA_VERSION")


# ==============================================================================
# Part B: CLI JSON Contract & Strict Exit Codes (0, 1, 2, 3, 4)
# ==============================================================================


def test_cli_json_envelope_no_prompts_and_strict_exit_codes(tmp_path: Path, monkeypatch):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    monkeypatch.chdir(workspace)

    # Ensure --json never falls back to interactive prompt/confirm
    def forbid_prompt(*_a, **_kw):
        raise AssertionError("Unexpected interactive prompt/confirm during --json execution")

    monkeypatch.setattr(click, "prompt", forbid_prompt)
    monkeypatch.setattr(click, "confirm", forbid_prompt)

    runner = CliRunner()

    # Click UsageError (including --yes rejection and bad options) -> exit 2 + JSON
    bad_opt = runner.invoke(cli, ["approve", "--yes", "--json"])
    assert bad_opt.exit_code == 2
    assert _parse_single_json(bad_opt.stdout)["error"] is not None

    # Missing entity / missing runs across commands -> exit 2 + JSON
    proj_pass = _create_python_project(tmp_path, "proj_pass")
    for args in (
        ["inspect", str(tmp_path / "missing_dir"), "--json"],
        ["plan", str(proj_pass), "--json"],
        ["approve", str(proj_pass), "--confirm-all", "--json"],
        ["run", str(proj_pass), "--json"],
        ["status", "--json"],
        ["cancel", "--json"],
        ["rerun", str(proj_pass), "--json"],
        ["report", "--json"],
        ["project", "update", str(proj_pass), "--name", "x", "--json"],
        ["project", "archive", str(proj_pass), "--json"],
        ["project", "delete", str(proj_pass), "--confirm-delete", "--json"],
    ):
        res = runner.invoke(cli, args)
        assert res.exit_code == 2, f"{args}: {res.output}"
        payload = _parse_single_json(res.stdout)
        assert payload["exit_code"] == 2
        assert payload["error"] is not None

    # `project add --json` without `--confirm-ownership` refuses cleanly with exit 2 and no prompt
    need_confirm = runner.invoke(cli, ["project", "add", str(proj_pass), "--types", "unit", "--json"])
    assert need_confirm.exit_code == 2
    assert _parse_single_json(need_confirm.stdout)["status"] == "confirmation_required"
    assert not (workspace / ".asta" / "projects").exists()

    # Happy flow -> exit 0 across add, inspect, plan, approve, run, status, report, update
    add_res = runner.invoke(
        cli, ["project", "add", str(proj_pass), "--types", "unit", "--confirm-ownership", "--json"]
    )
    assert add_res.exit_code == 0, add_res.output
    assert _parse_single_json(add_res.stdout)["command"] == "project.add"

    ins_res = runner.invoke(cli, ["inspect", str(proj_pass), "--json"])
    assert ins_res.exit_code == 0
    assert _parse_single_json(ins_res.stdout)["data"]["detected_type"] == "python"

    plan_res = runner.invoke(cli, ["plan", str(proj_pass), "--json"])
    assert plan_res.exit_code == 0, plan_res.output
    assert _parse_single_json(plan_res.stdout)["command"] == "plan"

    app_res = runner.invoke(cli, ["approve", str(proj_pass), "--confirm-all", "--json"])
    assert app_res.exit_code == 0, app_res.output
    assert _parse_single_json(app_res.stdout)["command"] == "approve"

    pass_junit = (
        '<testsuite name="pytest" tests="1" failures="0" errors="0" skipped="0">'
        '<testcase classname="tests.unit.test_unit" name="test_unit_ok" time="0.01"/>'
        "</testsuite>"
    )
    _install_fake_docker_runner(monkeypatch, tmp_path, junit_cases_by_selector={"tests/unit": pass_junit})

    run_pass = runner.invoke(cli, ["run", str(proj_pass), "--json"])
    assert run_pass.exit_code == 0, run_pass.output
    p_pass = _parse_single_json(run_pass.stdout)
    assert p_pass["command"] == "run" and p_pass["exit_code"] == 0 and p_pass["error"] is None

    status_res = runner.invoke(cli, ["status", str(proj_pass), "--json"])
    assert status_res.exit_code == 0
    assert _parse_single_json(status_res.stdout)["command"] == "status"

    report_res = runner.invoke(cli, ["report", str(proj_pass), "--json"])
    assert report_res.exit_code == 0
    assert _parse_single_json(report_res.stdout)["command"] == "report"

    # Simulated failure verdict -> exit code 1 on `run` & `rerun`
    proj_fail = _create_python_project(
        tmp_path,
        "proj_fail",
        unit_code="def test_bad():\n    assert 1 == 2\n",
    )
    assert (
        runner.invoke(
            cli, ["project", "add", str(proj_fail), "--types", "unit", "--confirm-ownership", "--json"]
        ).exit_code
        == 0
    )
    assert runner.invoke(cli, ["plan", str(proj_fail), "--json"]).exit_code == 0
    assert runner.invoke(cli, ["approve", str(proj_fail), "--confirm-all", "--json"]).exit_code == 0

    fail_junit = (
        '<testsuite name="pytest" tests="1" failures="1" errors="0" skipped="0">'
        '<testcase classname="tests.unit.test_unit" name="test_bad" time="0.01">'
        '<failure message="assert 1 == 2">AssertionError</failure>'
        "</testcase></testsuite>"
    )
    _install_fake_docker_runner(
        monkeypatch,
        tmp_path,
        junit_cases_by_selector={"tests/unit": fail_junit},
        fail_selectors={"tests/unit"},
    )
    run_fail = runner.invoke(cli, ["run", str(proj_fail), "--json"])
    assert run_fail.exit_code == 1
    p_fail = _parse_single_json(run_fail.stdout)
    assert p_fail["exit_code"] == 1 and p_fail["status"] == "failed"

    rerun_fail = runner.invoke(cli, ["rerun", str(proj_fail), "--json"])
    assert rerun_fail.exit_code == 1
    assert _parse_single_json(rerun_fail.stdout)["command"] == "rerun"

    # Simulated cancelled run -> exit code 3 + JSON envelope
    monkeypatch.setattr(
        WorkerRunner,
        "execute_run",
        lambda *_a, **_kw: RunExecutionSummary(
            run_id="run_cancel_3",
            project_id="p",
            project_name="proj_pass",
            plan_revision=1,
            content_hash="h",
            binding_id="b",
            status="cancelled",
            verdict="No result",
            quality_disposition="Needs review",
            started_at="2026-01-01T00:00:00Z",
            completed_at="2026-01-01T00:00:01Z",
            scope_types=["unit"],
            checks_total=1,
            passed_count=0,
            failed_count=0,
            flaky_count=0,
            skipped_count=1,
            blocked_count=0,
            unsupported_count=0,
            inconclusive_count=0,
            error_count=0,
            source_hash_before="h",
            source_hash_after="h",
            source_unchanged=True,
            worker_started=True,
            cleanup={"cleanup_ok": True},
            unmeasured={"coverage": "not measured", "mutation_score": "not measured"},
            checks=[],
            exit_code=3,
        ),
    )
    cancel_exit3 = runner.invoke(cli, ["run", str(proj_pass), "--json"])
    assert cancel_exit3.exit_code == 3
    p_cancel3 = _parse_single_json(cancel_exit3.stdout)
    assert p_cancel3["exit_code"] == 3 and p_cancel3["status"] == "cancelled"

    # Simulated internal error -> exit code 4 + JSON error envelope
    def explode(*_a, **_kw):
        raise RuntimeError("boom internal")

    monkeypatch.setattr(WorkerRunner, "execute_run", explode)
    err_res = runner.invoke(cli, ["run", str(proj_pass), "--json"])
    assert err_res.exit_code == 4
    p_err = _parse_single_json(err_res.stdout)
    assert p_err["exit_code"] == 4
    assert p_err["status"] == "internal_error"
    assert "boom internal" in p_err["error"]["message"]


# ==============================================================================
# Part C: Intake Rejection (Archives + Remote URLs + Windows Drive Safety)
# ==============================================================================


def test_intake_rejects_archives_and_remote_urls_without_side_effects(tmp_path: Path, monkeypatch):
    workspace = tmp_path / "ws_intake"
    workspace.mkdir()
    monkeypatch.chdir(workspace)
    runner = CliRunner()

    # Windows local drive path must NOT be classified as remote URL
    assert classify_intake_source(r"D:\some\project") is None
    assert classify_intake_source("D:/some/project") is None

    # Create a real .zip file on disk as well as non-existent archive filenames
    real_zip = tmp_path / "repo.zip"
    real_zip.write_bytes(b"PK\x05\x06" + b"\x00" * 18)

    unsupported_inputs = [
        str(real_zip),
        str(tmp_path / "archive.tar"),
        str(tmp_path / "archive.tar.gz"),
        str(tmp_path / "archive.tgz"),
        str(tmp_path / "archive.tar.bz2"),
        str(tmp_path / "archive.7z"),
        str(tmp_path / "archive.rar"),
        "https://github.com/org/repo.git",
        "http://example.com/repo",
        "git@github.com:org/repo.git",
        "ssh://git@example.com/repo.git",
        "file:///C:/repos/sample",
    ]
    for src in unsupported_inputs:
        res = runner.invoke(cli, ["project", "add", src, "--confirm-ownership", "--json"])
        assert res.exit_code == 2, f"{src}: {res.output}"
        payload = _parse_single_json(res.stdout)
        assert payload["status"] == "unsupported", f"{src}: {payload}"
        assert "unsupported" in payload["error"]["message"].lower()

    assert not (workspace / ".asta").exists()


# ==============================================================================
# Part D: Project Update, Archive & Delete Lifecycle
# ==============================================================================


def test_project_update_archive_and_delete_lifecycle(tmp_path: Path, monkeypatch):
    workspace = tmp_path / "ws_lifecycle"
    workspace.mkdir()
    monkeypatch.chdir(workspace)
    runner = CliRunner()

    proj_a = _create_python_project(
        tmp_path,
        "proj_a",
        unit_code="def test_a():\n    assert True\n",
        integration_code="def test_a_int():\n    assert True\n",
    )
    proj_b = _create_python_project(tmp_path, "proj_b")

    source_before_a = compute_source_tree_hash(proj_a)

    assert (
        runner.invoke(
            cli, ["project", "add", str(proj_a), "--types", "unit", "--confirm-ownership", "--json"]
        ).exit_code
        == 0
    )
    assert (
        runner.invoke(
            cli, ["project", "add", str(proj_b), "--types", "unit", "--confirm-ownership", "--json"]
        ).exit_code
        == 0
    )

    assert runner.invoke(cli, ["plan", str(proj_a), "--json"]).exit_code == 0
    assert runner.invoke(cli, ["approve", str(proj_a), "--confirm-all", "--json"]).exit_code == 0

    pass_junit = (
        '<testsuite name="pytest" tests="1" failures="0" errors="0" skipped="0">'
        '<testcase classname="tests.unit.test_unit" name="test_a" time="0.01"/>'
        "</testsuite>"
    )
    _install_fake_docker_runner(monkeypatch, tmp_path, junit_cases_by_selector={"tests/unit": pass_junit})
    run_res = runner.invoke(cli, ["run", str(proj_a), "--json"])
    assert run_res.exit_code == 0, run_res.output
    run_id_a = _parse_single_json(run_res.stdout)["data"]["run_id"]

    # Seed a shared artifact referenced by BOTH proj_a and proj_b AND a unique artifact for proj_a
    pm = PersistenceManager(workspace)
    loaded_a = Project.load(str(proj_a), workspace)
    loaded_b = Project.load(str(proj_b), workspace)
    assert loaded_a is not None and loaded_b is not None

    sm = RunStateMachine(pm.db_path)
    att_a = sm.engine.get_attempts_for_check(sm.engine.get_checks_for_run(run_id_a)[0]["check_id"])[0]["attempt_id"]
    att_b = "att_proj_b_shared"
    shared_art = pm.artifact_manager.store_artifact(att_a, "stdout", b"SHARED_ARTIFACT_BYTES")
    pm.artifact_manager.store_artifact(att_b, "stdout", b"SHARED_ARTIFACT_BYTES")
    # Bind att_b to a terminal run belonging to proj_b so delete_project_data counts it for proj_b
    with sqlite3.connect(pm.db_path) as conn:
        conn.execute(
            "INSERT INTO run_state_machine (run_id, project_id, state, plan_revision, content_hash, scope_types_json, risk_approval, created_at, updated_at) "
            "VALUES ('run_b_1', ?, 'completed', 1, 'h', '[\"unit\"]', 'high', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
            (loaded_b.id,),
        )
        conn.execute(
            "INSERT INTO check_state_machine (check_id, run_id, check_key, capability_id, state) "
            "VALUES ('chk_b_1', 'run_b_1', 'pytest_unit', 'pytest_unit', 'completed')"
        )
        conn.execute(
            "INSERT INTO attempt_state_machine (attempt_id, check_id, attempt_number, state) "
            "VALUES (?, 'chk_b_1', 1, 'passed')",
            (att_b,),
        )
        conn.commit()
    unique_art = pm.artifact_manager.store_artifact(att_a, "custom_log", b"UNIQUE_PROJECT_A_ONLY")

    # project update: scope change invalidates approval binding & syncs SQLite
    upd = runner.invoke(
        cli,
        ["project", "update", str(proj_a), "--name", "Renamed A", "--types", "unit,integration", "--json"],
    )
    assert upd.exit_code == 0, upd.output
    assert _parse_single_json(upd.stdout)["data"]["name"] == "Renamed A"
    assert runner.invoke(cli, ["run", str(proj_a), "--json"]).exit_code == 2

    # project archive: preserves read-only history while blocking plan/approve/run/rerun/update
    arch = runner.invoke(cli, ["project", "archive", str(proj_a), "--json"])
    assert arch.exit_code == 0, arch.output
    assert _parse_single_json(arch.stdout)["data"]["status"] == "archived"

    assert runner.invoke(cli, ["status", str(proj_a), "--json"]).exit_code == 0
    assert runner.invoke(cli, ["report", str(proj_a), "--json"]).exit_code == 0
    for blocked_args in (
        ["plan", str(proj_a), "--json"],
        ["approve", str(proj_a), "--confirm-all", "--json"],
        ["run", str(proj_a), "--json"],
        ["rerun", str(proj_a), "--json"],
        ["project", "update", str(proj_a), "--name", "Blocked", "--json"],
    ):
        blk = runner.invoke(cli, blocked_args)
        assert blk.exit_code == 2, f"{blocked_args}: {blk.output}"
        assert _parse_single_json(blk.stdout)["status"] == "blocked"

    # Unarchive works cleanly
    unarch = runner.invoke(cli, ["project", "update", str(proj_a), "--status", "active", "--json"])
    assert unarch.exit_code == 0
    assert _parse_single_json(unarch.stdout)["data"]["status"] == "active"

    # project delete: refuses unconfirmed AND refuses when active run exists
    del_unconf = runner.invoke(cli, ["project", "delete", str(proj_a), "--json"])
    assert del_unconf.exit_code == 2
    assert _parse_single_json(del_unconf.stdout)["status"] == "confirmation_required"

    with sqlite3.connect(pm.db_path) as conn:
        conn.execute(
            "INSERT INTO run_state_machine (run_id, project_id, state, plan_revision, content_hash, scope_types_json, risk_approval, created_at, updated_at) "
            "VALUES ('run_active_a', ?, 'running', 1, 'h', '[\"unit\"]', 'high', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
            (loaded_a.id,),
        )
        conn.commit()
    del_active = runner.invoke(cli, ["project", "delete", str(proj_a), "--confirm-delete", "--json"])
    assert del_active.exit_code == 2
    assert _parse_single_json(del_active.stdout)["error"]["code"] == "active_run_present"

    with sqlite3.connect(pm.db_path) as conn:
        conn.execute("UPDATE run_state_machine SET state = 'cancelled' WHERE run_id = 'run_active_a'")
        conn.commit()

    # Delete confirmed -> removes proj_a state & unique artifact, retains shared artifact & audit, preserves source
    del_ok = runner.invoke(cli, ["project", "delete", str(proj_a), "--confirm-delete", "--json"])
    assert del_ok.exit_code == 0, del_ok.output
    del_data = _parse_single_json(del_ok.stdout)["data"]
    assert unique_art["content_hash"] in del_data["removed_artifact_hashes"]
    assert shared_art["content_hash"] in del_data["retained_shared_hashes"]
    assert not Path(unique_art["file_path"]).exists()
    assert Path(shared_art["file_path"]).exists()
    assert not (workspace / ".asta" / "projects" / loaded_a.id).exists()
    assert not (workspace / "reports" / run_id_a).exists()
    assert (workspace / ".asta" / "projects" / loaded_b.id).exists()
    assert compute_source_tree_hash(proj_a) == source_before_a

    audit_events = AuditLogger(pm.db_path).query_events(entity_id=loaded_a.id, limit=50)
    assert any(ev["event_type"] == AuditEventType.PROJECT_DELETED.value for ev in audit_events)


# ==============================================================================
# Part E: Check-Level Exclusion & Approval Safety
# ==============================================================================


def test_approve_exclude_updates_hash_invalidates_prior_and_keeps_excluded_from_worker(
    tmp_path: Path, monkeypatch
):
    workspace = tmp_path / "ws_exclude"
    workspace.mkdir()
    monkeypatch.chdir(workspace)
    runner = CliRunner()

    proj = _create_python_project(
        tmp_path,
        "proj_excl",
        unit_code="def test_u():\n    assert 1 == 1\n",
        integration_code="def test_i():\n    assert 2 == 2\n",
    )
    assert (
        runner.invoke(
            cli,
            ["project", "add", str(proj), "--types", "unit,integration", "--confirm-ownership", "--json"],
        ).exit_code
        == 0
    )
    assert runner.invoke(cli, ["plan", str(proj), "--json"]).exit_code == 0

    project = Project.load(str(proj), workspace)
    assert project is not None
    hash_before = project.get_current_plan(workspace).content_hash

    # Invalid exclude ID rejected cleanly without mutating plan or creating binding
    bad_excl = runner.invoke(
        cli, ["approve", str(proj), "--exclude", "nonexistent_check", "--confirm-all", "--json"]
    )
    assert bad_excl.exit_code == 2
    assert not (workspace / ".asta" / "recommendations" / "approval_bindings.json").exists()

    # Approve both checks first -> binding 1
    assert runner.invoke(cli, ["approve", str(proj), "--confirm-all", "--json"]).exit_code == 0
    wf1 = RecommendationReviewWorkflow(capability_registry=None, project_path=workspace)  # type: ignore[arg-type]
    bind_1 = wf1.binding_manager.get_latest_binding(project.name)
    assert bind_1 is not None and bind_1.valid

    # Re-approve with `--exclude pytest_integration`: hash changes, bind_1 invalidates, bind_2 binds only pytest_unit
    excl_res = runner.invoke(
        cli,
        ["approve", str(proj), "--exclude", "pytest_integration", "--confirm-all", "--json"],
    )
    assert excl_res.exit_code == 0, excl_res.output
    excl_data = _parse_single_json(excl_res.stdout)["data"]
    assert excl_data["newly_excluded_checks"] == ["pytest_integration"]
    assert "pytest_integration" in excl_data["excluded_checks"]
    assert excl_data["included_checks"] == ["pytest_unit"]
    assert excl_data["content_hash"] != hash_before

    wf2 = RecommendationReviewWorkflow(capability_registry=None, project_path=workspace)  # type: ignore[arg-type]
    assert wf2.binding_manager.get_binding(bind_1.binding_id).valid is False
    bind_2 = wf2.binding_manager.get_latest_binding(project.name)
    assert bind_2 is not None and bind_2.valid
    assert bind_2.approved_checks == ["pytest_unit"]
    assert "pytest_integration" in bind_2.excluded_checks
    assert "pytest_integration" not in bind_2.execution_bindings

    # Verify audit recorded both exclusion scope modification and approval
    events = AuditLogger(workspace / ".asta" / "asta.db").query_events(limit=20)
    assert any(ev["event_type"] == AuditEventType.SCOPE_MODIFIED.value for ev in events)
    assert any(ev["event_type"] == AuditEventType.PLAN_APPROVED.value for ev in events)

    # Worker executes ONLY pytest_unit and NEVER sees pytest_integration
    unit_junit = (
        '<testsuite name="pytest" tests="1" failures="0" errors="0" skipped="0">'
        '<testcase classname="tests.unit.test_unit" name="test_u" time="0.01"/>'
        "</testsuite>"
    )
    captured_argvs = _install_fake_docker_runner(
        monkeypatch, tmp_path, junit_cases_by_selector={"tests/unit": unit_junit}
    )
    run_res = runner.invoke(cli, ["run", str(proj), "--json"])
    assert run_res.exit_code == 0, run_res.output
    run_data = _parse_single_json(run_res.stdout)["data"]
    assert "pytest_integration" in run_data["excluded_checks"]
    assert len(captured_argvs) == 1
    assert all("tests/integration" not in " ".join(argv) for argv in captured_argvs)

    # Report records Declined disposition + limitation notice
    report_path = workspace / "reports" / run_data["run_id"] / "report.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    declined = next(d for d in report["dispositions"] if d["status"] == "Declined")
    assert "pytest_integration" in declined["check_ids"]
    assert any("pytest_integration" in lim for lim in report["limitations"])


# ==============================================================================
# Part F: Assertion-Free Pytest AST Analysis & QualityDisposition
# ==============================================================================


def test_assertion_free_and_uncertain_helpers_trigger_needs_review(tmp_path: Path, monkeypatch):
    proj = tmp_path / "proj_ast"
    (proj / "tests" / "unit").mkdir(parents=True)
    (proj / "helper_ext.py").write_text("def check_something(x):\n    assert x == 1\n", encoding="utf-8")
    (proj / "tests" / "unit" / "test_cases.py").write_text(
        """
import pytest
from helper_ext import check_something

def _local_helper(val):
    assert val > 0

def test_noop():
    x = 1 + 1

def test_local_helper():
    _local_helper(3)

def test_raises():
    with pytest.raises(ValueError):
        raise ValueError("bad")

def test_external_helper():
    check_something(1)

def test_skipped_noop():
    pass
""".lstrip(),
        encoding="utf-8",
    )

    # 1) Pure noop executed test -> assertion_free + Needs review while Passing verdict stays intact
    noop_analysis = analyze_executed_pytest_assertions(
        proj,
        [{"classname": "tests.unit.test_cases", "name": "test_noop", "outcome": "passed"}],
    )
    assert noop_analysis.status == "assertion_free"
    assert noop_analysis.needs_review is True

    evaluator = DeterministicEvaluator()
    chk_eval = CheckEvaluation(
        check_id="chk_u",
        check_key="pytest_unit",
        capability_id="pytest_unit",
        status=AttemptStatus.PASSED,
        attempt_statuses=[AttemptStatus.PASSED],
        expectation_source="tests",
        reason="Passed",
        evidence_verified=True,
    )
    run_eval = evaluator.evaluate_run([chk_eval], tested_scope=["unit"], assertion_analysis=noop_analysis)
    assert run_eval.overall_verdict == OverallVerdict.PASSED_IN_TESTED_SCOPE
    assert run_eval.quality_disposition == QualityDisposition.NEEDS_REVIEW
    assert "no meaningful assertions" in (run_eval.quality_reason or "")

    # 2) Same-file helper + pytest.raises + skipped assertion-free test -> verified / Accepted
    ok_analysis = analyze_executed_pytest_assertions(
        proj,
        [
            {"classname": "tests.unit.test_cases", "name": "test_local_helper", "outcome": "passed"},
            {"classname": "tests.unit.test_cases", "name": "test_raises", "outcome": "passed"},
            {"classname": "tests.unit.test_cases", "name": "test_skipped_noop", "outcome": "skipped"},
        ],
    )
    assert ok_analysis.status == "verified"
    assert ok_analysis.needs_review is False

    # 3) External unresolvable helper -> uncertain + Needs review
    ext_analysis = analyze_executed_pytest_assertions(
        proj,
        [{"classname": "tests.unit.test_cases", "name": "test_external_helper", "outcome": "passed"}],
    )
    assert ext_analysis.status == "uncertain"
    assert ext_analysis.needs_review is True

    # 3b) Subproject pytest layout (e.g. backend/tests/unit/test_calc.py) resolves cleanly
    subproj = tmp_path / "poly_sub"
    (subproj / "backend" / "tests" / "unit").mkdir(parents=True)
    (subproj / "backend" / "requirements.txt").write_text("pytest\n", encoding="utf-8")
    (subproj / "backend" / "tests" / "unit" / "test_calc.py").write_text(
        "class TestCalculator:\n    def test_add(self):\n        assert 2 + 3 == 5\n",
        encoding="utf-8",
    )
    sub_analysis = analyze_executed_pytest_assertions(
        subproj,
        [{"classname": "tests.unit.test_calc.TestCalculator", "name": "test_add", "outcome": "passed"}],
    )
    assert sub_analysis.status == "verified"
    assert sub_analysis.needs_review is False

    # 4) End-to-end CLI check on assertion-free test suite -> exit 0, Verdict Passed, Quality Needs review
    workspace = tmp_path / "ws_ast"
    workspace.mkdir()
    monkeypatch.chdir(workspace)
    noop_proj = _create_python_project(
        tmp_path, "proj_noop", unit_code="def test_noop():\n    pass\n"
    )
    runner = CliRunner()
    assert (
        runner.invoke(
            cli, ["project", "add", str(noop_proj), "--types", "unit", "--confirm-ownership", "--json"]
        ).exit_code
        == 0
    )
    assert runner.invoke(cli, ["plan", str(noop_proj), "--json"]).exit_code == 0
    assert runner.invoke(cli, ["approve", str(noop_proj), "--confirm-all", "--json"]).exit_code == 0

    noop_junit = (
        '<testsuite name="pytest" tests="1" failures="0" errors="0" skipped="0">'
        '<testcase classname="tests.unit.test_unit" name="test_noop" time="0.01"/>'
        "</testsuite>"
    )
    _install_fake_docker_runner(monkeypatch, tmp_path, junit_cases_by_selector={"tests/unit": noop_junit})
    run_res = runner.invoke(cli, ["run", str(noop_proj), "--json"])
    assert run_res.exit_code == 0, run_res.output
    data = _parse_single_json(run_res.stdout)["data"]
    assert data["verdict"] == "Passed in tested scope"
    assert data["quality_disposition"] == "Needs review"
    assert "no meaningful assertions" in data["quality_reason"]


# ==============================================================================
# Part G: Partial State on Post-Run Reporting & Persistence Failures
# ==============================================================================


@pytest.mark.parametrize("failure_mode", ["report_generate", "summary_json", "snapshot"])
def test_partial_state_on_post_run_failure_and_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure_mode: str
):
    workspace = tmp_path / f"ws_partial_{failure_mode}"
    workspace.mkdir()
    monkeypatch.chdir(workspace)
    runner = CliRunner()

    proj = _create_python_project(tmp_path, f"proj_partial_{failure_mode}")
    assert (
        runner.invoke(
            cli, ["project", "add", str(proj), "--types", "unit", "--confirm-ownership", "--json"]
        ).exit_code
        == 0
    )
    assert runner.invoke(cli, ["plan", str(proj), "--json"]).exit_code == 0
    assert runner.invoke(cli, ["approve", str(proj), "--confirm-all", "--json"]).exit_code == 0

    pass_junit = (
        '<testsuite name="pytest" tests="1" failures="0" errors="0" skipped="0">'
        '<testcase classname="tests.unit.test_unit" name="test_unit_ok" time="0.01"/>'
        "</testsuite>"
    )
    _install_fake_docker_runner(monkeypatch, tmp_path, junit_cases_by_selector={"tests/unit": pass_junit})

    with monkeypatch.context() as mp:
        if failure_mode == "report_generate":
            mp.setattr(
                ReportComposer,
                "generate",
                lambda *_a, **_kw: (_ for _ in ()).throw(
                    OSError("simulated disk full during report")
                ),
            )
        elif failure_mode == "summary_json":
            import asta.worker.runner as runner_mod

            mp.setattr(
                runner_mod,
                "write_run_json_summary",
                lambda *_a, **_kw: (_ for _ in ()).throw(
                    OSError("simulated run summary write failure")
                ),
            )
        elif failure_mode == "snapshot":
            orig_snap = RunStateMachine.snapshot
            calls = {"n": 0}

            def fail_second_snapshot(self, rid):
                calls["n"] += 1
                if calls["n"] >= 2:
                    raise RuntimeError("simulated snapshot write failure")
                return orig_snap(self, rid)

            mp.setattr(RunStateMachine, "snapshot", fail_second_snapshot)

        run_res = runner.invoke(cli, ["run", str(proj), "--json"])

    assert run_res.exit_code == 2, run_res.output
    payload = _parse_single_json(run_res.stdout)
    assert payload["status"] == "partial"
    assert payload["exit_code"] == 2
    assert payload["data"]["quality_disposition"] == "Needs review"
    assert payload["data"]["partial_reason"]
    run_id = payload["data"]["run_id"]

    db_path = workspace / ".asta" / "asta.db"
    sm = RunStateMachine(db_path)
    run_row = sm.get_run_status(run_id)
    assert run_row is not None
    assert run_row["state"] == RunState.PARTIAL.value
    assert run_row["partial_reason"]

    checks = sm.engine.get_checks_for_run(run_id)
    assert len(checks) == 1
    assert checks[0]["state"] == CheckState.COMPLETED.value
    attempts = sm.engine.get_attempts_for_check(checks[0]["check_id"])
    assert len(attempts) == 1 and attempts[0]["evidence_hash"]

    events = AuditLogger(db_path).query_events(entity_id=run_id, limit=20)
    assert any(ev["event_type"] == AuditEventType.RUN_PARTIAL.value for ev in events)

    # `status` still sees the Partial run (even when run_<id>.json failed to persist!)
    status_res = runner.invoke(cli, ["status", str(proj), "--json"])
    assert status_res.exit_code == 0, status_res.output
    assert _parse_single_json(status_res.stdout)["data"]["status"] == "partial"

    # `cancel` refuses on Partial run with exit 2
    cancel_res = runner.invoke(cli, ["cancel", str(proj), "--json"])
    assert cancel_res.exit_code == 2

    # Failure injection automatically reverted after `with` block; report recovery & rerun succeed cleanly
    report_res = runner.invoke(
        cli, ["report", str(proj), "--run-id", run_id, "--replay", "--json"]
    )
    assert report_res.exit_code == 0, report_res.output
    rep_data = _parse_single_json(report_res.stdout)["data"]
    assert rep_data["run_id"] == run_id
    assert rep_data["run_status"] == "partial"

    rerun_res = runner.invoke(cli, ["rerun", str(proj), "--json"])
    assert rerun_res.exit_code == 0, rerun_res.output
    rerun_data = _parse_single_json(rerun_res.stdout)["data"]
    assert rerun_data["run_id"] != run_id
    assert rerun_data["prior_run_id"] == run_id
    # Prior Partial run remains preserved in DB
    assert sm.get_run_status(run_id)["state"] == RunState.PARTIAL.value
