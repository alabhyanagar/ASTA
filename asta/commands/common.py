"""Shared CLI exit codes, JSON response helpers, and Click group error handling."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import click

CLI_JSON_SCHEMA_VERSION = "1.0.0"

EXIT_SUCCESS = 0
EXIT_FAILED = 1
EXIT_BLOCKED_OR_INVALID = 2
EXIT_CANCELLED = 3
EXIT_INTERNAL_ERROR = 4

KNOWN_TOP_LEVEL_COMMANDS = frozenset(
    {
        "project",
        "inspect",
        "plan",
        "approve",
        "run",
        "status",
        "cancel",
        "rerun",
        "report",
        "test",
        "init",
        "suggest",
        "draft",
        "explore",
        "fix",
        "heal",
        "diff",
        "ai",
        "baseline",
        "mcp",
        "publish",
        "serve",
        "ui",
        "understand",
        "usecases",
        "cases",
        "codegen",
        "defects",
        "retest",
        "mocks",
    }
)
KNOWN_PROJECT_SUBCOMMANDS = frozenset({"add", "list", "update", "archive", "delete"})
KNOWN_BASELINE_SUBCOMMANDS = frozenset({"list", "approve", "delete"})


class AstaCliError(click.ClickException):
    """Domain or usage CLI error with explicit exit code and structured JSON payload."""

    def __init__(
        self,
        message: str,
        *,
        exit_code: int = EXIT_BLOCKED_OR_INVALID,
        status: str = "error",
        error_code: str | None = None,
        data: dict[str, Any] | None = None,
        command: str | None = None,
    ) -> None:
        super().__init__(message)
        self.exit_code = int(exit_code)
        self.status = status
        self.error_code = error_code or status
        self.data = dict(data) if data is not None else {}
        self.command = command


def build_json_response(
    *,
    command: str,
    status: str,
    exit_code: int,
    data: dict[str, Any] | None = None,
    error_message: str | None = None,
    error_code: str | None = None,
) -> dict[str, Any]:
    """Build the canonical CLI JSON envelope."""
    error_obj: dict[str, Any] | None = None
    if error_message is not None:
        error_obj = {
            "code": error_code or status,
            "message": error_message,
        }
    return {
        "schema_version": CLI_JSON_SCHEMA_VERSION,
        "command": command,
        "status": status,
        "exit_code": int(exit_code),
        "data": data if data is not None else {},
        "error": error_obj,
    }


def emit_json_response(
    *,
    command: str,
    status: str,
    exit_code: int,
    data: dict[str, Any] | None = None,
    error_message: str | None = None,
    error_code: str | None = None,
) -> None:
    """Emit exactly one valid JSON object to stdout."""
    payload = build_json_response(
        command=command,
        status=status,
        exit_code=exit_code,
        data=data,
        error_message=error_message,
        error_code=error_code,
    )
    click.echo(json.dumps(payload, ensure_ascii=False, sort_keys=True))


def finish_command(
    *,
    json_mode: bool,
    command: str,
    status: str,
    exit_code: int,
    data: dict[str, Any] | None = None,
    error_message: str | None = None,
    error_code: str | None = None,
) -> None:
    """Emit JSON output if requested and exit Click with the exact status code."""
    if json_mode:
        emit_json_response(
            command=command,
            status=status,
            exit_code=exit_code,
            data=data,
            error_message=error_message,
            error_code=error_code,
        )
    elif error_message and exit_code != EXIT_SUCCESS:
        click.echo(error_message)

    raise SystemExit(int(exit_code))


def resolve_project_for_cli(
    path: str | None,
    workspace_path: Path,
    *,
    json_mode: bool,
    command: str,
) -> tuple[Any, str]:
    """Resolve source path (never prompting in --json mode) and load a registered project."""
    from asta.models import Project

    if path is None:
        if json_mode:
            raise AstaCliError(
                "Project path is required when --json is enabled.",
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="invalid_usage",
                error_code="missing_argument",
                command=command,
            )
        path = click.prompt("Project path", type=str)

    # Use the original path for project loading (not resolved)
    # Project.load() will handle path resolution internally
    project = Project.load(path, workspace_path)
    if project is None:
        project = Project.load(str(path), workspace_path)
    if project is None:
        raise AstaCliError(
            "Project not found. Run 'asta project add' first.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="not_found",
            error_code="project_not_found",
            data={"project_path": path},
            command=command,
        )
    return project, str(Path(project.source_path).resolve())


def ensure_project_mutable(project: Any, *, command: str, action: str) -> None:
    """Fail closed with exit code 2 when attempting write/execution actions on an archived project."""
    if getattr(project, "status", "active") == "archived":
        raise AstaCliError(
            f"Project '{project.name}' is archived and read-only; cannot {action}. "
            "Run 'asta project update --status active' to reactivate it.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="blocked",
            error_code="project_archived",
            data={
                "project_id": project.id,
                "project_name": project.name,
                "project_status": "archived",
            },
            command=command,
        )


def prepare_run_scope(
    project: Any,
    resolved_path: str,
    types: tuple[str, ...] | list[str],
    *,
    command: str,
    default_scope_types: list[str] | None = None,
) -> list[str]:
    """Validate project configuration consistency and requested run scope types."""
    import hashlib

    from asta.configuration import ProjectConfigurationError, load_project_configuration
    from asta.scope import normalize_scope_types

    try:
        config_data = load_project_configuration(Path(resolved_path))
    except ProjectConfigurationError as exc:
        raise AstaCliError(
            str(exc),
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="invalid_config",
            error_code="invalid_config",
            command=command,
        ) from exc

    # Compute config digest for stale config detection
    config_digest = hashlib.sha256(
        json.dumps(config_data, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest() if config_data else None

    if config_data:
        configured_timeout = config_data.get("execution", {}).get("timeout_seconds")
        if configured_timeout and configured_timeout != project.config.timeout_seconds:
            raise AstaCliError(
                "Project configuration changed since the plan was created. "
                "Regenerate with 'asta plan' and re-approve.",
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="stale_plan",
                error_code="config_changed",
                command=command,
            )

        # Check if config digest matches plan provenance (if plan exists)
        from asta.models import resolve_workspace_path

        plan = project.get_current_plan(resolve_workspace_path())
        if plan is not None and plan.provenance is not None:
            stored_digest = (
                plan.provenance.get("config_digest")
                if isinstance(plan.provenance, dict)
                else getattr(plan.provenance, "config_digest", None)
            )
            if stored_digest and stored_digest != config_digest:
                raise AstaCliError(
                    "Project configuration changed since the plan was created. "
                    "Regenerate with 'asta plan' and re-approve.",
                    exit_code=EXIT_BLOCKED_OR_INVALID,
                    status="stale_plan",
                    error_code="config_changed",
                    command=command,
                )

    try:
        fallback_types = (
            list(default_scope_types)
            if default_scope_types is not None
            else list(project.scope.types)
        )
        selected_types = normalize_scope_types(list(types)) if types else fallback_types
    except ValueError as exc:
        raise AstaCliError(
            str(exc),
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="invalid_usage",
            error_code="invalid_types",
            command=command,
        ) from exc

    if not selected_types:
        raise AstaCliError(
            "No test scope is selected. Run 'asta plan <path> --types unit,integration' first.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="invalid_usage",
            error_code="missing_scope",
            command=command,
        )
    return selected_types


def resolve_changed_since(
    source_path: Path,
    changed_since: str | None,
    *,
    command: str,
) -> tuple[Any, Any]:
    """Resolve --changed-since into (ChangedMapping, ChangedFilesResult).

    Returns (None, None) when no scoping was requested. Invalid refs and
    non-repository roots are usage errors (exit 2), never silent full runs.
    """
    if not changed_since:
        return None, None
    from asta.inspection import inspect_git_diff, map_changed_files_to_tests

    try:
        result = inspect_git_diff(Path(source_path), changed_since)
        mapping = map_changed_files_to_tests(Path(source_path), result)
    except ValueError as exc:
        raise AstaCliError(
            str(exc),
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="invalid_usage",
            error_code="invalid_changed_since",
            command=command,
        ) from exc
    return mapping, result


def run_summary_outcome(summary: Any) -> tuple[str, int, str | None, str | None]:
    """Map RunExecutionSummary to canonical CLI (status, exit_code, error_message, error_code)."""
    status = str(summary.status)
    exit_code = int(summary.exit_code)
    if exit_code == 2:
        reason = (
            summary.partial_reason
            or f"Run ended with status '{status}' and verdict '{summary.verdict}'."
        )
        return status, exit_code, reason, status
    return status, exit_code, None, None


def _infer_command_name(raw_args: list[str]) -> str:
    """Infer canonical command name from raw argv for Click-level usage/internal errors."""
    tokens = [arg for arg in raw_args if not arg.startswith("-")]
    if not tokens:
        return "cli"
    first = tokens[0]
    if first == "project" and len(tokens) >= 2 and tokens[1] in KNOWN_PROJECT_SUBCOMMANDS:
        return f"project.{tokens[1]}"
    if first == "baseline" and len(tokens) >= 2 and tokens[1] in KNOWN_BASELINE_SUBCOMMANDS:
        return f"baseline.{tokens[1]}"
    if first == "mcp" and len(tokens) >= 2:
        return f"mcp.{tokens[1]}"
    if first == "ai" and len(tokens) >= 2 and tokens[1] in {"setup", "status", "disable"}:
        return f"ai.{tokens[1]}"
    if first in KNOWN_TOP_LEVEL_COMMANDS:
        return first
    return "cli"


class AstaGroup(click.Group):
    """Click group enforcing ASTA's exit-code contract (0/1/2/3/4) and --json error envelopes."""

    def main(
        self,
        args: Any = None,
        prog_name: str | None = None,
        complete_var: str | None = None,
        standalone_mode: bool = True,
        **extra: Any,
    ) -> Any:
        raw_args = list(sys.argv[1:] if args is None else args)
        wants_json = "--json" in raw_args and "--help" not in raw_args and "-h" not in raw_args
        cmd_name = _infer_command_name(raw_args)

        try:
            rv = super().main(
                args=raw_args,
                prog_name=prog_name,
                complete_var=complete_var,
                standalone_mode=False,
                **extra,
            )
            if standalone_mode:
                exit_val = rv if isinstance(rv, int) else EXIT_SUCCESS
                sys.exit(exit_val)
            return rv
        except click.exceptions.Exit as exc:
            if standalone_mode:
                sys.exit(int(exc.exit_code))
            raise
        except click.UsageError as exc:
            if wants_json:
                emit_json_response(
                    command=cmd_name,
                    status="invalid_usage",
                    exit_code=EXIT_BLOCKED_OR_INVALID,
                    data={},
                    error_message=exc.format_message(),
                    error_code="invalid_usage",
                )
            else:
                exc.show()
            if standalone_mode:
                sys.exit(EXIT_BLOCKED_OR_INVALID)
            raise
        except AstaCliError as exc:
            if wants_json:
                emit_json_response(
                    command=exc.command or cmd_name,
                    status=exc.status,
                    exit_code=exc.exit_code,
                    data=exc.data,
                    error_message=exc.format_message(),
                    error_code=exc.error_code,
                )
            else:
                click.echo(f"Error: {exc.format_message()}", err=True)
            if standalone_mode:
                sys.exit(exc.exit_code)
            raise
        except click.ClickException as exc:
            if wants_json:
                emit_json_response(
                    command=cmd_name,
                    status="invalid_usage",
                    exit_code=EXIT_BLOCKED_OR_INVALID,
                    data={},
                    error_message=exc.format_message(),
                    error_code="cli_error",
                )
            else:
                exc.show()
            if standalone_mode:
                sys.exit(EXIT_BLOCKED_OR_INVALID)
            raise
        except click.Abort:
            if wants_json:
                emit_json_response(
                    command=cmd_name,
                    status="aborted",
                    exit_code=EXIT_CANCELLED,
                    data={},
                    error_message="Operation aborted.",
                    error_code="aborted",
                )
            else:
                click.echo("Aborted!", err=True)
            if standalone_mode:
                sys.exit(EXIT_CANCELLED)
            raise
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else EXIT_BLOCKED_OR_INVALID
            if standalone_mode:
                sys.exit(code)
            raise
        except Exception as exc:
            msg = f"{type(exc).__name__}: {exc}"
            if wants_json:
                emit_json_response(
                    command=cmd_name,
                    status="internal_error",
                    exit_code=EXIT_INTERNAL_ERROR,
                    data={},
                    error_message=msg,
                    error_code="internal_error",
                )
            else:
                click.echo(f"Internal error: {msg}", err=True)
            if standalone_mode:
                sys.exit(EXIT_INTERNAL_ERROR)
            raise


