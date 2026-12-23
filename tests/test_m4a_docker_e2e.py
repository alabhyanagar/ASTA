"""Live Docker E2E verification for M4a (v2.0.0) parallel worker pool & cleanup."""

from __future__ import annotations

import shutil
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from asta.inspection import inspect_project
from asta.models import Project, ProjectConfig
from asta.persistence import PersistenceManager
from asta.planner import create_plan
from asta.recommendation import approve_command_impl
from asta.state_machine import RunState
from asta.worker.docker_sandbox import DockerSandbox
from asta.worker.runner import WorkerRunner, compute_source_tree_hash


def _docker_images_ready(*images: str) -> bool:
    for img in images:
        sb = DockerSandbox(image=img)
        if not sb.is_available:
            return False
    return True


def _assert_no_run_docker_leftovers(run_id: str) -> None:
    import docker

    client = docker.from_env()
    try:
        cts = client.containers.list(all=True, filters={"label": f"asta.run_id={run_id}"})
        nets = client.networks.list(filters={"label": f"asta.run_id={run_id}"})
        assert cts == [], f"Leftover containers for {run_id}: {[c.short_id for c in cts]}"
        assert nets == [], f"Leftover networks for {run_id}: {[n.name for n in nets]}"
    finally:
        client.close()


def test_m4a_docker_parallel_polycalc_unit_and_zero_leaks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Copy polycalc/ to tmp_path and verify concurrent Python + Vitest/Go execution with 0 leaks."""
    if not _docker_images_ready("asta-worker:1.0", "asta-worker-node:1.1", "asta-worker-go:1.1"):
        pytest.skip("M4a parallel Docker E2E requires Docker Desktop + worker/node/go images.")

    repo_root = Path(__file__).resolve().parent.parent
    src_copy = tmp_path / "polycalc_copy"
    shutil.copytree(
        repo_root / "polycalc",
        src_copy,
        ignore=shutil.ignore_patterns(".asta", "node_modules", ".venv", "__pycache__"),
    )
    hash_before = compute_source_tree_hash(src_copy)

    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.chdir(ws)

    proj = Project.create(str(src_copy), ws, scope_types=["unit"], name="polycalc-m4a")
    proj.ownership_confirmed = True
    proj.authorization_confirmed = True
    proj.config = ProjectConfig(timeout_seconds=120, max_workers=3)
    proj.save(ws)
    PersistenceManager(ws).sync_project_record(proj)
    plan = create_plan(
        project=proj,
        inspection_facts=[f.to_dict() for f in inspect_project(str(src_copy)).facts],
        project_scope=proj.scope,
        authorization_manifest={},
        plan_revision=1,
    )
    assert len(plan.get_included_checks()) >= 2
    plan.save(ws, proj.id)
    proj.selected_plan_revision = plan.plan_revision
    proj.save(ws)
    assert (
        approve_command_impl(
            str(src_copy), confirm_all=True, workspace_path=ws, non_interactive=True, quiet=True
        )["exit_code"]
        == 0
    )

    runner = WorkerRunner(ws)
    intervals: list[tuple[str, float, float]] = []
    iv_lock = threading.Lock()
    real_exec = runner._execute_single_attempt

    def _timed_exec(**kwargs: Any) -> Any:
        t0 = time.monotonic()
        res = real_exec(**kwargs)
        t1 = time.monotonic()
        with iv_lock:
            intervals.append((kwargs["plan_check"].capability_id, t0, t1))
        return res

    monkeypatch.setattr(runner, "_execute_single_attempt", _timed_exec)
    summary = runner.execute_run(project=proj, selected_types=["unit"], max_workers=3)
    assert summary.source_unchanged is True
    assert compute_source_tree_hash(src_copy) == hash_before
    assert runner.state_machine.engine.list_active_leases(summary.run_id) == []
    _assert_no_run_docker_leftovers(summary.run_id)

    # Verify at least two checks actually overlapped in wall-clock time.
    overlaps = any(
        max(s1, s2) < min(e1, e2)
        for i, (_c1, s1, e1) in enumerate(intervals)
        for _c2, s2, e2 in intervals[i + 1 :]
    )
    assert overlaps, f"Expected overlapping container execution intervals, got {intervals}"
    # Verify deterministic plan order preserved in summary.
    expected_keys = [c.key for c in plan.get_included_checks()]
    assert [c["check_key"] for c in summary.checks] == expected_keys


def test_m4a_docker_parallel_cancel_cleans_all_resources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cancel 2 concurrent slow Docker checks and verify zero leaked containers, networks, or leases."""
    if not _docker_images_ready("asta-worker:1.0"):
        pytest.skip("M4a Docker cancel E2E requires Docker Desktop + asta-worker:1.0.")

    repo = tmp_path / "slow_repo"
    (repo / "tests" / "unit").mkdir(parents=True)
    (repo / "tests" / "integration").mkdir(parents=True)
    (repo / "pyproject.toml").write_text(
        '[project]\nname = "slow"\nversion = "0.1.0"\ndependencies = ["pytest>=8.0"]\n',
        encoding="utf-8",
    )
    (repo / "tests" / "unit" / "test_slow_u.py").write_text(
        "import time\ndef test_slow_u():\n    time.sleep(20)\n    assert True\n",
        encoding="utf-8",
    )
    (repo / "tests" / "integration" / "test_slow_i.py").write_text(
        "import time\ndef test_slow_i():\n    time.sleep(20)\n    assert True\n",
        encoding="utf-8",
    )

    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.chdir(ws)

    proj = Project.create(str(repo), ws, scope_types=["unit", "integration"], name="slow-m4a")
    proj.ownership_confirmed = True
    proj.authorization_confirmed = True
    proj.config = ProjectConfig(timeout_seconds=60, max_workers=2)
    proj.save(ws)
    PersistenceManager(ws).sync_project_record(proj)
    plan = create_plan(
        project=proj,
        inspection_facts=[f.to_dict() for f in inspect_project(str(repo)).facts],
        project_scope=proj.scope,
        authorization_manifest={},
        plan_revision=1,
    )
    plan.save(ws, proj.id)
    proj.selected_plan_revision = plan.plan_revision
    proj.save(ws)
    assert (
        approve_command_impl(
            str(repo), confirm_all=True, workspace_path=ws, non_interactive=True, quiet=True
        )["exit_code"]
        == 0
    )

    runner = WorkerRunner(ws)
    box: dict[str, Any] = {}

    def _run() -> None:
        box["summary"] = runner.execute_run(
            project=proj, selected_types=["unit", "integration"], max_workers=2
        )

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    deadline = time.monotonic() + 20.0
    run_id: str | None = None
    while time.monotonic() < deadline:
        latest = runner.state_machine.engine.get_latest_run(proj.id)
        if latest and latest["state"] == RunState.RUNNING.value:
            leases = runner.state_machine.engine.list_active_leases(latest["run_id"])
            if len(leases) >= 1:
                run_id = latest["run_id"]
                break
        time.sleep(0.1)
    assert run_id is not None, "Parallel run did not enter RUNNING state in time"
    time.sleep(0.5)
    assert runner.state_machine.cancel_run(run_id, "M4a parallel cancel test")[0]
    t.join(timeout=30.0)
    assert not t.is_alive()
    assert box["summary"].status == RunState.CANCELLED.value
    assert runner.state_machine.engine.list_active_leases(run_id) == []
    _assert_no_run_docker_leftovers(run_id)
