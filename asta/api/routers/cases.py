"""Test-case review routes (G2): generate/list/approve/reject/edit.

API generation is deterministic: remote AI payload preview/consent is a CLI
interaction; enrichment stays available via `asta cases`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from asta.api.auth import Principal, get_current_principal, require_project_access
from asta.api.errors import ApiError
from asta.cases.models import Selection
from asta.cases.selection import parse_csv
from asta.cases.service import approve_all_cases, generate_case_bundle, set_case_status
from asta.cases.storage import load_cases
from asta.models import Project

router = APIRouter(prefix="/api/v1/projects", tags=["cases"])


class GenerateCasesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    types: list[str] = Field(default_factory=list)
    level: str | None = None
    techniques: list[str] = Field(default_factory=list)


class EditCaseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = None
    expected_result: str | None = None


def _project(request: Request, project_id: str, principal: Principal, *, write: bool) -> Project:
    workspace: Path = request.app.state.settings.workspace_path
    project = Project.load(project_id, workspace)
    if project is None:
        raise ApiError("project_not_found", f"Project '{project_id}' not found.", status_code=404)
    require_project_access(principal, project.id, write=write)
    if write and project.status == "archived":
        raise ApiError(
            "project_archived",
            f"Project '{project.name}' is archived and read-only.",
            status_code=409,
        )
    return project


def _payload(request: Request, project: Project) -> dict[str, Any]:
    workspace: Path = request.app.state.settings.workspace_path
    bundle = load_cases(workspace, project.id)
    if bundle is None:
        return {
            "project_id": project.id,
            "project_name": project.name,
            "mode": "deterministic",
            "notice": "No test cases yet. Generate from approved use cases first.",
            "count": 0,
            "approved_count": 0,
            "manual_count": 0,
            "cases": [],
            "selection": {"types": [], "level": None, "techniques": [],
                          "proposed": False, "reasons": []},
        }
    return {"project_name": project.name, **bundle.to_dict()}


@router.get("/{project_id}/cases")
def list_cases(
    project_id: str,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    project = _project(request, project_id, principal, write=False)
    return _payload(request, project)


@router.post("/{project_id}/cases/generate")
def generate_cases_route(
    project_id: str,
    payload: GenerateCasesRequest,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    project = _project(request, project_id, principal, write=True)
    workspace: Path = request.app.state.settings.workspace_path
    selection = None
    if payload.types or payload.techniques or payload.level:
        selection = Selection(
            types=parse_csv(payload.types),
            level=payload.level,
            techniques=parse_csv(payload.techniques),
        )
        if selection.types and not selection.techniques:
            selection.techniques = ["use_case_scenario"]
        if selection.techniques and not selection.types:
            selection.types = ["system"]
    try:
        generate_case_bundle(workspace, project, selection=selection)
    except ValueError as exc:
        raise ApiError("cases_invalid", str(exc), status_code=422) from exc
    return _payload(request, project)


@router.post("/{project_id}/cases/approve-all")
def approve_all(
    project_id: str,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    project = _project(request, project_id, principal, write=True)
    workspace: Path = request.app.state.settings.workspace_path
    try:
        approve_all_cases(workspace, project.id)
    except ValueError as exc:
        raise ApiError("cases_not_found", str(exc), status_code=404) from exc
    return _payload(request, project)


@router.post("/{project_id}/cases/{case_id}/approve")
def approve_one(
    project_id: str,
    case_id: str,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    return _set_status(request, project_id, case_id, "approved", principal)


@router.post("/{project_id}/cases/{case_id}/reject")
def reject_one(
    project_id: str,
    case_id: str,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    return _set_status(request, project_id, case_id, "rejected", principal)


@router.post("/{project_id}/cases/{case_id}/edit")
def edit_one(
    project_id: str,
    case_id: str,
    payload: EditCaseRequest,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    return _set_status(
        request, project_id, case_id, "edited", principal,
        title=payload.title, expected_result=payload.expected_result,
    )


def _set_status(
    request: Request,
    project_id: str,
    case_id: str,
    status: str,
    principal: Principal,
    *,
    title: str | None = None,
    expected_result: str | None = None,
) -> dict[str, Any]:
    project = _project(request, project_id, principal, write=True)
    workspace: Path = request.app.state.settings.workspace_path
    try:
        set_case_status(
            workspace, project.id, case_id, status,
            title=title, expected_result=expected_result,
        )
    except ValueError as exc:
        raise ApiError("case_not_found", str(exc), status_code=404) from exc
    return _payload(request, project)
