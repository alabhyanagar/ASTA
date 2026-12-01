#!/usr/bin/env python3
"""ASTA M1b Rerun Command."""

from __future__ import annotations

import sys
from pathlib import Path

import click

from asta.configuration import ProjectConfigurationError, load_project_configuration
from asta.models import Project, resolve_workspace_path
from asta.scope import normalize_scope_types
from asta.worker.runner import BlockedExecutionError, PreflightError, WorkerRunner


@click.command("rerun", help="Rerun checks while preserving prior attempts and evidence")
@click.argument("path", type=click.Path(exists=True), required=False)
@click.option("--types", multiple=True, help="Select types from the saved project scope.")
def sta_rerun(path, types):
    """Revalidate target/plan/approval/policy and execute rerun preserving prior results."""
    if path is None:
        path = click.prompt("Project path", type=click.Path(exists=True))

    workspace_path = resolve_workspace_path()
    resolved_path = str(Path(path).resolve())

    project = Project.load(resolved_path, workspace_path)
    if not project:
        click.echo("Project not found. Run 'asta project add' first.")
        return

    runs = Project.get_runs(workspace_path)
    project_runs = [r for r in runs if r.get("project_id") in (None, project.id)]
    if not project_runs:
        click.echo("  No prior runs found.")
        click.echo("  Use 'asta plan' to create a plan first.")
        click.echo("")
        click.echo("  Rerun planning (AI-off):")
        click.echo(f"  - Scope: {', '.join(project.scope.types)}")
        return

    try:
        config_data = load_project_configuration(Path(resolved_path))
    except ProjectConfigurationError as exc:
        raise click.ClickException(str(exc)) from exc
    if config_data:
        configured_timeout = config_data.get("execution", {}).get("timeout_seconds")
        if configured_timeout and configured_timeout != project.config.timeout_seconds:
            raise click.ClickException(
                "Project configuration changed since the plan was created. Regenerate with 'asta plan' and re-approve."
            )

    try:
        selected_types = normalize_scope_types(list(types)) if types else list(project.scope.types)
    except ValueError as exc:
        raise click.BadParameter(str(exc), param_hint="--types") from exc

    prior_run = project_runs[-1]
    prior_run_id = prior_run.get("run_id", prior_run.get("id"))

    click.echo("--- Rerun Summary ---")
    click.echo(f"  Project: {project.name}")
    click.echo(f"  Prior run ID: {prior_run_id}")
    click.echo(f"  Prior run status: {prior_run.get('status', 'unknown')}")
    click.echo("  Preserving prior runs, attempt history, and evidence.")

    runner = WorkerRunner(workspace_path)
    try:
        summary = runner.rerun_project(
            project=project,
            selected_types=selected_types,
            prior_run_id=prior_run_id,
            progress_cb=lambda msg: click.echo(f"  {msg}"),
        )
    except PreflightError as exc:
        raise click.ClickException(str(exc)) from exc
    except BlockedExecutionError as exc:
        raise click.ClickException(f"Rerun blocked (no worker started): {exc}") from exc

    click.echo(f"  New/Resumed Run ID: {summary.run_id}")
    click.echo(f"  Status: {summary.status}")
    click.echo(f"  Overall Verdict: {summary.verdict}")
    click.echo(f"  Quality Disposition: {summary.quality_disposition}")
    click.echo(
        f"  Counts: passed={summary.passed_count}, failed={summary.failed_count}, "
        f"flaky={summary.flaky_count}, error={summary.error_count}"
    )
    if summary.exit_code != 0:
        sys.exit(summary.exit_code)
