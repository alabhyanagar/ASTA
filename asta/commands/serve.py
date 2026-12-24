"""ASTA serve command: launch local FastAPI REST API + built Web UI (M4b)."""

from __future__ import annotations

import threading
import webbrowser
from pathlib import Path

import click

from asta.api.config import DEFAULT_ALLOWED_ORIGINS, ApiSettings, is_loopback_host
from asta.commands.common import EXIT_BLOCKED_OR_INVALID, AstaCliError
from asta.models import resolve_workspace_path


@click.command("serve", help="Start the local ASTA REST API and Web UI server")
@click.option("--host", default="127.0.0.1", show_default=True, help="Bind address (loopback by default).")
@click.option("--port", default=8000, type=click.IntRange(1, 65535), show_default=True, help="Port to listen on.")
@click.option(
    "--allow-non-loopback",
    is_flag=True,
    help="Explicitly allow binding to a non-loopback address (security warning).",
)
@click.option("--open-browser", is_flag=True, help="Open the Web UI URL in the default browser.")
@click.option(
    "--cors-origin",
    multiple=True,
    help="Allowed CORS origin (repeatable; defaults to localhost/127.0.0.1:5173).",
)
@click.option(
    "--web-dist",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Path to built apps/web/dist directory.",
)
def sta_serve(
    host: str,
    port: int,
    allow_non_loopback: bool,
    open_browser: bool,
    cors_origin: tuple[str, ...],
    web_dist: Path | None,
) -> None:
    """Launch the local FastAPI API server and optionally serve built apps/web/dist."""
    if not is_loopback_host(host) and not allow_non_loopback:
        raise AstaCliError(
            f"Refusing to bind non-loopback host '{host}' without --allow-non-loopback.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="blocked",
            error_code="non_loopback_refused",
            command="serve",
        )

    try:
        import uvicorn

        from asta.api.app import create_app
    except ImportError as exc:
        raise AstaCliError(
            "Install API dependencies with: uv sync --extra api",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="missing_dependency",
            error_code="api_deps_missing",
            command="serve",
        ) from exc

    if web_dist is not None and not web_dist.is_dir():
        raise AstaCliError(
            f"--web-dist directory does not exist: {web_dist}",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="not_found",
            error_code="path_not_found",
            command="serve",
        )
    workspace = resolve_workspace_path()
    resolved_dist = web_dist
    if resolved_dist is None:
        candidate = Path(__file__).resolve().parents[2] / "apps" / "web" / "dist"
        if candidate.is_dir():
            resolved_dist = candidate

    safe_origins = tuple(o for o in cors_origin if o.strip() and o.strip() != "*")
    if cors_origin and len(safe_origins) != len(cors_origin):
        raise AstaCliError(
            "Wildcard '*' CORS origin is disallowed.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="blocked",
            error_code="invalid_cors_origin",
            command="serve",
        )
    settings = ApiSettings(
        workspace_path=workspace,
        host=host,
        port=port,
        allowed_origins=safe_origins or DEFAULT_ALLOWED_ORIGINS,
        serve_static_dir=resolved_dist,
    )
    try:
        app = create_app(workspace, settings=settings)
    except ValueError as exc:
        raise AstaCliError(
            str(exc),
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="invalid_config",
            error_code="invalid_config",
            command="serve",
        ) from exc

    url = f"http://{host}:{port}"
    click.echo(f"ASTA API listening on {url}/api/v1")
    if resolved_dist is not None and resolved_dist.is_dir():
        click.echo(f"ASTA Web UI served at {url}/")
    else:
        click.echo("Web UI bundle (apps/web/dist) not found; run 'npm run build' in apps/web or use 'npm run dev'.")
    token_path = app.state.bootstrap_token_path
    if token_path is not None:
        click.echo(f"Bootstrap token file: {token_path}")
    else:
        click.echo("Bootstrap token loaded from ASTA_API_BOOTSTRAP_TOKEN environment variable.")

    if not is_loopback_host(host):
        click.echo(
            "WARNING: Server is bound to a non-loopback address. Ensure network access is restricted."
        )

    if open_browser:
        threading.Timer(0.8, lambda: webbrowser.open(f"{url}/")).start()

    import logging
    import re

    class _RedactTicketFilter(logging.Filter):
        _TICKET_RE = re.compile(r"([?&]ticket=)[^&\s\"']+")

        def filter(self, record: logging.LogRecord) -> bool:
            if isinstance(record.args, tuple):
                record.args = tuple(
                    self._TICKET_RE.sub(r"\1[REDACTED]", a) if isinstance(a, str) else a
                    for a in record.args
                )
            elif isinstance(record.msg, str):
                record.msg = self._TICKET_RE.sub(r"\1[REDACTED]", record.msg)
            return True

    logging.getLogger("uvicorn.access").addFilter(_RedactTicketFilter())
    uvicorn.run(app, host=host, port=port, log_level="info")
