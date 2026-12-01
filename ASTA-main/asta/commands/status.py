#!/usr/bin/env python3
"""ASTA M1b Status Command."""

from __future__ import annotations

import click

from asta.models import Project, resolve_workspace_path
from asta.state_machine import RunStateMachine


@click.command("status", help="Show run state")
def sta_status():
    """Show current persisted run, check, and attempt state."""
    workspace_path = resolve_workspace_path()
    runs = Project.get_runs(workspace_path)
    db_path = workspace_path / ".asta" / "asta.db"

    latest_db_run = None
    db_checks = []
    if db_path.exists():
        sm = RunStateMachine(db_path)
        latest_db_run = sm.engine.get_latest_run()
        if latest_db_run:
            db_checks = sm.engine.get_checks_for_run(latest_db_run["run_id"])

    if runs:
        latest_run = runs[-1]
        run_id = latest_run.get("run_id", latest_run.get("id", "unknown"))
        status_val = latest_run.get("status", "unknown")
        if latest_db_run and latest_db_run.get("run_id") == run_id:
            status_val = latest_db_run.get("state", status_val)

        click.echo("--- Run State ---")
        click.echo(f"  Run ID: {run_id}")
        click.echo(f"  Status: {status_val}")
        if latest_run.get("verdict"):
            click.echo(f"  Overall Verdict: {latest_run['verdict']}")
        if latest_run.get("quality_disposition"):
            click.echo(f"  Quality Disposition: {latest_run['quality_disposition']}")
        click.echo(
            f"  Started: {latest_run.get('started', latest_run.get('started_at', 'unknown'))}"
        )
        click.echo(
            f"  Completed: {latest_run.get('completed', latest_run.get('completed_at', 'unknown'))}"
        )
        click.echo(f"  Checks: {latest_run.get('checks_total', 0)} total")
        click.echo(f"  Passed: {latest_run.get('passed_count', 0)}")
        click.echo(f"  Failed: {latest_run.get('failed_count', 0)}")
        if latest_run.get("flaky_count", 0):
            click.echo(f"  Flaky: {latest_run.get('flaky_count', 0)}")
        click.echo(f"  Blocked: {latest_run.get('blocked_count', 0)}")
        click.echo(f"  Unsupported: {latest_run.get('unsupported_count', 0)}")
        if latest_run.get("error_count", 0):
            click.echo(f"  Error: {latest_run.get('error_count', 0)}")
        if "cleanup" in latest_run:
            click.echo(f"  Cleanup Verified: {latest_run['cleanup'].get('cleanup_ok', False)}")
        for chk in latest_run.get("checks", []):
            attempts = chk.get("attempts", [])
            click.echo(
                f"  - {chk.get('capability_id')}: {chk.get('status')} (attempts={len(attempts)})"
            )
    elif latest_db_run:
        click.echo("--- Run State ---")
        click.echo(f"  Run ID: {latest_db_run['run_id']}")
        click.echo(f"  Status: {latest_db_run['state']}")
        click.echo(f"  Started: {latest_db_run.get('started_at', 'unknown')}")
        click.echo(f"  Completed: {latest_db_run.get('completed_at', 'unknown')}")
        click.echo(f"  Checks: {latest_db_run.get('checks_total', 0)} total")
        for chk in db_checks:
            click.echo(
                f"  - {chk['capability_id']}: {chk['state']} (attempts={chk['attempt_count']})"
            )
    else:
        click.echo("--- Run State ---")
        click.echo("  No run records found.")
        click.echo("  Use 'asta project add' to start a new project.")
        click.echo("  Use 'asta plan' to create a plan.")
        click.echo("  Use 'asta approve' and 'asta run' to execute approved checks.")
