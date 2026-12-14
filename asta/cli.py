"""Unified CLI entry point for ASTA."""

import click

from asta.commands import (
    project_add,
    project_archive,
    project_delete,
    project_update,
    sta_approve,
    sta_cancel,
    sta_diff,
    sta_draft,
    sta_init,
    sta_inspect,
    sta_mcp,
    sta_plan,
    sta_report,
    sta_rerun,
    sta_run,
    sta_status,
    sta_suggest,
    sta_test,
)
from asta.commands.common import AstaGroup

CONTEXT_SETTINGS = {"help_option_names": ["--help", "-h"]}


@click.group(cls=AstaGroup, invoke_without_command=True, context_settings=CONTEXT_SETTINGS)
@click.pass_context
def cli(ctx: click.Context) -> None:
    """ASTA - Autonomous Software Testing Platform."""
    if ctx.invoked_subcommand is None:
        click.echo(ctx.get_help())


@cli.group(cls=AstaGroup, name="project", help="Manage ASTA projects")
def project_group() -> None:
    """Project management commands."""


project_group.add_command(project_add)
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
cli.add_command(sta_diff)
cli.add_command(sta_mcp)


def main() -> None:
    """CLI entry point."""
    cli()


if __name__ == "__main__":
    main()
