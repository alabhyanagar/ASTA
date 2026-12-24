"""ACL-checked artifact metadata, 60s media tickets, Range streaming, and trace summary (FR-REP-009)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response

from asta.api.auth import (
    Principal,
    TokenManager,
    _extract_bearer,
    get_current_principal,
    require_project_access,
)
from asta.api.errors import ApiError
from asta.persistence import PersistenceManager
from asta.trace_viewer import TraceParseError, parse_trace_zip_bytes

router = APIRouter(prefix="/api/v1", tags=["artifacts"])

_SAFE_CONTENT_TYPES: dict[str, tuple[str, bool]] = {
    "screenshot": ("image/png", False),
    "visual_baseline": ("image/png", False),
    "visual_diff": ("image/png", False),
    "layout_audit": ("application/json; charset=utf-8", True),
    "video": ("video/webm", False),
    "trace": ("application/zip", True),
    "axe_results": ("application/json; charset=utf-8", True),
    "scan_report": ("application/json; charset=utf-8", True),
    "report_json": ("application/json; charset=utf-8", True),
    "report_html": ("text/html; charset=utf-8", True),
    "report_junit": ("application/xml; charset=utf-8", True),
    "report_sarif": ("application/json; charset=utf-8", True),
    "report_csv": ("text/csv; charset=utf-8", True),
    "report_pdf": ("application/pdf", True),
    "stdout": ("text/plain; charset=utf-8", True),
    "stderr": ("text/plain; charset=utf-8", True),
    "junit_xml": ("application/xml; charset=utf-8", True),
    "coverage": ("application/json; charset=utf-8", True),
}
_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


def _get_artifact_meta_or_404(workspace: Path, artifact_id: str) -> dict[str, Any]:
    pm = PersistenceManager(workspace)
    meta = pm.artifact_manager.get_artifact_metadata(artifact_id, include_file_path=False)
    if meta is None:
        raise ApiError("artifact_not_found", f"Artifact '{artifact_id}' not found.", status_code=404)
    return meta


def _parse_range(range_header: str, total_size: int) -> tuple[int, int]:
    match = _RANGE_RE.fullmatch(range_header.strip())
    if not match or total_size <= 0:
        raise ApiError("range_not_satisfiable", "Invalid Range header.", status_code=416)
    start_str, end_str = match.group(1), match.group(2)
    if not start_str and not end_str:
        raise ApiError("range_not_satisfiable", "Empty Range bounds.", status_code=416)
    if not start_str:
        suffix_len = int(end_str)
        if suffix_len <= 0:
            raise ApiError("range_not_satisfiable", "Suffix length must be > 0.", status_code=416)
        start = max(total_size - suffix_len, 0)
        end = total_size - 1
    else:
        start = int(start_str)
        end = int(end_str) if end_str else total_size - 1
        end = min(end, total_size - 1)
    if start > end or start >= total_size:
        raise ApiError(
            "range_not_satisfiable",
            "Requested byte range is outside artifact length.",
            status_code=416,
            headers={"Content-Range": f"bytes */{total_size}"},
        )
    return start, end


@router.get("/runs/{run_id}/artifacts")
def list_run_artifacts(
    run_id: str,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    project_id = request.app.state.run_manager.resolve_project_id(run_id)
    if project_id is None:
        raise ApiError("run_not_found", f"Run '{run_id}' not found.", status_code=404)
    require_project_access(principal, project_id)
    workspace: Path = request.app.state.settings.workspace_path
    items = PersistenceManager(workspace).artifact_manager.list_artifacts_for_run(
        run_id, include_file_path=False
    )
    return {"run_id": run_id, "artifacts": items, "count": len(items)}


@router.post("/artifacts/{artifact_id}/ticket")
def create_media_ticket(
    artifact_id: str,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    workspace: Path = request.app.state.settings.workspace_path
    meta = _get_artifact_meta_or_404(workspace, artifact_id)
    project_id = str(meta["project_id"])
    require_project_access(principal, project_id)
    if meta.get("artifact_type") != "video":
        raise ApiError(
            "validation_error",
            "Media tickets are restricted to streamable video artifacts.",
            status_code=422,
        )
    manager: TokenManager = request.app.state.token_manager
    return manager.mint_media_ticket(
        subject=principal.subject,
        artifact_id=artifact_id,
        project_id=project_id,
    )


@router.get("/artifacts/{artifact_id}")
def get_artifact_content(
    artifact_id: str,
    request: Request,
    ticket: str | None = Query(default=None),
) -> Response:
    workspace: Path = request.app.state.settings.workspace_path
    manager: TokenManager = request.app.state.token_manager
    meta = _get_artifact_meta_or_404(workspace, artifact_id)
    project_id = str(meta["project_id"])

    if ticket is not None:
        claims = manager.decode_token(ticket, expected_typ="media_ticket")
        if claims.get("artifact_id") != artifact_id or claims.get("project_id") != project_id:
            raise ApiError(
                "forbidden",
                "Media ticket is not valid for this artifact.",
                status_code=403,
            )
    else:
        raw_bearer = _extract_bearer(request)
        claims = manager.decode_token(raw_bearer, expected_typ="access")
        principal = Principal(
            subject=str(claims["sub"]),
            projects=[str(p) for p in (claims.get("projects") or [])],
            scopes=[str(s) for s in (claims.get("scopes") or [])],
            jti=str(claims["jti"]),
        )
        require_project_access(principal, project_id)

    pm = PersistenceManager(workspace)
    try:
        content = pm.artifact_manager.get_artifact(artifact_id)
    except OSError as exc:
        raise ApiError("artifact_corrupt", str(exc), status_code=500) from exc
    if content is None:
        raise ApiError("artifact_not_found", f"Artifact '{artifact_id}' content missing.", status_code=404)

    art_type = str(meta.get("artifact_type") or "")
    media_type, as_attachment = _SAFE_CONTENT_TYPES.get(
        art_type, ("application/octet-stream", True)
    )
    ext_map = {
        "screenshot": "png",
        "visual_baseline": "png",
        "visual_diff": "png",
        "layout_audit": "json",
        "video": "webm",
        "trace": "zip",
        "axe_results": "json",
        "scan_report": "json",
        "report_pdf": "pdf",
        "report_sarif": "sarif",
        "report_csv": "csv",
        "report_junit": "xml",
        "junit_xml": "xml",
    }
    ext = ext_map.get(art_type, "bin")
    headers: dict[str, str] = {
        "X-Content-Type-Options": "nosniff",
        "Accept-Ranges": "bytes",
        "Cache-Control": "private, no-store",
    }
    if as_attachment:
        headers["Content-Disposition"] = f'attachment; filename="{artifact_id}.{ext}"'

    range_header = request.headers.get("Range")
    if range_header:
        start, end = _parse_range(range_header, len(content))
        chunk = content[start : end + 1]
        headers["Content-Range"] = f"bytes {start}-{end}/{len(content)}"
        headers["Content-Length"] = str(len(chunk))
        return Response(content=chunk, status_code=206, media_type=media_type, headers=headers)

    headers["Content-Length"] = str(len(content))
    return Response(content=content, status_code=200, media_type=media_type, headers=headers)


@router.get("/artifacts/{artifact_id}/trace")
def get_artifact_trace_summary(
    artifact_id: str,
    request: Request,
    max_events: int = Query(default=300, ge=1, le=2000),
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    workspace: Path = request.app.state.settings.workspace_path
    meta = _get_artifact_meta_or_404(workspace, artifact_id)
    require_project_access(principal, str(meta["project_id"]))
    if meta.get("artifact_type") != "trace":
        raise ApiError(
            "validation_error",
            f"Artifact '{artifact_id}' is not a Playwright trace archive.",
            status_code=422,
        )
    pm = PersistenceManager(workspace)
    try:
        content = pm.artifact_manager.get_artifact(artifact_id)
    except OSError as exc:
        raise ApiError("artifact_corrupt", str(exc), status_code=500) from exc
    if content is None:
        raise ApiError("artifact_not_found", f"Artifact '{artifact_id}' content missing.", status_code=404)
    try:
        summary = parse_trace_zip_bytes(content, artifact_id=artifact_id, max_events=max_events)
    except TraceParseError as exc:
        raise ApiError("invalid_trace", str(exc), status_code=422) from exc
    return summary.model_dump()
