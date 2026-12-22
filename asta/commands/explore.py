"""ASTA explore command: bounded exploratory Playwright agent inside DockerSandbox (ASTA-303)."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import click

from asta.ai.explorer import (
    ExploratoryBrowserAgent,
    ExploreConfig,
    ExploreOutcome,
    _origin_for_url,
)
from asta.commands import common as cmd_common
from asta.commands.common import (
    EXIT_BLOCKED_OR_INVALID,
    EXIT_FAILED,
    EXIT_SUCCESS,
    AstaCliError,
    ensure_project_mutable,
    finish_command,
    resolve_project_for_cli,
)
from asta.configuration import ProjectConfigurationError, load_project_configuration
from asta.models import resolve_workspace_path


def build_explore_config(
    *,
    project: Any,
    resolved_path: Path,
    target_url: str | None = None,
    max_steps: int = 10,
    max_wall_clock: int = 120,
    max_files: int = 3,
    focus: str | None = None,
    output_dir: Path | None = None,
    sidecar: bool = False,
    start_cmd: str | None = None,
    health_url: str | None = None,
    sidecar_port: int = 8000,
    allow_loopback: bool = False,
) -> ExploreConfig:
    """Resolve target allowlist and safety bounds for exploratory browser execution."""
    cfg_data = load_project_configuration(resolved_path) or {}
    api_cfg = cfg_data.get("api") or {}
    auth_cfg = cfg_data.get("auth") or {}

    sidecar_cfg: dict[str, Any] | None = None
    sidecar_origin: str | None = None
    if start_cmd and not sidecar:
        sidecar = True
    effective_target = target_url or getattr(project, "target_url", None) or api_cfg.get("target_url")
    allow_private = bool(api_cfg.get("allow_private_targets", False))

    if sidecar:
        if not start_cmd:
            raise ValueError("--sidecar requires --start-cmd.")
        sidecar_cfg = {
            "enabled": True,
            "start_cmd": start_cmd,
            "health_url": health_url or "/health",
            "port": int(sidecar_port),
        }
        sidecar_origin = (
            "http://sidecar" if int(sidecar_port) == 80 else f"http://sidecar:{int(sidecar_port)}"
        )
        if not effective_target:
            effective_target = f"{sidecar_origin}/"

    if not effective_target:
        raise ValueError(
            "Exploration requires an authorized target URL (--target-url, --black-box target, "
            "[api].target_url in asta.toml, or --sidecar --start-cmd)."
        )

    eff_url_str = str(effective_target)
    eff_origin = _origin_for_url(eff_url_str)
    if sidecar_origin is not None and eff_origin == sidecar_origin:
        allow_private = True

    authorized_origins: set[str] = set()
    for cand in (
        getattr(project, "target_url", None),
        api_cfg.get("target_url"),
        *(api_cfg.get("allowed_targets") or []),
    ):
        if cand and "://" in str(cand):
            authorized_origins.add(_origin_for_url(str(cand)))

    storage_state_ref = auth_cfg.get("storage_state_ref")
    if storage_state_ref:
        eff_parsed = urlsplit(eff_url_str)
        eff_host = (eff_parsed.hostname or "").lower()
        downgraded = any(
            urlsplit(auth_o).scheme == "https"
            and eff_parsed.scheme == "http"
            and (urlsplit(auth_o).hostname or "").lower() == eff_host
            for auth_o in authorized_origins
        )
        if downgraded:
            raise ValueError(
                "Refusing to bind [auth].storage_state_ref across an HTTPS->HTTP downgrade."
            )
        if authorized_origins:
            if eff_origin not in authorized_origins:
                raise ValueError(
                    f"Refusing to bind [auth].storage_state_ref to unauthorized origin '{eff_origin}'. "
                    "Use a configured target origin in asta.toml or project target_url."
                )
        elif sidecar_origin is None or eff_origin != sidecar_origin:
            raise ValueError(
                "Refusing to bind [auth].storage_state_ref without an authorized target origin configured."
            )

    allowed_hosts: list[str] = [str(h) for h in (api_cfg.get("allowed_hosts") or []) if h]
    for cand in api_cfg.get("allowed_targets") or []:
        if cand and cand not in allowed_hosts:
            allowed_hosts.append(str(cand))

    return ExploreConfig(
        target_url=eff_url_str,
        max_steps=max_steps,
        max_wall_clock_seconds=max_wall_clock,
        max_files=max_files,
        focus=focus,
        allow_private_targets=allow_private,
        allow_loopback_targets=bool(api_cfg.get("allow_loopback_targets", False) or allow_loopback),
        allowed_hosts=allowed_hosts,
        storage_state_ref=storage_state_ref,
        sidecar=sidecar_cfg,
        output_dir=output_dir,
    )


@click.command(
    "explore",
    help="Run bounded exploratory Playwright agent in Docker and emit candidate drafts.",
)
@click.argument("path", type=str, required=False)
@click.option(
    "--target-url",
    type=str,
    default=None,
    help="Explicitly authorized HTTP(S) target URL (defaults to registered black-box or asta.toml target).",
)
@click.option(
    "--max-steps",
    type=click.IntRange(1, 30),
    default=10,
    show_default=True,
    help="Hard cap on exploratory browser steps.",
)
@click.option(
    "--max-wall-clock",
    type=click.IntRange(15, 600),
    default=120,
    show_default=True,
    help="Hard wall-clock budget in seconds.",
)
@click.option(
    "--max-files",
    type=click.IntRange(1, 10),
    default=3,
    show_default=True,
    help="Maximum candidate Playwright .spec.ts draft files to synthesize.",
)
@click.option(
    "--focus",
    type=str,
    default=None,
    help="Optional flow, route subpath, or UI label filter to prioritize.",
)
@click.option(
    "--output-dir",
    "-o",
    type=click.Path(path_type=Path),
    default=None,
    help="Optional directory for generated candidate Playwright drafts.",
)
@click.option("--sidecar/--no-sidecar", default=False, help="Start an isolated app sidecar container.")
@click.option("--start-cmd", type=str, default=None, help="Command to launch app sidecar.")
@click.option("--health-url", type=str, default=None, help="Health endpoint for sidecar readiness.")
@click.option(
    "--sidecar-port",
    type=int,
    default=8000,
    show_default=True,
    help="Container TCP port exposed by sidecar service.",
)
@click.option(
    "--allow-loopback",
    is_flag=True,
    default=False,
    help="Explicitly allow loopback targets (localhost/127.0.0.1/::1) via host gateway.",
)
@click.option(
    "--ai/--no-ai",
    "ai_enabled",
    default=None,
    help="Enable or disable AI guidance & Playwright draft synthesis.",
)
@click.option("--model", "model_override", type=str, default=None, help="Override configured AI model.")
@click.option(
    "--yes",
    "confirm_remote_ai",
    is_flag=True,
    default=False,
    help="Confirm remote AI payload preview non-interactively.",
)
@click.option("--json", "json_mode", is_flag=True, help="Output structured JSON.")
def sta_explore(
    path: str | None,
    target_url: str | None,
    max_steps: int = 10,
    max_wall_clock: int = 120,
    max_files: int = 3,
    focus: str | None = None,
    output_dir: Path | None = None,
    sidecar: bool = False,
    start_cmd: str | None = None,
    health_url: str | None = None,
    sidecar_port: int = 8000,
    allow_loopback: bool = False,
    ai_enabled: bool | None = None,
    model_override: str | None = None,
    confirm_remote_ai: bool = False,
    json_mode: bool = False,
) -> None:
    """Execute bounded exploratory Playwright session in DockerSandbox."""
    workspace_path = resolve_workspace_path()
    project, resolved_path = resolve_project_for_cli(
        path, workspace_path, json_mode=json_mode, command="explore"
    )
    ensure_project_mutable(project, command="explore", action="run exploratory browser session")

    try:
        config = build_explore_config(
            project=project,
            resolved_path=Path(resolved_path),
            target_url=target_url,
            max_steps=max_steps,
            max_wall_clock=max_wall_clock,
            max_files=max_files,
            focus=focus,
            output_dir=output_dir,
            sidecar=sidecar,
            start_cmd=start_cmd,
            health_url=health_url,
            sidecar_port=sidecar_port,
            allow_loopback=allow_loopback,
        )
    except (ValueError, ProjectConfigurationError) as exc:
        raise AstaCliError(
            str(exc),
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="invalid_usage",
            error_code="invalid_explore_target",
            command="explore",
        ) from exc

    llm_client, effective_ai, confirm_remote_cb = cmd_common.maybe_init_llm_client_with_consent(
        workspace_path,
        Path(resolved_path),
        ai_enabled=ai_enabled,
        json_mode=json_mode,
        purpose="exploratory browser testing",
        model_override=model_override,
        confirm_remote_ai=confirm_remote_ai,
    )

    report = ExploratoryBrowserAgent(workspace_path).explore(
        project=project,
        config=config,
        llm_client=llm_client,
        ai_enabled=effective_ai,
        confirm_remote_cb=confirm_remote_cb,
    )
    payload = report.model_dump(mode="json")

    if report.outcome == ExploreOutcome.DOCKER_UNAVAILABLE:
        raise AstaCliError(
            report.message or "Docker Playwright worker unavailable.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="blocked",
            error_code="docker_unavailable",
            data=payload,
            command="explore",
        )
    if report.outcome == ExploreOutcome.BLOCKED:
        raise AstaCliError(
            report.message or "Exploratory run blocked.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="blocked",
            error_code="explore_blocked",
            data=payload,
            command="explore",
        )

    exit_code = EXIT_SUCCESS if report.outcome == ExploreOutcome.COMPLETED else EXIT_FAILED
    if not json_mode:
        click.echo(
            f"Exploration Result ({report.outcome.value}, verdict={report.verdict}): {report.message}"
        )
        click.echo(
            f"Target: {report.target_url} | Steps: {report.steps_executed}/{report.max_steps} | "
            f"Visited routes: {len(report.visited_urls)} | Findings: {len(report.findings)}"
        )
        if report.findings:
            for finding in report.findings[:8]:
                click.echo(
                    f"  - [{finding.severity}] {finding.category} @ {finding.url}: {finding.detail}"
                )
        if report.trace_file:
            click.echo(f"Trace: {report.trace_file}")
        if report.draft_dir:
            click.echo(f"Candidate drafts ({len(report.draft_files)}): {report.draft_dir}")
            click.echo(
                f"Next: asta plan \"{resolved_path}\" --include-drafts \"{report.draft_dir}\"  ->  "
                f"asta approve \"{resolved_path}\" --include-drafts \"{report.draft_dir}\" --confirm-all"
            )

    finish_command(
        json_mode=json_mode,
        command="explore",
        status=report.outcome.value,
        exit_code=exit_code,
        data=payload,
    )
