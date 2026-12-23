"""Local HS256 JWT authentication, refresh rotation, and project-scoped ACLs (ADR-026)."""

from __future__ import annotations

import hmac
import time
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any

import jwt
from fastapi import Depends, Request
from pydantic import BaseModel, Field

from asta.api.config import MIN_JWT_SECRET_BYTES
from asta.api.errors import ApiError
from asta.sqlite_utils import connect_sqlite, sqlite_transaction

JWT_ALGORITHM = "HS256"
REQUIRED_CLAIMS = ["exp", "iat", "sub", "typ", "jti"]


class Principal(BaseModel):
    """Authenticated caller identity extracted from a validated JWT."""

    subject: str
    projects: list[str] = Field(default_factory=list)
    scopes: list[str] = Field(default_factory=list)
    jti: str


class TokenManager:
    """Issues, validates, rotates, and revokes HS256 JWTs backed by WAL SQLite."""

    def __init__(
        self,
        secret: str,
        db_path: Path,
        *,
        access_ttl_seconds: int = 86400,
        refresh_ttl_seconds: int = 604800,
        media_ticket_ttl_seconds: int = 60,
    ) -> None:
        if len(secret.encode("utf-8")) < MIN_JWT_SECRET_BYTES:
            raise ValueError(f"JWT secret must be at least {MIN_JWT_SECRET_BYTES} bytes.")
        self._secret = secret
        self.db_path = Path(db_path)
        self.access_ttl_seconds = access_ttl_seconds
        self.refresh_ttl_seconds = refresh_ttl_seconds
        self.media_ticket_ttl_seconds = media_ticket_ttl_seconds
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _init_schema(self) -> None:
        with closing(connect_sqlite(self.db_path)) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS api_revoked_tokens (
                    jti TEXT PRIMARY KEY,
                    expires_at INTEGER NOT NULL
                )
                """
            )
            conn.commit()

    def _is_revoked(self, jti: str) -> bool:
        with closing(connect_sqlite(self.db_path)) as conn:
            row = conn.execute(
                "SELECT 1 FROM api_revoked_tokens WHERE jti = ?",
                (jti,),
            ).fetchone()
            return row is not None

    def revoke_jti(self, jti: str, expires_at: int) -> None:
        now = int(time.time())
        with closing(connect_sqlite(self.db_path)) as conn:
            conn.execute("DELETE FROM api_revoked_tokens WHERE expires_at <= ?", (now,))
            conn.execute(
                "INSERT OR IGNORE INTO api_revoked_tokens (jti, expires_at) VALUES (?, ?)",
                (jti, expires_at),
            )
            conn.commit()

    def _encode(self, payload: dict[str, Any]) -> str:
        return str(jwt.encode(payload, self._secret, algorithm=JWT_ALGORITHM))

    def mint_access_token(
        self,
        *,
        subject: str,
        projects: list[str],
        scopes: list[str],
        ttl_seconds: int | None = None,
        sid: str | None = None,
    ) -> tuple[str, int]:
        now = int(time.time())
        ttl = ttl_seconds if ttl_seconds is not None else self.access_ttl_seconds
        payload: dict[str, Any] = {
            "sub": subject,
            "typ": "access",
            "jti": uuid.uuid4().hex,
            "iat": now,
            "exp": now + ttl,
            "projects": list(projects),
            "scopes": list(scopes),
        }
        if sid:
            payload["sid"] = sid
        return self._encode(payload), ttl

    def mint_token_pair(
        self,
        *,
        subject: str = "local-operator",
        projects: list[str] | None = None,
        scopes: list[str] | None = None,
        sid: str | None = None,
    ) -> dict[str, Any]:
        eff_projects = list(projects) if projects is not None else ["*"]
        eff_scopes = list(scopes) if scopes is not None else ["read", "write"]
        session_id = sid or uuid.uuid4().hex
        now = int(time.time())
        access_token, access_ttl = self.mint_access_token(
            subject=subject, projects=eff_projects, scopes=eff_scopes, sid=session_id
        )
        refresh_token = self._encode(
            {
                "sub": subject,
                "typ": "refresh",
                "jti": uuid.uuid4().hex,
                "sid": session_id,
                "iat": now,
                "exp": now + self.refresh_ttl_seconds,
                "projects": eff_projects,
                "scopes": eff_scopes,
            }
        )
        return {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "token_type": "bearer",
            "expires_in": access_ttl,
            "projects": eff_projects,
            "scopes": eff_scopes,
        }

    def mint_media_ticket(
        self,
        *,
        subject: str,
        artifact_id: str,
        project_id: str,
    ) -> dict[str, Any]:
        now = int(time.time())
        token = self._encode(
            {
                "sub": subject,
                "typ": "media_ticket",
                "jti": uuid.uuid4().hex,
                "iat": now,
                "exp": now + self.media_ticket_ttl_seconds,
                "artifact_id": artifact_id,
                "project_id": project_id,
                "scopes": ["read"],
            }
        )
        return {
            "ticket": token,
            "artifact_id": artifact_id,
            "expires_in": self.media_ticket_ttl_seconds,
        }

    def decode_token(self, raw_token: str, *, expected_typ: str) -> dict[str, Any]:
        """Validate HS256 signature, expiry, required claims, and exact ``typ``."""
        try:
            claims = jwt.decode(
                raw_token,
                self._secret,
                algorithms=[JWT_ALGORITHM],
                options={"require": REQUIRED_CLAIMS},
            )
        except jwt.ExpiredSignatureError as exc:
            raise ApiError("token_expired", "Token has expired.", status_code=401) from exc
        except jwt.PyJWTError as exc:
            raise ApiError("invalid_token", "Invalid authentication token.", status_code=401) from exc

        if claims.get("typ") != expected_typ:
            raise ApiError("invalid_token_type", "Unexpected token type.", status_code=401)
        if expected_typ == "refresh" and self._is_revoked(str(claims["jti"])):
            raise ApiError("token_revoked", "Refresh token has been revoked.", status_code=401)
        sid = claims.get("sid")
        if sid and self._is_revoked(f"sid:{sid}"):
            raise ApiError("token_revoked", "Session has been revoked.", status_code=401)
        return dict(claims)

    def rotate_refresh_token(self, raw_refresh_token: str) -> dict[str, Any]:
        claims = self.decode_token(raw_refresh_token, expected_typ="refresh")
        now = int(time.time())
        jti = str(claims["jti"])
        exp = int(claims["exp"])
        # Atomically claim the refresh token JTI so concurrent replays cannot double-rotate.
        with sqlite_transaction(self.db_path, immediate=True) as conn:
            conn.execute("DELETE FROM api_revoked_tokens WHERE expires_at <= ?", (now,))
            cur = conn.execute(
                "INSERT OR IGNORE INTO api_revoked_tokens (jti, expires_at) VALUES (?, ?)",
                (jti, exp),
            )
            if cur.rowcount == 0:
                raise ApiError("token_revoked", "Refresh token has been revoked.", status_code=401)
        projects = [str(p) for p in (claims.get("projects") or [])]
        scopes = [str(s) for s in (claims.get("scopes") or [])]
        sid = str(claims["sid"]) if claims.get("sid") else None
        return self.mint_token_pair(
            subject=str(claims["sub"]),
            projects=projects,
            scopes=scopes,
            sid=sid,
        )

    def revoke_refresh_token(self, raw_refresh_token: str) -> None:
        claims = self.decode_token(raw_refresh_token, expected_typ="refresh")
        exp = int(claims["exp"])
        self.revoke_jti(str(claims["jti"]), exp)
        if claims.get("sid"):
            self.revoke_jti(f"sid:{claims['sid']}", exp)


def verify_bootstrap_token(provided: str, expected: str) -> bool:
    """Constant-time verification for the local bootstrap token."""
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


def _extract_bearer(request: Request) -> str:
    auth_header = request.headers.get("Authorization") or ""
    parts = auth_header.split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise ApiError(
            "unauthorized",
            "Missing or malformed Bearer Authorization header.",
            status_code=401,
            headers={"WWW-Authenticate": "Bearer"},
        )
    return parts[1].strip()


def get_current_principal(request: Request) -> Principal:
    """FastAPI dependency validating a standard ``access`` Bearer JWT."""
    token = _extract_bearer(request)
    manager: TokenManager = request.app.state.token_manager
    claims = manager.decode_token(token, expected_typ="access")
    return Principal(
        subject=str(claims["sub"]),
        projects=[str(p) for p in (claims.get("projects") or [])],
        scopes=[str(s) for s in (claims.get("scopes") or [])],
        jti=str(claims["jti"]),
    )


def has_project_access(
    principal: Principal, project_id: str, *, write: bool = False
) -> bool:
    """Check whether ``principal`` is authorized for ``project_id`` and read/write scope."""
    if write and "write" not in principal.scopes:
        return False
    if not write and not ({"read", "write"} & set(principal.scopes)):
        return False
    return "*" in principal.projects or project_id in principal.projects


def require_project_access(
    principal: Principal, project_id: str, *, write: bool = False
) -> None:
    """Raise ``403 forbidden`` if ``principal`` lacks access to ``project_id``."""
    if not has_project_access(principal, project_id, write=write):
        raise ApiError(
            "forbidden",
            "Caller does not have permission for this project or operation.",
            status_code=403,
        )


def require_write_scope(principal: Principal = Depends(get_current_principal)) -> Principal:
    if "write" not in principal.scopes:
        raise ApiError("forbidden", "Write scope is required for this operation.", status_code=403)
    return principal
