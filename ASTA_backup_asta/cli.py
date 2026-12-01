import click

from asta.commands.approve import sta_approve
from asta.commands.cancel import sta_cancel
from asta.commands.inspect import sta_inspect
from asta.commands.plan import sta_plan
from asta.commands.project_add import project_add
from asta.commands.report import sta_report
from asta.commands.rerun import sta_rerun
from asta.commands.run import sta_run
from asta.commands.status import sta_status

CONTEXT_SETTINGS = {"help_option_names": ["--help", "-h"]}


@click.group(invoke_without_command=True, context_settings=CONTEXT_SETTINGS)
@click.pass_context
def cli(ctx: click.Context) -> None:
    """ASTA - Autonomous Software Testing Platform."""
    if ctx.invoked_subcommand is None:
        click.echo(ctx.get_help())


@cli.group(name="project", help="Manage ASTA projects")
def project_group() -> None:
    """Project management commands."""


project_group.add_command(project_add)

cli.add_command(sta_inspect)
cli.add_command(sta_plan)
cli.add_command(sta_approve)
cli.add_command(sta_run)
cli.add_command(sta_status)
cli.add_command(sta_cancel)
cli.add_command(sta_rerun)
cli.add_command(sta_report)


def main() -> None:
    """CLI entry point."""
    cli()


if __name__ == "__main__":
    main()
