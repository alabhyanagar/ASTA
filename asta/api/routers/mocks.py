"""Mock stub + mutation result routes (M5b step 7).

Reads are available to read-scope principals; generate/approve/reject/
edit require write scope and never mutate for read-only roles.
Mutation results are read-only here — running mutation stays a plan/
run action, never an API side effect.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from asta.api.auth import Principal, get_current_principal, require_project_access
from asta.api.errors import ApiError
from asta.mocks.service import (
    approve_all_stubs,
    edit_stub,
    generate_mocks,
    set_stub_status,
)
from asta.mocks.storage import load_mocks
from asta.models import Project
from asta.mutation.models import aggregate_results
from asta.mutation.storage import load_mutation_bundle

router = APIRouter(prefix="/api/v1", tags=["mocks", "mutation"])


class GenerateMocksRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    service: str = "default"
    openapi_spec: str | None = None


class EditMockRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    method: str | None = None
    path_pattern: str | None = None
    response_status: int | None = Field(default=None, ge=100, le=599)
    response_body: Any = None
    delay_ms: int | None = Field(default=None, ge=0, le=30_000)
    fault_mode: str | None = None


def _project(request: Request, project_id: str, principal: Principal,
             *, write: bool) -> Project:
    workspace: Path = request.app.state.settings.workspace_path
    project = Project.load(project_id, workspace)
    if project is None:
        raise ApiError("project_not_found",
                       f"Project '{project_id}' not found.", status_code=404)
    require_project_access(principal, project.id, write=write)
    if write and project.status == "archived":
        raise ApiError("project_archived",
                       f"Project '{project.name}' is archived and read-only.",
                       status_code=409)
    return project


def _mocks_payload(request: Request, project: Project) -> dict[str, Any]:
    workspace: Path = request.app.state.settings.workspace_path
    bundle = load_mocks(workspace, project.id)
    if bundle is None:
        return {
            "project_id": project.id, "project_name": project.name,
            "count": 0, "approved_count": 0, "services": [], "stubs": [],
            "notice": "No mock stubs yet. Generate from G1 routes/OpenAPI, "
                      "review inferred bodies, then approve.",
        }
    return {"project_name": project.name, **bundle.to_dict()}


@router.get("/projects/{project_id}/mocks")
def list_mocks(project_id: str, request: Request,
               principal: Principal = Depends(get_current_principal),
               ) -> dict[str, Any]:
    return _mocks_payload(request, _project(request, project_id, principal,
                                            write=False))


@router.post("/projects/{project_id}/mocks/generate")
def generate_mocks_route(project_id: str, payload: GenerateMocksRequest,
                         request: Request,
                         principal: Principal = Depends(get_current_principal),
                         ) -> dict[str, Any]:
    project = _project(request, project_id, principal, write=True)
    workspace: Path = request.app.state.settings.workspace_path
    try:
        generate_mocks(workspace, project, service=payload.service,
                       openapi_spec=payload.openapi_spec)
    except ValueError as exc:
        raise ApiError("mocks_invalid", str(exc), status_code=422) from exc
    return _mocks_payload(request, project)


@router.post("/projects/{project_id}/mocks/approve-all")
def approve_all_mocks(project_id: str, request: Request,
                      principal: Principal = Depends(get_current_principal),
                      ) -> dict[str, Any]:
    project = _project(request, project_id, principal, write=True)
    workspace: Path = request.app.state.settings.workspace_path
    try:
        approve_all_stubs(workspace, project.id)
    except ValueError as exc:
        raise ApiError("mocks_not_found", str(exc), status_code=404) from exc
    return _mocks_payload(request, project)


def _set_status(request: Request, project_id: str, stub_id: str,
                status: str, principal: Principal) -> dict[str, Any]:
    project = _project(request, project_id, principal, write=True)
    workspace: Path = request.app.state.settings.workspace_path
    try:
        set_stub_status(workspace, project.id, stub_id, status)
    except ValueError as exc:
        raise ApiError("mock_not_found", str(exc), status_code=404) from exc
    return _mocks_payload(request, project)


@router.post("/projects/{project_id}/mocks/{stub_id}/approve")
def approve_mock(project_id: str, stub_id: str, request: Request,
                 principal: Principal = Depends(get_current_principal),
                 ) -> dict[str, Any]:
    return _set_status(request, project_id, stub_id, "approved", principal)


@router.post("/projects/{project_id}/mocks/{stub_id}/reject")
def reject_mock(project_id: str, stub_id: str, request: Request,
                principal: Principal = Depends(get_current_principal),
                ) -> dict[str, Any]:
    return _set_status(request, project_id, stub_id, "rejected", principal)


@router.post("/projects/{project_id}/mocks/{stub_id}/edit")
def edit_mock(project_id: str, stub_id: str, payload: EditMockRequest,
              request: Request,
              principal: Principal = Depends(get_current_principal),
              ) -> dict[str, Any]:
    project = _project(request, project_id, principal, write=True)
    workspace: Path = request.app.state.settings.workspace_path
    try:
        edit_stub(workspace, project.id, stub_id,
                  method=payload.method, path_pattern=payload.path_pattern,
                  response_status=payload.response_status,
                  response_body=payload.response_body,
                  delay_ms=payload.delay_ms, fault_mode=payload.fault_mode)
    except ValueError as exc:
        raise ApiError("mocks_invalid", str(exc), status_code=422) from exc
    return _mocks_payload(request, project)


def mutation_payload(workspace: Path, project: Project,
                     run_id: str | None = None) -> dict[str, Any]:
    bundle = load_mutation_bundle(workspace, project.id)
    results = list(bundle.results) if bundle else []
    if run_id:
        results = [r for r in results if r.run_id == run_id]
    elif results:
        latest_run = results[-1].run_id
        results = [r for r in results if r.run_id == latest_run]
    aggregate = aggregate_results(results) if results else None
    if aggregate is None or not aggregate.get("measured"):
        return {
            "project_id": project.id, "project_name": project.name,
            "run_id": run_id, "measured": False,
            "mutation_score": None, "mutation_score_label": "not measured",
            "counts": (aggregate or {}).get("counts"),
            "per_file": [], "survivors": [],
            "results": [r.model_dump() for r in results],
            "notice": "Mutation score is not measured until a real "
                      "mutation run (--techniques mutation) produces "
                      "killed/survived mutants.",
        }
    return {
        "project_id": project.id, "project_name": project.name,
        "run_id": results[-1].run_id if results else run_id,
        "mutation_score_label": f"{aggregate['mutation_score'] * 100:.1f}%",
        **aggregate,
    }


@router.get("/projects/{project_id}/mutation")
def project_mutation(project_id: str, request: Request,
                     principal: Principal = Depends(get_current_principal),
                     ) -> dict[str, Any]:
    project = _project(request, project_id, principal, write=False)
    workspace: Path = request.app.state.settings.workspace_path
    return mutation_payload(workspace, project)


@router.get("/runs/{run_id}/mutation")
def run_mutation(run_id: str, request: Request,
                 principal: Principal = Depends(get_current_principal),
                 ) -> dict[str, Any]:
    workspace: Path = request.app.state.settings.workspace_path
    for entry in Project.get_runs(workspace):
        if entry.get("run_id") == run_id and entry.get("project_id"):
            project = _project(request, str(entry["project_id"]), principal,
                               write=False)
            payload = mutation_payload(workspace, project, run_id=run_id)
            if not payload["measured"] and isinstance(entry.get("mutation"), dict):
                from asta.mutation.models import validate_mutation_summary

                aggregate = validate_mutation_summary(entry["mutation"])
                if aggregate is not None:
                    payload.update(aggregate)
                    payload["mutation_score_label"] = (
                        f"{aggregate['mutation_score'] * 100:.1f}%")
            return payload
    raise ApiError("run_not_found", f"Run '{run_id}' not found.", status_code=404)


@router.get("/runs/{run_id}/mocks")
def run_mocks(run_id: str, request: Request,
              principal: Principal = Depends(get_current_principal),
              ) -> dict[str, Any]:
    workspace: Path = request.app.state.settings.workspace_path
    for entry in Project.get_runs(workspace):
        if entry.get("run_id") == run_id and entry.get("project_id"):
            _project(request, str(entry["project_id"]), principal, write=False)
            return {
                "run_id": run_id, "project_id": entry["project_id"],
                "mocks": entry.get("mocks"),
                "notice": None if entry.get("mocks") else
                "This run did not use mock sidecars.",
            }
    raise ApiError("run_not_found", f"Run '{run_id}' not found.", status_code=404)
