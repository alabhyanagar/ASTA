"""Plan review, selection, and hash-bound approval routes (IF-API-001, IF-API-002)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Request
from starlette.concurrency import run_in_threadpool

from asta.api.auth import Principal, get_current_principal, require_project_access
from asta.api.errors import ApiError
from asta.api.routers.projects import _contain_paths_within
from asta.api.schemas import PlanApprovalRequest, PlanCreateRequest, PlanPatchRequest
from asta.mcp_server import AstaMCPService
from asta.models import Project
from asta.recommendation import approve_command_impl

router = APIRouter(prefix="/api/v1/projects/{project_id}/plans", tags=["plans"])


def _load_project_and_authorize(
    workspace: Path, project_id: str, principal: Principal, *, write: bool = False
) -> Project:
    project = Project.load(project_id, workspace)
    if project is None:
        raise ApiError("project_not_found", f"Project '{project_id}' not found.", status_code=404)
    require_project_access(principal, project.id, write=write)
    return project


@router.get("")
def list_plans(
    project_id: str,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    workspace: Path = request.app.state.settings.workspace_path
    project = _load_project_and_authorize(workspace, project_id, principal)
    res = AstaMCPService(workspace).list_plans(project.id)
    if not res.get("ok"):
        raise ApiError(str(res.get("status") or "plan_error"), str(res.get("error")), status_code=404)
    return res


@router.post("", status_code=201)
async def create_plan(
    project_id: str,
    payload: PlanCreateRequest,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    workspace: Path = request.app.state.settings.workspace_path
    project = _load_project_and_authorize(workspace, project_id, principal, write=True)
    if project.status == "archived":
        raise ApiError("project_archived", "Archived project is read-only.", status_code=409)
    safe_import_specs = (
        _contain_paths_within(
            Path(project.source_path), payload.import_specs, field_name="import_specs"
        )
        if payload.import_specs
        else None
    )
    safe_include_drafts: str | None = None
    if payload.include_drafts:
        project_ws = workspace / ".asta" / "projects" / project.id
        cand = Path(payload.include_drafts)
        if not cand.is_absolute():
            cand = Path(project.source_path) / cand
        if cand.is_symlink():
            raise ApiError("validation_error", "Symlink paths are not allowed in include_drafts.", status_code=422)
        resolved_drafts = cand.resolve()
        if not (
            resolved_drafts.is_relative_to(Path(project.source_path).resolve())
            or resolved_drafts.is_relative_to(project_ws.resolve())
        ):
            raise ApiError("forbidden", "include_drafts must stay within the project or workspace project directory.", status_code=403)
        safe_include_drafts = str(resolved_drafts)

    service = AstaMCPService(workspace)
    res = await run_in_threadpool(
        service.plan,
        project.id,
        scope_types=payload.scope_types,
        nl_request=payload.nl_request,
        confirm_nl_scope=payload.confirm_nl_scope,
        target_url=payload.target_url,
        openapi_spec=payload.openapi_spec,
        changed_since=payload.changed_since,
        full_suite=payload.full_suite,
        plan_name=payload.plan_name,
        risk_approval=payload.risk_approval,
        sidecar=payload.sidecar,
        start_cmd=payload.start_cmd,
        health_url=payload.health_url,
        sidecar_port=payload.sidecar_port,
        service_sidecars=payload.service_sidecars,
        shard=payload.shard,
        import_specs=safe_import_specs,
        include_drafts=safe_include_drafts,
        propose_next=payload.propose_next,
        from_run_id=payload.from_run_id,
        no_ai=payload.no_ai,
        model=payload.model,
        browsers=payload.browsers,
        viewports=payload.viewports,
        themes=payload.themes,
        responsive=payload.responsive,
        visual=payload.visual,
        visual_threshold=payload.visual_threshold,
        techniques=payload.techniques,
        mutation_paths=payload.mutation_paths,
        mutation_max_mutants=payload.mutation_max_mutants,
        mutation_timeout_seconds=payload.mutation_timeout_seconds,
        mutation_per_mutant_timeout_seconds=(
            payload.mutation_per_mutant_timeout_seconds),
        protocol_checks=(
            _contain_paths_within(
                Path(project.source_path), payload.protocol_checks,
                field_name="protocol_checks")
            if payload.protocol_checks else None),
        async_checks=(
            _contain_paths_within(
                Path(project.source_path), payload.async_checks,
                field_name="async_checks")
            if payload.async_checks else None),
        db_checks=(_contain_paths_within(Path(project.source_path), payload.db_checks, field_name="db_checks") if payload.db_checks else None),
        authz_checks=(_contain_paths_within(Path(project.source_path), payload.authz_checks, field_name="authz_checks") if payload.authz_checks else None),
        load_checks=(_contain_paths_within(Path(project.source_path), payload.load_checks, field_name="load_checks") if payload.load_checks else None),
        dast_checks=(_contain_paths_within(Path(project.source_path), payload.dast_checks, field_name="dast_checks") if payload.dast_checks else None),
        iac=payload.iac,
        iac_checks=(_contain_paths_within(Path(project.source_path), payload.iac_checks, field_name="iac_checks") if payload.iac_checks else None),
        requires_mocks=payload.requires_mocks,
        mock_expect=payload.mock_expect,
        mock_runtime=payload.mock_runtime,
    )
    if not res.get("ok"):
        status_map = {
            "not_found": 404,
            "invalid_usage": 422,
            "invalid_scope": 422,
            "confirmation_required": 422,
            "blocked": 409,
        }
        code = str(res.get("status") or "plan_failed")
        raise ApiError(
            code,
            str(res.get("error") or "Failed to generate plan."),
            status_code=status_map.get(code, 422),
        )
    return res


@router.get("/{selector}")
def get_plan(
    project_id: str,
    selector: str,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    workspace: Path = request.app.state.settings.workspace_path
    project = _load_project_and_authorize(workspace, project_id, principal)
    plan = project.get_plan(workspace, selector)
    if plan is None:
        raise ApiError("plan_not_found", f"Plan '{selector}' not found.", status_code=404)
    data = plan.to_dict()
    data["included_checks"] = [c.to_dict() for c in plan.get_included_checks()]
    data["excluded_checks"] = [c.to_dict() for c in plan.get_excluded_checks()]
    data["blocked_checks"] = [c.to_dict() for c in plan.get_blocked_checks()]
    data["unsupported_checks"] = [c.to_dict() for c in plan.get_unsupported_checks()]
    return data


@router.patch("/{selector}")
def select_plan(
    project_id: str,
    selector: str,
    payload: PlanPatchRequest,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    workspace: Path = request.app.state.settings.workspace_path
    project = _load_project_and_authorize(workspace, project_id, principal, write=True)
    if not payload.select:
        raise ApiError("validation_error", "Only select=true is currently supported.", status_code=422)
    res = AstaMCPService(workspace).select_plan(project.id, selector)
    if not res.get("ok"):
        code = str(res.get("status") or "plan_error")
        status_code = 409 if code == "blocked" else 404
        raise ApiError(code, str(res.get("error") or "Failed to select plan."), status_code=status_code)
    return res


@router.post("/{selector}/approvals")
def approve_plan(
    project_id: str,
    selector: str,
    payload: PlanApprovalRequest,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    workspace: Path = request.app.state.settings.workspace_path
    project = _load_project_and_authorize(workspace, project_id, principal, write=True)
    plan = project.get_plan(workspace, selector)
    if plan is None:
        raise ApiError("plan_not_found", f"Plan '{selector}' not found.", status_code=404)
    if plan.content_hash != payload.content_hash:
        raise ApiError(
            "stale_plan_hash",
            "Provided content_hash does not match the saved plan revision.",
            status_code=409,
        )
    if not payload.confirm_all and not payload.approved_check_ids:
        raise ApiError(
            "confirmation_required",
            "Approval requires confirm_all=true or a non-empty approved_check_ids list.",
            status_code=422,
            details=[{"field": "confirm_all", "message": "Explicit approval confirmation required."}],
        )

    exclude_checks: list[str] = []
    if not payload.confirm_all and payload.approved_check_ids is not None:
        included = plan.get_included_checks()
        allowed = set(payload.approved_check_ids)
        included_keys = [c.key for c in included]
        included_caps = {c.capability_id for c in included}
        unknown = [cid for cid in allowed if cid not in included_keys and cid not in included_caps]
        if unknown:
            raise ApiError(
                "validation_error",
                f"Unknown check identifiers in approved_check_ids: {', '.join(sorted(unknown))}",
                status_code=422,
                details=[{"field": "approved_check_ids", "message": "Contains unknown check IDs."}],
            )
        for check in included:
            if check.key not in allowed and check.capability_id not in allowed:
                exclude_checks.append(check.key)

    res = approve_command_impl(
        path=project.source_path,
        confirm_all=True,
        show_plan=False,
        workspace_path=workspace,
        exclude_checks=exclude_checks,
        approve_recommendations=[],
        decline_recommendations=[],
        non_interactive=True,
        quiet=True,
        plan_selector=str(plan.plan_revision),
        actor_id=principal.subject,
        actor_source="api",
    )
    if not isinstance(res, dict) or res.get("status") not in {"approved", "ok"}:
        code = str(res.get("status") or "approval_failed") if isinstance(res, dict) else "approval_failed"
        msg = (
            str(res.get("error") or res.get("message") or f"Approval failed with status '{code}'.")
            if isinstance(res, dict)
            else "Approval failed."
        )
        raise ApiError(code, msg, status_code=422 if code == "invalid_usage" else 409)
    return dict(res)
