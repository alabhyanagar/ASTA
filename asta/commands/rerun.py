#!/usr/bin/env python3
"""ASTA M1b Rerun Command."""

from __future__ import annotations

from typing import Any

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
from asta.models import Project, resolve_workspace_path
from asta.schema import MAX_WORKERS_LIMIT
from asta.state_machine import RunStateMachine
from asta.worker.runner import BlockedExecutionError, PreflightError, WorkerRunner


@click.command("rerun", help="Rerun checks while preserving prior attempts and evidence")
@click.argument("path", type=str, required=False)
@click.option("--types", multiple=True, help="Select types from the saved project scope.")
@click.option("--json", "json_mode", is_flag=True, help="Output structured JSON.")
@click.option("--flake-check", is_flag=True, help="Quarantine flaky tests: only rerun flaky checks from prior run.")
@click.option("--fail-fast", is_flag=True, help="Stop execution on first failure.")
@click.option("--timeout", type=int, help="Override timeout in seconds.")
@click.option(
    "--max-workers",
    type=click.IntRange(1, MAX_WORKERS_LIMIT),
    default=None,
    help=f"Maximum concurrent check workers (1..{MAX_WORKERS_LIMIT}; defaults to asta.toml max_workers or 1).",
)
@click.option("--keep-artifacts-on-fail", is_flag=True, help="Preserve artifacts on failure.")
@click.option(
    "--plan",
    "plan_selector",
    default=None,
    help="Target plan revision number or plan name (defaults to active selected plan).",
)
@click.option(
    "--name",
    "--run-name",
    "run_name",
    default=None,
    help="Optional unique label for this rerun (used with 'asta diff' / 'asta report').",
)
def sta_rerun(
    path: str | None,
    types: tuple[str, ...],
    json_mode: bool,
    flake_check: bool,
    fail_fast: bool,
    timeout: int | None,
    max_workers: int | None,
    keep_artifacts_on_fail: bool,
    plan_selector: str | None,
    run_name: str | None,
) -> None:
    """Revalidate target/plan/approval/policy and execute rerun preserving prior results."""
    workspace_path = resolve_workspace_path()
    project, resolved_path = resolve_project_for_cli(
        path, workspace_path, json_mode=json_mode, command="rerun"
    )
    ensure_project_mutable(project, command="rerun", action="rerun checks")

    runs = Project.get_runs(workspace_path)
    project_runs = [r for r in runs if r.get("project_id") in (None, project.id)]
    prior_run = project_runs[-1] if project_runs else None
    if prior_run is None:
        db_path = workspace_path / ".asta" / "asta.db"
        if db_path.is_file():
            latest_db = RunStateMachine(db_path).engine.get_latest_run(project.id)
            if latest_db is not None:
                prior_run = {
                    "run_id": latest_db["run_id"],
                    "status": latest_db["state"],
                }

    if prior_run is None:
        if not json_mode:
            click.echo("  No prior runs found.")
            click.echo("  Use 'asta plan' to create a plan first.")
            click.echo("")
            click.echo("  Rerun planning (deterministic):")
            click.echo(f"  - Scope: {', '.join(project.scope.types)}")
        finish_command(
            json_mode=json_mode,
            command="rerun",
            status="not_found",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            data={"project_id": project.id, "project_name": project.name},
            error_message="No prior runs found for this project." if json_mode else None,
            error_code="no_prior_runs",
        )
        return

    default_scope: list[str] | None = None
    if plan_selector is not None:
        target_plan = project.get_plan(workspace_path, plan_selector)
        if target_plan is None:
            raise AstaCliError(
                f"Plan '{plan_selector}' not found for project '{project.name}'. Run 'asta plan --list' to inspect plans.",
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="not_found",
                error_code="plan_not_found",
                command="rerun",
            )
        default_scope = list(target_plan.scope_types)
    selected_types = prepare_run_scope(
        project,
        resolved_path,
        types,
        command="rerun",
        default_scope_types=default_scope,
    )
    prior_run_id = prior_run.get("run_id", prior_run.get("id"))

    if not json_mode:
        click.echo("--- Rerun Summary ---")
        click.echo(f"  Project: {project.name}")
        click.echo(f"  Prior run ID: {prior_run_id}")
        click.echo(f"  Prior run status: {prior_run.get('status', 'unknown')}")
        if flake_check:
            click.echo("  Mode: Flake check (quarantine flaky tests from prior run)")
        click.echo("  Preserving prior runs, attempt history, and evidence.")

    runner = WorkerRunner(workspace_path)
    progress = None if json_mode else (lambda msg: click.echo(f"  {msg}"))
    try:
        rerun_kwargs: dict[str, Any] = {
            "project": project,
            "selected_types": selected_types,
            "prior_run_id": prior_run_id,
            "progress_cb": progress,
            "flake_check": flake_check,
        }
        if fail_fast:
            rerun_kwargs["fail_fast"] = fail_fast
        if timeout is not None:
            rerun_kwargs["timeout_override"] = timeout
        if keep_artifacts_on_fail:
            rerun_kwargs["keep_artifacts_on_fail"] = keep_artifacts_on_fail
        if plan_selector is not None:
            rerun_kwargs["plan_selector"] = plan_selector
        if run_name is not None:
            rerun_kwargs["run_name"] = run_name
        if max_workers is not None:
            rerun_kwargs["max_workers"] = max_workers
        summary = runner.rerun_project(**rerun_kwargs)
    except PreflightError as exc:
        raise AstaCliError(
            str(exc),
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="preflight_failed",
            error_code="preflight_failed",
            command="rerun",
        ) from exc
    except BlockedExecutionError as exc:
        raise AstaCliError(
            f"Rerun blocked (no worker started): {exc}",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="blocked",
            error_code="execution_blocked",
            data={"run_id": getattr(exc, "run_id", None)},
            command="rerun",
        ) from exc

    if not json_mode:
        if summary.run_name:
            click.echo(f"  New Run Name: {summary.run_name}")
        click.echo(f"  New/Resumed Run ID: {summary.run_id}")
        click.echo(f"  Status: {summary.status}")
        click.echo(f"  Overall Verdict: {summary.verdict}")
        click.echo(f"  Quality Disposition: {summary.quality_disposition}")
        if summary.quality_reason:
            click.echo(f"  Quality Reason: {summary.quality_reason}")
        if summary.partial_reason:
            click.echo(f"  Partial Reason: {summary.partial_reason}")
        if summary.excluded_checks:
            click.echo(f"  Excluded Checks: {', '.join(summary.excluded_checks)}")
        click.echo(
            f"  Counts: passed={summary.passed_count}, failed={summary.failed_count}, "
            f"flaky={summary.flaky_count}, error={summary.error_count}"
        )
        case_results = getattr(summary, "case_results", None)
        if case_results:
            counts = case_results.get("counts") or {}
            click.echo(
                "  Test Cases: "
                + ", ".join(f"{k}={v}" for k, v in sorted(counts.items()) if v)
            )
            for case_id in sorted(case_results.get("results") or {}):
                entry = case_results["results"][case_id]
                node = f" ({entry['node_id']})" if entry.get("node_id") else ""
                msg = entry.get("message") or ""
                suffix = f" — {msg}" if msg and entry["status"] in {
                    "pending", "not_executed"
                } else ""
                click.echo(f"    {case_id}: {entry['status']}{node}{suffix}")
        run_ref = summary.run_name or summary.run_id
        click.echo(f"  Inspect/Diff: asta report --run-id {run_ref} | asta diff {prior_run_id} {run_ref}")

    data = summary.to_dict()
    data["prior_run_id"] = prior_run_id
    data["flake_check"] = flake_check
    status, exit_code, error_message, error_code = run_summary_outcome(summary)
    finish_command(
        json_mode=json_mode,
        command="rerun",
        status=status,
        exit_code=exit_code,
        data=data,
        error_message=error_message if json_mode else None,
        error_code=error_code,
    )
