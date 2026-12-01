"""Generate deterministic Markdown and versioned JSON reports from saved runs."""

from __future__ import annotations

from pathlib import Path

import click

from asta.models import Project, resolve_workspace_path
from asta.reporting import ReportComposer, ReportError


@click.command("report", help="Generate Markdown and versioned JSON reports from a saved run")
@click.argument(
    "path", required=False, type=click.Path(file_okay=False, path_type=Path, exists=False)
)
@click.option(
    "--run-id", default=None, help="Report a specific saved run (default: latest matching run)."
)
@click.option(
    "--format",
    "report_format",
    type=click.Choice(["markdown", "json", "all"]),
    default="all",
    show_default=True,
)
@click.option("--output-dir", type=click.Path(file_okay=False, path_type=Path), default=None)
@click.option(
    "--replay",
    is_flag=True,
    help="Rebuild reports from saved results and verify stored evidence; never starts a worker.",
)
def sta_report(
    path: Path | None, run_id: str | None, report_format: str, output_dir: Path | None, replay: bool
) -> None:
    """Create run reports without rerunning project code."""
    if replay and not run_id:
        raise click.ClickException(
            "--replay requires --run-id so the replay is bound to one saved run."
        )

    workspace_path = resolve_workspace_path()
    saved_runs = Project.get_runs(workspace_path)
    composer = ReportComposer(workspace_path)
    if not saved_runs:
        click.echo("  No runs found to generate report from.")
        click.echo("  Use 'asta project add' and 'asta run' first.")
        click.echo("  Or use 'asta status' to check for prior runs.")
        return

    selected = composer.select_run(run_id=run_id, project_path=path)
    if selected is None:
        if run_id:
            raise click.ClickException(f"No saved run found with ID '{run_id}'.")
        click.echo("  No runs found to generate report from.")
        click.echo("  Use 'asta project add' and 'asta run' first.")
        click.echo("  Or use 'asta status' to check for prior runs.")
        return

    summary, project = selected
    try:
        generated = composer.generate(
            summary,
            project,
            report_format=report_format,
            output_dir=output_dir,
        )
    except (ReportError, OSError, ValueError, RuntimeError) as exc:
        raise click.ClickException(str(exc)) from exc

    if replay:
        click.echo(
            "Replay used the saved run snapshot and integrity-checked evidence; no worker was started."
        )
    click.echo(f"Report run: {summary.get('run_id')}")
    click.echo(f"Verdict: {summary.get('verdict') or 'No result'}")
    unmeasured = summary.get("unmeasured") or {
        "coverage": "not measured",
        "mutation_score": "not measured",
    }
    click.echo(
        f"Measurements: coverage={unmeasured.get('coverage', 'not measured')}; "
        f"mutation_score={unmeasured.get('mutation_score', 'not measured')}"
    )
    click.echo("Generated reports:")
    for item in generated:
        click.echo(f"  {item.path}  SHA-256: {item.sha256}  Artifact: {item.artifact_id}")
