"""ASTA fix command: opt-in branch-isolated source patching with Docker regression gate (ASTA-307, ASTA-308)."""

from __future__ import annotations

from pathlib import Path

import click

from asta.ai.fixer import FixOutcome, SourceFixConfig, SourceFixEngine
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
from asta.models import resolve_workspace_path


@click.command(
    "fix",
    help="Draft and Docker-verify a minimal APP_BUG patch on an isolated branch copy (opt-in).",
)
@click.argument("path", type=str, required=False)
@click.option(
    "--allow-source-fix",
    is_flag=True,
    default=False,
    help="Explicitly enable opt-in branch-isolated source patching (disabled by default).",
)
@click.option(
    "--run-id",
    type=str,
    default=None,
    help="Saved run ID or run name containing the confirmed APP_BUG finding.",
)
@click.option(
    "--bug-id",
    type=str,
    default=None,
    help="Specific BugCard ID or cluster ID to target.",
)
@click.option(
    "--selector",
    "selectors",
    multiple=True,
    help="Impacted pytest selector(s) to verify inside DockerSandbox (repeatable).",
)
@click.option(
    "--export",
    "export_path",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Export verified unified diff patch file (blocked unless Docker regression gate passes).",
)
@click.option(
    "--max-wall-clock",
    type=click.IntRange(15, 600),
    default=180,
    show_default=True,
    help="Hard Docker regression check wall-clock budget in seconds.",
)
@click.option("--model", "model_override", type=str, default=None, help="Override configured AI model.")
@click.option(
    "--ai/--no-ai",
    "ai_enabled",
    default=None,
    help="Enable or disable AI patch synthesis (default: auto when .asta/ai.toml is enabled).",
)
@click.option(
    "--yes",
    "confirm_remote_ai",
    is_flag=True,
    default=False,
    help="Confirm remote AI payload preview non-interactively.",
)
@click.option("--json", "json_mode", is_flag=True, help="Output structured JSON.")
def sta_fix(
    path: str | None,
    allow_source_fix: bool = False,
    run_id: str | None = None,
    bug_id: str | None = None,
    selectors: tuple[str, ...] = (),
    export_path: Path | None = None,
    max_wall_clock: int = 180,
    model_override: str | None = None,
    ai_enabled: bool | None = None,
    confirm_remote_ai: bool = False,
    json_mode: bool = False,
) -> None:
    """Draft minimal APP_BUG patch on an isolated branch copy and gate export on Docker proof."""
    workspace_path = resolve_workspace_path()
    project, resolved_path = resolve_project_for_cli(
        path, workspace_path, json_mode=json_mode, command="fix"
    )
    ensure_project_mutable(project, command="fix", action="generate source fix")
    if not allow_source_fix:
        raise AstaCliError(
            "Source fix mode is disabled by default (ASTA-307). "
            "Pass --allow-source-fix to explicitly opt in to branch-isolated source patching.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status=FixOutcome.OPT_IN_REQUIRED.value,
            error_code="opt_in_required",
            data={"project_id": project.id, "export_allowed": False},
            command="fix",
        )

    llm_client, effective_ai, confirm_remote_cb = cmd_common.maybe_init_llm_client_with_consent(
        workspace_path,
        Path(resolved_path),
        ai_enabled=ai_enabled,
        json_mode=json_mode,
        confirm_remote_ai=confirm_remote_ai,
        purpose="branch-isolated source patching",
        model_override=model_override,
    )

    config = SourceFixConfig(
        allow_source_fix=True,
        run_id=run_id,
        bug_id=bug_id,
        selectors=list(selectors),
        export_path=export_path,
        max_wall_clock_seconds=max_wall_clock,
    )
    manifest = SourceFixEngine(workspace_path).propose_and_verify_fix(
        project=project,
        config=config,
        llm_client=llm_client,
        ai_enabled=effective_ai,
        confirm_remote_cb=confirm_remote_cb,
    )
    data = manifest.model_dump(mode="json")

    if manifest.outcome == FixOutcome.VERIFIED_READY:
        exit_code = EXIT_SUCCESS
        err_msg = None
        err_code = None
    elif manifest.outcome == FixOutcome.REGRESSION_FAILED:
        exit_code = EXIT_FAILED
        err_msg = manifest.message
        err_code = manifest.outcome.value
    else:
        exit_code = EXIT_BLOCKED_OR_INVALID
        err_msg = manifest.message
        err_code = manifest.outcome.value

    if not json_mode:
        click.echo(f"Fix ID: {manifest.fix_id}")
        click.echo(f"Outcome: {manifest.outcome.value}")
        click.echo(f"Primary checkout unchanged: {manifest.source_unchanged}")
        if manifest.branch_name:
            click.echo(f"Isolated branch: {manifest.branch_name}")
        if manifest.modified_files:
            click.echo(f"Modified files: {', '.join(manifest.modified_files)}")
        if manifest.patch_file:
            click.echo(f"Patch diff: {manifest.patch_file}")
        if manifest.unified_diff:
            click.echo("--- Unified Diff ---")
            click.echo(manifest.unified_diff.rstrip())
        click.echo(
            f"Regression gate: original_failing_passed={manifest.original_failing_passed}, "
            f"regression_passed={manifest.regression_passed}, export_allowed={manifest.export_allowed}"
        )
        if manifest.exported_to:
            click.echo(f"Exported patch: {manifest.exported_to}")
        if manifest.message:
            click.echo(manifest.message)

    finish_command(
        json_mode=json_mode,
        command="fix",
        status=manifest.outcome.value,
        exit_code=exit_code,
        data=data,
        error_message=err_msg if json_mode else None,
        error_code=err_code,
    )
