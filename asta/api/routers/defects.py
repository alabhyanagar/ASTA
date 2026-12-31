"""Per-case run results + defect routes (G4 §3.7).

- ``GET /projects/{id}/runs/{run_id}/cases`` — per-test-case report
  rows for one run (expected vs actual, verdict, weak flags, defect
  link), built deterministically from stored run data.
- ``GET /projects/{id}/defects[/{defect_id}]`` — case-linked defect
  records, each with tracker-ready Markdown for export.
- ``POST /projects/{id}/defects/{defect_id}/close`` and
  ``.../severity`` — the only mutations; user actions, write scope.

Defect creation is deterministic and idempotent from stored case
results. Like the ``asta defects`` CLI (which syncs before listing),
a write-scope caller syncs the latest/selected run first so the Web
UI matches the CLI even when no report was generated yet. A
read-only token never mutates anything: it sees stored defects only.
No route can change a verdict; severity stays a labelled suggestion
until the user confirms it here or in the CLI.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict

from asta.api.auth import Principal, get_current_principal, require_project_access
from asta.api.errors import ApiError
from asta.defects.models import DEFECT_STATUSES, Defect
from asta.defects.service import (
    case_report_payload,
    close_defect,
    get_defect,
    list_defects,
    render_defect_markdown,
    render_defects_index_markdown,
    set_defect_severity,
    sync_defects_for_run,
)
from asta.models import Project
from asta.reporting import ReportError

router = APIRouter(prefix="/api/v1/projects", tags=["defects"])


class SeverityRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    severity: Literal["critical", "high", "medium", "low"]


def _project(
    request: Request, project_id: str, principal: Principal, *, write: bool
) -> Project:
    workspace: Path = request.app.state.settings.workspace_path
    project = Project.load(project_id, workspace)
    if project is None:
        raise ApiError(
            "project_not_found", f"Project '{project_id}' not found.",
            status_code=404)
    require_project_access(principal, project.id, write=write)
    if write and project.status == "archived":
        raise ApiError(
            "project_archived",
            f"Project '{project.name}' is archived and read-only.",
            status_code=409,
        )
    return project


def _can_sync(principal: Principal, project: Project) -> bool:
    """Only a write-scope caller on a live project materialises defects."""
    return "write" in principal.scopes and project.status != "archived"


def _sync(
    request: Request, project: Project, *, run_id: str | None = None
) -> bool:
    """Idempotent defect sync; False when no matching run exists."""
    workspace: Path = request.app.state.settings.workspace_path
    try:
        linked = sync_defects_for_run(
            workspace, project_id=project.id,
            source_path=str(project.source_path), run_id=run_id)
    except ReportError as exc:
        raise ApiError(
            "ambiguous_run_reference", str(exc), status_code=409) from exc
    except ValueError as exc:
        raise ApiError(
            "defects_invalid", str(exc), status_code=409) from exc
    return linked is not None


def _defect_payload(defect: Defect) -> dict[str, Any]:
    return {**defect.to_dict(), "markdown": render_defect_markdown(defect)}


@router.get("/{project_id}/runs/{run_id}/cases")
def get_run_cases(
    project_id: str,
    run_id: str,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    project = _project(request, project_id, principal, write=False)
    workspace: Path = request.app.state.settings.workspace_path
    if _can_sync(principal, project):
        # Sync first so failed/error rows link their defect ids.
        if not _sync(request, project, run_id=run_id):
            raise ApiError(
                "run_not_found",
                f"Run '{run_id}' not found for this project.",
                status_code=404)
    try:
        payload = case_report_payload(
            workspace, project_id=project.id, project_name=project.name,
            source_path=str(project.source_path), run_id=run_id)
    except ReportError as exc:
        raise ApiError(
            "ambiguous_run_reference", str(exc), status_code=409) from exc
    if payload is None:
        raise ApiError(
            "run_not_found",
            f"Run '{run_id}' not found for this project.", status_code=404)
    return payload


@router.get("/{project_id}/defects")
def get_defects(
    project_id: str,
    request: Request,
    status: str | None = Query(default=None),
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    project = _project(request, project_id, principal, write=False)
    if status is not None and status not in DEFECT_STATUSES:
        raise ApiError(
            "defects_invalid",
            f"status must be one of {', '.join(DEFECT_STATUSES)}.",
            status_code=422)
    workspace: Path = request.app.state.settings.workspace_path
    if _can_sync(principal, project):
        _sync(request, project)
    defects = list_defects(workspace, project.id, status=status)
    return {
        "project_id": project.id,
        "project_name": project.name,
        "count": len(defects),
        "defects": [_defect_payload(d) for d in defects],
        "index_markdown": render_defects_index_markdown(defects),
        "notice": (
            None if defects else
            "No defects recorded. Defects are created deterministically "
            "from failed/error test cases when a report is generated, "
            "the defects page/CLI syncs the latest run, or a retest runs."),
    }


@router.get("/{project_id}/defects/{defect_id}")
def get_one_defect(
    project_id: str,
    defect_id: str,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    project = _project(request, project_id, principal, write=False)
    workspace: Path = request.app.state.settings.workspace_path
    if _can_sync(principal, project):
        _sync(request, project)
    defect = get_defect(workspace, project.id, defect_id)
    if defect is None:
        raise ApiError(
            "defect_not_found",
            f"Defect {defect_id} not found for this project.",
            status_code=404)
    return {
        "project_id": project.id,
        "project_name": project.name,
        "defect": _defect_payload(defect),
    }


def _mutate_defect(
    request: Request,
    project: Project,
    defect_id: str,
    *,
    severity: str | None = None,
) -> dict[str, Any]:
    workspace: Path = request.app.state.settings.workspace_path
    _sync(request, project)
    try:
        if severity is None:
            defect = close_defect(
                workspace, project.id, defect_id, actor="user")
        else:
            defect = set_defect_severity(
                workspace, project.id, defect_id, severity, actor="user")
    except ValueError as exc:
        status_code = 404 if "not found" in str(exc) else 422
        raise ApiError(
            "defect_not_found" if status_code == 404 else "defects_invalid",
            str(exc), status_code=status_code) from exc
    return {
        "project_id": project.id,
        "project_name": project.name,
        "defect": _defect_payload(defect),
    }


@router.post("/{project_id}/defects/{defect_id}/close")
def close_one_defect(
    project_id: str,
    defect_id: str,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    """Close a defect (explicit user action; never automatic)."""
    project = _project(request, project_id, principal, write=True)
    return _mutate_defect(request, project, defect_id)


@router.post("/{project_id}/defects/{defect_id}/severity")
def confirm_defect_severity(
    project_id: str,
    defect_id: str,
    payload: SeverityRequest,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    """Confirm severity (user override; the suggestion is preserved)."""
    project = _project(request, project_id, principal, write=True)
    return _mutate_defect(
        request, project, defect_id, severity=payload.severity)
