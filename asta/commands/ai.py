"""CLI commands for workspace-scoped AI configuration (`asta ai setup|status|disable`)."""

from __future__ import annotations

import json
import os
import re
import tomllib
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import click

from asta.commands.common import (
    EXIT_BLOCKED_OR_INVALID,
    EXIT_SUCCESS,
    AstaCliError,
    AstaGroup,
    finish_command,
)
from asta.configuration import load_effective_ai_dict, workspace_ai_config_path
from asta.models import resolve_workspace_path

_ENV_VAR_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
_VALID_PROVIDERS = ("openai", "ollama", "anthropic", "gemini")


def _validate_endpoint_url(endpoint: str) -> str:
    cleaned = endpoint.strip()
    parsed = urlsplit(cleaned)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise AstaCliError(
            f"Invalid AI endpoint URL '{endpoint}'. Expected http:// or https:// URL without embedded credentials.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="invalid_usage",
            error_code="invalid_endpoint",
            command="ai.setup",
        )
    return cleaned


def _validate_env_var_name(api_key_env: str) -> str:
    cleaned = api_key_env.strip()
    if cleaned.startswith("env:"):
        cleaned = cleaned[4:].strip()
    if not _ENV_VAR_NAME_RE.match(cleaned) or cleaned.startswith(("sk-", "AIza")):
        raise AstaCliError(
            "--api-key-env must be an environment variable NAME (for example ASTA_AI_API_KEY), "
            "never a literal secret value.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="invalid_usage",
            error_code="invalid_api_key_env",
            command="ai.setup",
        )
    return cleaned


def _format_ai_toml(ai_section: dict[str, Any]) -> str:
    ordered_keys = [
        "enabled",
        "provider",
        "endpoint",
        "model",
        "vision_model",
        "credential_ref",
        "allow_remote",
        "require_preview_confirmation",
        "timeout_seconds",
        "max_tokens_per_run",
    ]
    lines = ["# Managed by `asta ai setup` — secret values are never stored here.", "[ai]"]
    seen: set[str] = set()
    for key in [*ordered_keys, *sorted(ai_section.keys())]:
        if key in seen or key not in ai_section:
            continue
        val = ai_section[key]
        if val is None or isinstance(val, dict):
            continue
        seen.add(key)
        if isinstance(val, bool):
            lines.append(f"{key} = {'true' if val else 'false'}")
        elif isinstance(val, int | float):
            lines.append(f"{key} = {val}")
        elif isinstance(val, str):
            lines.append(f"{key} = {json.dumps(val)}")
    routing = ai_section.get("task_routing")
    if isinstance(routing, dict) and routing:
        lines.append("")
        lines.append("[ai.task_routing]")
        for task_key in sorted(routing.keys()):
            task_val = routing[task_key]
            if isinstance(task_val, str):
                lines.append(f"{task_key} = {json.dumps(task_val)}")
    rendered = "\n".join(lines) + "\n"
    # Validate round-trip TOML syntax before touching disk.
    tomllib.loads(rendered)
    return rendered


def _write_workspace_ai_toml(ai_toml_path: Path, ai_section: dict[str, Any]) -> None:
    content = _format_ai_toml(ai_section)
    ai_toml_path.parent.mkdir(parents=True, exist_ok=True)
    ai_toml_path.write_text(content, encoding="utf-8")


def _credential_env_present(credential_ref: str | None) -> bool | None:
    if not isinstance(credential_ref, str) or not credential_ref.startswith("env:"):
        return None
    env_name = credential_ref[4:].strip()
    if not env_name:
        return False
    return bool(os.environ.get(env_name))


@click.group(cls=AstaGroup, name="ai", help="Configure and inspect ASTA's single-API AI integration")
def sta_ai() -> None:
    """Manage workspace `.asta/ai.toml` AI provider settings."""


