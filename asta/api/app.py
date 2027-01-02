"""FastAPI application factory for the ASTA local REST API & Web UI (ASTA-403)."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from starlette.middleware.base import BaseHTTPMiddleware

from asta import __version__
from asta.api.auth import TokenManager
from asta.api.config import (
    ApiSettings,
    load_or_create_bootstrap_token,
    load_or_create_jwt_secret,
)
from asta.api.errors import ApiError, register_exception_handlers
from asta.api.routers import (
    artifacts,
    auth,
    cases,
    codegen,
    defects,
    mocks,
    plans,
    projects,
    protocols,
    reports,
    runs,
    usecases,
)
from asta.api.run_manager import ApiRunManager


class _SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:  # type: ignore[no-untyped-def]
        response: Response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("X-Frame-Options", "DENY")
        return response


def create_app(
    workspace_path: Path | None = None,
    *,
    settings: ApiSettings | None = None,
) -> FastAPI:
    """Create a configured FastAPI application bound to one ASTA workspace."""
    cfg = settings or ApiSettings.from_env(workspace_path)
    ws = cfg.workspace_path.resolve()
    ws.mkdir(parents=True, exist_ok=True)
    db_path = ws / ".asta" / "asta.db"

    jwt_secret = load_or_create_jwt_secret(ws, explicit_secret=cfg.jwt_secret)
    bootstrap_token, bootstrap_path = load_or_create_bootstrap_token(
        ws, explicit_token=cfg.bootstrap_token
    )

    app = FastAPI(
        title="ASTA REST API",
        version=__version__,
        description="Local-first deterministic software testing platform API (IF-API-001).",
        docs_url="/api/v1/docs",
        openapi_url="/openapi.json",
    )
    app.state.settings = cfg
    app.state.bootstrap_token = bootstrap_token
    app.state.bootstrap_token_path = bootstrap_path
    app.state.token_manager = TokenManager(
        jwt_secret,
        db_path,
        access_ttl_seconds=cfg.access_ttl_seconds,
        refresh_ttl_seconds=cfg.refresh_ttl_seconds,
        media_ticket_ttl_seconds=cfg.media_ticket_ttl_seconds,
    )
    app.state.run_manager = ApiRunManager(
        ws, poll_interval_seconds=cfg.sse_poll_interval_seconds
    )

    register_exception_handlers(app)
    app.add_middleware(_SecurityHeadersMiddleware)
    safe_origins = [o for o in cfg.allowed_origins if o.strip() != "*"]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=safe_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "Range"],
        expose_headers=["Content-Range", "Accept-Ranges", "Content-Disposition"],
    )

    app.include_router(auth.router)
    app.include_router(projects.router)
    app.include_router(plans.router)
    app.include_router(runs.router)
    app.include_router(reports.router)
    app.include_router(artifacts.router)
    app.include_router(usecases.router)
    app.include_router(cases.router)
    app.include_router(codegen.router)
    app.include_router(defects.router)
    app.include_router(mocks.router)
    app.include_router(protocols.router)

    if cfg.serve_static_dir is not None and cfg.serve_static_dir.is_dir():
        static_root = cfg.serve_static_dir.resolve()
        index_html = static_root / "index.html"

        @app.get("/{full_path:path}", include_in_schema=False)
        async def _serve_spa(full_path: str) -> Response:
            if full_path.startswith("api/") or full_path == "api" or full_path == "openapi.json":
                raise ApiError("not_found", "API endpoint not found.", status_code=404)
            candidate = (static_root / full_path).resolve()
            if full_path and candidate.is_relative_to(static_root) and candidate.is_file():
                return FileResponse(candidate)
            if index_html.is_file():
                return FileResponse(index_html)
            raise ApiError("not_found", "Web UI bundle not found.", status_code=404)

    return app
