"""ASTA draft command: generate test drafts for review."""

from __future__ import annotations

from pathlib import Path

import click

from asta.ai.gap_analysis import analyze_and_draft
from asta.commands.common import (
    EXIT_BLOCKED_OR_INVALID,
    EXIT_SUCCESS,
    AstaCliError,
    finish_command,
    resolve_project_for_cli,
)
from asta.models import resolve_workspace_path


@click.command("draft", help="Generate test drafts from gap analysis for review")
@click.argument("path", type=str, required=False)
@click.option("--output-dir", "-o", type=click.Path(path_type=Path), help="Output directory for drafts (default: .asta/drafts)")
@click.option(
    "--spec",
    "spec_files",
    multiple=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="Requirements, PRD, user-story, or Jira JSON spec file(s) to extract RequirementOracles from (repeatable).",
)
@click.option("--json", "json_mode", is_flag=True, help="Output structured JSON")
def sta_draft(
    path: str | None,
    output_dir: Path | None,
    spec_files: tuple[Path, ...],
    json_mode: bool,
) -> None:
    """Generate test drafts from gap analysis for review and approval."""
    workspace_path = resolve_workspace_path()
    project, resolved_path = resolve_project_for_cli(
        path, workspace_path, json_mode=json_mode, command="draft"
    )

    oracles = []
    if spec_files:
        from asta.oracle_extractor import extract_oracles_from_files, save_project_oracles

        try:
            bundle = extract_oracles_from_files(list(spec_files), project_id=project.id)
            save_project_oracles(workspace_path, project.id, bundle)
            oracles = bundle.oracles
        except Exception as exc:
            raise AstaCliError(
                f"Spec oracle extraction failed: {exc}",
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="invalid_usage",
                error_code="invalid_spec",
                command="draft",
            ) from exc
    else:
        from asta.oracle_extractor import load_project_oracles

        existing_bundle = load_project_oracles(workspace_path, project.id)
        if existing_bundle is not None:
            oracles = existing_bundle.oracles

    # Run gap analysis and generate drafts
    try:
        gap_analysis, draft_result = analyze_and_draft(
            str(resolved_path),
            str(output_dir) if output_dir else None,
            oracles=oracles,
        )
    except Exception as exc:
        raise AstaCliError(
            f"Draft generation failed: {exc}",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="generation_failed",
            error_code="draft_generation_failed",
            command="draft",
        ) from exc

    if json_mode:
        finish_command(
            json_mode=json_mode,
            command="draft",
            status="completed",
            exit_code=EXIT_SUCCESS,
            data={
                "gap_analysis": gap_analysis.to_dict(),
                "drafts": draft_result.to_dict(),
                "oracles_count": len(oracles),
            },
        )
        return

    output_path = output_dir or (resolved_path / ".asta" / "drafts")
    click.echo(f"Test Draft Generation for {resolved_path}")
    click.echo(f"Output directory: {output_path}")
    click.echo()

    if not draft_result.drafts:
        click.echo("No drafts generated (no gaps found or no suggestions).")
        finish_command(
            json_mode=json_mode,
            command="draft",
            status="completed",
            exit_code=EXIT_SUCCESS,
            data={"drafts": []},
        )
        return

    click.echo(f"Generated {len(draft_result.drafts)} draft(s):")
    for i, draft in enumerate(draft_result.drafts, 1):
        click.echo(f"  {i}. {draft['type']} → {draft['file']}")
        click.echo(f"     {draft.get('description', 'No description')}")

    click.echo()
    click.echo(f"Drafts written to: {output_path.resolve()}")
    click.echo("Review drafts before adding to your project.")

    finish_command(
        json_mode=json_mode,
        command="draft",
        status="completed",
        exit_code=EXIT_SUCCESS,
        data={"drafts": draft_result.to_dict()},
    )
