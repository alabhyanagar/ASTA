"""Findings, triage bug cards, and report generation/download routes (FR-REP-006, FR-REP-009)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from asta.api.auth import Principal, get_current_principal, require_project_access
from asta.api.errors import ApiError
from asta.api.schemas import ReportGenerateRequest
from asta.mcp_server import AstaMCPService
from asta.reporting import ReportComposer, ReportError

router = APIRouter(prefix="/api/v1/runs/{run_id}", tags=["reports"])

_FORMAT_FILE_MAP: dict[str, tuple[str, str, bool]] = {
    "json": ("report.json", "application/json", False),
    "html": ("report.html", "text/html; charset=utf-8", False),
    "markdown": ("report_consolidated.md", "text/markdown; charset=utf-8", True),
    "junit": ("junit.xml", "application/xml; charset=utf-8", True),
    "sarif": ("report.sarif", "application/json; charset=utf-8", True),
    "csv": ("report.csv", "text/csv; charset=utf-8", True),
    "pdf": ("report.pdf", "application/pdf", True),
    "bug_cards": ("bug_cards.json", "application/json; charset=utf-8", False),
}


def _authorize_run(request: Request, run_id: str, principal: Principal, *, write: bool = False) -> str:
    project_id = request.app.state.run_manager.resolve_project_id(run_id)
    if project_id is None:
        raise ApiError("run_not_found", f"Run '{run_id}' not found.", status_code=404)
    require_project_access(principal, project_id, write=write)
    return project_id


def _build_report_for_run(workspace: Path, run_id: str) -> dict[str, Any]:
    composer = ReportComposer(workspace)
    try:
        selected = composer.select_run(run_id=run_id)
    except ReportError as exc:
        raise ApiError("report_error", str(exc), status_code=409) from exc
    if selected is None:
        raise ApiError("run_not_found", f"Run summary for '{run_id}' not found.", status_code=404)
    summary, project = selected
    return composer.build_report(summary=summary, project=project)


@router.get("/findings")
def get_findings(
    run_id: str,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    _authorize_run(request, run_id, principal)
    workspace: Path = request.app.state.settings.workspace_path
    report = _build_report_for_run(workspace, run_id)
    return {
        "run_id": run_id,
        "verdict": report.get("verdict"),
        "quality_disposition": report.get("quality_disposition"),
        "findings": report.get("findings") or [],
        "checks": report.get("checks") or [],
        "visual_diffs": report.get("visual_diffs") or [],
    }


@router.get("/bug-cards")
def get_bug_cards(
    run_id: str,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    _authorize_run(request, run_id, principal)
    workspace: Path = request.app.state.settings.workspace_path
    report = _build_report_for_run(workspace, run_id)
    return {
        "run_id": run_id,
        "verdict": report.get("verdict"),
        "triage": report.get("triage"),
        "bug_cards": report.get("bug_cards") or [],
        "ai_diagnosis": report.get("ai_diagnosis"),
    }


@router.get("/reports")
def list_reports(
    run_id: str,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    _authorize_run(request, run_id, principal)
    workspace: Path = request.app.state.settings.workspace_path
    run_dir = workspace / "reports" / run_id
    available: list[dict[str, Any]] = []
    for fmt, (filename, media_type, _) in _FORMAT_FILE_MAP.items():
        path = run_dir / filename
        available.append(
            {
                "format": fmt,
                "filename": filename,
                "media_type": media_type,
                "exists": path.is_file(),
                "size_bytes": path.stat().st_size if path.is_file() else None,
            }
        )
    return {"run_id": run_id, "formats": available}


@router.post("/reports")
async def generate_report(
    run_id: str,
    payload: ReportGenerateRequest,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    project_id = _authorize_run(request, run_id, principal, write=True)
    workspace: Path = request.app.state.settings.workspace_path
    service = AstaMCPService(workspace)
    res = await run_in_threadpool(
        service.report,
        project_id,
        run_id=run_id,
        report_format=payload.format,
        replay=payload.replay,
        no_ai=payload.no_ai,
        model=payload.model,
    )
    if not res.get("ok"):
        raise ApiError(
            str(res.get("status") or "report_error"),
            str(res.get("error") or "Failed to generate report."),
            status_code=404 if res.get("status") == "not_found" else 400,
        )
    return res


@router.get("/reports/{fmt}")
def download_report(
    run_id: str,
    fmt: str,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> Response:
    _authorize_run(request, run_id, principal)
    entry = _FORMAT_FILE_MAP.get(fmt)
    if entry is None:
        raise ApiError(
            "unsupported_format",
            f"Unsupported report format '{fmt}'.",
            status_code=422,
            details=[{"field": "fmt", "message": f"Choose from: {', '.join(sorted(_FORMAT_FILE_MAP))}."}],
        )
    filename, media_type, as_attachment = entry
    workspace: Path = request.app.state.settings.workspace_path
    reports_root = (workspace / "reports").resolve()
    run_dir = (reports_root / run_id).resolve()
    if not run_dir.is_relative_to(reports_root) or run_dir == reports_root:
        raise ApiError("report_not_found", f"Invalid report path for run '{run_id}'.", status_code=404)
    target = (run_dir / filename).resolve()
    if not target.is_relative_to(run_dir) or not target.is_file():
        raise ApiError(
            "report_not_found",
            f"Report format '{fmt}' has not been generated for run '{run_id}'.",
            status_code=404,
        )
    headers: dict[str, str] = {"X-Content-Type-Options": "nosniff"}
    if as_attachment:
        headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    if fmt == "html":
        headers["Content-Security-Policy"] = (
            "sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; "
            "style-src 'unsafe-inline'; img-src 'self' data:; media-src 'self'; "
            "base-uri 'none'; form-action 'none'"
        )
    return Response(content=target.read_bytes(), media_type=media_type, headers=headers)


@router.get("/reports/media/{filename}")
def get_report_media(
    run_id: str,
    filename: str,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> Response:
    """Serve verified exported media files beside report.html with strict ACL & confinement."""
    import re

    _authorize_run(request, run_id, principal)
    if not re.fullmatch(r"art_[a-f0-9]+\.(png|webm|zip)", filename):
        raise ApiError("not_found", "Media file not found.", status_code=404)
    reports_root = (request.app.state.settings.workspace_path / "reports").resolve()
    run_dir = (reports_root / run_id).resolve()
    media_dir = (run_dir / "media").resolve()
    target = (media_dir / filename).resolve()
    if (
        not run_dir.is_relative_to(reports_root)
        or not media_dir.is_relative_to(run_dir)
        or not target.is_relative_to(media_dir)
        or not target.is_file()
    ):
        raise ApiError("not_found", "Media file not found.", status_code=404)
    ext = filename.rsplit(".", 1)[1]
    media_types = {"png": "image/png", "webm": "video/webm", "zip": "application/zip"}
    headers = {"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"}
    if ext == "zip":
        headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    return Response(content=target.read_bytes(), media_type=media_types[ext], headers=headers)