@sta_ai.command("setup", help="Configure workspace .asta/ai.toml for zero-flag AI workflows")
@click.option("--endpoint", type=str, default=None, help="OpenAI-compatible or provider endpoint URL")
@click.option("--model", type=str, default=None, help="Default model identifier")
@click.option(
    "--provider",
    type=click.Choice(list(_VALID_PROVIDERS), case_sensitive=False),
    default="openai",
    show_default=True,
    help="AI provider wire format",
)
@click.option(
    "--api-key-env",
    type=str,
    default="ASTA_AI_API_KEY",
    show_default=True,
    help="Environment variable name holding the API key (never pass the key itself)",
)
@click.option("--yes", "-y", is_flag=True, help="Skip confirmation prompt")
@click.option(
    "--allow-remote",
    is_flag=True,
    default=False,
    help="Explicitly authorize sending bounded redacted context to a remote AI endpoint",
)
@click.option(
    "--no-preview-confirm",
    is_flag=True,
    default=False,
    help="Disable per-run payload preview prompts (opt-in; default keeps confirmation enabled)",
)
@click.option(
    "--keep-routing",
    is_flag=True,
    default=False,
    help="Preserve existing [ai.task_routing] entries when updating provider/model",
)
@click.option("--verify", is_flag=True, help="Send a minimal ping request to verify connectivity")
@click.option(
    "--workspace",
    type=click.Path(path_type=Path),
    default=None,
    help="Workspace path holding .asta/ai.toml (default: current directory)",
)
@click.option("--json", "json_mode", is_flag=True, help="Emit structured JSON output")
def ai_setup(
    endpoint: str | None,
    model: str | None,
    provider: str,
    api_key_env: str,
    yes: bool,
    allow_remote: bool,
    no_preview_confirm: bool,
    keep_routing: bool,
    verify: bool,
    workspace: Path | None,
    json_mode: bool,
) -> None:
    """Write ``<workspace>/.asta/ai.toml`` without storing any raw secret value."""
    workspace_path = Path(workspace).resolve() if workspace else resolve_workspace_path()
    if endpoint is None:
        if json_mode:
            raise AstaCliError(
                "--endpoint is required when --json is enabled.",
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="invalid_usage",
                error_code="missing_argument",
                command="ai.setup",
            )
        endpoint = click.prompt("AI endpoint URL", type=str)
    if model is None:
        if json_mode:
            raise AstaCliError(
                "--model is required when --json is enabled.",
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="invalid_usage",
                error_code="missing_argument",
                command="ai.setup",
            )
        model = click.prompt("AI model name", type=str)

    clean_endpoint = _validate_endpoint_url(endpoint)
    clean_model = model.strip()
    if not clean_model:
        raise AstaCliError(
            "--model must not be empty.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="invalid_usage",
            error_code="invalid_model",
            command="ai.setup",
        )
    env_var_name = _validate_env_var_name(api_key_env)
    credential_ref = f"env:{env_var_name}"
    normalized_provider = provider.lower()
    endpoint_host = (urlsplit(clean_endpoint).hostname or "").lower()
    is_loopback_ollama = normalized_provider == "ollama" and endpoint_host in {
        "localhost",
        "127.0.0.1",
        "::1",
    }

    if is_loopback_ollama:
        effective_allow_remote = False
        effective_require_preview = True
    else:
        if not allow_remote:
            if json_mode or yes:
                raise AstaCliError(
                    f"Remote provider '{normalized_provider}' ({clean_endpoint}) requires explicit "
                    "--allow-remote consent.",
                    exit_code=EXIT_BLOCKED_OR_INVALID,
                    status="remote_consent_required",
                    error_code="remote_consent_required",
                    command="ai.setup",
                )
            click.confirm(
                f"Allow sending bounded redacted project context to remote endpoint {clean_endpoint}?",
                abort=True,
            )
            effective_allow_remote = True
        else:
            effective_allow_remote = True
        effective_require_preview = not no_preview_confirm

    if not yes and not json_mode:
        click.confirm(
            f"Write AI config (provider={normalized_provider}, endpoint={clean_endpoint}, "
            f"model={clean_model}, credential_ref={credential_ref}) to {workspace_ai_config_path(workspace_path)}?",
            abort=True,
        )

    existing = load_effective_ai_dict(workspace_path)
    if not keep_routing:
        existing = {k: v for k, v in existing.items() if k != "task_routing"}
    ai_section = {
        **existing,
        "enabled": True,
        "provider": normalized_provider,
        "endpoint": clean_endpoint,
        "model": clean_model,
        # Vision tasks must use a model the configured provider actually
        # serves; loopback Ollama keeps its local vision default (None).
        **({} if is_loopback_ollama else {"vision_model": clean_model}),
        "credential_ref": credential_ref,
        "allow_remote": effective_allow_remote,
        "require_preview_confirmation": effective_require_preview,
    }

    verified: bool | None = None
    verify_error: str | None = None
    if verify:
        from pydantic import BaseModel

        from asta.ai.provider import AIConfig, AITask, LLMClient

        class _PingPayload(BaseModel):
            ok: bool = True

        try:
            cfg = AIConfig.model_validate(ai_section)
            client = LLMClient(cfg)
            client.generate_structured(
                task=AITask.PLAN_RECOMMEND,
                system_prompt="Reply with JSON {\"ok\": true}.",
                user_prompt="Ping connectivity check.",
                response_model=_PingPayload,
            )
            verified = True
        except Exception as exc:
            verified = False
            verify_error = str(exc)

    ai_toml_path = workspace_ai_config_path(workspace_path)
    if verify and not verified:
        # Never leave a broken endpoint enabled after a failed verify.
        ai_section = {**ai_section, "enabled": False}
    _write_workspace_ai_toml(ai_toml_path, ai_section)

    data: dict[str, Any] = {
        "config_path": str(ai_toml_path),
        "enabled": bool(ai_section.get("enabled", True)),
        "provider": normalized_provider,
        "endpoint": clean_endpoint,
        "model": clean_model,
        "credential_ref": credential_ref,
        "env_var_present": _credential_env_present(credential_ref),
        "allow_remote": effective_allow_remote,
        "require_preview_confirmation": effective_require_preview,
        **({"verified": verified, "verify_error": verify_error} if verify else {}),
    }
    if verify and not verified:
        finish_command(
            json_mode=json_mode,
            command="ai.setup",
            status="ai_verify_failed",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            data=data,
            error_message=f"AI endpoint verification failed: {verify_error}. Config saved disabled at {ai_toml_path}.",
            error_code="ai_verify_failed",
        )

    if not json_mode:
        click.echo(f"AI configuration saved: {ai_toml_path}")
        click.echo(
            f"  provider={normalized_provider}, model={clean_model}, "
            f"endpoint={clean_endpoint}, credential_ref={credential_ref}"
        )
        if verify and verified:
            click.echo("  connectivity=verified")

    finish_command(
        json_mode=json_mode,
        command="ai.setup",
        status="ok",
        exit_code=EXIT_SUCCESS,
        data=data,
    )


