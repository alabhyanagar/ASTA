"""Unified CLI entry point for ASTA."""

import os
import sys

import click

from asta import __version__
from asta.commands import (
    project_add,
    project_archive,
    project_delete,
    project_list,
    project_update,
    sta_ai,
    sta_approve,
    sta_baseline,
    sta_cancel,
    sta_cases,
    sta_codegen,
    sta_defects,
    sta_diff,
    sta_doctor,
    sta_draft,
    sta_explore,
    sta_fix,
    sta_heal,
    sta_init,
    sta_inspect,
    sta_mcp,
    sta_mocks,
    sta_plan,
    sta_publish,
    sta_report,
    sta_rerun,
    sta_retest,
    sta_run,
    sta_serve,
    sta_status,
    sta_suggest,
    sta_test,
    sta_understand,
    sta_usecases,
)
from asta.commands.common import AstaGroup

CONTEXT_SETTINGS = {"help_option_names": ["--help", "-h"]}


def _should_launch_interactive_ui() -> bool:
    """Auto-launch TUI only on bare `asta` in a live interactive terminal."""
    if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("ASTA_NO_INTERACTIVE") == "1":
        return False
    try:
        return bool(sys.stdin.isatty() and sys.stdout.isatty())
    except Exception:
        return False


@click.group(cls=AstaGroup, invoke_without_command=True, context_settings=CONTEXT_SETTINGS)
@click.version_option(__version__, "--version", "-V", prog_name="asta")
@click.pass_context
def cli(ctx: click.Context) -> None:
    """ASTA - Autonomous Software Testing Platform."""
    if ctx.invoked_subcommand is None:
        if _should_launch_interactive_ui():
            from asta.ui import launch_interactive_shell

            ctx.exit(launch_interactive_shell())
        click.echo(ctx.get_help())


@cli.command("ui", help="Launch interactive ASTA terminal UI shell")
@click.argument("project_path", required=False, type=str)
def sta_ui(project_path: str | None = None) -> None:
    """Launch the Antigravity / Claude Code-style interactive ASTA terminal UI."""
    from asta.ui import launch_interactive_shell

    raise SystemExit(launch_interactive_shell(initial_project=project_path))


@cli.group(cls=AstaGroup, name="project", help="Manage ASTA projects")
def project_group() -> None:
    """Project management commands."""


project_group.add_command(project_add)
project_group.add_command(project_list)
project_group.add_command(project_update)
project_group.add_command(project_archive)
project_group.add_command(project_delete)

cli.add_command(sta_test)
cli.add_command(sta_init)
cli.add_command(sta_inspect)
cli.add_command(sta_plan)
cli.add_command(sta_approve)
cli.add_command(sta_run)
cli.add_command(sta_status)
cli.add_command(sta_cancel)
cli.add_command(sta_rerun)
cli.add_command(sta_report)
cli.add_command(sta_suggest)
cli.add_command(sta_draft)
cli.add_command(sta_explore)
cli.add_command(sta_fix)
cli.add_command(sta_heal)
cli.add_command(sta_diff)
cli.add_command(sta_ai)
cli.add_command(sta_baseline)
cli.add_command(sta_mcp)
cli.add_command(sta_serve)
cli.add_command(sta_publish)
cli.add_command(sta_understand)
cli.add_command(sta_usecases)
cli.add_command(sta_cases)
cli.add_command(sta_codegen)
cli.add_command(sta_defects)
cli.add_command(sta_retest)
cli.add_command(sta_mocks)
cli.add_command(sta_doctor)


def main() -> None:
    """CLI entry point."""
    cli()


if __name__ == "__main__":
    main()
