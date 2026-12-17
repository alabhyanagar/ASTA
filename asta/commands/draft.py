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
    maybe_init_llm_client,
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
@click.option(
    "--import-spec",
    "import_specs",
    multiple=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="Import manual/codegen Playwright .spec.ts/.spec.js file(s) into workspace specs (repeatable).",
)
@click.option("--json", "json_mode", is_flag=True, help="Output structured JSON")
@click.option(
    "--ai",
    "ai_enabled",
    is_flag=True,
    default=False,
    help="Use AI to normalize spec oracles and enhance draft generation (requires [ai].enabled=true in asta.toml).",
)
def sta_draft(
    path: str | None,
    output_dir: Path | None,
    spec_files: tuple[Path, ...],
    import_specs: tuple[Path, ...],
    json_mode: bool,
    ai_enabled: bool,
) -> None:
    """Generate test drafts from gap analysis for review and approval."""
    workspace_path = resolve_workspace_path()
    project, resolved_path = resolve_project_for_cli(
        path, workspace_path, json_mode=json_mode, command="draft"
    )

    llm_client, effective_ai = maybe_init_llm_client(
        workspace_path,
        Path(resolved_path),
        ai_enabled=ai_enabled,
        json_mode=json_mode,
        purpose="AI enhancement",
    )

    oracles = []
    if spec_files:
        from asta.oracle_extractor import extract_oracles_from_files, save_project_oracles

        try:
            bundle = extract_oracles_from_files(
                list(spec_files),
                llm_client=llm_client,
                ai_enabled=effective_ai,
                project_id=project.id,
            )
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

    from asta.adapters.playwright_crawler import (
        import_workspace_playwright_specs,
        load_page_contexts,
    )
    from asta.inspection import load_project_context

    imported_specs: list[str] = []
    if import_specs:
        try:
            imported_specs = import_workspace_playwright_specs(
                workspace_path, project.id, import_specs
            )
        except ValueError as exc:
            raise AstaCliError(
                str(exc),
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="invalid_usage",
                error_code="invalid_playwright_spec",
                command="draft",
            ) from exc

    page_contexts = load_page_contexts(workspace_path, project.id)
    context_bundle = load_project_context(workspace_path, project.id)
    default_out = (
        Path(workspace_path) / ".asta" / "projects" / project.id / "drafts"
        if getattr(project, "intake_mode", "local") == "black_box"
        else Path(resolved_path) / ".asta" / "drafts"
    )
    effective_out = output_dir or default_out

    # Run gap analysis and generate drafts
    try:
        gap_analysis, draft_result = analyze_and_draft(
            str(resolved_path),
            str(effective_out),
            oracles=oracles,
            page_contexts=page_contexts,
            context_bundle=context_bundle,
            intake_mode=getattr(project, "intake_mode", "local"),
            target_url=getattr(project, "target_url", None),
            llm_client=llm_client,
            ai_enabled=effective_ai,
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
                "page_contexts_count": len(page_contexts),
                "imported_specs": imported_specs,
            },
        )
        return

    output_path = effective_out
    click.echo(f"Test Draft Generation for {resolved_path}")
    click.echo(f"Output directory: {output_path}")
    if imported_specs:
        click.echo(f"Imported workspace Playwright spec(s): {', '.join(imported_specs)}")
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
