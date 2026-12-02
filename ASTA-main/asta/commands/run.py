#!/usr/bin/env python3
"""ASTA M1b run command: execute approved checks via verified Docker isolation."""

from __future__ import annotations

import click

from asta.commands.common import (
    EXIT_BLOCKED_OR_INVALID,
    AstaCliError,
    ensure_project_mutable,
    finish_command,
    prepare_run_scope,
    resolve_project_for_cli,
    run_summary_outcome,
)
from asta.models import resolve_workspace_path
from asta.worker.runner import BlockedExecutionError, PreflightError, WorkerRunner


@click.command("run", help="Run approved checks inside the isolated Docker worker")
@click.argument("path", type=str, required=False)
@click.option("--types", multiple=True, help="Select types from the saved project scope.")
@click.option("--json", "json_mode", is_flag=True, help="Output structured JSON.")
def sta_run(path: str | None, types: tuple[str, ...], json_mode: bool) -> None:
    """Validate plan, approval, scope, and worker isolation, then execute approved checks."""
    workspace_path = resolve_workspace_path()
    project, resolved_path = resolve_project_for_cli(
        path, workspace_path, json_mode=json_mode, command="run"
    )
    ensure_project_mutable(project, command="run", action="execute checks")
    selected_types = prepare_run_scope(project, resolved_path, types, command="run")

    runner = WorkerRunner(workspace_path)
    progress = None if json_mode else (lambda msg: click.echo(f"  {msg}"))
    try:
        summary = runner.execute_run(
            project=project,
            selected_types=selected_types,
            progress_cb=progress,
        )
    except PreflightError as exc:
        raise AstaCliError(
            str(exc),
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="preflight_failed",
            error_code="preflight_failed",
            command="run",
        ) from exc
    except BlockedExecutionError as exc:
        raise AstaCliError(
            f"Execution blocked (no worker started): {exc}",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="blocked",
            error_code="execution_blocked",
            data={"run_id": getattr(exc, "run_id", None)},
            command="run",
        ) from exc

    if not json_mode:
        click.echo("--- Execution Summary ---")
        click.echo(f"  Run ID: {summary.run_id}")
        click.echo(f"  Project: {summary.project_name}")
        click.echo(f"  Status: {summary.status}")
        click.echo(f"  Overall Verdict: {summary.verdict}")
        click.echo(f"  Quality Disposition: {summary.quality_disposition}")
        if summary.quality_reason:
            click.echo(f"  Quality Reason: {summary.quality_reason}")
        if summary.partial_reason:
            click.echo(f"  Partial Reason: {summary.partial_reason}")
        click.echo(f"  Tested Scope: {', '.join(summary.scope_types)}")
        if summary.excluded_checks:
            click.echo(f"  Excluded Checks: {', '.join(summary.excluded_checks)}")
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

    status, exit_code, error_message, error_code = run_summary_outcome(summary)
    finish_command(
        json_mode=json_mode,
        command="run",
        status=status,
        exit_code=exit_code,
        data=summary.to_dict(),
        error_message=error_message if json_mode else None,
        error_code=error_code,
    )
