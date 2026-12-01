#!/usr/bin/env python3
"""ASTA M1b Cancel Command."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

import click

from asta.audit import AuditActorType, AuditEventType, AuditFacade, AuditSeverity
from asta.models import Project, resolve_workspace_path
from asta.state_machine import RunState, RunStateMachine
from asta.worker.docker_sandbox import DockerSandbox

TERMINAL_RUN_STATES = {
    RunState.COMPLETED.value,
    RunState.FAILED.value,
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
def sta_cancel():
    """Stop active worker promptly, preserve partial evidence, and record cleanup."""
    workspace_path = resolve_workspace_path()
    runs = Project.get_runs(workspace_path)
    db_path = workspace_path / ".asta" / "asta.db"

    active_run_id = None
    active_status = None
    latest_run_id = None
    latest_status = None
    worker_pid = None

    sm = RunStateMachine(db_path) if db_path.exists() else None
    if sm is not None:
        latest_db = sm.engine.get_latest_run()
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
            click.echo(
                f"No active run to cancel. Latest run '{latest_run_id}' is already '{latest_status}'."
            )
            click.echo("Use 'asta status' to inspect run details.")
        else:
            click.echo("  No active run to cancel.")
            click.echo("  Use 'asta status' to check for runs.")
        return

    click.echo(f"--- Cancelling run: {active_run_id} (current state: {active_status}) ---")
    if sm is not None:
        with sqlite3.connect(db_path) as conn:
            worker_row = conn.execute(
                "SELECT pid FROM active_worker WHERE run_id = ?",
                (active_run_id,),
            ).fetchone()
            if worker_row:
                worker_pid = worker_row[0]
        ok, msg = sm.cancel_run(active_run_id, reason="User requested cancellation via asta cancel")
        if ok:
            sm.snapshot(active_run_id)

        if worker_pid is not None:
            # The active worker polls the persisted cancellation state and owns its
            # container teardown. Avoid racing it with a second Docker client.
            cleanup_info = _wait_for_worker_cleanup(workspace_path, active_run_id)
        else:
            # No worker record means this is an orphaned run; remove only artifacts
            # carrying this run's Docker labels.
            cleanup_info = DockerSandbox.cleanup_by_run_id(active_run_id)
        audit = AuditFacade(db_path)
        audit.run_cancelled(active_run_id, "cli-user", "user", "User requested cancellation via CLI")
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
        click.echo(f"  State: {msg}")
    else:
        cleanup_info = DockerSandbox.cleanup_by_run_id(active_run_id)
        click.echo("  Run cancelled")

    if worker_pid is None:
        _update_run_json_for_cancel(workspace_path, active_run_id, cleanup_info)
    click.echo("  Completed attempts and partial evidence preserved; unstarted checks marked Skipped.")
    if cleanup_info.get("cleanup_pending"):
        click.echo("  Cleanup delegated to the active in-process worker.")
    else:
        click.echo(f"  Cleanup verified: {cleanup_info.get('cleanup_ok', False)}")
