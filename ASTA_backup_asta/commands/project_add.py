#!/usr/bin/env python3
"""ASTA project registration command."""

import sys

import click

from asta.models import project_add_command, resolve_workspace_path
from asta.scope import normalize_scope_types


@click.command(name="add", help="Create project from enabled local folder")
@click.argument("path", type=click.Path(exists=True))
@click.option("--risk-approval", type=click.Choice(["low", "medium", "high", "critical"]), help="Set the required risk approval level.")
@click.option(
    "--types",
    "scope_types",
    multiple=True,
    help="Select test types (repeat the option or use a comma-separated list).",
)
def project_add(path, scope_types, risk_approval):
    """Register a project and optionally save its test scope."""
    workspace_path = resolve_workspace_path()
    try:
        normalized_types = normalize_scope_types(list(scope_types)) if scope_types else []
        project = project_add_command(
            path,
            scope_types=normalized_types,
            risk_approval=risk_approval,
            workspace_path=workspace_path,
        )
        click.echo(f"Project created: {project.name}")
        click.echo(f"  Source: {project.source_path}")
        click.echo(f"  Type: {project.profile.detected_type.value}")
        if project.scope.types:
            click.echo(f"  Scope: {', '.join(project.scope.types)}")
        else:
            click.echo("  Scope: not selected")
            click.echo(
                f"  Next: asta plan \"{project.source_path}\" --types unit,integration"
            )
        click.echo(f"  Risk approval required: {project.scope.risk_approval}")
    except Exception as exc:
        click.echo(f"Error: {exc}")
        sys.exit(1)
