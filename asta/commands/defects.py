"""ASTA defects command (G4 §3.4): list/show/export/close/severity.

Defects are synced deterministically (idempotently) from the stored
per-case results of the selected/latest run before every action, so
``asta defects`` works whether or not ``asta report`` ran first.
Close and severity confirmation are user actions only.
"""

from __future__ import annotations

from pathlib import Path

import click

from asta.commands.common import (
    EXIT_BLOCKED_OR_INVALID,
    EXIT_SUCCESS,
    AstaCliError,
    ensure_project_mutable,
    finish_command,
    resolve_project_for_cli,
)
from asta.defects.models import DEFECT_STATUSES, SEVERITIES
from asta.defects.service import (
    close_defect,
    export_defects_markdown,
    get_defect,
    list_defects,
    render_defect_markdown,
    set_defect_severity,
    sync_defects_from_report,
)
from asta.models import resolve_workspace_path
from asta.reporting import ReportComposer, ReportError


def _sync_from_run(
    workspace: Path,
    project: object,
    *,
    run_id: str | None,
    json_mode: bool,
) -> None:
    """Sync defects from stored case results of the selected run."""
    composer = ReportComposer(workspace)
    try:
        selected = composer.select_run(
            run_id=run_id,
            project_path=Path(str(getattr(project, "source_path", ""))),
        )
    except ReportError as exc:
        raise AstaCliError(
            str(exc), exit_code=EXIT_BLOCKED_OR_INVALID,
            status="ambiguous", error_code="ambiguous_run_reference",
            data={"run_id": run_id}, command="defects",
        ) from exc
    if selected is None:
        if run_id:
            raise AstaCliError(
                f"No saved run found with ID '{run_id}'.",
                exit_code=EXIT_BLOCKED_OR_INVALID, status="not_found",
                error_code="run_not_found", data={"run_id": run_id},
                command="defects",
            )
        return
    summary, project_dict = selected
    if str(summary.get("project_id") or project_dict.get("id")) != str(
        getattr(project, "id", "")
    ):
        return
    from asta.persistence import PersistenceManager

    report = composer.build_report(
        summary,
        project_dict,
        artifact_manager=PersistenceManager(workspace).artifact_manager,
    )
    sync_defects_from_report(
        workspace, str(project.id), report, summary=summary)


@click.command(
    "defects",
    help="List/show/export case-linked defect reports; close or "
         "confirm severity (user actions only)",
)
@click.argument("path", type=str, required=False)
@click.option("--list", "list_only", is_flag=True,
              help="List defects (default action).")
@click.option("--show", "show_id", type=str, default=None,
              help="Show one defect, e.g. --show DEF-001.")
@click.option("--export", "export_fmt", type=str, default=None,
              help="Export defects: md (DEF-###.md + index.md).")
@click.option("--output-dir", type=click.Path(file_okay=False, path_type=Path),
              default=None,
              help="Export directory (default: reports/defects/<project>).")
@click.option("--close", "close_id", type=str, default=None,
              help="Close a defect (user action), e.g. --close DEF-001.")
@click.option("--severity", "severity_pair", nargs=2, default=None,
              metavar="DEF_ID LEVEL",
              help="Confirm severity (user action), e.g. "
                   "--severity DEF-001 high.")
@click.option("--status", "status_filter", type=str, default=None,
              help="Filter list: open|retest_passed|still_failing|closed.")
@click.option("--run-id", type=str, default=None,
              help="Sync defects from this run instead of the latest.")
@click.option("--json", "json_mode", is_flag=True,
              help="Output structured JSON.")
