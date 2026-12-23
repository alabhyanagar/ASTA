"""Unit and concurrency stress tests for M4a (v2.0.0) parallel single-host worker pool."""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from click.testing import CliRunner

from asta.cli import cli
from asta.evaluator import AttemptStatus
from asta.mcp_server import create_mcp_server
from asta.models import Project, ProjectConfig
from asta.persistence import PersistenceManager
from asta.planner import PlanCheck, create_plan
from asta.recommendation import approve_command_impl
from asta.schema import ASTA_TOML_SCHEMA, MAX_WORKERS_LIMIT
from asta.state_machine import RunState, RunStateMachine
from asta.ui.shell import _VALUE_OPTIONS
from asta.worker.runner import WorkerRunner


def _make_fake_attempt(
    runner: WorkerRunner,
    plan_check: PlanCheck,
    *,
    status: AttemptStatus = AttemptStatus.PASSED,
    cancelled: bool = False,
    duration: float = 0.05,
    attempt_num: int = 1,
) -> tuple[Any, dict[str, Any], dict[str, Any]]:
    raw_outcome = (
        "cancelled"
        if cancelled
        else ("failed" if status == AttemptStatus.FAILED else "passed")
    )
    out = {
        "adapter_id": plan_check.adapter_id,
        "exit_code": 0 if status == AttemptStatus.PASSED and not cancelled else 1,
        "raw_outcome": raw_outcome,
        "junit_valid": not cancelled,
        "tests_executed": 0 if cancelled else 1,
        "cases": [] if cancelled else [{"name": f"case_{plan_check.key}", "status": raw_outcome}],
        "summary": {
            "total": 0 if cancelled else 1,
            "passed": 1 if status == AttemptStatus.PASSED and not cancelled else 0,
            "failed": 1 if status == AttemptStatus.FAILED and not cancelled else 0,
        },
    }
    ev = runner.evaluator.evaluate_attempt(
        adapter_output=None if cancelled else out,
        expectation_source=plan_check.execution_spec.get("expectation_source", "existing_test"),
        cancelled_before_start=cancelled,
    )
    rec = {
        "attempt_id": f"att_{plan_check.capability_id}_{attempt_num}",
        "attempt_number": attempt_num,
        "status": ev.status.value,
        "exit_code": out["exit_code"],
        "duration_seconds": duration,
        "cancelled": cancelled,
        "adapter_output": out,
    }
    return ev, rec, {"attempt_id": rec["attempt_id"], "cleanup_ok": True}


def _setup_approved_project(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    max_workers: int = 1,
) -> tuple[Path, Path, Project, Any]:
    ws = tmp_path / "ws"
    repo = tmp_path / "repo"
    ws.mkdir()
    (repo / "tests" / "unit").mkdir(parents=True)
    (repo / "tests" / "integration").mkdir(parents=True)
    (repo / "pyproject.toml").write_text(
        '[project]\nname = "m4a-proj"\nversion = "0.1.0"\ndependencies = ["pytest>=8.0"]\n',
        encoding="utf-8",
    )
    (repo / "asta.toml").write_text(
        f'schema_version = 1\n\n[project]\nname = "m4a-proj"\nsource = "."\n\n'
        f'[scope]\ntypes = ["unit", "integration"]\nrisk_approval = "low"\n\n'
        f'[execution]\ntimeout_seconds = 60\nmax_workers = {max_workers}\n',
        encoding="utf-8",
    )
    (repo / "tests" / "unit" / "test_a.py").write_text("def test_a(): assert 1 == 1\n", encoding="utf-8")
    (repo / "tests" / "integration" / "test_b.py").write_text(
        "def test_b(): assert 2 == 2\n", encoding="utf-8"
    )
    monkeypatch.chdir(ws)
    proj = Project.create(str(repo), ws, scope_types=["unit", "integration"], name="m4a-proj")
    proj.ownership_confirmed = True
    proj.authorization_confirmed = True
    proj.config = ProjectConfig(timeout_seconds=60, max_workers=max_workers)
    proj.save(ws)
    pm = PersistenceManager(ws)
    pm.sync_project_record(proj)
    from asta.inspection import inspect_project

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
    binding = approve_command_impl(
        str(repo), confirm_all=True, workspace_path=ws, non_interactive=True, quiet=True
    )
    assert binding["exit_code"] == 0, binding
    return ws, repo, proj, plan


