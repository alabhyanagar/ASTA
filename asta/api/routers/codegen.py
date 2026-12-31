"""Generated-test review routes (G3 step 7): list/generate/diff/approve/apply.

API generation is deterministic: remote AI payload preview/consent is a CLI
interaction; AI generation stays available via `asta codegen --ai`.
Apply is the only route that writes into the target repo, and only with an
explicit confirm payload bound to the reviewed bundle content hash:
``{"confirm": true, "content_hash": "<hash from list/diff>"}``.
It writes on a new git branch (see asta.codegen.apply), never the current
branch, and never merges. PR creation stays CLI-only (`--apply --pr`).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict

from asta.api.auth import Principal, get_current_principal, require_project_access
from asta.api.errors import ApiError
from asta.codegen.apply import ApplyError, apply_codegen_bundle
from asta.codegen.service import (
    approve_all_generated,
    bundle_diff,
    generate_codegen_bundle,
    load_review_bundle,
    set_generated_status,
)
from asta.codegen.storage import load_codegen
from asta.models import Project

router = APIRouter(prefix="/api/v1/projects", tags=["codegen"])


class ApplyCodegenRequest(BaseModel):
    """Explicit apply confirmation; both fields are required."""

    model_config = ConfigDict(extra="forbid")

    confirm: bool
    content_hash: str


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
    if load_codegen(workspace, project.id) is None:
        return {
            "project_id": project.id,
            "project_name": project.name,
            "mode": "deterministic",
            "notice": (
                "No generated tests yet. Approve test cases first, then "
                "generate code from them."
            ),
            "notices": [],
            "count": 0,
            "approved_count": 0,
            "concrete_count": 0,
            "weak_count": 0,
            "user_confirmed_count": 0,
            "content_hash": None,
            "approved_hash": None,
            "applied_branch": None,
            "applied_commit": None,
            "applied_base_branch": None,
            "pr_url": None,
            "declined": [],
            "files": [],
            "tests": [],
            "diff": "",
            "diff_label": "proposed (not yet approved)",
        }
    # Refreshes (and persists) staleness against current cases.
    bundle = load_review_bundle(workspace, project.id)
    diff, _files, label = bundle_diff(bundle, Path(project.source_path))
    return {
        "project_name": project.name,
        "notice": None,
        **bundle.to_dict(),
        "diff": diff,
        "diff_label": label,
    }


@router.get("/{project_id}/codegen")
def list_generated(
    project_id: str,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    project = _project(request, project_id, principal, write=False)
    return _payload(request, project)


@router.get("/{project_id}/codegen/diff")
def generated_diff(
    project_id: str,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    project = _project(request, project_id, principal, write=False)
    workspace: Path = request.app.state.settings.workspace_path
    try:
        bundle = load_review_bundle(workspace, project.id)
    except ValueError as exc:
        raise ApiError("codegen_not_found", str(exc), status_code=404) from exc
    diff, files, label = bundle_diff(bundle, Path(project.source_path))
    return {
        "project_id": project.id,
        "project_name": project.name,
        "diff": diff,
        "diff_label": label,
        "files": [f.path for f in files],
        "content_hash": bundle.content_hash(),
        "approved_hash": bundle.approved_hash,
    }


@router.post("/{project_id}/codegen/generate")
def generate_code_route(
    project_id: str,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    """Deterministic generation only; AI codegen is CLI (`--ai`)."""
    project = _project(request, project_id, principal, write=True)
    workspace: Path = request.app.state.settings.workspace_path
    try:
        generate_codegen_bundle(workspace, project)
    except ValueError as exc:
        raise ApiError("codegen_invalid", str(exc), status_code=422) from exc
    return _payload(request, project)


@router.post("/{project_id}/codegen/approve-all")
def approve_all(
    project_id: str,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    project = _project(request, project_id, principal, write=True)
    workspace: Path = request.app.state.settings.workspace_path
    try:
        approve_all_generated(workspace, project.id)
    except ValueError as exc:
        raise ApiError("codegen_not_found", str(exc), status_code=404) from exc
    return _payload(request, project)


@router.post("/{project_id}/codegen/{case_id}/approve")
def approve_one(
    project_id: str,
    case_id: str,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    return _set_status(request, project_id, case_id, "approved", principal)


@router.post("/{project_id}/codegen/{case_id}/reject")
def reject_one(
    project_id: str,
    case_id: str,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    return _set_status(request, project_id, case_id, "rejected", principal)


def _set_status(
    request: Request,
    project_id: str,
    case_id: str,
    status: str,
    principal: Principal,
) -> dict[str, Any]:
    project = _project(request, project_id, principal, write=True)
    workspace: Path = request.app.state.settings.workspace_path
    try:
        set_generated_status(workspace, project.id, case_id, status)
    except ValueError as exc:
        raise ApiError("generated_test_not_found", str(exc), status_code=404) from exc
    return _payload(request, project)


@router.post("/{project_id}/codegen/apply")
def apply_generated(
    project_id: str,
    payload: ApplyCodegenRequest,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    """Write approved tests on a new branch; explicit confirm required.

    The confirm payload must carry ``confirm: true`` and the exact
    ``content_hash`` the user reviewed (from list/diff). A missing field
    is a 422 from request validation; a false confirm or a stale hash is
    refused here before anything is written.
    """
    project = _project(request, project_id, principal, write=True)
    workspace: Path = request.app.state.settings.workspace_path
    if not payload.confirm:
        raise ApiError(
            "codegen_confirm_required",
            "Apply requires explicit confirmation: send "
            '{"confirm": true, "content_hash": "<reviewed hash>"} '
            "after reviewing the diff.",
            status_code=422,
        )
    try:
        bundle = load_review_bundle(workspace, project.id)
    except ValueError as exc:
        raise ApiError("codegen_not_found", str(exc), status_code=404) from exc
    if payload.content_hash != bundle.content_hash():
        raise ApiError(
            "codegen_hash_mismatch",
            "Generated code changed since review (content hash mismatch). "
            "Reload the diff and confirm the current hash before apply.",
            status_code=409,
        )
    try:
        result = apply_codegen_bundle(workspace, project, yes=True)
    except ApplyError as exc:
        raise ApiError("codegen_apply_failed", str(exc), status_code=409) from exc
    return {**_payload(request, project), "apply": result.to_dict()}
