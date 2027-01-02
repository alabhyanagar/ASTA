"""Protocol + async result routes (M5c step 7).

Read-only for every role: running protocol/async checks stays a
plan/approve/run action, never an API side effect. Results derive
from the stored run summary, validated/recomputed before serving.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Request

from asta.api.auth import Principal, get_current_principal, require_project_access
from asta.api.errors import ApiError
from asta.models import Project
from asta.protocols.reporting import validate_protocol_async_summary

router = APIRouter(prefix="/api/v1", tags=["protocol", "async"])


def _project(request: Request, project_id: str,
             principal: Principal) -> Project:
    workspace: Path = request.app.state.settings.workspace_path
    project = Project.load(project_id, workspace)
    if project is None:
        raise ApiError("project_not_found",
                       f"Project '{project_id}' not found.", status_code=404)
    require_project_access(principal, project.id, write=False)
    return project


def _latest_summary(workspace: Path, project: Project,
                    run_id: str | None) -> dict[str, Any] | None:
    entries = [
        e for e in Project.get_runs(workspace)
        if e.get("project_id") == project.id
        and (run_id is None or e.get("run_id") == run_id)
        and isinstance(e.get("protocol_async"), dict)
    ]
    if not entries:
        return None
    validated = validate_protocol_async_summary(entries[-1]["protocol_async"])
    if validated is None:
        return None
    return {"run_id": entries[-1].get("run_id"), **validated}


def protocol_payload(workspace: Path, project: Project,
                     run_id: str | None = None) -> dict[str, Any]:
    summary = _latest_summary(workspace, project, run_id)
    if summary is None:
        return {
            "project_id": project.id, "project_name": project.name,
            "run_id": run_id, "measured": False, "protocols": {},
            "summary_lines": [],
            "notice": "No protocol results yet. Plan with "
                      "--protocol-check <spec-file>, approve, then run.",
        }
    return {
        "project_id": project.id, "project_name": project.name,
        "run_id": summary["run_id"], "measured": True,
        "protocols": summary.get("protocols") or {},
        "summary_lines": [
            line for line in summary.get("summary_lines") or []
            if line.startswith("Protocols:")
        ],
        "notice": None,
    }


def async_payload(workspace: Path, project: Project,
                  run_id: str | None = None) -> dict[str, Any]:
    summary = _latest_summary(workspace, project, run_id)
    if summary is None or not (summary.get("async") or {}).get("results"):
        return {
            "project_id": project.id, "project_name": project.name,
            "run_id": run_id, "measured": False,
            "async": {"passed": 0, "total": 0, "max_wait_seconds": 0.0,
                      "results": []},
            "summary_lines": [],
            "notice": "No async results yet. Plan with "
                      "--async-check <spec-file>, approve, then run.",
        }
    return {
        "project_id": project.id, "project_name": project.name,
        "run_id": summary["run_id"], "measured": True,
        "async": summary.get("async") or {},
        "summary_lines": [
            line for line in summary.get("summary_lines") or []
            if line.startswith("Async:")
        ],
        "notice": None,
    }


def discovery_payload(workspace: Path, project: Project) -> dict[str, Any]:
    """Stored G1 protocol/async evidence (never rescans target code)."""
    from asta.protocols.discovery import aggregate_signals, signal_summary
    from asta.understand.storage import load_index

    index = load_index(workspace, project.id)
    if index is None:
        return {"total": 0, "by_group": {}, "signals": [],
                "notice": "Run 'asta understand' to collect "
                          "protocol/async evidence."}
    return {**signal_summary(aggregate_signals(index)), "notice": None}


@router.get("/projects/{project_id}/protocol")
def project_protocol(project_id: str, request: Request,
                     principal: Principal = Depends(get_current_principal),
                     ) -> dict[str, Any]:
    project = _project(request, project_id, principal)
    workspace: Path = request.app.state.settings.workspace_path
    return {**protocol_payload(workspace, project),
            "discovery": discovery_payload(workspace, project)}


@router.get("/projects/{project_id}/async")
def project_async(project_id: str, request: Request,
                  principal: Principal = Depends(get_current_principal),
                  ) -> dict[str, Any]:
    project = _project(request, project_id, principal)
    workspace: Path = request.app.state.settings.workspace_path
    return {**async_payload(workspace, project),
            "discovery": discovery_payload(workspace, project)}


def _run_project(request: Request, run_id: str,
                 principal: Principal) -> Project:
    workspace: Path = request.app.state.settings.workspace_path
    for entry in Project.get_runs(workspace):
        if entry.get("run_id") == run_id and entry.get("project_id"):
            return _project(request, str(entry["project_id"]), principal)
    raise ApiError("run_not_found", f"Run '{run_id}' not found.",
                   status_code=404)


@router.get("/runs/{run_id}/protocol")
def run_protocol(run_id: str, request: Request,
                 principal: Principal = Depends(get_current_principal),
                 ) -> dict[str, Any]:
    project = _run_project(request, run_id, principal)
    workspace: Path = request.app.state.settings.workspace_path
    return protocol_payload(workspace, project, run_id=run_id)


@router.get("/runs/{run_id}/async")
def run_async(run_id: str, request: Request,
              principal: Principal = Depends(get_current_principal),
              ) -> dict[str, Any]:
    project = _run_project(request, run_id, principal)
    workspace: Path = request.app.state.settings.workspace_path
    return async_payload(workspace, project, run_id=run_id)


def m5d_payload(workspace: Path, project: Project,
                run_id: str | None = None,
                kind: str | None = None) -> dict[str, Any]:
    """Latest M5d results (read-only, validated/recomputed)."""
    from asta.m5d.reporting import validate_m5d_summary

    entries = [
        e for e in Project.get_runs(workspace)
        if e.get("project_id") == project.id
        and (run_id is None or e.get("run_id") == run_id)
        and isinstance(e.get("m5d"), dict)
    ]
    validated = validate_m5d_summary(entries[-1]["m5d"]) if entries else None
    if validated is None:
        return {"project_id": project.id, "project_name": project.name,
                "run_id": run_id, "measured": False, "groups": {},
                "summary_lines": [],
                "notice": "No M5d results yet. Plan with --db-check/--authz-check/"
                          "--load-check/--dast-check/--iac, approve, then run."}
    groups = validated.get("groups") or {}
    if kind:
        groups = {kind: groups[kind]} if kind in groups else {}
    return {"project_id": project.id, "project_name": project.name,
            "run_id": entries[-1].get("run_id"), "measured": bool(groups),
            "groups": groups, "summary_lines": validated.get("summary_lines") or [],
            "notice": None}


@router.get("/projects/{project_id}/m5d")
def project_m5d(project_id: str, request: Request,
                principal: Principal = Depends(get_current_principal),
                ) -> dict[str, Any]:
    project = _project(request, project_id, principal)
    workspace: Path = request.app.state.settings.workspace_path
    return {**m5d_payload(workspace, project),
            "discovery": discovery_payload(workspace, project)}


@router.get("/runs/{run_id}/m5d")
def run_m5d(run_id: str, request: Request,
            principal: Principal = Depends(get_current_principal),
            ) -> dict[str, Any]:
    project = _run_project(request, run_id, principal)
    workspace: Path = request.app.state.settings.workspace_path
    return m5d_payload(workspace, project, run_id=run_id)


def mobile_payload(workspace: Path, project: Project,
                   run_id: str | None = None) -> dict[str, Any]:
    """Latest M6a mobile results (read-only, validated/recomputed)."""
    from asta.mobile.reporting import validate_mobile_summary

    entries = [
        e for e in Project.get_runs(workspace)
        if e.get("project_id") == project.id
        and (run_id is None or e.get("run_id") == run_id)
        and isinstance(e.get("mobile"), dict)
    ]
    validated = validate_mobile_summary(entries[-1]["mobile"]) if entries else None
    if validated is None:
        return {"project_id": project.id, "project_name": project.name,
                "run_id": run_id, "measured": False, "groups": {},
                "summary_lines": [],
                "notice": "No mobile results yet. Plan with "
                          "--mobile-check <spec-file>, approve, then run. "
                          "iOS is unsupported without macOS + Xcode simulator."}
    return {"project_id": project.id, "project_name": project.name,
            "run_id": entries[-1].get("run_id"), "measured": True,
            "groups": validated.get("groups") or {},
            "summary_lines": validated.get("summary_lines") or [],
            "notice": None}


@router.get("/projects/{project_id}/mobile")
def project_mobile(project_id: str, request: Request,
                   principal: Principal = Depends(get_current_principal),
                   ) -> dict[str, Any]:
    project = _project(request, project_id, principal)
    workspace: Path = request.app.state.settings.workspace_path
    return {**mobile_payload(workspace, project),
            "discovery": discovery_payload(workspace, project)}


@router.get("/runs/{run_id}/mobile")
def run_mobile(run_id: str, request: Request,
               principal: Principal = Depends(get_current_principal),
               ) -> dict[str, Any]:
    project = _run_project(request, run_id, principal)
    workspace: Path = request.app.state.settings.workspace_path
    return mobile_payload(workspace, project, run_id=run_id)