def test_schema_and_project_config_max_workers_bounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """max_workers accepts 1..16 and rejects 0, -1, 17, strings, and booleans."""
    base_cfg = {
        "schema_version": 1,
        "project": {"name": "demo", "source": "."},
        "scope": {"types": ["unit"], "risk_approval": "low"},
        "execution": {"timeout_seconds": 60, "max_workers": 1},
    }
    for valid in (1, 4, MAX_WORKERS_LIMIT):
        cfg = {**base_cfg, "execution": {"timeout_seconds": 60, "max_workers": valid}}
        jsonschema.validate(instance=cfg, schema=ASTA_TOML_SCHEMA)
        assert ProjectConfig(timeout_seconds=60, max_workers=valid).max_workers == valid

    for invalid in (0, -1, MAX_WORKERS_LIMIT + 1, "4", True):
        cfg = {**base_cfg, "execution": {"timeout_seconds": 60, "max_workers": invalid}}
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(instance=cfg, schema=ASTA_TOML_SCHEMA)
        with pytest.raises(ValueError):
            ProjectConfig(timeout_seconds=60, max_workers=invalid)  # type: ignore[arg-type]

    ws, repo, _proj, _plan = _setup_approved_project(tmp_path, monkeypatch, max_workers=1)
    cli_runner = CliRunner()
    bad = cli_runner.invoke(
        cli, ["project", "update", str(repo), "--max-workers", str(MAX_WORKERS_LIMIT + 1), "--json"]
    )
    assert bad.exit_code == 2
    ok = cli_runner.invoke(
        cli, ["project", "update", str(repo), "--max-workers", "4", "--json"]
    )
    assert ok.exit_code == 0, ok.output
    assert json.loads(ok.output)["data"]["max_workers"] == 4