@sta_ai.command("status", help="Show effective workspace AI configuration without exposing secrets")
@click.option("--path", type=str, default=None, help="Optional target project path for project overrides")
@click.option(
    "--workspace",
    type=click.Path(path_type=Path),
    default=None,
    help="Workspace path holding .asta/ai.toml (default: current directory)",
)
@click.option("--json", "json_mode", is_flag=True, help="Emit structured JSON output")
def ai_status(path: str | None, workspace: Path | None, json_mode: bool) -> None:
    """Display the merged AI configuration safely."""
    from asta.configuration import ProjectConfigurationError
    from asta.models import Project

    workspace_path = Path(workspace).resolve() if workspace else resolve_workspace_path()
    ai_toml_path = workspace_ai_config_path(workspace_path)
    project_path: Path | None = None
    if path:
        proj = Project.load(path, workspace_path)
        if proj is None and not Path(path).exists() and any(c in path for c in "/\\"):
            raise AstaCliError(
                f"Project path does not exist: {path}",
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="not_found",
                error_code="path_not_found",
                command="ai.status",
            )
        project_path = Path(proj.source_path).resolve() if proj is not None else Path(path).resolve()
    try:
        merged = load_effective_ai_dict(workspace_path, project_path)
    except ProjectConfigurationError as exc:
        raise AstaCliError(
            f"Invalid AI configuration: {exc}",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="invalid_config",
            error_code="invalid_ai_config",
            command="ai.status",
        ) from exc

    enabled = bool(merged.get("enabled", False))
    provider = merged.get("provider")
    endpoint = merged.get("endpoint")
    model = merged.get("model")
    vision_model = merged.get("vision_model")
    credential_ref = merged.get("credential_ref")
    env_present = _credential_env_present(credential_ref)

    data = {
        "config_path": str(ai_toml_path),
        "config_exists": ai_toml_path.is_file(),
        "enabled": enabled,
        "provider": provider,
        "endpoint": endpoint,
        "model": model,
        "vision_model": vision_model,
        "credential_ref": credential_ref,
        "env_var_present": env_present,
        "allow_remote": bool(merged.get("allow_remote", False)),
        "require_preview_confirmation": bool(merged.get("require_preview_confirmation", True)),
    }
    if not json_mode:
        click.echo(f"AI config path : {ai_toml_path} ({'present' if data['config_exists'] else 'not created'})")
        click.echo(f"AI enabled     : {'true' if enabled else 'false'}")
        if provider or model or endpoint:
            click.echo(f"Provider       : {provider or '(unset)'}")
            click.echo(f"Endpoint       : {endpoint or '(default)'}")
            click.echo(f"Model          : {model or '(unset)'}")
            click.echo(f"Vision model   : {vision_model or model or '(provider default)'}")
            click.echo(
                f"Credential Ref : {credential_ref or '(unset)'}"
                + (
                    f" ({'set' if env_present else 'not set in env'})"
                    if env_present is not None
                    else ""
                )
            )
            click.echo(f"Allow remote   : {'true' if data['allow_remote'] else 'false'}")

    finish_command(
        json_mode=json_mode,
        command="ai.status",
        status="ok",
        exit_code=EXIT_SUCCESS,
        data=data,
    )


