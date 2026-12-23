"""Configuration and local secret bootstrap for the ASTA REST API (ADR-026)."""

from __future__ import annotations

import ipaddress
import os
import secrets
from dataclasses import dataclass
from pathlib import Path

from asta.models import resolve_workspace_path

KEYRING_SERVICE = "asta-api"
KEYRING_JWT_USERNAME = "jwt-secret"
MIN_JWT_SECRET_BYTES = 32
MIN_BOOTSTRAP_TOKEN_BYTES = 16
DEFAULT_ALLOWED_ORIGINS: tuple[str, ...] = (
    "http://127.0.0.1:5173",
    "http://localhost:5173",
)


def is_loopback_host(host: str) -> bool:
    """Return True if ``host`` resolves exclusively to a local loopback address."""
    normalized = host.strip().lower().strip("[]")
    if normalized == "localhost":
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def _write_secret_file(path: Path, secret: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    try:
        if os.name != "nt":
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(secret)
            except BaseException:
                raise
        else:
            tmp.write_text(secret, encoding="utf-8")
        os.replace(tmp, path)
        if os.name != "nt":
            os.chmod(path, 0o600)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def load_or_create_jwt_secret(workspace_path: Path, *, explicit_secret: str | None = None) -> str:
    """Load HS256 JWT secret from explicit arg, env, OS keyring, or workspace file."""
    if explicit_secret is not None:
        if len(explicit_secret.encode("utf-8")) < MIN_JWT_SECRET_BYTES:
            raise ValueError(f"JWT secret must be at least {MIN_JWT_SECRET_BYTES} bytes.")
        return explicit_secret

    env_secret = os.environ.get("ASTA_API_JWT_SECRET")
    if env_secret:
        if len(env_secret.encode("utf-8")) < MIN_JWT_SECRET_BYTES:
            raise ValueError(
                f"ASTA_API_JWT_SECRET must be at least {MIN_JWT_SECRET_BYTES} bytes."
            )
        return env_secret

    try:
        import keyring

        stored = keyring.get_password(KEYRING_SERVICE, KEYRING_JWT_USERNAME)
        if stored:
            if len(stored.encode("utf-8")) < MIN_JWT_SECRET_BYTES:
                raise ValueError(
                    f"Keyring JWT secret must be at least {MIN_JWT_SECRET_BYTES} bytes."
                )
            return stored
    except Exception:
        pass

    secret_file = workspace_path / ".asta" / "api_jwt_secret"
    if secret_file.is_file():
        value = secret_file.read_text(encoding="utf-8").strip()
        if len(value.encode("utf-8")) < MIN_JWT_SECRET_BYTES:
            raise ValueError(
                f"Workspace JWT secret at {secret_file} must be at least {MIN_JWT_SECRET_BYTES} bytes."
            )
        return value

    generated = secrets.token_urlsafe(48)
    _write_secret_file(secret_file, generated)
    return generated


def load_or_create_bootstrap_token(
    workspace_path: Path, *, explicit_token: str | None = None
) -> tuple[str, Path | None]:
    """Load or create the local operator bootstrap token for ``POST /api/v1/auth/token``."""
    if explicit_token is not None:
        if len(explicit_token.encode("utf-8")) < MIN_BOOTSTRAP_TOKEN_BYTES:
            raise ValueError(
                f"Bootstrap token must be at least {MIN_BOOTSTRAP_TOKEN_BYTES} bytes."
            )
        return explicit_token, None

    env_token = os.environ.get("ASTA_API_BOOTSTRAP_TOKEN")
    if env_token:
        if len(env_token.encode("utf-8")) < MIN_BOOTSTRAP_TOKEN_BYTES:
            raise ValueError(
                f"ASTA_API_BOOTSTRAP_TOKEN must be at least {MIN_BOOTSTRAP_TOKEN_BYTES} bytes."
            )
        return env_token, None

    token_file = workspace_path / ".asta" / "api_bootstrap_token"
    if token_file.is_file():
        value = token_file.read_text(encoding="utf-8").strip()
        if len(value.encode("utf-8")) < MIN_BOOTSTRAP_TOKEN_BYTES:
            raise ValueError(
                f"Workspace bootstrap token at {token_file} must be at least {MIN_BOOTSTRAP_TOKEN_BYTES} bytes."
            )
        return value, token_file

    generated = secrets.token_urlsafe(32)
    _write_secret_file(token_file, generated)
    return generated, token_file


@dataclass(frozen=True)
class ApiSettings:
    """Immutable runtime settings for one ASTA FastAPI server instance."""

    workspace_path: Path
    host: str = "127.0.0.1"
    port: int = 8000
    allowed_origins: tuple[str, ...] = DEFAULT_ALLOWED_ORIGINS
    serve_static_dir: Path | None = None
    access_ttl_seconds: int = 86400
    refresh_ttl_seconds: int = 604800
    media_ticket_ttl_seconds: int = 60
    sse_poll_interval_seconds: float = 0.5
    jwt_secret: str | None = None
    bootstrap_token: str | None = None

    @classmethod
    def from_env(cls, workspace_path: Path | None = None) -> ApiSettings:
        ws_env = os.environ.get("ASTA_WORKSPACE")
        ws = (
            Path(workspace_path)
            if workspace_path is not None
            else (Path(ws_env) if ws_env else resolve_workspace_path())
        )
        web_dist_env = os.environ.get("ASTA_WEB_DIST")
        static_dir: Path | None = None
        if web_dist_env:
            candidate = Path(web_dist_env)
            if candidate.is_dir():
                static_dir = candidate
        else:
            repo_dist = Path(__file__).resolve().parents[2] / "apps" / "web" / "dist"
            if repo_dist.is_dir():
                static_dir = repo_dist
        origins_env = os.environ.get("ASTA_API_CORS_ORIGINS")
        origins = (
            tuple(o.strip() for o in origins_env.split(",") if o.strip())
            if origins_env
            else DEFAULT_ALLOWED_ORIGINS
        )
        return cls(
            workspace_path=ws.resolve(),
            allowed_origins=origins,
            serve_static_dir=static_dir,
        )