def test_worker_leases_concurrency_exclusivity_and_reclamation(tmp_path: Path) -> None:
    """12 threads racing 8 checks respect max_workers=4, resource_group exclusivity, and dead-PID reclaim."""
    db_path = tmp_path / "asta.db"
    sm = RunStateMachine(db_path)
    checks = [
        {"check_id": f"chk_{i}", "check_key": f"k_{i}", "capability_id": f"cap_{i}"}
        for i in range(8)
    ]
    assert sm.start_run("run_lease_1", "proj_1", 1, "h" * 64, ["unit"], "low", checks)
    assert sm.start_worker("run_lease_1", "coord_1")[0]
    assert sm.start_checks("run_lease_1", "coord_1")

    # Separate run still blocked on singleton active_worker coordinator slot.
    assert sm.start_run("run_lease_2", "proj_1", 1, "h" * 64, ["unit"], "low", [])
    ok2, msg2 = sm.start_worker("run_lease_2", "coord_2")
    assert not ok2 and "occupied" in msg2.lower()

    lock = threading.Lock()
    acquired: list[tuple[str, str]] = []
    max_seen = 0

    def _race(idx: int) -> None:
        nonlocal max_seen
        cid = f"chk_{idx % 8}"
        ok, _msg, lease_id = sm.engine.acquire_check_lease(
            "run_lease_1", cid, f"w-{idx}", max_workers=4
        )
        if ok and lease_id is not None:
            with lock:
                acquired.append((cid, lease_id))
                max_seen = max(max_seen, len(sm.engine.list_active_leases("run_lease_1")))
            time.sleep(0.05)
            assert sm.engine.release_check_lease(lease_id, check_id=cid)

    with ThreadPoolExecutor(max_workers=12) as pool:
        list(pool.map(_race, range(12)))

    assert 1 <= max_seen <= 4
    assert len({cid for cid, _ in acquired}) == len(acquired)
    assert sm.engine.list_active_leases("run_lease_1") == []

    # Exclusive resource_group='sidecar' blocks second sidecar check while independent check proceeds.
    ok_s1, _, l_s1 = sm.engine.acquire_check_lease(
        "run_lease_1", "chk_0", "ws1", max_workers=3, resource_group="sidecar"
    )
    assert ok_s1 and l_s1
    ok_s2, msg_s2, _ = sm.engine.acquire_check_lease(
        "run_lease_1", "chk_1", "ws2", max_workers=3, resource_group="sidecar"
    )
    assert not ok_s2 and "busy" in msg_s2.lower()
    ok_u, _, l_u = sm.engine.acquire_check_lease(
        "run_lease_1", "chk_2", "wu", max_workers=3, resource_group=None
    )
    assert ok_u and l_u
    sm.engine.release_check_lease(l_s1)
    sm.engine.release_check_lease(l_u)

    # Dead-PID & expired lease reclamation.
    ok_dead, _, l_dead = sm.engine.acquire_check_lease(
        "run_lease_1", "chk_3", "wdead", max_workers=1
    )
    assert ok_dead and l_dead
    from asta.sqlite_utils import connect_sqlite

    with connect_sqlite(db_path) as conn:
        conn.execute("UPDATE worker_leases SET pid = -999999 WHERE lease_id = ?", (l_dead,))
        conn.commit()
    ok_reclaim, _, l_new = sm.engine.acquire_check_lease(
        "run_lease_1", "chk_4", "wnew", max_workers=1
    )
    assert ok_reclaim and l_new
    sm.engine.release_check_lease(l_new)

    ok_exp, _, l_exp = sm.engine.acquire_check_lease(
        "run_lease_1", "chk_5", "wexp", max_workers=1
    )
    assert ok_exp and l_exp
    with connect_sqlite(db_path) as conn:
        conn.execute(
            "UPDATE worker_leases SET lease_expires_at = '2000-01-01T00:00:00Z' WHERE lease_id = ?",
            (l_exp,),
        )
        conn.commit()
    # Same live PID lease must NOT be stolen strictly on wall-clock TTL expiry (e.g., laptop sleep).
    ok_keep, _, _ = sm.engine.acquire_check_lease(
        "run_lease_1", "chk_6", "wnew2", max_workers=1
    )
    assert not ok_keep
    # Expired lease from a dead PID MUST be reclaimed.
    with connect_sqlite(db_path) as conn:
        conn.execute(
            "UPDATE worker_leases SET pid = -999998 WHERE lease_id = ?",
            (l_exp,),
        )
        conn.commit()
    ok_reclaim2, _, l_new2 = sm.engine.acquire_check_lease(
        "run_lease_1", "chk_6", "wnew2", max_workers=1
    )
    assert ok_reclaim2 and l_new2
    sm.engine.release_check_lease(l_new2)


