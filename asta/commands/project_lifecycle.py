"""CLI handlers for ASTA project lifecycle commands: update, archive, delete."""

from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import click

from asta.audit import AuditActorType, AuditEventType, AuditFacade, AuditSeverity
from asta.commands.common import (
    EXIT_BLOCKED_OR_INVALID,
    EXIT_SUCCESS,
    AstaCliError,
    ensure_project_mutable,
    finish_command,
    resolve_project_for_cli,
)
from asta.models import Project, resolve_workspace_path
from asta.persistence import PersistenceManager
from asta.schema import MAX_WORKERS_LIMIT
from asta.scope import normalize_scope_types


def _collect_project_run_and_attempt_ids(project_dir: Path) -> tuple[set[str], set[str]]:
    """Collect run IDs and attempt IDs from persisted run JSON files before deletion."""
    run_ids: set[str] = set()
    attempt_ids: set[str] = set()
    runs_dir = project_dir / "runs"
    if not runs_dir.is_dir():
        return run_ids, attempt_ids

    for run_file in sorted(runs_dir.glob("run_*.json")):
        try:
            payload = json.loads(run_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        rid = str(payload.get("run_id") or "").strip()
        if rid:
            run_ids.add(rid)
        for check in payload.get("checks") or []:
            if not isinstance(check, dict):
                continue
            for attempt in check.get("attempts") or []:
                if isinstance(attempt, dict) and attempt.get("attempt_id"):
                    attempt_ids.add(str(attempt["attempt_id"]))
    return run_ids, attempt_ids


def _prune_approval_bindings_for_project(
    workspace_path: Path, project_name: str, source_path: str
) -> int:
    """Remove persisted approval bindings belonging to a deleted project while keeping others."""
    bindings_file = workspace_path / ".asta" / "recommendations" / "approval_bindings.json"
    if not bindings_file.is_file():
        return 0
    try:
        items = json.loads(bindings_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return 0
    if not isinstance(items, list):
        return 0

    kept: list[Any] = []
    removed = 0
    resolved_src = str(Path(source_path).resolve())
    for item in items:
        if not isinstance(item, dict):
            kept.append(item)
            continue
        item_src = str(item.get("source_path") or "")
        matches_src = False
        if item_src:
            try:
                matches_src = str(Path(item_src).resolve()) == resolved_src
            except (OSError, ValueError):
                matches_src = item_src == source_path
        if item.get("project_name") == project_name and (not item_src or matches_src):
            removed += 1
        else:
            kept.append(item)

    if removed:
        bindings_file.write_text(json.dumps(kept, indent=2), encoding="utf-8")
    return removed


def _count_project_runs(project: Project, workspace_path: Path) -> int:
    runs_dir = project.get_runs_dir(workspace_path)
    if not runs_dir.exists():
        return 0
    return sum(1 for _ in runs_dir.glob("run_*.json"))


def _project_summary_row(project: Project, workspace_path: Path) -> dict[str, Any]:
    plans = project.list_plans(workspace_path)
    active_plan = project.get_current_plan(workspace_path)
    target = (
        project.target_url
        if project.intake_mode == "black_box" and project.target_url
        else project.source_path
    )
    return {
        "project_id": project.id,
        "name": project.name,
        "status": project.status,
        "intake_mode": project.intake_mode,
        "detected_type": project.profile.detected_type.value,
        "scope": list(project.scope.types),
        "plans_count": len(plans),
        "active_plan_revision": active_plan.plan_revision if active_plan else None,
        "active_plan_name": active_plan.plan_name if active_plan else None,
        "runs_count": _count_project_runs(project, workspace_path),
        "target": target,
        "source_path": project.source_path,
        "target_url": project.target_url,
        "updated_at": project.updated_at,
    }


@click.command("list", help="List registered ASTA projects")
@click.option(
    "--status",
    "status_filter",
    type=click.Choice(["active", "archived", "all"], case_sensitive=False),
    default="all",
    help="Filter projects by lifecycle status (default: all).",
)
@click.option("--json", "json_mode", is_flag=True, help="Output structured JSON.")
def project_list(status_filter: str = "all", json_mode: bool = False) -> None:
    """List all registered ASTA projects in the current workspace."""
    import io
    import sys

    from rich.console import Console
    from rich.table import Table

    workspace_path = resolve_workspace_path()
    normalized_filter = status_filter.lower()
    projects = Project.list_all(
        workspace_path,
        status_filter=None if normalized_filter == "all" else normalized_filter,
    )
    rows = [_project_summary_row(project, workspace_path) for project in projects]

    if not json_mode:
        if not rows:
            click.echo(f"No ASTA projects found in workspace: {workspace_path}")
            click.echo("Register a project with: asta project add <path>")
        else:
            table = Table(
                title=f"ASTA Projects ({len(rows)})",
                show_header=True,
                header_style="bold cyan",
            )
            table.add_column("ID", overflow="fold", no_wrap=True)
            table.add_column("Name", overflow="fold")
            table.add_column("Status")
            table.add_column("Mode")
            table.add_column("Type")
            table.add_column("Scope")
            table.add_column("Plan")
            table.add_column("Runs", justify="right")
            table.add_column("Target", overflow="fold")

            for row in rows:
                rev = row["active_plan_revision"]
                pname = row["active_plan_name"]
                if rev is None:
                    plan_str = "-"
                elif pname:
                    plan_str = f"rev {rev} ({pname}) [{row['plans_count']}]"
                else:
                    plan_str = f"rev {rev} [{row['plans_count']}]"

                table.add_row(
                    row["project_id"],
                    row["name"],
                    row["status"],
                    row["intake_mode"],
                    row["detected_type"],
                    ", ".join(row["scope"]) or "-",
                    plan_str,
                    str(row["runs_count"]),
                    str(row["target"] or ""),
                )

            buf = io.StringIO()
            is_tty = sys.stdout.isatty()
            console = Console(file=buf, force_terminal=is_tty, no_color=not is_tty, width=160)
            console.print(table)
            click.echo(buf.getvalue().rstrip())

    finish_command(
        json_mode=json_mode,
        command="project.list",
        status="ok",
        exit_code=EXIT_SUCCESS,
        data={
            "workspace": str(workspace_path),
            "status_filter": normalized_filter,
            "count": len(rows),
            "projects": rows,
        },
    )


@click.command("update")
@click.argument("path", type=str, required=False)
@click.option("--name", type=str, default=None, help="Update the project display name.")
@click.option(
    "--types",
    "scope_types",
    multiple=True,
    help="Update project scope test types (repeat or comma-separated).",
)
@click.option(
    "--risk-approval",
    type=click.Choice(["low", "medium", "high", "critical"], case_sensitive=False),
    default=None,
    help="Update the required risk approval level.",
)
@click.option(
    "--timeout-seconds",
    type=int,
    default=None,
    help="Update default execution timeout in seconds (> 0).",
)
@click.option(
    "--max-workers",
    type=int,
    default=None,
    help="Update maximum worker count (> 0).",
)
@click.option(
    "--status",
    "new_status",
    type=click.Choice(["active", "archived"], case_sensitive=False),
    default=None,
    help="Set lifecycle status ('active' or 'archived').",
)
@click.option(
    "--storage-state-ref",
    type=str,
    default=None,
    help="Credential reference (env:NAME or os-keyring:SERVICE:ACCOUNT) for Playwright storageState auth.",
)
@click.option("--json", "json_mode", is_flag=True, help="Output structured JSON.")
def project_update(
    path: str | None,
    name: str | None,
    scope_types: tuple[str, ...],
    risk_approval: str | None,
    timeout_seconds: int | None,
    max_workers: int | None,
    new_status: str | None,
    storage_state_ref: str | None,
    json_mode: bool,
) -> None:
    """Update project configuration, scope, or lifecycle status."""
    workspace_path = resolve_workspace_path()
    project, _ = resolve_project_for_cli(
        path, workspace_path, json_mode=json_mode, command="project.update"
    )

    if (
        name is None
        and not scope_types
        and risk_approval is None
        and timeout_seconds is None
        and max_workers is None
        and new_status is None
        and storage_state_ref is None
    ):
        raise AstaCliError(
            "Specify at least one field to update (--name, --types, --risk-approval, --timeout-seconds, --max-workers, --status, --storage-state-ref).",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="invalid_usage",
            error_code="missing_update_fields",
            command="project.update",
        )

    requested_status = new_status.lower() if new_status is not None else None
    if getattr(project, "status", "active") == "archived" and requested_status != "active":
        ensure_project_mutable(project, command="project.update", action="update project settings")

    changes: dict[str, dict[str, Any]] = {}
    scope_changed = False
    now_iso = datetime.now(UTC).isoformat().replace("+00:00", "Z")

    if name is not None:
        cleaned_name = name.strip()
        if not cleaned_name:
            raise AstaCliError(
                "Project name cannot be empty.",
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="invalid_usage",
                error_code="invalid_name",
                command="project.update",
            )
        if cleaned_name != project.name:
            changes["name"] = {"old": project.name, "new": cleaned_name}
            project.name = cleaned_name

    if scope_types:
        try:
            normalized_types = normalize_scope_types(list(scope_types))
        except ValueError as exc:
            raise AstaCliError(
                str(exc),
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="invalid_usage",
                error_code="invalid_scope",
                command="project.update",
            ) from exc
        if normalized_types != list(project.scope.types):
            changes["scope_types"] = {"old": list(project.scope.types), "new": normalized_types}
            project.scope.types = normalized_types
            scope_changed = True

    if risk_approval is not None:
        normalized_risk = risk_approval.lower()
        if normalized_risk != project.scope.risk_approval:
            changes["risk_approval"] = {
                "old": project.scope.risk_approval,
                "new": normalized_risk,
            }
            project.scope.risk_approval = normalized_risk
            scope_changed = True

    if timeout_seconds is not None:
        if timeout_seconds <= 0:
            raise AstaCliError(
                "--timeout-seconds must be greater than 0.",
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="invalid_usage",
                error_code="invalid_config",
                command="project.update",
            )
        if timeout_seconds != project.config.timeout_seconds:
            changes["timeout_seconds"] = {
                "old": project.config.timeout_seconds,
                "new": timeout_seconds,
            }
            project.config.timeout_seconds = timeout_seconds

    if max_workers is not None:
        if max_workers < 1 or max_workers > MAX_WORKERS_LIMIT:
            raise AstaCliError(
                f"--max-workers must be between 1 and {MAX_WORKERS_LIMIT}.",
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="invalid_usage",
                error_code="invalid_config",
                command="project.update",
            )
        if max_workers != project.config.max_workers:
            changes["max_workers"] = {"old": project.config.max_workers, "new": max_workers}
            project.config.max_workers = max_workers

    if requested_status is not None:
        old_status = getattr(project, "status", "active")
        if requested_status != old_status:
            changes["status"] = {"old": old_status, "new": requested_status}
        project.status = requested_status
        project.archived_at = (
            (getattr(project, "archived_at", None) or now_iso)
            if requested_status == "archived"
            else None
        )

    if storage_state_ref is not None:
        from asta.models import save_project_storage_state_ref

        try:
            save_project_storage_state_ref(project, storage_state_ref)
        except ValueError as exc:
            raise AstaCliError(
                str(exc),
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="invalid_usage",
                error_code="invalid_config",
                command="project.update",
            ) from exc
        changes["storage_state_ref"] = {"new": storage_state_ref}
        scope_changed = True

    if scope_changed:
        from asta.capability import CapabilityRegistry
        from asta.recommendation import RecommendationReviewWorkflow

        workflow = RecommendationReviewWorkflow(CapabilityRegistry(), workspace_path)
        invalidated = False
        for binding in workflow.binding_manager.bindings.values():
            if binding.project_name == project.name and binding.valid:
                workflow.binding_manager.invalidate_binding(
                    binding.binding_id,
                    "Project scope or risk approval updated; regenerate plan and re-approve.",
                )
                invalidated = True
        if invalidated:
            workflow._save_to_workspace()

    project.updated_at = now_iso
    project.save(workspace_path)
    pm = PersistenceManager(workspace_path)
    pm.sync_project_record(project)

    audit = AuditFacade(pm.db_path)
    audit.logger.log_event(
        event_type=AuditEventType.PROJECT_UPDATED,
        severity=AuditSeverity.INFO,
        actor_type=AuditActorType.USER,
        actor_id="cli-user",
        actor_source="cli",
        entity_type="project",
        entity_id=project.id,
        action="update_project",
        reason="Updated registered ASTA project settings/lifecycle status.",
        metadata={"changes": changes, "scope_changed": scope_changed},
    )

    data = {
        "project_id": project.id,
        "name": project.name,
        "source_path": project.source_path,
        "status": project.status,
        "archived_at": project.archived_at,
        "scope_types": list(project.scope.types),
        "risk_approval": project.scope.risk_approval,
        "timeout_seconds": project.config.timeout_seconds,
        "max_workers": project.config.max_workers,
        "changes": changes,
    }
    if not json_mode:
        click.echo(f"Project updated: {project.name} ({project.id})")
        click.echo(f"  Status: {project.status}")
        click.echo(f"  Scope: {project.scope.types} (risk={project.scope.risk_approval})")
        if scope_changed:
            click.echo("  Prior approval bindings invalidated; regenerate plan with 'asta plan'.")
    finish_command(
        json_mode=json_mode,
        command="project.update",
        status="updated",
        exit_code=EXIT_SUCCESS,
        data=data,
    )


@click.command("archive")
@click.argument("path", type=str, required=False)
@click.option("--json", "json_mode", is_flag=True, help="Output structured JSON.")
def project_archive(path: str | None, json_mode: bool) -> None:
    """Archive a project so historical data remains readable while mutations/runs are blocked."""
    workspace_path = resolve_workspace_path()
    project, _ = resolve_project_for_cli(
        path, workspace_path, json_mode=json_mode, command="project.archive"
    )
    pm = PersistenceManager(workspace_path)
    if pm.has_active_run_for_project(project.id):
        raise AstaCliError(
            f"Cannot archive project '{project.name}' while an active run is still executing.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="blocked",
            error_code="active_run_present",
            data={"project_id": project.id, "project_name": project.name},
            command="project.archive",
        )

    already_archived = getattr(project, "status", "active") == "archived"
    now_iso = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    if not already_archived:
        project.status = "archived"
        project.archived_at = now_iso
        project.updated_at = now_iso
        project.save(workspace_path)
        pm.sync_project_record(project)
        AuditFacade(pm.db_path).logger.log_event(
            event_type=AuditEventType.PROJECT_ARCHIVED,
            severity=AuditSeverity.INFO,
            actor_type=AuditActorType.USER,
            actor_id="cli-user",
            actor_source="cli",
            entity_type="project",
            entity_id=project.id,
            action="archive_project",
            reason="Archived project for read-only history retention.",
            metadata={"archived_at": project.archived_at, "project_name": project.name},
        )

    data = {
        "project_id": project.id,
        "name": project.name,
        "source_path": project.source_path,
        "status": project.status,
        "archived_at": project.archived_at,
        "already_archived": already_archived,
    }
    if not json_mode:
        if already_archived:
            click.echo(f"Project '{project.name}' is already archived (read-only).")
        else:
            click.echo(f"Project archived: {project.name} ({project.id})")
            click.echo(
                "  History/status/reports remain readable; new runs/plans/approvals are blocked."
            )
    finish_command(
        json_mode=json_mode,
        command="project.archive",
        status="archived",
        exit_code=EXIT_SUCCESS,
        data=data,
    )


def delete_project_state(
    project: Project,
    workspace_path: Path,
    *,
    actor_id: str = "cli-user",
    actor_source: str = "cli",
) -> dict[str, Any]:
    """Delete ASTA-owned DB records, workspace artifacts, reports, and bindings for a project."""
    pm = PersistenceManager(workspace_path)
    project_dir = workspace_path / ".asta" / "projects" / project.id
    extra_run_ids, extra_attempt_ids = _collect_project_run_and_attempt_ids(project_dir)

    if pm.has_active_run_for_project(project.id, extra_run_ids=sorted(extra_run_ids)):
        raise RuntimeError(
            f"Cannot delete project '{project.name}' while an active run is still executing."
        )

    db_summary = pm.delete_project_data(
        project.id,
        extra_run_ids=sorted(extra_run_ids),
        extra_attempt_ids=sorted(extra_attempt_ids),
    )

    all_run_ids = set(db_summary["deleted_run_ids"]) | extra_run_ids
    reports_root = (workspace_path / "reports").resolve()
    removed_report_dirs: list[str] = []
    for rid in sorted(all_run_ids):
        candidate = (reports_root / rid).resolve()
        if candidate.is_relative_to(reports_root) and candidate.is_dir():
            shutil.rmtree(candidate)
            removed_report_dirs.append(str(candidate))

    if project_dir.is_dir():
        shutil.rmtree(project_dir)

    pruned_bindings = _prune_approval_bindings_for_project(
        workspace_path, project.name, project.source_path
    )

    AuditFacade(pm.db_path).logger.log_event(
        event_type=AuditEventType.PROJECT_DELETED,
        severity=AuditSeverity.WARNING,
        actor_type=AuditActorType.USER,
        actor_id=actor_id,
        actor_source=actor_source,
        entity_type="project",
        entity_id=project.id,
        action="delete_project",
        reason="Deleted ASTA-owned project data without modifying target source tree.",
        metadata={
            "project_name": project.name,
            "deleted_run_ids": sorted(all_run_ids),
            "removed_artifact_hashes": db_summary["removed_artifact_hashes"],
            "retained_shared_hashes": db_summary["retained_shared_hashes"],
            "pruned_bindings": pruned_bindings,
        },
    )

    return {
        "project_id": project.id,
        "name": project.name,
        "source_path": project.source_path,
        "deleted_run_ids": sorted(all_run_ids),
        "removed_artifact_hashes": db_summary["removed_artifact_hashes"],
        "retained_shared_hashes": db_summary["retained_shared_hashes"],
        "removed_report_dirs": removed_report_dirs,
        "pruned_bindings": pruned_bindings,
        "target_source_untouched": True,
    }


@click.command("delete")
@click.argument("path", type=str, required=False)
@click.option(
    "--confirm-delete",
    "--confirm",
    "confirm_delete",
    is_flag=True,
    help="Confirm removal of ASTA project state (required in --json / non-interactive mode).",
)
@click.option("--json", "json_mode", is_flag=True, help="Output structured JSON.")
def project_delete(path: str | None, confirm_delete: bool, json_mode: bool) -> None:
    """Remove ASTA-owned state for a project without touching target source files."""
    workspace_path = resolve_workspace_path()
    project, _ = resolve_project_for_cli(
        path, workspace_path, json_mode=json_mode, command="project.delete"
    )
    pm = PersistenceManager(workspace_path)
    project_dir = workspace_path / ".asta" / "projects" / project.id
    extra_run_ids, _ = _collect_project_run_and_attempt_ids(project_dir)

    if pm.has_active_run_for_project(project.id, extra_run_ids=sorted(extra_run_ids)):
        raise AstaCliError(
            f"Cannot delete project '{project.name}' while an active run is still executing.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="blocked",
            error_code="active_run_present",
            data={"project_id": project.id, "project_name": project.name},
            command="project.delete",
        )

    if not confirm_delete:
        if json_mode:
            raise AstaCliError(
                "Explicit confirmation required: pass --confirm-delete with --json.",
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="confirmation_required",
                error_code="confirmation_required",
                data={"project_id": project.id, "project_name": project.name},
                command="project.delete",
            )
        confirmed = click.confirm(
            f"Delete ASTA workspace data for '{project.name}' ({project.id})? Target source at '{project.source_path}' will NOT be modified.",
            default=False,
        )
        if not confirmed:
            raise AstaCliError(
                "Project deletion declined; no state was removed.",
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="declined",
                error_code="confirmation_declined",
                data={"project_id": project.id, "project_name": project.name},
                command="project.delete",
            )

    try:
        data = delete_project_state(project, workspace_path)
    except RuntimeError as exc:
        raise AstaCliError(
            str(exc),
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="blocked",
            error_code="active_run_present",
            data={"project_id": project.id, "project_name": project.name},
            command="project.delete",
        ) from exc

    if not json_mode:
        click.echo(f"Deleted ASTA project data for '{project.name}' ({project.id}).")
        click.echo(f"  Target source untouched: {project.source_path}")
    finish_command(
        json_mode=json_mode,
        command="project.delete",
        status="deleted",
        exit_code=EXIT_SUCCESS,
        data=data,
    )
