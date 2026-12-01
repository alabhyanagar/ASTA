#!/usr/bin/env python3
"""ASTA M1b run command: execute approved checks via verified Docker isolation."""

from __future__ import annotations

import sys
from pathlib import Path

import click

from asta.configuration import ProjectConfigurationError, load_project_configuration
from asta.models import Project, resolve_workspace_path
from asta.scope import normalize_scope_types
from asta.worker.runner import BlockedExecutionError, PreflightError, WorkerRunner


@click.command("run", help="Run approved checks inside the isolated Docker worker")
@click.argument("path", type=click.Path(exists=True), required=False)
@click.option("--types", multiple=True, help="Select types from the saved project scope.")
def sta_run(path, types):
    """Validate plan, approval, scope, and worker isolation, then execute approved checks."""
    if path is None:
        path = click.prompt("Project path", type=click.Path(exists=True))

    workspace_path = resolve_workspace_path()
    resolved_path = str(Path(path).resolve())
    project = Project.load(resolved_path, workspace_path)
    if not project:
        click.echo("Project not found. Run 'asta project add' first.")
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

    if not selected_types:
        raise click.ClickException(
            "No test scope is selected. Run 'asta plan <path> --types unit,integration' first."
        )

    runner = WorkerRunner(workspace_path)
    try:
        summary = runner.execute_run(
            project=project,
            selected_types=selected_types,
            progress_cb=lambda msg: click.echo(f"  {msg}"),
        )
    except PreflightError as exc:
        raise click.ClickException(str(exc)) from exc
    except BlockedExecutionError as exc:
        raise click.ClickException(f"Execution blocked (no worker started): {exc}") from exc

    click.echo("--- Execution Summary ---")
    click.echo(f"  Run ID: {summary.run_id}")
    click.echo(f"  Project: {summary.project_name}")
    click.echo(f"  Status: {summary.status}")
    click.echo(f"  Overall Verdict: {summary.verdict}")
    click.echo(f"  Quality Disposition: {summary.quality_disposition}")
    click.echo(f"  Tested Scope: {', '.join(summary.scope_types)}")
    click.echo(
        f"  Counts: total={summary.checks_total}, passed={summary.passed_count}, "
        f"failed={summary.failed_count}, flaky={summary.flaky_count}, "
        f"skipped={summary.skipped_count}, blocked={summary.blocked_count}, "
        f"unsupported={summary.unsupported_count}, inconclusive={summary.inconclusive_count}, "
        f"error={summary.error_count}"
    )
    click.echo(
        f"  Source Unchanged: {summary.source_unchanged} (sha256={summary.source_hash_after[:12]}...)"
    )
    click.echo(f"  Cleanup Verified: {summary.cleanup.get('cleanup_ok', False)}")
    click.echo(
        f"  Unmeasured: coverage={summary.unmeasured.get('coverage')}, "
        f"mutation_score={summary.unmeasured.get('mutation_score')}"
    )
    for chk in summary.checks:
        click.echo(f"  - {chk['capability_id']}: {chk['status']} ({chk['reason']})")

    if summary.exit_code != 0:
        sys.exit(summary.exit_code)
