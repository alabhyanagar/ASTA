"""Projects, targets, and static/black-box inspection routes (IF-API-001, IF-API-002)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Query, Request
from starlette.concurrency import run_in_threadpool

from asta.api.auth import (
    Principal,
    get_current_principal,
    has_project_access,
    require_project_access,
)
from asta.api.errors import ApiError
from asta.api.schemas import (
    InspectionRequest,
    ProjectCreateRequest,
    ProjectUpdateRequest,
    TargetUpdateRequest,
)
from asta.audit import AuditActorType, AuditEventType, AuditFacade, AuditSeverity
from asta.capability import CapabilityRegistry
from asta.commands.project_lifecycle import delete_project_state
from asta.mcp_server import AstaMCPService
from asta.models import (
    ConfirmationRequiredError,
    Project,
    UnsupportedIntakeError,
    project_add_command,
    save_project_storage_state_ref,
)
from asta.persistence import PersistenceManager
from asta.recommendation import RecommendationReviewWorkflow
from asta.scope import normalize_scope_types

router = APIRouter(prefix="/api/v1/projects", tags=["projects"])


def _serialize_project(project: Project, *, include_profile: bool = False) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": project.id,
        "name": project.name,
        "source_path": project.source_path,
        "intake_mode": project.intake_mode,
        "target_url": project.target_url,
        "status": project.status,
        "scope_types": list(project.scope.types),
        "risk_approval": project.scope.risk_approval,
        "ownership_confirmed": bool(project.ownership_confirmed),
        "authorization_confirmed": bool(project.authorization_confirmed),
        "max_workers": project.config.max_workers,
        "created_at": project.created_at,
        "updated_at": project.updated_at,
        "archived_at": project.archived_at,
    }
    if include_profile:
        payload["profile"] = project.profile.model_dump() if hasattr(project.profile, "model_dump") else project.profile
    return payload


def _load_project_or_404(workspace: Path, project_id: str) -> Project:
    project = Project.load(project_id, workspace)
    if project is None:
        raise ApiError("project_not_found", f"Project '{project_id}' not found.", status_code=404)
    return project


@router.get("")
def list_projects(
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    workspace: Path = request.app.state.settings.workspace_path
    projects = [
        _serialize_project(p)
        for p in Project.list_all(workspace)
        if has_project_access(principal, p.id)
    ]
    return {"projects": projects, "count": len(projects)}


@router.post("", status_code=201)
def create_project(
    payload: ProjectCreateRequest,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    if "write" not in principal.scopes or "*" not in principal.projects:
        raise ApiError(
            "forbidden",
            "Wildcard write scope is required to register a new project.",
            status_code=403,
        )
    workspace: Path = request.app.state.settings.workspace_path
    if payload.black_box:
        parsed = urlsplit(payload.path_or_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ApiError(
                "validation_error",
                "Black-box target must be a valid http:// or https:// URL.",
                status_code=422,
                details=[{"field": "path_or_url", "message": "Invalid HTTP(S) URL."}],
            )
    try:
        project = project_add_command(
            payload.path_or_url,
            scope_types=payload.scope_types,
            risk_approval=payload.risk_approval,
            confirm_ownership=payload.confirm_ownership,
            black_box=payload.black_box,
            workspace_path=workspace,
            storage_state_ref=payload.storage_state_ref,
        )
    except (ConfirmationRequiredError, UnsupportedIntakeError, ValueError) as exc:
        raise ApiError(
            "validation_error",
            str(exc),
            status_code=422,
            details=[{"field": "path_or_url", "message": str(exc)}],
        ) from exc
    return _serialize_project(project, include_profile=True)


@router.get("/{project_id}")
def get_project(
    project_id: str,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    workspace: Path = request.app.state.settings.workspace_path
    project = _load_project_or_404(workspace, project_id)
    require_project_access(principal, project.id)
    payload = _serialize_project(project, include_profile=True)
    from asta.api.routers.protocols import discovery_payload

    payload["protocol_async_discovery"] = discovery_payload(workspace, project)
    return payload


@router.patch("/{project_id}")
def update_project(
    project_id: str,
    payload: ProjectUpdateRequest,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    workspace: Path = request.app.state.settings.workspace_path
    project = _load_project_or_404(workspace, project_id)
    require_project_access(principal, project.id, write=True)

    reactivating = payload.status == "active"
    if project.status == "archived" and not reactivating:
        raise ApiError(
            "project_archived",
            f"Project '{project.name}' is archived; set status='active' to reactivate.",
            status_code=409,
        )

    material_change = False
    if payload.scope_types is not None:
        try:
            new_types = normalize_scope_types(payload.scope_types)
        except ValueError as exc:
            raise ApiError(
                "validation_error",
                str(exc),
                status_code=422,
                details=[{"field": "scope_types", "message": str(exc)}],
            ) from exc
        if new_types != project.scope.types:
            material_change = True
        project.scope.types = new_types

    if payload.risk_approval is not None:
        if payload.risk_approval != project.scope.risk_approval:
            material_change = True
        project.scope.risk_approval = payload.risk_approval

    if payload.status is not None:
        project.status = payload.status
        if payload.status == "active":
            project.archived_at = None
        elif not project.archived_at:
            project.archived_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")

    project.updated_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    project.save(workspace)
    PersistenceManager(workspace).sync_project_record(project)

    if material_change:
        wf = RecommendationReviewWorkflow(CapabilityRegistry(), workspace)
        for binding in wf.binding_manager.bindings.values():
            if binding.project_name == project.name and binding.valid:
                wf.binding_manager.invalidate_binding(
                    binding.binding_id, "Project scope/risk updated via REST API"
                )
        wf._save_to_workspace()

    AuditFacade(workspace / ".asta" / "asta.db").logger.log_event(
        event_type=AuditEventType.PROJECT_UPDATED,
        severity=AuditSeverity.INFO,
        actor_type=AuditActorType.USER,
        actor_id=principal.subject,
        actor_source="api",
        entity_type="project",
        entity_id=project.id,
        action="update_project",
        reason="Project updated via REST API",
        metadata={"material_change": material_change, "status": project.status},
    )
    return _serialize_project(project)


@router.post("/{project_id}/archive")
def archive_project(
    project_id: str,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    workspace: Path = request.app.state.settings.workspace_path
    project = _load_project_or_404(workspace, project_id)
    require_project_access(principal, project.id, write=True)
    if (workspace / ".asta" / "asta.db").is_file():
        if PersistenceManager(workspace).has_active_run_for_project(project.id):
            raise ApiError(
                "run_in_progress",
                "Cannot archive project while an active run is in progress.",
                status_code=409,
            )
    now_iso = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    project.status = "archived"
    project.archived_at = now_iso
    project.updated_at = now_iso
    project.save(workspace)
    PersistenceManager(workspace).sync_project_record(project)
    AuditFacade(workspace / ".asta" / "asta.db").logger.log_event(
        event_type=AuditEventType.PROJECT_ARCHIVED,
        severity=AuditSeverity.INFO,
        actor_type=AuditActorType.USER,
        actor_id=principal.subject,
        actor_source="api",
        entity_type="project",
        entity_id=project.id,
        action="archive_project",
        reason="Project archived via REST API",
    )
    return _serialize_project(project)


@router.delete("/{project_id}")
def delete_project(
    project_id: str,
    request: Request,
    confirm: bool = Query(default=False),
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    workspace: Path = request.app.state.settings.workspace_path
    project = _load_project_or_404(workspace, project_id)
    require_project_access(principal, project.id, write=True)
    if not confirm:
        raise ApiError(
            "confirmation_required",
            "Pass ?confirm=true to permanently delete ASTA state for this project.",
            status_code=422,
            details=[{"field": "confirm", "message": "Must be true."}],
        )
    try:
        deleted = delete_project_state(
            project,
            workspace,
            actor_id=principal.subject,
            actor_source="api",
        )
    except RuntimeError as exc:
        raise ApiError("run_in_progress", str(exc), status_code=409) from exc
    return {"status": "deleted", **deleted}


@router.post("/{project_id}/targets")
def update_target(
    project_id: str,
    payload: TargetUpdateRequest,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    workspace: Path = request.app.state.settings.workspace_path
    project = _load_project_or_404(workspace, project_id)
    require_project_access(principal, project.id, write=True)
    if project.status == "archived":
        raise ApiError("project_archived", "Archived project is read-only.", status_code=409)
    parsed = urlsplit(payload.target_url)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ApiError(
            "validation_error",
            "target_url must be a clean http:// or https:// URL without credentials, query, or fragment.",
            status_code=422,
            details=[{"field": "target_url", "message": "Invalid HTTP(S) target URL."}],
        )
    if not payload.confirm_ownership:
        raise ApiError(
            "confirmation_required",
            "Explicit ownership confirmation is required to authorize a target URL.",
            status_code=422,
            details=[{"field": "confirm_ownership", "message": "Must be true."}],
        )
    target_changed = project.target_url != payload.target_url
    project.target_url = payload.target_url
    project.ownership_confirmed = True
    project.authorization_confirmed = True
    if payload.storage_state_ref is not None:
        try:
            save_project_storage_state_ref(project, payload.storage_state_ref)
            target_changed = True
        except ValueError as exc:
            raise ApiError("validation_error", str(exc), status_code=422) from exc
    project.updated_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    project.save(workspace)
    PersistenceManager(workspace).sync_project_record(project)
    if target_changed:
        wf = RecommendationReviewWorkflow(CapabilityRegistry(), workspace)
        for binding in wf.binding_manager.bindings.values():
            if binding.project_name == project.name and binding.valid:
                wf.binding_manager.invalidate_binding(
                    binding.binding_id, "Authorized target updated via REST API"
                )
        wf._save_to_workspace()
    AuditFacade(workspace / ".asta" / "asta.db").target_authorized(
        actor_id=principal.subject,
        actor_source="api",
        target=payload.target_url,
        reason="Authorized target URL updated via REST API.",
    )
    return _serialize_project(project)


def _contain_paths_within(root: Path, raw_paths: list[str], *, field_name: str) -> list[str]:
    root_resolved = root.resolve()
    safe_paths: list[str] = []
    for raw in raw_paths:
        cand = Path(raw)
        if not cand.is_absolute():
            cand = root_resolved / cand
        if cand.is_symlink():
            raise ApiError(
                "validation_error",
                f"Symlink paths are not allowed in {field_name}.",
                status_code=422,
                details=[{"field": field_name, "message": "Symlink rejected."}],
            )
        resolved = cand.resolve()
        if not resolved.is_relative_to(root_resolved):
            raise ApiError(
                "forbidden",
                f"Path in {field_name} must remain inside the project root.",
                status_code=403,
            )
        safe_paths.append(str(resolved))
    return safe_paths


@router.post("/{project_id}/inspections")
async def run_inspection(
    project_id: str,
    payload: InspectionRequest,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    workspace: Path = request.app.state.settings.workspace_path
    project = _load_project_or_404(workspace, project_id)
    require_project_access(principal, project.id, write=True)
    if project.status == "archived":
        raise ApiError("project_archived", "Archived project is read-only.", status_code=409)
    safe_spec_files = (
        _contain_paths_within(Path(project.source_path), payload.spec_files, field_name="spec_files")
        if payload.spec_files
        else None
    )
    service = AstaMCPService(workspace)
    res = await run_in_threadpool(
        service.inspect,
        project.id,
        spec_files=safe_spec_files,
        include_context=payload.include_context,
        crawl=payload.crawl,
        max_pages=payload.max_pages,
        max_depth=payload.max_depth,
        no_ai=payload.no_ai,
        model=payload.model,
    )
    if not res.get("ok"):
        status_map = {"not_found": 404, "invalid_usage": 422, "invalid_spec": 422, "crawl_failed": 502}
        code = str(res.get("status") or "inspection_failed")
        raise ApiError(code, str(res.get("error") or "Inspection failed."), status_code=status_map.get(code, 400))
    return res


@router.get("/{project_id}/profile")
def get_profile(
    project_id: str,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    workspace: Path = request.app.state.settings.workspace_path
    project = _load_project_or_404(workspace, project_id)
    require_project_access(principal, project.id)
    from asta.adapters.playwright_crawler import load_page_contexts

    pages = [p.model_dump() for p in load_page_contexts(workspace, project.id)]
    service = AstaMCPService(workspace)
    inspect_res = service.inspect(project.id)
    return {
        "project_id": project.id,
        "project_name": project.name,
        "intake_mode": project.intake_mode,
        "target_url": project.target_url,
        "inspection": inspect_res,
        "crawled_pages": pages,
    }
