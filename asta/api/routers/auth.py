"""Health and local HS256 JWT authentication endpoints (ADR-026)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request

from asta import __version__
from asta.api.auth import (
    Principal,
    TokenManager,
    get_current_principal,
    verify_bootstrap_token,
)
from asta.api.errors import ApiError
from asta.api.schemas import (
    LogoutRequest,
    ProjectTokenRequest,
    RefreshRequest,
    TokenRequest,
)

router = APIRouter(prefix="/api/v1", tags=["auth"])


@router.get("/health")
def health(request: Request) -> dict[str, Any]:
    """Minimal unauthenticated liveness check (no paths or secrets)."""
    return {
        "status": "ok",
        "version": __version__,
        "active_run": bool(request.app.state.run_manager.is_busy()),
    }


@router.post("/auth/token")
def issue_token(payload: TokenRequest, request: Request) -> dict[str, Any]:
    expected: str = request.app.state.bootstrap_token
    if not verify_bootstrap_token(payload.bootstrap_token, expected):
        raise ApiError("invalid_credentials", "Invalid bootstrap token.", status_code=401)
    manager: TokenManager = request.app.state.token_manager
    return manager.mint_token_pair(subject="local-operator", projects=["*"], scopes=["read", "write"])


@router.post("/auth/refresh")
def refresh_token(payload: RefreshRequest, request: Request) -> dict[str, Any]:
    manager: TokenManager = request.app.state.token_manager
    return manager.rotate_refresh_token(payload.refresh_token)


@router.post("/auth/logout")
def logout(payload: LogoutRequest, request: Request) -> dict[str, Any]:
    manager: TokenManager = request.app.state.token_manager
    manager.revoke_refresh_token(payload.refresh_token)
    return {"status": "revoked"}


@router.post("/auth/project-token")
def mint_project_scoped_token(
    payload: ProjectTokenRequest,
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> dict[str, Any]:
    if "write" not in principal.scopes:
        raise ApiError("forbidden", "Write scope required to mint scoped tokens.", status_code=403)
    caller_all = "*" in principal.projects
    if not caller_all:
        # Scoped tokens must not self-renew indefinitely.
        raise ApiError(
            "forbidden",
            "Only an operator (wildcard) token can mint scoped tokens.",
            status_code=403,
        )
    for proj_id in payload.projects:
        if proj_id == "*" and not caller_all:
            raise ApiError("forbidden", "Cannot broaden token to wildcard projects.", status_code=403)
        if not caller_all and proj_id not in principal.projects:
            raise ApiError("forbidden", "Cannot mint token for unauthorized project.", status_code=403)
    manager: TokenManager = request.app.state.token_manager
    token, expires_in = manager.mint_access_token(
        subject=principal.subject,
        projects=payload.projects,
        scopes=list(payload.scopes),
        ttl_seconds=payload.ttl_seconds,
    )
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_in": expires_in,
        "projects": payload.projects,
        "scopes": list(payload.scopes),
    }


@router.get("/auth/me")
def whoami(principal: Principal = Depends(get_current_principal)) -> dict[str, Any]:
    return {
        "subject": principal.subject,
        "projects": principal.projects,
        "scopes": principal.scopes,
    }
