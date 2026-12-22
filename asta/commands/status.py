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
from asta.reporting import ReportComposer
from asta.state_machine import RunStateMachine


def _render_runs_table(rows: list[dict]) -> None:
    import io
    import sys

    from rich.console import Console
    from rich.table import Table

    table = Table(
        title=f"ASTA Runs ({len(rows)})",
        show_header=True,
        header_style="bold cyan",
    )
    table.add_column("Run Name", overflow="fold")
    table.add_column("Run ID", overflow="fold", no_wrap=True)
    table.add_column("Project", overflow="fold")
    table.add_column("Plan", justify="right")
    table.add_column("Status")
    table.add_column("Verdict", overflow="fold")
    table.add_column("Coverage")
    table.add_column("Started")

    for row in rows:
        cov = row.get("coverage")
        if isinstance(cov, dict) and cov.get("line_rate") is not None:
            cov_str = f"{float(cov['line_rate']) * 100:.1f}%"
        else:
            cov_str = "not measured"
        table.add_row(
            row.get("run_name") or "-",
            str(row.get("run_id") or ""),
            str(row.get("project_name") or row.get("project_id") or ""),
            f"rev {row['plan_revision']}" if row.get("plan_revision") is not None else "-",
            str(row.get("status") or ""),
            str(row.get("verdict") or "-"),
            cov_str,
            str(row.get("started_at") or "-"),
        )

    buf = io.StringIO()
    is_tty = sys.stdout.isatty()
    console = Console(file=buf, force_terminal=is_tty, no_color=not is_tty, width=160)
    console.print(table)
    click.echo(buf.getvalue().rstrip())


