#!/usr/bin/env python3
"""ASTA M1b Cancel Command."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

import click

from asta.audit import AuditActorType, AuditEventType, AuditFacade, AuditSeverity
from asta.commands.common import (
    EXIT_BLOCKED_OR_INVALID,
    EXIT_SUCCESS,
    finish_command,
    resolve_project_for_cli,
)
from asta.models import Project, resolve_workspace_path
from asta.state_machine import RunState, RunStateMachine
from asta.worker.docker_sandbox import DockerSandbox

TERMINAL_RUN_STATES = {
    RunState.COMPLETED.value,
    RunState.FAILED.value,
    RunState.PARTIAL.value,
    RunState.BLOCKED.value,
    RunState.CANCELLED.value,
    RunState.NO_RESULT.value,
}


def _read_run_summary(workspace_path: Path, run_id: str) -> dict | None:
    projects_dir = workspace_path / ".asta" / "projects"
    if not projects_dir.exists():
        return None
    for run_file in projects_dir.glob("*/runs/run_*.json"):
        try:
            data = json.loads(run_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if data.get("run_id") == run_id:
            return data
    return None


def _wait_for_worker_cleanup(
    workspace_path: Path,
    run_id: str,
    timeout_seconds: float = 15.0,
) -> dict:
    """Wait for the active worker to persist its cleanup verification."""
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        summary = _read_run_summary(workspace_path, run_id)
        if summary and summary.get("status") == RunState.CANCELLED.value:
            cleanup = summary.get("cleanup", {})
            return {
                **cleanup,
                "run_id": run_id,
                "cleanup_pending": False,
                "worker_summary_observed": True,
            }
        time.sleep(0.05)
    return {
        "run_id": run_id,
        "cleanup_ok": False,
        "cleanup_pending": True,
        "worker_summary_observed": False,
        "removed_containers": [],
        "removed_networks": [],
        "errors": ["Timed out waiting for the active worker to verify cleanup"],
    }


def _update_run_json_for_cancel(workspace_path: Path, run_id: str, cleanup_info: dict) -> None:
    projects_dir = workspace_path / ".asta" / "projects"
    if not projects_dir.exists():
        return
    for run_file in sorted(projects_dir.glob("*/runs/run_*.json")):
        try:
            data = json.loads(run_file.read_text(encoding="utf-8"))
        except Exception:
            continue
        if data.get("run_id") == run_id:
            data["status"] = RunState.CANCELLED.value
            data["cleanup"] = cleanup_info
            run_file.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")


@click.command("cancel", help="Cancel active run")
@click.argument("path", type=str, required=False)
@click.option("--json", "json_mode", is_flag=True, help="Output structured JSON.")
def sta_cancel(path: str | None = None, json_mode: bool = False) -> None:
    """Stop active worker promptly, preserve partial evidence, and record cleanup."""
    workspace_path = resolve_workspace_path()
    target_project = None
    if path is not None:
        target_project, _ = resolve_project_for_cli(
            path, workspace_path, json_mode=json_mode, command="cancel"
        )

    runs = Project.get_runs(workspace_path)
    if target_project is not None:
        runs = [r for r in runs if r.get("project_id") == target_project.id]
    db_path = workspace_path / ".asta" / "asta.db"

    active_run_id = None
    active_status = None
    latest_run_id = None
    latest_status = None
    worker_pid = None

    sm = RunStateMachine(db_path) if db_path.exists() else None
    if sm is not None:
        latest_db = sm.engine.get_latest_run(
            target_project.id if target_project is not None else None
        )
        if latest_db:
            latest_run_id = latest_db["run_id"]
            latest_status = latest_db["state"]
            if latest_status not in TERMINAL_RUN_STATES:
                active_run_id = latest_run_id
                active_status = latest_status

    if active_run_id is None and runs:
        for run in reversed(runs):
            rid = run.get("run_id", run.get("id", "unknown"))
            rstatus = str(run.get("status", "unknown")).lower()
            if latest_run_id is None:
                latest_run_id = rid
                latest_status = rstatus
            if rstatus not in TERMINAL_RUN_STATES:
                active_run_id = rid
                active_status = rstatus
                break

    if active_run_id is None:
        if latest_run_id is not None:
            msg = f"No active run to cancel. Latest run '{latest_run_id}' is already '{latest_status}'."
            err_status = "no_active_run"
            if not json_mode:
                click.echo(msg)
                click.echo("Use 'asta status' to inspect run details.")
        else:
            msg = "No active run to cancel."
            err_status = "not_found"
            if not json_mode:
                click.echo("  No active run to cancel.")
                click.echo("  Use 'asta status' to check for runs.")
        finish_command(
            json_mode=json_mode,
            command="cancel",
            status=err_status,
            exit_code=EXIT_BLOCKED_OR_INVALID,
            data={"latest_run_id": latest_run_id, "latest_status": latest_status},
            error_message=msg if json_mode else None,
            error_code=err_status,
        )
        return

    if not json_mode:
        click.echo(f"--- Cancelling run: {active_run_id} (current state: {active_status}) ---")

    cancel_msg = "Cancelled"
    if sm is not None:
        with sqlite3.connect(db_path) as conn:
            worker_row = conn.execute(
                "SELECT pid FROM active_worker WHERE run_id = ?",
                (active_run_id,),
            ).fetchone()
            if worker_row:
                worker_pid = worker_row[0]
        ok, cancel_msg = sm.cancel_run(
            active_run_id, reason="User requested cancellation via asta cancel"
        )
        if ok:
            sm.snapshot(active_run_id)

        if worker_pid is not None:
            cleanup_info = _wait_for_worker_cleanup(workspace_path, active_run_id)
        else:
            cleanup_info = DockerSandbox.cleanup_by_run_id(active_run_id)
        audit = AuditFacade(db_path)
        audit.run_cancelled(
            active_run_id, "cli-user", "user", "User requested cancellation via CLI"
        )
        audit.logger.log_event(
            event_type=AuditEventType.RUN_CANCELLED,
            severity=(
                AuditSeverity.INFO
                if cleanup_info.get("cleanup_ok") or cleanup_info.get("cleanup_pending")
                else AuditSeverity.ERROR
            ),
            actor_type=AuditActorType.SYSTEM,
            actor_id="cancel_command",
            actor_source="cli",
            entity_type="run",
            entity_id=active_run_id,
            action="cleanup",
            reason="Container and network cleanup on cancellation",
            outcome=(
                "pending"
                if cleanup_info.get("cleanup_pending")
                else ("success" if cleanup_info.get("cleanup_ok") else "failure")
            ),
            metadata=cleanup_info,
        )
        if not json_mode:
            click.echo(f"  State: {cancel_msg}")
    else:
        cleanup_info = DockerSandbox.cleanup_by_run_id(active_run_id)
        if not json_mode:
            click.echo("  Run cancelled")

    if worker_pid is None:
        _update_run_json_for_cancel(workspace_path, active_run_id, cleanup_info)

    if not json_mode:
        click.echo(
            "  Completed attempts and partial evidence preserved; unstarted checks marked Skipped."
        )
        if cleanup_info.get("cleanup_pending"):
            click.echo("  Cleanup delegated to the active in-process worker.")
        else:
            click.echo(f"  Cleanup verified: {cleanup_info.get('cleanup_ok', False)}")

    finish_command(
        json_mode=json_mode,
        command="cancel",
        status="cancelled",
        exit_code=EXIT_SUCCESS,
        data={
            "run_id": active_run_id,
            "previous_status": active_status,
            "status": RunState.CANCELLED.value,
            "message": cancel_msg,
            "cleanup": cleanup_info,
        },
    )
