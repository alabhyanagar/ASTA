"""CLI handler for `asta approve`."""

from __future__ import annotations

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
@click.option("--json", "json_mode", is_flag=True, help="Output structured JSON.")
def sta_approve(
    path: str | None,
    confirm_all: bool,
    show_plan: bool,
    exclude_checks: tuple[str, ...],
    plan_selector: str | None,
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
        non_interactive=json_mode,
        quiet=json_mode,
        plan_selector=plan_selector,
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