def _deny_remote_preview(_preview: Any) -> bool:
    return False


def maybe_init_llm_client_with_consent(
    workspace_path: Path,
    project_path: Path | None = None,
    *,
    ai_enabled: bool | None = None,
    json_mode: bool = False,
    purpose: str = "AI enhancement",
    model_override: str | None = None,
    confirm_remote_ai: bool = False,
) -> tuple[Any | None, bool, Callable[[Any], bool]]:
    """Initialize LLMClient and return ``(llm_client, effective_ai, confirm_remote_cb)``.

    ``ai_enabled`` semantics:
    - ``False`` (``--no-ai``): disabled immediately with no warning.
    - ``None`` (auto mode): enabled silently if merged ``.asta/ai.toml`` or ``asta.toml`` has
      ``[ai].enabled = true``; otherwise silently returns ``(None, False, _deny_remote_preview)``.
    - ``True`` (explicit ``--ai``): warns if ``[ai].enabled`` is not true.
    """
    if ai_enabled is False:
        return None, False, _deny_remote_preview

    from asta.configuration import ProjectConfigurationError, load_effective_ai_dict

    try:
        effective_ai_config = load_effective_ai_dict(
            Path(workspace_path),
            Path(project_path) if project_path is not None else None,
            model_override=model_override,
        )
    except ProjectConfigurationError as exc:
        if not json_mode:
            click.echo(f"Warning: Failed to load asta.toml for {purpose}: {exc}. Skipping AI.")
        return None, False, _deny_remote_preview
    except Exception as exc:
        if not json_mode:
            click.echo(f"Warning: Failed to load AI config for {purpose}: {exc}. Skipping AI.")
        return None, False, _deny_remote_preview

    config_enabled = bool(effective_ai_config.get("enabled", False))
    if not config_enabled:
        if ai_enabled is True and not json_mode:
            click.echo(
                f"Warning: --ai flag used but [ai].enabled is not set to true in asta.toml or .asta/ai.toml. Skipping {purpose}."
            )
        return None, False, _deny_remote_preview

    def confirm_remote_cb(preview: Any) -> bool:
        if confirm_remote_ai:
            return True
        if json_mode or not sys.stdin.isatty():
            return False
        click.echo("--- Remote AI Payload Preview ---")
        click.echo(f"  Provider: {getattr(preview, 'provider', 'unknown')}")
        click.echo(f"  Model: {getattr(preview, 'model', 'unknown')}")
        click.echo(f"  Endpoint: {getattr(preview, 'endpoint', 'unknown')}")
        click.echo(f"  Estimated tokens: {getattr(preview, 'estimated_tokens', 0)}")
        findings = getattr(preview, "redaction_findings", []) or []
        click.echo(f"  Redacted secrets: {len(findings)}")
        excerpt = str(getattr(preview, "redacted_prompt_excerpt", ""))[:400]
        if excerpt:
            click.echo(f"  Excerpt: {excerpt}")
        return bool(click.confirm("Send redacted payload to remote AI API?", default=False))

    try:
        from asta.ai.provider import AIConfig, LLMClient
        from asta.audit import AuditFacade

        ai_config_obj = AIConfig.from_project_config({"ai": effective_ai_config})
        if not ai_config_obj.enabled:
            if not json_mode:
                click.echo(
                    f"Warning: [ai].enabled is true but LLMClient could not be initialized. Skipping {purpose}."
                )
            return None, False, _deny_remote_preview
        db_path = Path(workspace_path) / ".asta" / "asta.db"
        audit = AuditFacade(db_path)
        return (
            LLMClient(
                config=ai_config_obj,
                db_path=db_path,
                audit=audit,
            ),
            True,
            confirm_remote_cb,
        )
    except Exception as exc:
        if not json_mode:
            click.echo(f"Warning: Failed to initialize LLMClient: {exc}. Skipping {purpose}.")
        return None, False, _deny_remote_preview


def maybe_init_llm_client(
    workspace_path: Path,
    project_path: Path,
    *,
    ai_enabled: bool | None = None,
    json_mode: bool = False,
    purpose: str = "AI enhancement",
    model_override: str | None = None,
) -> tuple[Any | None, bool]:
    """Backwards-compatible 2-tuple wrapper returning ``(llm_client, effective_ai)``."""
    client, effective_ai, _cb = maybe_init_llm_client_with_consent(
        workspace_path,
        project_path,
        ai_enabled=ai_enabled,
        json_mode=json_mode,
        purpose=purpose,
        model_override=model_override,
    )
    return client, effective_ai
