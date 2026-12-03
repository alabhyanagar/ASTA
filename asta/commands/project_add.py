"""CLI handler for `asta project add`."""

from __future__ import annotations

import click

from asta.commands.common import EXIT_BLOCKED_OR_INVALID, EXIT_SUCCESS, finish_command
from asta.models import (
    ConfirmationRequiredError,
    UnsupportedIntakeError,
    project_add_command,
    resolve_workspace_path,
)
from asta.scope import normalize_scope_types


@click.command(name="add", help="Create project from enabled local folder")
@click.argument("path", type=str)
@click.option(
    "--risk-approval",
    type=click.Choice(["low", "medium", "high", "critical"]),
    help="Set the required risk approval level.",
)
@click.option(
    "--types",
    "scope_types",
    multiple=True,
    help="Select test types (repeat the option or use a comma-separated list).",
)
@click.option(
    "--confirm-ownership",
    is_flag=True,
    help="Explicitly confirm ownership and authorization without interactive prompting.",
)
@click.option("--json", "json_mode", is_flag=True, help="Output structured JSON.")
def project_add(
    path: str,
    scope_types: tuple[str, ...],
    risk_approval: str | None,
    confirm_ownership: bool,
    json_mode: bool,
) -> None:
    """Register a project and optionally save its test scope."""
    workspace_path = resolve_workspace_path()
    confirm_arg: bool | None = True if confirm_ownership else (False if json_mode else None)

    try:
        normalized_types = normalize_scope_types(list(scope_types)) if scope_types else []
        project = project_add_command(
            path,
            scope_types=normalized_types,
            risk_approval=risk_approval,
            workspace_path=workspace_path,
            confirm_ownership=confirm_arg,
        )
    except UnsupportedIntakeError as exc:
        finish_command(
            json_mode=json_mode,
            command="project.add",
            status="unsupported",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            data={"source": path},
            error_message=str(exc),
            error_code="unsupported_intake",
        )
        return
    except ConfirmationRequiredError as exc:
        finish_command(
            json_mode=json_mode,
            command="project.add",
            status="confirmation_required",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            data={"source": path},
            error_message=str(exc),
            error_code="confirmation_required",
        )
        return
    except ValueError as exc:
        finish_command(
            json_mode=json_mode,
            command="project.add",
            status="invalid_usage",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            data={"source": path},
            error_message=str(exc),
            error_code="invalid_project",
        )
        return

    data = {
        "project_id": project.id,
        "name": project.name,
        "source_path": project.source_path,
        "status": project.status,
        "detected_type": project.profile.detected_type.value,
        "confidence": project.profile.confidence,
        "scope_types": list(project.scope.types),
        "risk_approval": project.scope.risk_approval,
        "ownership_confirmed": project.ownership_confirmed,
        "authorization_confirmed": project.authorization_confirmed,
    }
    if not json_mode:
        click.echo(f"Project created: {project.name}")
        click.echo(f"  ID: {project.id}")
        click.echo(f"  Source: {project.source_path}")
        click.echo(
            f"  Detected: {project.profile.detected_type.value} ({project.profile.confidence:.0%} confidence)"
        )
        if project.scope.types:
            click.echo(f"  Scope: {project.scope.types} (risk={project.scope.risk_approval})")
    finish_command(
        json_mode=json_mode,
        command="project.add",
        status="created",
        exit_code=EXIT_SUCCESS,
        data=data,
    )