@click.command("status", help="Show run state")
@click.argument("path", type=str, required=False)
@click.option(
    "--list",
    "--all",
    "list_runs_mode",
    is_flag=True,
    default=False,
    help="List saved runs with run names, IDs, plans, verdicts, and coverage.",
)
@click.option("--run-id", "run_id", type=str, default=None, help="Show status for a specific run by ID, prefix, or run_name.")
@click.option("--json", "json_mode", is_flag=True, help="Output structured JSON.")
def sta_status(
    path: str | None = None,
    list_runs_mode: bool = False,
    run_id: str | None = None,
    json_mode: bool = False,
) -> None:
    """Show current persisted run, check, and attempt state."""
    workspace_path = resolve_workspace_path()
    target_project = None
    if path is not None:
        target_project, _ = resolve_project_for_cli(
            path, workspace_path, json_mode=json_mode, command="status"
        )

    # If run_id is specified, show status for that specific run
    if run_id is not None:
        discovered = ReportComposer(workspace_path).discover_runs()
        if target_project is not None:
            discovered = [
                item
                for item in discovered
                if str(item[0].get("project_id") or "") == target_project.id
            ]
        target_run = None
        for summary, proj, _ in discovered:
            rid = summary.get("run_id", "")
            rname = summary.get("run_name", "")
            if rid == run_id or rid.startswith(run_id) or rname == run_id:
                target_run = (summary, proj)
                break
        if target_run is None:
            # Also check SQLite
            db_path = workspace_path / ".asta" / "asta.db"
            if db_path.exists():
                sm = RunStateMachine(db_path)
                latest_db = sm.engine.get_latest_run(
                    target_project.id if target_project is not None else None
                )
                if latest_db and (
                    latest_db["run_id"] == run_id
                    or latest_db["run_id"].startswith(run_id)
                    or latest_db.get("run_name") == run_id
                ):
                    target_run = (
                        {
                            "run_id": latest_db["run_id"],
                            "run_name": latest_db.get("run_name"),
                            "project_id": latest_db["project_id"],
                            "project_name": latest_db.get("project_name"),
                            "status": latest_db["state"],
                            "verdict": latest_db.get("verdict"),
                            "quality_disposition": latest_db.get("quality_disposition"),
                            "plan_revision": latest_db.get("plan_revision"),
                            "checks_total": latest_db.get("checks_total", 0),
                            "passed_count": latest_db.get("passed_count", 0),
                            "failed_count": latest_db.get("failed_count", 0),
                            "blocked_count": latest_db.get("blocked_count", 0),
                        },
                        {"name": latest_db.get("project_name")},
                    )
        if target_run is None:
            msg = f"Run '{run_id}' not found."
            err_status = "not_found"
            if not json_mode:
                click.echo(msg)
            finish_command(
                json_mode=json_mode,
                command="status",
                status=err_status,
                exit_code=EXIT_BLOCKED_OR_INVALID,
                error_message=msg if json_mode else None,
                error_code=err_status,
            )
            return

        summary, proj = target_run
        triage_summary: dict | None = None
        if summary.get("checks") or summary.get("findings"):
            from asta.ai.triage import build_triage_report
            from asta.persistence import PersistenceManager

            canonical_report = ReportComposer(workspace_path).build_report(
                summary,
                proj.to_dict() if hasattr(proj, "to_dict") else proj,
                artifact_manager=PersistenceManager(workspace_path).artifact_manager,
            )
            triage_rep = build_triage_report(canonical_report)
            if triage_rep.clusters:
                triage_summary = {
                    "cluster_count": triage_rep.cluster_count,
                    "deduplicated_count": triage_rep.deduplicated_count,
                    "bug_cards": [
                        {
                            "bug_id": c.bug_id,
                            "category": c.category,
                            "severity": c.severity,
                            "title": c.title,
                        }
                        for c in triage_rep.bug_cards
                    ],
                }
        if not json_mode:
            click.echo("--- Run State ---")
            if summary.get("run_name"):
                click.echo(f"  Run Name: {summary['run_name']}")
            click.echo(f"  Run ID: {summary['run_id']}")
            click.echo(f"  Status: {summary['status']}")
            if summary.get("verdict"):
                click.echo(f"  Verdict: {summary['verdict']}")
            if summary.get("quality_disposition"):
                click.echo(f"  Quality Disposition: {summary['quality_disposition']}")
            if summary.get("plan_revision") is not None:
                click.echo(f"  Plan Revision: {summary['plan_revision']}")
            click.echo(f"  Project: {proj.get('name')}")
            click.echo(f"  Checks: {summary.get('checks_total', 0)} total")
            click.echo(f"  Passed: {summary.get('passed_count', 0)}")
            click.echo(f"  Failed: {summary.get('failed_count', 0)}")
            click.echo(f"  Blocked: {summary.get('blocked_count', 0)}")
            if triage_summary is not None:
                click.echo(
                    f"  Root-Cause Clusters: {triage_summary['cluster_count']} "
                    f"({triage_summary['deduplicated_count']} deduplicated)"
                )
        finish_command(
            json_mode=json_mode,
            command="status",
            status="ok",
            exit_code=EXIT_SUCCESS,
            data={
                "run_id": summary.get("run_id"),
                "run_name": summary.get("run_name"),
                "project_id": summary.get("project_id"),
                "project_name": summary.get("project_name"),
                "status": summary.get("status"),
                "verdict": summary.get("verdict"),
                "quality_disposition": summary.get("quality_disposition"),
                "plan_revision": summary.get("plan_revision"),
                "checks_total": summary.get("checks_total", 0),
                "passed_count": summary.get("passed_count", 0),
                "failed_count": summary.get("failed_count", 0),
                "blocked_count": summary.get("blocked_count", 0),
                **({"triage": triage_summary} if triage_summary is not None else {}),
            },
        )
        return

    if list_runs_mode:
        discovered = ReportComposer(workspace_path).discover_runs()
        if target_project is not None:
            discovered = [
                item
                for item in discovered
                if str(item[0].get("project_id") or "") == target_project.id
            ]
        discovered.sort(
            key=lambda item: str(
                item[0].get("started_at")
                or item[0].get("started")
                or item[0].get("completed_at")
                or ""
            ),
            reverse=True,
        )
        run_rows = [
            {
                "run_id": summary.get("run_id", summary.get("id")),
                "run_name": summary.get("run_name"),
                "project_id": summary.get("project_id"),
                "project_name": summary.get("project_name") or proj.get("name"),
                "plan_revision": summary.get("plan_revision"),
                "status": summary.get("status"),
                "verdict": summary.get("verdict"),
                "quality_disposition": summary.get("quality_disposition"),
                "coverage": summary.get("coverage"),
                "started_at": summary.get("started_at") or summary.get("started"),
                "completed_at": summary.get("completed_at") or summary.get("completed"),
            }
            for summary, proj, _ in discovered
        ]
        if not json_mode:
            if not run_rows:
                click.echo("No saved runs found in workspace.")
            else:
                _render_runs_table(run_rows)
        finish_command(
            json_mode=json_mode,
            command="status.list",
            status="ok",
            exit_code=EXIT_SUCCESS,
            data={
                "project_id": target_project.id if target_project is not None else None,
                "count": len(run_rows),
                "runs": run_rows,
            },
        )
        return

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
            "run_name": latest_run.get("run_name"),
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
            if latest_run.get("run_name"):
                click.echo(f"  Run Name: {latest_run['run_name']}")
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
            "run_name": latest_db_run.get("run_name"),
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
            if latest_db_run.get("run_name"):
                click.echo(f"  Run Name: {latest_db_run['run_name']}")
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