def sta_defects(
    path: str | None,
    list_only: bool = False,
    show_id: str | None = None,
    export_fmt: str | None = None,
    output_dir: Path | None = None,
    close_id: str | None = None,
    severity_pair: tuple[str, str] | None = None,
    status_filter: str | None = None,
    run_id: str | None = None,
    json_mode: bool = False,
) -> None:
    workspace = resolve_workspace_path()
    project, _resolved = resolve_project_for_cli(
        path, workspace, json_mode=json_mode, command="defects")
    actions = [
        name for name, active in (
            ("show", show_id), ("export", export_fmt),
            ("close", close_id), ("severity", severity_pair),
        ) if active
    ]
    if len(actions) > 1:
        raise AstaCliError(
            "Choose one action: --show, --export, --close, or --severity.",
            exit_code=EXIT_BLOCKED_OR_INVALID, status="invalid_usage",
            error_code="defects_invalid", command="defects",
        )
    if status_filter and status_filter not in DEFECT_STATUSES:
        raise AstaCliError(
            f"--status must be one of {', '.join(DEFECT_STATUSES)}.",
            exit_code=EXIT_BLOCKED_OR_INVALID, status="invalid_usage",
            error_code="defects_invalid", command="defects",
        )
    if export_fmt and export_fmt.lower() not in ("md", "markdown"):
        raise AstaCliError(
            "--export supports md only.",
            exit_code=EXIT_BLOCKED_OR_INVALID, status="invalid_usage",
            error_code="defects_invalid", command="defects",
        )
    if severity_pair and severity_pair[1].lower() not in SEVERITIES:
        raise AstaCliError(
            f"Severity must be one of {', '.join(SEVERITIES)}.",
            exit_code=EXIT_BLOCKED_OR_INVALID, status="invalid_usage",
            error_code="defects_invalid", command="defects",
        )
    if close_id or severity_pair:
        ensure_project_mutable(
            project, command="defects",
            action="close/confirm severity on defects")

    try:
        _sync_from_run(workspace, project, run_id=run_id, json_mode=json_mode)
        data: dict = {}
        if show_id:
            defect = get_defect(workspace, project.id, show_id)
            if defect is None:
                raise AstaCliError(
                    f"Defect {show_id} not found for this project.",
                    exit_code=EXIT_BLOCKED_OR_INVALID, status="not_found",
                    error_code="defect_not_found",
                    data={"defect_id": show_id}, command="defects",
                )
            data = {"defect": defect.to_dict()}
            if not json_mode:
                click.echo(render_defect_markdown(defect))
        elif close_id:
            defect = close_defect(workspace, project.id, close_id)
            data = {"defect": defect.to_dict()}
            if not json_mode:
                click.echo(f"{defect.id} closed.")
        elif severity_pair:
            defect = set_defect_severity(
                workspace, project.id,
                severity_pair[0], severity_pair[1])
            data = {"defect": defect.to_dict()}
            if not json_mode:
                click.echo(
                    f"{defect.id} severity confirmed: "
                    f"{defect.severity_confirmed} "
                    f"(suggestion was {defect.severity_suggestion}).")
        elif export_fmt:
            defects = list_defects(
                workspace, project.id, status=status_filter)
            target_dir = output_dir or (
                workspace / "reports" / "defects" / project.id)
            written = export_defects_markdown(defects, target_dir)
            data = {
                "defects": [d.to_dict() for d in defects],
                "exported_files": [str(p) for p in written],
            }
            if not json_mode:
                click.echo(
                    f"Exported {len(defects)} defect(s) to {target_dir}:")
                for written_path in written:
                    click.echo(f"  {written_path}")
        else:
            defects = list_defects(
                workspace, project.id, status=status_filter)
            data = {"defects": [d.to_dict() for d in defects]}
            if not json_mode:
                if not defects:
                    click.echo(
                        "No defects recorded. Defects are created from "
                        "failed/error test cases when a report is built "
                        "or this command syncs the latest run.")
                else:
                    click.echo(f"Defects: {len(defects)}")
                    for defect in defects:
                        confirmed = (
                            " (user-confirmed)"
                            if defect.severity_confirmed
                            else " (suggested)")
                        click.echo(
                            f"  {defect.id} [{defect.status}/"
                            f"{defect.effective_severity}{confirmed}] "
                            f"{defect.case_id} {defect.title} "
                            f"(last seen {defect.last_seen_run})")
    except ValueError as exc:
        raise AstaCliError(
            str(exc), exit_code=EXIT_BLOCKED_OR_INVALID,
            status="invalid_usage", error_code="defects_invalid",
            command="defects",
        ) from exc

    finish_command(
        json_mode=json_mode, command="defects", status="ok",
        exit_code=EXIT_SUCCESS, data=data)
