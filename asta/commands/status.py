#!/usr/bin/env python3
"""ASTA M1b Status Command."""

from __future__ import annotations

import click

from asta.commands.common import (
    EXIT_BLOCKED_OR_INVALID,
    EXIT_SUCCESS,
    finish_command,
    resolve_project_for_cli,
)
from asta.models import Project, resolve_workspace_path
from asta.state_machine import RunStateMachine


@click.command("status", help="Show run state")
@click.argument("path", type=str, required=False)
@click.option("--json", "json_mode", is_flag=True, help="Output structured JSON.")
def sta_status(path: str | None = None, json_mode: bool = False) -> None:
    """Show current persisted run, check, and attempt state."""
    workspace_path = resolve_workspace_path()
    target_project = None
    if path is not None:
        target_project, _ = resolve_project_for_cli(
            path, workspace_path, json_mode=json_mode, command="status"
        )

    runs = Project.get_runs(workspace_path)
    if target_project is not None:
        runs = [r for r in runs if r.get("project_id") == target_project.id]

    db_path = workspace_path / ".asta" / "asta.db"
    latest_db_run = None
    db_checks = []
    if db_path.exists():
        sm = RunStateMachine(db_path)
        latest_db_run = sm.engine.get_latest_run(
            target_project.id if target_project is not None else None
        )
        if latest_db_run:
            db_checks = sm.engine.get_checks_for_run(latest_db_run["run_id"])

    if runs:
        latest_run = runs[-1]
        run_id = latest_run.get("run_id", latest_run.get("id", "unknown"))
        status_val = latest_run.get("status", "unknown")
        partial_reason = latest_run.get("partial_reason")
        if latest_db_run and latest_db_run.get("run_id") == run_id:
            status_val = latest_db_run.get("state", status_val)
            partial_reason = latest_db_run.get("partial_reason") or partial_reason

        data = {
            "run_id": run_id,
            "project_id": latest_run.get("project_id"),
            "project_name": latest_run.get("project_name"),
            "project_status": getattr(target_project, "status", None),
            "status": status_val,
            "verdict": latest_run.get("verdict"),
            "quality_disposition": latest_run.get("quality_disposition"),
            "quality_reason": latest_run.get("quality_reason"),
            "partial_reason": partial_reason,
            "excluded_checks": latest_run.get("excluded_checks", []),
            "started_at": latest_run.get("started_at", latest_run.get("started")),
            "completed_at": latest_run.get("completed_at", latest_run.get("completed")),
            "checks_total": latest_run.get("checks_total", 0),
            "passed_count": latest_run.get("passed_count", 0),
            "failed_count": latest_run.get("failed_count", 0),
            "flaky_count": latest_run.get("flaky_count", 0),
            "blocked_count": latest_run.get("blocked_count", 0),
            "unsupported_count": latest_run.get("unsupported_count", 0),
            "error_count": latest_run.get("error_count", 0),
            "cleanup": latest_run.get("cleanup"),
            "checks": [
                {
                    "capability_id": chk.get("capability_id"),
                    "status": chk.get("status"),
                    "attempts_count": len(chk.get("attempts", [])),
                }
                for chk in latest_run.get("checks", [])
            ],
        }
        if not json_mode:
            click.echo("--- Run State ---")
            click.echo(f"  Run ID: {run_id}")
            click.echo(f"  Status: {status_val}")
            if (
                target_project is not None
                and getattr(target_project, "status", "active") == "archived"
            ):
                click.echo("  Project Status: archived (read-only history)")
            if latest_run.get("verdict"):
                click.echo(f"  Overall Verdict: {latest_run['verdict']}")
            if latest_run.get("quality_disposition"):
                click.echo(f"  Quality Disposition: {latest_run['quality_disposition']}")
            if latest_run.get("quality_reason"):
                click.echo(f"  Quality Reason: {latest_run['quality_reason']}")
            if partial_reason:
                click.echo(f"  Partial Reason: {partial_reason}")
            if latest_run.get("excluded_checks"):
                click.echo(f"  Excluded Checks: {', '.join(latest_run['excluded_checks'])}")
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
        finish_command(
            json_mode=json_mode,
            command="status",
            status="ok",
            exit_code=EXIT_SUCCESS,
            data=data,
        )
        return

    if latest_db_run:
        data = {
            "run_id": latest_db_run["run_id"],
            "project_id": latest_db_run.get("project_id"),
            "project_status": getattr(target_project, "status", None),
            "status": latest_db_run["state"],
            "partial_reason": latest_db_run.get("partial_reason"),
            "started_at": latest_db_run.get("started_at"),
            "completed_at": latest_db_run.get("completed_at"),
            "checks_total": latest_db_run.get("checks_total", 0),
            "checks": [
                {
                    "capability_id": chk["capability_id"],
                    "status": chk["state"],
                    "attempts_count": chk["attempt_count"],
                }
                for chk in db_checks
            ],
        }
        if not json_mode:
            click.echo("--- Run State ---")
            click.echo(f"  Run ID: {latest_db_run['run_id']}")
            click.echo(f"  Status: {latest_db_run['state']}")
            if latest_db_run.get("partial_reason"):
                click.echo(f"  Partial Reason: {latest_db_run['partial_reason']}")
            click.echo(f"  Started: {latest_db_run.get('started_at', 'unknown')}")
            click.echo(f"  Completed: {latest_db_run.get('completed_at', 'unknown')}")
            click.echo(f"  Checks: {latest_db_run.get('checks_total', 0)} total")
            for chk in db_checks:
                click.echo(
                    f"  - {chk['capability_id']}: {chk['state']} (attempts={chk['attempt_count']})"
                )
        finish_command(
            json_mode=json_mode,
            command="status",
            status="ok",
            exit_code=EXIT_SUCCESS,
            data=data,
        )
        return

    if not json_mode:
        click.echo("--- Run State ---")
        click.echo("  No run records found.")
        click.echo("  Use 'asta project add' to start a new project.")
        click.echo("  Use 'asta plan' to create a plan.")
        click.echo("  Use 'asta approve' and 'asta run' to execute approved checks.")
    finish_command(
        json_mode=json_mode,
        command="status",
        status="not_found",
        exit_code=EXIT_BLOCKED_OR_INVALID,
        data={"project_id": target_project.id if target_project is not None else None},
        error_message="No run records found." if json_mode else None,
        error_code="no_runs",
    )