@sta_ai.command("disable", help="Disable zero-flag AI workflows in workspace .asta/ai.toml")
@click.option(
    "--workspace",
    type=click.Path(path_type=Path),
    default=None,
    help="Workspace path holding .asta/ai.toml (default: current directory)",
)
@click.option("--json", "json_mode", is_flag=True, help="Emit structured JSON output")
def ai_disable(workspace: Path | None, json_mode: bool) -> None:
    """Set ``[ai].enabled = false`` in ``<workspace>/.asta/ai.toml``."""
    workspace_path = Path(workspace).resolve() if workspace else resolve_workspace_path()
    ai_toml_path = workspace_ai_config_path(workspace_path)
    existing: dict[str, Any] = {}
    if ai_toml_path.is_file():
        try:
            raw = tomllib.loads(ai_toml_path.read_text(encoding="utf-8-sig"))
            if isinstance(raw.get("ai"), dict):
                existing = dict(raw["ai"])
        except (OSError, tomllib.TOMLDecodeError):
            existing = {}

    if not ai_toml_path.is_file():
        data = {"config_path": str(ai_toml_path), "enabled": False, "config_exists": False}
        if not json_mode:
            click.echo("AI is not configured; nothing to disable.")
        finish_command(
            json_mode=json_mode,
            command="ai.disable",
            status="ok",
            exit_code=EXIT_SUCCESS,
            data=data,
        )
        return
    existing["enabled"] = False
    _write_workspace_ai_toml(ai_toml_path, existing)

    data = {
        "config_path": str(ai_toml_path),
        "enabled": False,
        "provider": existing.get("provider"),
        "endpoint": existing.get("endpoint"),
        "model": existing.get("model"),
        "credential_ref": existing.get("credential_ref"),
    }
    if not json_mode:
        click.echo(f"AI disabled in {ai_toml_path}")

    finish_command(
        json_mode=json_mode,
        command="ai.disable",
        status="ok",
        exit_code=EXIT_SUCCESS,
        data=data,
    )
