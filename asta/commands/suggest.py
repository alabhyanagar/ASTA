"""ASTA suggest command: list coverage gaps with suggested test types."""

from __future__ import annotations

from pathlib import Path

import click

from asta.ai.gap_analysis import analyze_test_gaps
from asta.commands.common import (
    EXIT_BLOCKED_OR_INVALID,
    EXIT_SUCCESS,
    AstaCliError,
    finish_command,
    maybe_init_llm_client_with_consent,
    resolve_project_for_cli,
)
from asta.models import resolve_workspace_path


@click.command("suggest", help="List test coverage gaps with suggested test types")
@click.argument("path", type=str, required=False)
@click.option("--json", "json_mode", is_flag=True, help="Output structured JSON")
@click.option(
    "--ai/--no-ai",
    "ai_enabled",
    default=None,
    help="Enable or disable AI test gap enhancement (default: auto when .asta/ai.toml is enabled).",
)
@click.option(
    "--model",
    "model_override",
    type=str,
    default=None,
    help="Override configured AI model for this command.",
)
def sta_suggest(
    path: str | None,
    json_mode: bool,
    ai_enabled: bool | None = None,
    model_override: str | None = None,
) -> None:
    """Analyze project for test coverage gaps and suggest test types to add."""
    workspace_path = resolve_workspace_path()
    project, resolved_path = resolve_project_for_cli(
        path, workspace_path, json_mode=json_mode, command="suggest"
    )

    llm_client, effective_ai, confirm_remote_cb = maybe_init_llm_client_with_consent(
        workspace_path,
        Path(resolved_path),
        ai_enabled=ai_enabled,
        json_mode=json_mode,
        purpose="AI gap analysis",
        model_override=model_override,
    )

    from asta.adapters.playwright_crawler import load_page_contexts
    from asta.inspection import load_project_context
    from asta.oracle_extractor import load_project_oracles

    page_contexts = load_page_contexts(workspace_path, project.id)
    oracle_bundle = load_project_oracles(workspace_path, project.id)
    context_bundle = load_project_context(workspace_path, project.id)
    oracles = oracle_bundle.oracles if oracle_bundle is not None else []

    # Run gap analysis
    try:
        result = analyze_test_gaps(
            str(resolved_path),
            oracles=oracles,
            page_contexts=page_contexts,
            context_bundle=context_bundle,
            intake_mode=getattr(project, "intake_mode", "local"),
            target_url=getattr(project, "target_url", None),
            llm_client=llm_client,
            ai_enabled=effective_ai,
            confirm_remote_cb=confirm_remote_cb,
        )
    except Exception as exc:
        raise AstaCliError(
            f"Gap analysis failed: {exc}",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="analysis_failed",
            error_code="gap_analysis_failed",
            command="suggest",
        ) from exc

    if json_mode:
        finish_command(
            json_mode=json_mode,
            command="suggest",
            status="completed",
            exit_code=EXIT_SUCCESS,
            data=result.to_dict(),
        )
        return

    # Human-readable output
    if not result.gaps:
        click.echo("✓ No test coverage gaps detected!")
        click.echo(f"Stacks detected: {', '.join(result.stacks)}")
        click.echo("Existing coverage:")
        for test_type, count in result.existing_coverage.items():
            click.echo(f"  {test_type}: {count} test file(s)")
        finish_command(
            json_mode=json_mode,
            command="suggest",
            status="completed",
            exit_code=EXIT_SUCCESS,
            data=result.to_dict(),
        )
        return

    click.echo(f"Test Gap Analysis for {resolved_path}")
    click.echo(f"Stacks detected: {', '.join(result.stacks)}")
    click.echo()

    if result.gaps:
        click.echo(f"Found {len(result.gaps)} gap(s):")
        for i, gap in enumerate(result.gaps, 1):
            severity_marker = {"high": "🔴", "medium": "🟡", "low": "🟢"}.get(gap.get("severity", "low"), "⚪")
            click.echo(f"  {i}. {severity_marker} [{gap.get('severity', 'low').upper()}] {gap['description']}")
            click.echo(f"     Type: {gap['type']}, Stack: {gap.get('stack', 'general')}")

    if result.suggested_checks:
        click.echo()
        click.echo(f"Suggested {len(result.suggested_checks)} test draft(s):")
        for i, check in enumerate(result.suggested_checks, 1):
            if check:
                click.echo(f"  {i}. {check.get('type', 'unknown')} → {check.get('file', 'unknown')}")
                click.echo(f"     {check.get('description', 'No description')}")

    click.echo()
    click.echo("Run 'asta draft' to generate test drafts for review.")

    finish_command(
        json_mode=json_mode,
        command="suggest",
        status="completed",
        exit_code=EXIT_SUCCESS,
        data=result.to_dict(),
    )
