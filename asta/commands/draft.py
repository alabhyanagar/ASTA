"""ASTA draft command: generate test drafts for review."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import click

from asta.ai.generator import DraftGenerator
from asta.ai.healer import SelfHealingEngine
from asta.commands import common as cmd_common
from asta.commands.common import (
    EXIT_BLOCKED_OR_INVALID,
    EXIT_SUCCESS,
    AstaCliError,
    finish_command,
    resolve_project_for_cli,
)
from asta.draft_manifest import load_and_verify_draft_dir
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
    "--ai/--no-ai",
    "ai_enabled",
    default=None,
    help="Enable or disable AI oracle normalization and draft synthesis (default: auto when .asta/ai.toml is enabled).",
)
@click.option(
    "--model",
    "model_override",
    type=str,
    default=None,
    help="Override configured AI model for this command.",
)
@click.option(
    "--focus",
    type=str,
    default=None,
    help="Focus test synthesis on a module, route, or capability.",
)
@click.option(
    "--max-files",
    type=click.IntRange(1, 50),
    default=5,
    show_default=True,
    help="Maximum number of draft files to synthesize.",
)
@click.option(
    "--auto-heal",
    is_flag=True,
    default=False,
    help="Run bounded ERROR-only self-healing in Docker after generating drafts (M3a).",
)
@click.option(
    "--max-heal-attempts",
    type=click.IntRange(1, 5),
    default=3,
    show_default=True,
    help="Maximum bounded repair attempts when --auto-heal is enabled.",
)
@click.option(
    "--allow-assertion-update",
    is_flag=True,
    default=False,
    help="Allow assertion updates or SUT mocks during --auto-heal (disabled by default).",
)
def sta_draft(
    path: str | None,
    output_dir: Path | None,
    spec_files: tuple[Path, ...],
    import_specs: tuple[Path, ...],
    json_mode: bool,
    ai_enabled: bool | None = None,
    model_override: str | None = None,
    focus: str | None = None,
    max_files: int = 5,
    auto_heal: bool = False,
    max_heal_attempts: int = 3,
    allow_assertion_update: bool = False,
) -> None:
    """Generate test drafts from gap analysis for review and approval."""
    workspace_path = resolve_workspace_path()
    project, resolved_path = resolve_project_for_cli(
        path, workspace_path, json_mode=json_mode, command="draft"
    )

    llm_client, effective_ai, confirm_remote_cb = cmd_common.maybe_init_llm_client_with_consent(
        workspace_path,
        Path(resolved_path),
        ai_enabled=ai_enabled,
        json_mode=json_mode,
        purpose="AI enhancement",
        model_override=model_override,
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
                confirm_remote_cb=confirm_remote_cb,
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

    from asta.configuration import load_project_configuration

    cfg_data = load_project_configuration(Path(resolved_path)) or {}
    raw_allowed = list((cfg_data.get("api") or {}).get("allowed_targets") or [])
    if getattr(project, "target_url", None):
        raw_allowed.append(str(project.target_url))

    # Run 4-step gap analysis + scenario matrix + draft synthesis pipeline
    cur_plan = project.get_current_plan(workspace_path)
    plan_hash = cur_plan.content_hash[:12] if cur_plan is not None else "unplanned"
    try:
        gap_analysis, manifest, bundle_dir = DraftGenerator().run_four_step_pipeline(
            project_path=Path(resolved_path),
            workspace_path=workspace_path,
            output_base_dir=effective_out,
            project_id=project.id,
            oracles=oracles,
            page_contexts=page_contexts,
            context_bundle=context_bundle,
            allowed_targets=raw_allowed or None,
            plan_hash=plan_hash,
            focus=focus,
            max_files=max_files,
            model_override=model_override,
            llm_client=llm_client,
            ai_enabled=effective_ai,
            confirm_remote_cb=confirm_remote_cb,
            intake_mode=getattr(project, "intake_mode", "local"),
            target_url=getattr(project, "target_url", None),
            ai_sub_dir=bool(
                (effective_ai or focus is not None or model_override is not None)
                and output_dir is None
            ),
        )
    except Exception as exc:
        raise AstaCliError(
            f"Draft generation failed: {exc}",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="generation_failed",
            error_code="draft_generation_failed",
            command="draft",
        ) from exc

    heal_payload: dict[str, Any] | None = None
    if auto_heal:
        heal_res = SelfHealingEngine(workspace_path).heal_draft_bundle(
            project=project,
            draft_dir=bundle_dir,
            max_attempts=max_heal_attempts,
            allow_assertion_update=allow_assertion_update,
            llm_client=llm_client,
            ai_enabled=effective_ai,
            confirm_remote_cb=confirm_remote_cb,
        )
        heal_payload = heal_res.model_dump(mode="json")
        if heal_res.bundle_sha256_after != manifest.bundle_sha256:
            manifest = load_and_verify_draft_dir(bundle_dir)

    draft_items = [
        {
            "type": entry.test_type,
            "file": entry.path,
            "stack": entry.stack,
            "description": (
                f"{entry.stack} {entry.test_type} draft ({entry.assertion_count} assertions)"
            ),
            "sha256": entry.sha256,
            "size_bytes": entry.size_bytes,
            "assertion_count": entry.assertion_count,
            "synthetic_data_used": entry.synthetic_data_used,
        }
        for entry in manifest.files
    ]
    drafts_payload = {
        "project_path": str(resolved_path),
        "drafts": draft_items,
    }

    if json_mode:
        finish_command(
            json_mode=json_mode,
            command="draft",
            status="completed",
            exit_code=EXIT_SUCCESS,
            data={
                "gap_analysis": gap_analysis.to_dict(),
                "drafts": drafts_payload,
                "draft_dir": str(bundle_dir),
                "bundle_sha256": manifest.bundle_sha256,
                "manifest": manifest.model_dump(),
                "oracles_count": len(oracles),
                "page_contexts_count": len(page_contexts),
                "imported_specs": imported_specs,
                **({"heal": heal_payload} if heal_payload is not None else {}),
            },
        )
        return

    output_path = bundle_dir
    click.echo(f"Test Draft Generation for {resolved_path}")
    click.echo(f"Output directory: {output_path}")
    click.echo(f"Generator mode: {manifest.generator_mode}")
    if imported_specs:
        click.echo(f"Imported workspace Playwright spec(s): {', '.join(imported_specs)}")
    click.echo()

    if not draft_items:
        click.echo("No drafts generated (no gaps found or no suggestions).")
        finish_command(
            json_mode=json_mode,
            command="draft",
            status="completed",
            exit_code=EXIT_SUCCESS,
            data={"drafts": [], "draft_dir": str(bundle_dir)},
        )
        return

    click.echo(f"Generated {len(draft_items)} draft(s):")
    for i, draft in enumerate(draft_items, 1):
        click.echo(f"  {i}. {draft['type']} → {draft['file']}")
        click.echo(f"     {draft.get('description', 'No description')}")

    click.echo()
    click.echo(f"Drafts written to: {output_path.resolve()}")
    if manifest.bundle_sha256:
        click.echo(f"Bundle SHA-256: {manifest.bundle_sha256}")
    if heal_payload is not None:
        click.echo(
            f"Auto-Heal ({heal_payload.get('outcome')}): {heal_payload.get('message', '')}"
        )
    click.echo("Review drafts before adding to your project.")

    finish_command(
        json_mode=json_mode,
        command="draft",
        status="completed",
        exit_code=EXIT_SUCCESS,
        data={
            "drafts": drafts_payload,
            "draft_dir": str(bundle_dir),
            "bundle_sha256": manifest.bundle_sha256,
            **({"heal": heal_payload} if heal_payload is not None else {}),
        },
    )