def test_parallel_pool_barrier_ordering_and_sidecar_serialization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Barrier proves real concurrency; sidecar checks serialize; report preserves plan index order."""
    ws, repo, proj, plan = _setup_approved_project(tmp_path, monkeypatch, max_workers=3)
    runner = WorkerRunner(ws)
    monkeypatch.setattr(runner, "_check_docker_worker_ready", lambda *a, **kw: (True, "ok", {}))
    monkeypatch.setattr(runner, "_check_extra_adapter_images_ready", lambda *a, **kw: (True, "ok"))
    monkeypatch.setattr(runner, "_prepare_environments", lambda *a, **kw: {})

    # Build 3 synthetic checks: 2 independent non-sidecar checks must pass Barrier(2),
    # while 2 sidecar checks must never overlap.
    from asta.worker.runner import _RunExecutionContext

    base_chk = plan.get_included_checks()[0]

    def _clone(cap: str, key: str, svcs: list[str] | None = None) -> PlanCheck:
        spec = dict(base_chk.execution_spec)
        if svcs:
            spec["service_sidecars"] = svcs
        else:
            spec.pop("service_sidecars", None)
        return PlanCheck(**{**base_chk.__dict__, "capability_id": cap, "key": key, "execution_spec": spec})

    checks = [
        _clone("cap_unit_a", "unit_a"),
        _clone("cap_sidecar_1", "sidecar_1", ["postgres"]),
        _clone("cap_unit_b", "unit_b"),
        _clone("cap_sidecar_2", "sidecar_2", ["postgres"]),
    ]
    run_id = "run_barrier_1"
    sm_checks = [
        {"check_id": f"chk_{i}", "check_key": c.key, "capability_id": c.capability_id}
        for i, c in enumerate(checks)
    ]
    assert runner.state_machine.start_run(run_id, proj.id, 1, plan.content_hash, ["unit"], "low", sm_checks)
    assert runner.state_machine.start_worker(run_id, "coord_b")[0]
    assert runner.state_machine.start_checks(run_id, "coord_b")

    unit_barrier = threading.Barrier(2, timeout=5.0)
    sc_lock = threading.Lock()
    sc_active = 0
    sc_max = 0

    def _stub_attempt(**kwargs: Any) -> Any:
        nonlocal sc_active, sc_max
        pc: PlanCheck = kwargs["plan_check"]
        if pc.key in {"unit_a", "unit_b"}:
            unit_barrier.wait()
            # Finish unit_b faster than unit_a to test deterministic plan-order assembly.
            time.sleep(0.15 if pc.key == "unit_a" else 0.01)
        else:
            with sc_lock:
                sc_active += 1
                sc_max = max(sc_max, sc_active)
            time.sleep(0.08)
            with sc_lock:
                sc_active -= 1
        return _make_fake_attempt(runner, pc, attempt_num=kwargs["attempt_num"])

    monkeypatch.setattr(runner, "_execute_single_attempt", _stub_attempt)
    ctx = _RunExecutionContext(
        run_id=run_id, worker_id="coord_b", source_path=repo, max_workers=3
    )
    evals, details, _cleanups, cancelled = runner._execute_checks_pool(
        run_ctx=ctx,
        project_id=proj.id,
        work_items=[{"idx": i, "plan_check": c, "check_id": f"chk_{i}"} for i, c in enumerate(checks)],
        prepared_caches={},
        image_prov={},
        explicit_timeout_assertion=False,
        timeout_override=None,
        keep_artifacts_on_fail=False,
        fail_fast=False,
    )
    assert not cancelled
    assert sc_max == 1
    assert [e.check_key for e in evals] == ["unit_a", "sidecar_1", "unit_b", "sidecar_2"]
    assert [d["check_key"] for d in details] == ["unit_a", "sidecar_1", "unit_b", "sidecar_2"]
    assert runner.state_machine.engine.list_active_leases(run_id) == []


def test_fail_fast_ends_failed_not_cancelled_and_cancel_releases_leases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """fail_fast aborts siblings & skips unstarted checks while ending 'failed'; cancel ends 'cancelled'."""
    ws, repo, proj, plan = _setup_approved_project(tmp_path, monkeypatch, max_workers=2)
    runner = WorkerRunner(ws)
    monkeypatch.setattr(runner, "_check_docker_worker_ready", lambda *a, **kw: (True, "ok", {}))
    monkeypatch.setattr(runner, "_check_extra_adapter_images_ready", lambda *a, **kw: (True, "ok"))
    monkeypatch.setattr(runner, "_prepare_environments", lambda *a, **kw: {})

    def _fail_fast_stub(**kwargs: Any) -> Any:
        pc: PlanCheck = kwargs["plan_check"]
        if pc.capability_id == "pytest_unit":
            time.sleep(0.05)
            return _make_fake_attempt(runner, pc, status=AttemptStatus.FAILED)
        # Sibling waits for fail_fast_event via cancel_check probe.
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if kwargs["cancel_check"]():
                return _make_fake_attempt(runner, pc, cancelled=True)
            time.sleep(0.02)
        return _make_fake_attempt(runner, pc, status=AttemptStatus.PASSED)

    monkeypatch.setattr(runner, "_execute_single_attempt", _fail_fast_stub)
    summary = runner.execute_run(
        project=proj,
        selected_types=["unit", "integration"],
        fail_fast=True,
        max_workers=2,
    )
    assert summary.status == RunState.FAILED.value
    assert runner.state_machine.engine.list_active_leases(summary.run_id) == []
    assert any(c["status"] == AttemptStatus.SKIPPED.value for c in summary.checks)

    # Now test mid-run user cancel.
    entered = threading.Event()

    def _cancel_stub(**kwargs: Any) -> Any:
        entered.set()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if kwargs["cancel_check"]():
                return _make_fake_attempt(runner, kwargs["plan_check"], cancelled=True)
            time.sleep(0.02)
        return _make_fake_attempt(runner, kwargs["plan_check"], status=AttemptStatus.PASSED)

    monkeypatch.setattr(runner, "_execute_single_attempt", _cancel_stub)
    res_box: dict[str, Any] = {}

    def _run_bg() -> None:
        res_box["summary"] = runner.execute_run(
            project=proj, selected_types=["unit", "integration"], max_workers=2
        )

    t = threading.Thread(target=_run_bg, daemon=True)
    t.start()
    assert entered.wait(timeout=3.0)
    time.sleep(0.05)
    latest = runner.state_machine.engine.get_latest_run(proj.id)
    assert latest is not None
    assert runner.state_machine.cancel_run(latest["run_id"], "user cancel test")[0]
    t.join(timeout=5.0)
    assert not t.is_alive()
    assert res_box["summary"].status == RunState.CANCELLED.value
    assert runner.state_machine.engine.list_active_leases(latest["run_id"]) == []


def test_artifact_store_parallel_stress(tmp_path: Path) -> None:
    """16 threads writing identical and distinct hashes hit zero PermissionError or hash mismatch."""
    pm = PersistenceManager(tmp_path)

    def _write(i: int) -> dict[str, Any]:
        payload = b"shared-payload" if i % 2 == 0 else f"unique-{i}".encode()
        return pm.artifact_manager.store_artifact(f"att_{i}", "stdout", payload)

    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(_write, range(32)))

    assert len(results) == 32
    for rec in results:
        assert pm.artifact_manager.verify_artifact_integrity(rec["artifact_id"])


def test_worker_scratch_not_swept_during_active_run(tmp_path: Path) -> None:
    """WorkerRunner.__init__ preserves ephemeral auth files while another run holds active_worker."""
    ws = tmp_path / "ws"
    ws.mkdir()
    pm = PersistenceManager(ws)
    sm = RunStateMachine(pm.db_path)
    assert sm.start_run("run_live", "proj_live", 1, "h" * 64, ["ui"], "low", [])
    assert sm.start_worker("run_live", "coord_live")[0]
    assert sm.start_checks("run_live", "coord_live")

    auth_file = pm.artifacts_dir / "worker_scratch" / "scratch-abc" / "storageState.json"
    auth_file.parent.mkdir(parents=True, exist_ok=True)
    auth_file.write_text('{"cookies": []}', encoding="utf-8")

    WorkerRunner(ws)
    assert auth_file.exists()

    # Once run completes, next idle WorkerRunner cleans the orphaned file.
    assert sm.complete_run("run_live", "coord_live", True)[0]
    WorkerRunner(ws)
    assert not auth_file.exists()


def test_start_sidecar_reuses_existing_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """_start_sidecar with existing_network_name attaches instead of calling networks.create()."""
    ws = tmp_path / "ws"
    repo = tmp_path / "repo"
    ws.mkdir()
    repo.mkdir()
    runner = WorkerRunner(ws)

    class _FakeNet:
        def connect(self, *_a: Any, **_kw: Any) -> None:
            pass

        def remove(self) -> None:
            pass

    class _FakeContainer:
        def start(self) -> None:
            pass

    class _FakeClient:
        def __init__(self) -> None:
            self.created_networks = 0
            self.api = self
            self.networks = self
            self.containers = self

        def create(self, **_kw: Any) -> Any:
            self.created_networks += 1
            raise AssertionError("Should not create a duplicate sidecar network!")

        def get(self, name: str) -> Any:
            return _FakeContainer() if name == "cid_1" else _FakeNet()

        def create_host_config(self, **kw: Any) -> dict[str, Any]:
            return kw

        def create_container(self, **_kw: Any) -> dict[str, str]:
            return {"Id": "cid_1"}

    class _FakeSandbox:
        def __init__(self) -> None:
            self._client = _FakeClient()
            self._image = "asta-worker:1.0"
            self._network_name = None
            self._network = None
            self._docker_mounts = {}
            self._prepared = False

        def _prepare_mounts(self, _mounts: Any) -> dict[str, Any]:
            return {}

        def _build_host_config(self, _req: Any) -> dict[str, Any]:
            return {}

    fake = _FakeSandbox()
    monkeypatch.setattr(runner, "_create_sandbox", lambda **_kw: fake)
    _ct, net_name, health_url = runner._start_sidecar(
        run_id="run_shared",
        worker_id="w1",
        source_path=repo,
        sidecar_config={"start_cmd": "uvicorn app:app", "health_url": "/health", "port": 8000},
        existing_network_name="asta-sidecar-run_shared",
    )
    assert net_name == "asta-sidecar-run_shared"
    assert health_url == "http://127.0.0.1:8000/health"
    assert fake._client.created_networks == 0


def test_cli_shell_mcp_max_workers_and_cancel_json_no_race(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify --max-workers wiring in shell/MCP and cancel --json respecting active worker_pid."""
    assert "--max-workers" in _VALUE_OPTIONS["run"]
    assert "--max-workers" in _VALUE_OPTIONS["rerun"]
    assert "--max-workers" in _VALUE_OPTIONS["test"]

    ws, repo, _proj, _plan = _setup_approved_project(tmp_path, monkeypatch, max_workers=1)
    server = create_mcp_server(workspace_path=ws)

    def _call(name: str, args: dict[str, Any]) -> dict[str, Any]:
        res = asyncio.run(server.call_tool(name, args))
        assert res.structured_content is not None
        return dict(res.structured_content)

    bad = _call("asta_run", {"path_or_url": str(repo), "max_workers": 17})
    assert bad["ok"] is False and bad["error_code"] == "invalid_max_workers"

    # Seed an active run with live PID; cancel --json must wait on worker instead of calling cleanup_by_run_id directly.
    pm = PersistenceManager(ws)
    sm = RunStateMachine(pm.db_path)
    proj = Project.load(str(repo), ws)
    assert proj is not None
    assert sm.start_run("run_cjson", proj.id, 1, "h" * 64, ["unit"], "low", [])
    assert sm.start_worker("run_cjson", "w_live")[0]
    assert sm.start_checks("run_cjson", "w_live")
    from asta.sqlite_utils import connect_sqlite

    with connect_sqlite(pm.db_path) as conn:
        conn.execute("UPDATE active_worker SET pid = ? WHERE run_id = 'run_cjson'", (os.getpid(),))
        conn.commit()
    runs_dir = ws / ".asta" / "projects" / proj.id / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    (runs_dir / "run_1.json").write_text(
        json.dumps({"run_id": "run_cjson", "project_id": proj.id, "status": "running"}),
        encoding="utf-8",
    )

    called_direct = {"hit": False}
    monkeypatch.setattr(
        "asta.commands.cancel.DockerSandbox.cleanup_by_run_id",
        lambda *_a, **_kw: called_direct.__setitem__("hit", True) or {"cleanup_ok": True},
    )
    monkeypatch.setattr(
        "asta.commands.cancel._wait_for_worker_cleanup",
        lambda *_a, **_kw: {"cleanup_ok": False, "cleanup_pending": True},
    )
    out = CliRunner().invoke(cli, ["cancel", str(repo), "--json"])
    assert out.exit_code == 0, out.output
    assert called_direct["hit"] is False
    assert json.loads(out.output)["data"]["cleanup"]["cleanup_pending"] is True


