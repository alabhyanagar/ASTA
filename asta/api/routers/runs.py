"""Run launch, live SSE progress, cancel, rerun, and diff routes (IF-API-001)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from sse_starlette.sse import EventSourceResponse

from asta.api.auth import (
    Principal,
    get_current_principal,
    has_project_access,
    require_project_access,
)
from asta.api.errors import ApiError
from asta.api.run_manager import ApiRunManager
from asta.api.schemas import RerunRequest, RunLaunchRequest
from asta.commands.diff import _diff_runs
from asta.mcp_server import AstaMCPService
from asta.models import Project
from asta.reporting import ReportComposer, ReportError
from asta.state_machine import RunStateMachine

router = APIRouter(prefix="/api/v1", tags=["runs"])


def _resolve_run_project_or_404(request: Request, run_id: str) -> str:
    manager: ApiRunManager = request.app.state.run_manager
    project_id = manager.resolve_project_id(run_id)
    if project_id is None:
        raise ApiError("run_not_found", f"Run '{run_id}' not found.", status_code=404)
    return project_id


def _collect_runs(workspace: Path, *, project_id: str | None = None) -> list[dict[str, Any]]:
    by_id: dict[str, dict[str, Any]] = {}
    for entry in Project.get_runs(workspace):
        rid = entry.get("run_id")
        if not rid:
            continue
        if project_id is not None and entry.get("project_id") != project_id:
            continue
        by_id[str(rid)] = dict(entry)

    db_path = workspace / ".asta" / "asta.db"
    if db_path.is_file():
        import sqlite3
        from contextlib import closing

        from asta.sqlite_utils import connect_sqlite

        with closing(connect_sqlite(db_path, row_factory=sqlite3.Row)) as conn:
            has_table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='run_state_machine'"
            ).fetchone()
            if has_table:
                if project_id is not None:
                    rows = conn.execute(
                        "SELECT * FROM run_state_machine WHERE project_id = ? ORDER BY created_at DESC",
                        (project_id,),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM run_state_machine ORDER BY created_at DESC"
                    ).fetchall()
                for row in rows:
                    data = dict(row)
                    rid = str(data["run_id"])
                    merged = by_id.get(rid, {})
                    merged.setdefault("run_id", rid)
                    merged.setdefault("project_id", data.get("project_id"))
                    merged.setdefault("run_name", data.get("run_name"))
                    merged.setdefault("plan_revision", data.get("plan_revision"))
                    merged["state"] = data.get("state")
                    merged.setdefault("status", data.get("state"))
                    merged.setdefault("started_at", data.get("started_at") or data.get("created_at"))
                    merged.setdefault("completed_at", data.get("completed_at"))
                    merged["checks_total"] = data.get("checks_total", 0)
                    merged["checks_completed"] = data.get("checks_completed", 0)
                    merged["checks_failed"] = data.get("checks_failed", 0)
                    by_id[rid] = merged

    # Resolve display names so the Web UI never shows raw proj_ ids.
    names: dict[str, str] = {}
    for entry in by_id.values():
        pid = entry.get("project_id")
        if pid and str(pid) not in names:
            proj = Project.load(str(pid), workspace)
            names[str(pid)] = proj.name if proj is not None else str(pid)
        if pid:
            entry.setdefault("project_name", names[str(pid)])
    items = list(by_id.values())
    items.sort(key=lambda r: str(r.get("started_at") or r.get("created_at") or ""), reverse=True)
    return items


@router.get("/runs")
def list_all_runs(
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    workspace: Path = request.app.state.settings.workspace_path
    runs = [
        r
        for r in _collect_runs(workspace)
        if r.get("project_id") and has_project_access(principal, str(r["project_id"]))
    ]
    return {"runs": runs, "count": len(runs)}


@router.get("/projects/{project_id}/runs")
def list_project_runs(
    project_id: str,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    workspace: Path = request.app.state.settings.workspace_path
    project = Project.load(project_id, workspace)
    if project is None:
        raise ApiError("project_not_found", f"Project '{project_id}' not found.", status_code=404)
    require_project_access(principal, project.id)
    runs = _collect_runs(workspace, project_id=project.id)
    return {"runs": runs, "count": len(runs)}


@router.post("/projects/{project_id}/runs", status_code=202)
def launch_run(
    project_id: str,
    payload: RunLaunchRequest,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    workspace: Path = request.app.state.settings.workspace_path
    project = Project.load(project_id, workspace)
    if project is None:
        raise ApiError("project_not_found", f"Project '{project_id}' not found.", status_code=404)
    require_project_access(principal, project.id, write=True)
    manager: ApiRunManager = request.app.state.run_manager
    return manager.start_run(
        project=project,
        selected_types=payload.types,
        plan_selector=payload.plan_selector,
        run_name=payload.run_name,
        fail_fast=payload.fail_fast,
        timeout_override=payload.timeout_override,
        keep_artifacts_on_fail=payload.keep_artifacts_on_fail,
        max_workers=payload.max_workers,
    )


@router.get("/runs/{run_id}")
def get_run(
    run_id: str,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    workspace: Path = request.app.state.settings.workspace_path
    project_id = _resolve_run_project_or_404(request, run_id)
    require_project_access(principal, project_id)
    db_path = workspace / ".asta" / "asta.db"
    result: dict[str, Any] = {"run_id": run_id, "project_id": project_id}
    if db_path.is_file():
        sm = RunStateMachine(db_path)
        status = sm.get_run_status(run_id)
        if status is not None:
            result.update(status)
        result["leases"] = sm.engine.list_active_leases(run_id)
        result["checks"] = sm.engine.get_checks_for_run(run_id)
    else:
        result["leases"] = []
        result["checks"] = []
    for entry in Project.get_runs(workspace):
        if entry.get("run_id") == run_id:
            result["summary"] = entry
            break
    startup_err = request.app.state.run_manager.get_startup_error(run_id)
    if startup_err:
        result["startup_error"] = startup_err
    return result


@router.get("/runs/{run_id}/events")
async def stream_run_events(
    run_id: str,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> EventSourceResponse:
    project_id = _resolve_run_project_or_404(request, run_id)
    require_project_access(principal, project_id)
    manager: ApiRunManager = request.app.state.run_manager
    return EventSourceResponse(manager.stream_run_events(run_id, request))


@router.post("/runs/{run_id}/cancel")
def cancel_run(
    run_id: str,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    workspace: Path = request.app.state.settings.workspace_path
    project_id = _resolve_run_project_or_404(request, run_id)
    require_project_access(principal, project_id, write=True)
    db_path = workspace / ".asta" / "asta.db"
    if not db_path.is_file():
        raise ApiError("run_not_active", f"Run '{run_id}' is not active.", status_code=409)
    sm = RunStateMachine(db_path)
    state = sm.engine.get_run_state(run_id)
    if state is None:
        raise ApiError("run_not_active", f"Run '{run_id}' is not active.", status_code=409)
    if str(state.get("state") or "") in {"completed", "failed", "partial", "blocked", "cancelled", "no_result"}:
        raise ApiError(
            "run_already_terminal",
            f"Run '{run_id}' has already ended with state '{state.get('state')}'.",
            status_code=409,
        )
    res = AstaMCPService(workspace).cancel(project_id, run_id=run_id)
    if not res.get("ok"):
        raise ApiError(
            str(res.get("status") or "cancel_failed"),
            str(res.get("error") or "Failed to cancel run."),
            status_code=409,
        )
    return res


@router.post("/runs/{run_id}/rerun", status_code=202)
def rerun_run(
    run_id: str,
    payload: RerunRequest,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    workspace: Path = request.app.state.settings.workspace_path
    project_id = _resolve_run_project_or_404(request, run_id)
    require_project_access(principal, project_id, write=True)
    project = Project.load(project_id, workspace)
    if project is None:
        raise ApiError("project_not_found", f"Project '{project_id}' not found.", status_code=404)

    explicit_keys: set[str] | None = None
    if payload.flake_check:
        prior = next((r for r in Project.get_runs(workspace) if r.get("run_id") == run_id), None)
        if prior is None:
            raise ApiError("run_not_found", f"Prior run summary '{run_id}' not found.", status_code=404)
        explicit_keys = {
            str(c.get("check_key"))
            for c in (prior.get("checks") or [])
            if c.get("status") == "Flaky" and c.get("check_key")
        }
        if not explicit_keys:
            raise ApiError(
                "no_flaky_checks",
                f"Run '{run_id}' contains no flaky checks to rerun.",
                status_code=409,
            )

    manager: ApiRunManager = request.app.state.run_manager
    return manager.start_run(
        project=project,
        selected_types=payload.types,
        plan_selector=payload.plan_selector,
        run_name=payload.run_name,
        fail_fast=payload.fail_fast,
        timeout_override=payload.timeout_override,
        keep_artifacts_on_fail=payload.keep_artifacts_on_fail,
        max_workers=payload.max_workers,
        prior_run_id=run_id,
        flake_check=payload.flake_check,
        explicit_check_keys=explicit_keys,
    )


@router.get("/diff")
def diff_runs(
    request: Request,
    run_a: str = Query(min_length=1),
    run_b: str = Query(min_length=1),
    project_id: str | None = Query(default=None),
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    workspace: Path = request.app.state.settings.workspace_path
    composer = ReportComposer(workspace)
    project_path_arg: Path | None = None
    if project_id is not None:
        proj = Project.load(project_id, workspace)
        if proj is None:
            raise ApiError("project_not_found", f"Project '{project_id}' not found.", status_code=404)
        require_project_access(principal, proj.id)
        project_path_arg = Path(proj.source_path)

    # Pre-filter candidate projects authorized for principal so error messages never leak foreign names/IDs.
    try:
        if project_path_arg is not None:
            selected_a = composer.select_run(run_id=run_a, project_path=project_path_arg)
            selected_b = composer.select_run(run_id=run_b, project_path=project_path_arg)
        else:
            allowed_projects = [
                p for p in Project.list_all(workspace) if has_project_access(principal, p.id)
            ]
            selected_a = None
            selected_b = None
            for proj in allowed_projects:
                cand_a = composer.select_run(run_id=run_a, project_path=Path(proj.source_path))
                if cand_a is not None:
                    if selected_a is not None:
                        raise ApiError(
                            "ambiguous_run_reference",
                            "Ambiguous run reference within authorized projects; specify full run_id or project_id.",
                            status_code=409,
                        )
                    selected_a = cand_a
                cand_b = composer.select_run(run_id=run_b, project_path=Path(proj.source_path))
                if cand_b is not None:
                    if selected_b is not None:
                        raise ApiError(
                            "ambiguous_run_reference",
                            "Ambiguous run reference within authorized projects; specify full run_id or project_id.",
                            status_code=409,
                        )
                    selected_b = cand_b
    except ReportError as exc:
        raise ApiError(
            "ambiguous_run_reference",
            "Ambiguous run reference within authorized projects; specify full run_id or project_id.",
            status_code=409,
        ) from exc

    if selected_a is None or selected_b is None:
        raise ApiError("run_not_found", "One or both run IDs were not found.", status_code=404)

    data_a, proj_a = selected_a
    data_b, proj_b = selected_b
    pid_a = str(proj_a.get("id") or data_a.get("project_id") or "")
    pid_b = str(proj_b.get("id") or data_b.get("project_id") or "")
    if not pid_a or not pid_b:
        raise ApiError("forbidden", "Cannot verify owning project for diff runs.", status_code=403)
    require_project_access(principal, pid_a)
    require_project_access(principal, pid_b)
    return _diff_runs(data_a, data_b)
