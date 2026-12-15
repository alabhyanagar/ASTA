"""Generate deterministic Markdown and versioned JSON reports from saved runs."""

from __future__ import annotations

from pathlib import Path

import click

from asta.commands.common import (
    EXIT_BLOCKED_OR_INVALID,
    EXIT_SUCCESS,
    AstaCliError,
    finish_command,
)
from asta.models import Project, resolve_workspace_path
from asta.reporting import ReportComposer, ReportError


@click.command("report", help="Generate Markdown and versioned JSON reports from a saved run")
@click.argument("path", required=False, type=str)
@click.option(
    "--run-id",
    default=None,
    help="Target run ID, prefix, or run name (default: latest matching run).",
)
@click.option(
    "--format",
    "report_format",
    type=str,
    default="all",
    show_default=True,
    help="Report format(s): all, markdown, json, html, junit, sarif, csv, pdf (comma-separated allowed).",
)
@click.option("--output-dir", type=click.Path(file_okay=False, path_type=Path), default=None)
@click.option(
    "--replay",
    is_flag=True,
    help="Rebuild reports from saved results and verify stored evidence; never starts a worker.",
)
@click.option("--json", "json_mode", is_flag=True, help="Output structured JSON.")
def sta_report(
    path: str | None,
    run_id: str | None,
    report_format: str,
    output_dir: Path | None,
    replay: bool,
    json_mode: bool,
) -> None:
    """Create run reports without rerunning project code."""
    if replay and not run_id:
        raise AstaCliError(
            "--replay requires --run-id so the replay is bound to one saved run.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="invalid_usage",
            error_code="missing_run_id",
            command="report",
        )

    workspace_path = resolve_workspace_path()
    _ = Project.get_runs(workspace_path)
    project_arg: Path | None = None
    if path is not None:
        resolved = Project.load(path, workspace_path)
        if resolved is None:
            raise AstaCliError(
                "Project not found. Run 'asta project add' first.",
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="not_found",
                error_code="project_not_found",
                data={"project_path": path},
                command="report",
            )
        project_arg = Path(resolved.source_path)

    composer = ReportComposer(workspace_path)
    try:
        selected = composer.select_run(run_id=run_id, project_path=project_arg)
    except ReportError as exc:
        raise AstaCliError(
            str(exc),
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="ambiguous",
            error_code="ambiguous_run_reference",
            data={"run_id": run_id},
            command="report",
        ) from exc
    if selected is None:
        if run_id:
            raise AstaCliError(
                f"No saved run found with ID '{run_id}'.",
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="not_found",
                error_code="run_not_found",
                data={"run_id": run_id},
                command="report",
            )
        if not json_mode:
            click.echo("  No runs found to generate report from.")
            click.echo("  Use 'asta project add' and 'asta run' first.")
            click.echo("  Or use 'asta status' to check for prior runs.")
        finish_command(
            json_mode=json_mode,
            command="report",
            status="not_found",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            data={"run_id": run_id},
            error_message="No runs found to generate report from." if json_mode else None,
            error_code="no_runs",
        )
        return

    allowed_formats = {"all", "markdown", "json", "html", "junit", "sarif", "csv", "pdf"}
    requested_formats = [item.strip().lower() for item in report_format.split(",") if item.strip()]
    if not requested_formats or any(fmt not in allowed_formats for fmt in requested_formats):
        raise AstaCliError(
            f"Invalid --format '{report_format}'. Choose from: {', '.join(sorted(allowed_formats))}.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="invalid_usage",
            error_code="invalid_format",
            command="report",
        )

    summary, project = selected
    try:
        if "all" in requested_formats:
            generated = composer.generate(
                summary,
                project,
                report_format="all",
                output_dir=output_dir,
            )
        else:
            generated = []
            seen_paths: set[Path] = set()
            for fmt in requested_formats:
                for item in composer.generate(
                    summary,
                    project,
                    report_format=fmt,
                    output_dir=output_dir,
                ):
                    if item.path not in seen_paths:
                        seen_paths.add(item.path)
                        generated.append(item)
    except (ReportError, OSError, ValueError, RuntimeError) as exc:
        raise AstaCliError(
            str(exc),
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="report_error",
            error_code="report_error",
            data={"run_id": summary.get("run_id")},
            command="report",
        ) from exc

    unmeasured = summary.get("unmeasured") or {
        "coverage": "not measured",
        "mutation_score": "not measured",
    }
    data = {
        "run_id": summary.get("run_id"),
        "run_status": summary.get("status"),
        "verdict": summary.get("verdict") or "No result",
        "quality_disposition": summary.get("quality_disposition"),
        "quality_reason": summary.get("quality_reason"),
        "partial_reason": summary.get("partial_reason"),
        "excluded_checks": summary.get("excluded_checks", []),
        "replay": replay,
        "unmeasured": unmeasured,
        "generated_reports": [
            {
                "path": str(item.path),
                "sha256": item.sha256,
                "artifact_id": item.artifact_id,
                "artifact_type": item.artifact_type,
            }
            for item in generated
        ],
    }

    if not json_mode:
        if replay:
            click.echo(
                "Replay used the saved run snapshot and integrity-checked evidence; no worker was started."
            )
        click.echo(f"Report run: {summary.get('run_id')}")
        click.echo(f"Verdict: {summary.get('verdict') or 'No result'}")
        if summary.get("excluded_checks"):
            click.echo(f"Excluded checks: {', '.join(summary['excluded_checks'])}")
        click.echo(
            f"Measurements: coverage={unmeasured.get('coverage', 'not measured')}; "
            f"mutation_score={unmeasured.get('mutation_score', 'not measured')}"
        )
        click.echo("Generated reports:")
        for item in generated:
            click.echo(f"  {item.path}  SHA-256: {item.sha256}  Artifact: {item.artifact_id}")

    finish_command(
        json_mode=json_mode,
        command="report",
        status="ok",
        exit_code=EXIT_SUCCESS,
        data=data,
    )
