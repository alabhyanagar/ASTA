"""Use-case review routes (G1): understand + list/approve/reject/edit."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict

from asta.api.auth import Principal, get_current_principal, require_project_access
from asta.api.errors import ApiError
from asta.models import Project
from asta.understand.service import (
    approve_all_use_cases,
    set_use_case_status,
    understand_project,
)
from asta.understand.storage import load_use_cases

router = APIRouter(prefix="/api/v1/projects", tags=["usecases"])


class UnderstandRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rebuild: bool = False


class EditUseCaseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = None
    goal: str | None = None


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
    bundle = load_use_cases(workspace, project.id)
    if bundle is None:
        return {
            "project_id": project.id,
            "project_name": project.name,
            "mode": "deterministic",
            "notice": "No use cases yet. Run understand first.",
            "count": 0,
            "approved_count": 0,
            "use_cases": [],
        }
    return {"project_name": project.name, **bundle.to_dict()}


@router.get("/{project_id}/usecases")
def list_use_cases(
    project_id: str,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    project = _project(request, project_id, principal, write=False)
    return _payload(request, project)


@router.post("/{project_id}/understand")
def run_understand(
    project_id: str,
    payload: UnderstandRequest,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    project = _project(request, project_id, principal, write=True)
    workspace: Path = request.app.state.settings.workspace_path
    # API path is deterministic: remote AI payload preview/consent is a CLI
    # interaction; enrichment stays available via `asta understand`.
    index, _bundle = understand_project(workspace, project, rebuild=payload.rebuild)
    result = _payload(request, project)
    result["index"] = {
        "index_hash": index.index_hash,
        "truncated": index.truncated,
        **index.stats.model_dump(),
    }
    return result


@router.post("/{project_id}/usecases/approve-all")
def approve_all(
    project_id: str,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    project = _project(request, project_id, principal, write=True)
    workspace: Path = request.app.state.settings.workspace_path
    try:
        approve_all_use_cases(workspace, project.id)
    except ValueError as exc:
        raise ApiError("usecases_not_found", str(exc), status_code=404) from exc
    return _payload(request, project)


@router.post("/{project_id}/usecases/{use_case_id}/approve")
def approve_one(
    project_id: str,
    use_case_id: str,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    return _set_status(request, project_id, use_case_id, "approved", principal)


@router.post("/{project_id}/usecases/{use_case_id}/reject")
def reject_one(
    project_id: str,
    use_case_id: str,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    return _set_status(request, project_id, use_case_id, "rejected", principal)


@router.post("/{project_id}/usecases/{use_case_id}/edit")
def edit_one(
    project_id: str,
    use_case_id: str,
    payload: EditUseCaseRequest,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    return _set_status(
        request, project_id, use_case_id, "edited", principal,
        title=payload.title, goal=payload.goal,
    )


def _set_status(
    request: Request,
    project_id: str,
    use_case_id: str,
    status: str,
    principal: Principal,
    *,
    title: str | None = None,
    goal: str | None = None,
) -> dict[str, Any]:
    project = _project(request, project_id, principal, write=True)
    workspace: Path = request.app.state.settings.workspace_path
    try:
        set_use_case_status(
            workspace, project.id, use_case_id, status, title=title, goal=goal
        )
    except ValueError as exc:
        raise ApiError("usecase_not_found", str(exc), status_code=404) from exc
    return _payload(request, project)
