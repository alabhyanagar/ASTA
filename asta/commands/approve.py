"""CLI handler for `asta approve`."""

from __future__ import annotations

from pathlib import Path

import click

from asta.commands.common import finish_command
from asta.models import resolve_workspace_path
from asta.recommendation import approve_command


@click.command(
    "approve", help="Review and approve checks; high-risk checks await separate authorization"
)
@click.argument("path", type=str, required=False)
@click.option(
    "--confirm-all", is_flag=True, help="Approve all included checks without individual review"
)
@click.option("--show-plan", is_flag=True, help="Show plan without prompting for approval")
@click.option(
    "--exclude",
    "exclude_checks",
    multiple=True,
    help="Exclude a check ID or key from approval/execution (repeatable).",
)
@click.option(
    "--plan",
    "plan_selector",
    default=None,
    help="Target plan revision number or plan name (defaults to active selected plan).",
)
@click.option(
    "--include-drafts",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    default=None,
    help="Verify and bind approved test drafts directory matching the active plan.",
)
@click.option(
    "--approve-recommendation",
    "approve_recommendations",
    multiple=True,
    help="Promote a pending follow-up recommendation ID or capability ID into included checks (repeatable).",
)
@click.option(
    "--decline-recommendation",
    "decline_recommendations",
    multiple=True,
    help="Decline a pending follow-up recommendation ID or capability ID (repeatable).",
)
@click.option("--json", "json_mode", is_flag=True, help="Output structured JSON.")
def sta_approve(
    path: str | None,
    confirm_all: bool,
    show_plan: bool,
    exclude_checks: tuple[str, ...],
    plan_selector: str | None,
    include_drafts: Path | None,
    approve_recommendations: tuple[str, ...],
    decline_recommendations: tuple[str, ...],
    json_mode: bool,
) -> None:
    """Review and approve checks; high-risk checks await separate authorization."""
    workspace_path = resolve_workspace_path()
    result = approve_command(
        path=path,
        confirm_all=confirm_all,
        show_plan=show_plan,
        workspace_path=workspace_path,
        exclude_checks=list(exclude_checks),
        approve_recommendations=list(approve_recommendations),
        decline_recommendations=list(decline_recommendations),
        non_interactive=json_mode,
        quiet=json_mode,
        plan_selector=plan_selector,
        include_drafts=include_drafts,
    )
    if json_mode:
        finish_command(
            json_mode=True,
            command="approve",
            status=result["status"],
            exit_code=int(result["exit_code"]),
            data=result.get("data", {}),
            error_message=result.get("error"),
            error_code=result["status"] if result.get("error") else None,
        )
        return

    ctx = click.get_current_context(silent=True)
    if ctx is not None:
        ctx.exit(int(result["exit_code"]))
    raise SystemExit(int(result["exit_code"]))