def test_wait_for_sidecar_health_uses_explicit_container(tmp_path: Path) -> None:
    """_wait_for_sidecar_health probes the passed container via exec_run rather than self._sidecar_container."""
    runner = WorkerRunner(tmp_path)
    calls: list[list[str]] = []

    class _FakeExecRes:
        exit_code = 0
        output = b""

    class _FakeContainer:
        def exec_run(self, cmd: list[str]) -> _FakeExecRes:
            calls.append(cmd)
            return _FakeExecRes()

    runner._wait_for_sidecar_health("http://127.0.0.1:8000/health", timeout=5, interval=0.01, container=_FakeContainer())
    assert len(calls) == 1
    assert calls[0][:2] == ["sh", "-c"]
    assert "http://127.0.0.1:8000/health" in calls[0][2]


def test_cleanup_run_sidecars_stops_app_before_infra_network_removal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """App sidecar stops/detaches before SidecarManager.cleanup_all() so the shared network can be removed."""
    from asta.worker.runner import _RunExecutionContext

    runner = WorkerRunner(tmp_path)
    order: list[tuple[str, str]] = []

    class _FakeSvcMgr:
        def cleanup_all(self) -> None:
            order.append(("infra", ""))

    monkeypatch.setattr(
        runner,
        "_cleanup_sidecar",
        lambda _ct, net_name: order.append(("app", net_name)),
    )
    ctx = _RunExecutionContext(run_id="run_ord", worker_id="w1", source_path=tmp_path, max_workers=1)
    ctx.sidecar_started = True
    ctx.sidecar_container = object()
    ctx.sidecar_network = "asta-sidecar-run_ord"
    ctx.service_sidecar_manager = _FakeSvcMgr()

    runner._cleanup_run_sidecars(ctx)
    assert order == [("app", ""), ("infra", "")]


def test_cancelled_finalize_clears_canaries_and_cleans_sidecars(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Early cancelled return in _finalize_execution_summary clears transient canaries and tears down sidecars."""
    from asta.worker.runner import _RunExecutionContext

    ws, repo, proj, plan = _setup_approved_project(tmp_path, monkeypatch, max_workers=1)
    runner = WorkerRunner(ws)
    cleaned = {"sidecars": False, "canaries_cleared": False}
    monkeypatch.setattr(
        runner,
        "_cleanup_run_sidecars",
        lambda _ctx, progress_cb=None: cleaned.__setitem__("sidecars", True),
    )
    monkeypatch.setattr(
        "asta.worker.result_parser.set_transient_run_canaries",
        lambda _rid, vals: cleaned.__setitem__("canaries_cleared", vals == ()),
    )
    run_id = "run_cancel_fin"
    assert runner.state_machine.start_run(run_id, proj.id, 1, plan.content_hash, ["unit"], "low", [])
    assert runner.state_machine.start_worker(run_id, "w_cf")[0]
    assert runner.state_machine.start_checks(run_id, "w_cf")
    assert runner.state_machine.cancel_run(run_id, "test cancel")[0]
    from types import SimpleNamespace

    binding = SimpleNamespace(binding_id="bind_cancel_fin")
    ctx = _RunExecutionContext(run_id=run_id, worker_id="w_cf", source_path=repo, max_workers=1)
    summary = runner._finalize_execution_summary(
        run_id=run_id,
        worker_id="w_cf",
        project=proj,
        plan=plan,
        binding=binding,
        selected_types=["unit"],
        source_path=repo,
        source_hash_before="a",
        source_hash_after="a",
        started_at="2026-12-23T00:00:00Z",
        check_evaluations=[],
        check_details=[],
        cleanup_reports=[],
        cancelled=True,
        run_canaries=["canary_secret"],
        run_ctx=ctx,
    )
    assert summary.status == RunState.CANCELLED.value
    assert cleaned["sidecars"] is True
    assert cleaned["canaries_cleared"] is True
