"""ASTA heal command: bounded ERROR-only self-healing for draft bundles (ASTA-301, ASTA-302)."""

from __future__ import annotations

from pathlib import Path

import click

from asta.ai.healer import HealOutcome, SelfHealingEngine
from asta.commands import common as cmd_common
from asta.commands.common import (
    EXIT_BLOCKED_OR_INVALID,
    EXIT_FAILED,
    EXIT_SUCCESS,
    AstaCliError,
    finish_command,
    resolve_project_for_cli,
)
from asta.draft_manifest import DRAFT_MANIFEST_FILENAME
from asta.models import resolve_workspace_path


def _resolve_default_draft_dir(
    workspace_path: Path, resolved_path: Path, project_id: str, plan_hash: str | None, intake_mode: str
) -> Path:
    base = (
        Path(workspace_path) / ".asta" / "projects" / project_id / "drafts"
        if intake_mode == "black_box"
        else Path(resolved_path) / ".asta" / "drafts"
    )
    candidates: list[Path] = []
    if plan_hash:
        candidates.append(base / plan_hash)
    candidates.append(base)
    for cand in candidates:
        if (cand / DRAFT_MANIFEST_FILENAME).is_file():
            return cand
    if base.is_dir():
        manifests = sorted(
            base.rglob(DRAFT_MANIFEST_FILENAME),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if manifests:
            return manifests[0].parent
    return base


@click.command(
    "heal",
    help="Verify and repair broken imports/syntax/fixtures in .asta/drafts/ inside Docker.",
)
@click.argument("path", type=str, required=False)
@click.option(
    "--draft-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Draft bundle directory to verify and heal (defaults to active project draft bundle).",
)
@click.option(
    "--output-dir",
    "-o",
    type=click.Path(path_type=Path),
    default=None,
    help="Optional target directory for healed drafts (default: update --draft-dir after verification).",
)
@click.option(
    "--max-attempts",
    type=click.IntRange(1, 5),
    default=3,
    show_default=True,
    help="Maximum bounded repair attempts.",
)
@click.option(
    "--max-wall-clock",
    type=click.IntRange(5, 900),
    default=180,
    show_default=True,
    help="Hard wall-clock budget in seconds.",
)
@click.option(
    "--max-tokens",
    type=click.IntRange(100, 200000),
    default=None,
    help="Optional cumulative token limit for heal repair calls.",
)
@click.option(
    "--allow-assertion-update",
    is_flag=True,
    default=False,
    help="Allow assertion updates or SUT mocks (explicit override; disabled by default per ASTA-302).",
)
@click.option("--model", "model_override", type=str, default=None, help="Override configured AI model.")
@click.option(
    "--ai/--no-ai",
    "ai_enabled",
    default=None,
    help="Enable or disable AI repair calls (default: auto when .asta/ai.toml is enabled).",
)
@click.option(
    "--yes",
    "confirm_remote_ai",
    is_flag=True,
    default=False,
    help="Confirm remote AI payload preview non-interactively.",
)
@click.option("--json", "json_mode", is_flag=True, help="Output structured JSON.")
def sta_heal(
    path: str | None,
    draft_dir: Path | None,
    output_dir: Path | None,
    max_attempts: int = 3,
    max_wall_clock: int = 180,
    max_tokens: int | None = None,
    allow_assertion_update: bool = False,
    model_override: str | None = None,
    ai_enabled: bool | None = None,
    confirm_remote_ai: bool = False,
    json_mode: bool = False,
) -> None:
    """Run bounded self-healing on a draft bundle inside DockerSandbox."""
    workspace_path = resolve_workspace_path()
    project, resolved_path = resolve_project_for_cli(
        path, workspace_path, json_mode=json_mode, command="heal"
    )
    cur_plan = project.get_current_plan(workspace_path)
    plan_hash = cur_plan.content_hash[:12] if cur_plan is not None else None
    target_draft_dir = draft_dir or _resolve_default_draft_dir(
        workspace_path,
        Path(resolved_path),
        project.id,
        plan_hash,
        getattr(project, "intake_mode", "local"),
    )
    if not (Path(target_draft_dir) / DRAFT_MANIFEST_FILENAME).is_file():
        raise AstaCliError(
            f"Draft bundle manifest not found under {target_draft_dir}. Run 'asta draft' first.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="invalid_usage",
            error_code="draft_not_found",
            command="heal",
        )

    llm_client, effective_ai, confirm_remote_cb = cmd_common.maybe_init_llm_client_with_consent(
        workspace_path,
        Path(resolved_path),
        ai_enabled=ai_enabled,
        json_mode=json_mode,
        purpose="self-healing test drafts",
        model_override=model_override,
        confirm_remote_ai=confirm_remote_ai,
    )

    try:
        heal_res = SelfHealingEngine(workspace_path).heal_draft_bundle(
            project=project,
            draft_dir=target_draft_dir,
            output_dir=output_dir,
            max_attempts=max_attempts,
            max_wall_clock_seconds=max_wall_clock,
            max_tokens=max_tokens,
            allow_assertion_update=allow_assertion_update,
            llm_client=llm_client,
            ai_enabled=effective_ai,
            confirm_remote_cb=confirm_remote_cb,
        )
    except (ValueError, OSError) as exc:
        raise AstaCliError(
            f"Draft bundle integrity validation failed: {exc}",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="invalid_drafts",
            error_code="draft_integrity_failed",
            command="heal",
        ) from exc

    payload = heal_res.model_dump(mode="json")
    if heal_res.outcome == HealOutcome.DOCKER_UNAVAILABLE:
        raise AstaCliError(
            heal_res.message or "Docker worker unavailable; cannot run self-healing.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="blocked",
            error_code="docker_unavailable",
            data=payload,
            command="heal",
        )
    if heal_res.outcome == HealOutcome.AI_DISABLED:
        raise AstaCliError(
            heal_res.message or "AI healing is disabled or unconfigured.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="blocked",
            error_code="ai_disabled",
            data=payload,
            command="heal",
        )

    exit_code = (
        EXIT_SUCCESS
        if heal_res.outcome in (HealOutcome.HEALED, HealOutcome.ALREADY_PASSING)
        else EXIT_FAILED
    )
    if not json_mode:
        click.echo(f"Self-Heal Result ({heal_res.outcome.value}): {heal_res.message}")
        click.echo(
            f"Draft directory: {heal_res.draft_dir} "
            f"(attempts: {heal_res.attempts_used}/{heal_res.max_attempts}, tokens: {heal_res.tokens_used})"
        )
        if heal_res.app_bug_findings:
            click.echo(f"App bugs detected ({len(heal_res.app_bug_findings)}; assertions left intact):")
            for bug in heal_res.app_bug_findings[:5]:
                click.echo(f"  - {bug.test_name}: {bug.message}")
        if heal_res.converged:
            click.echo(
                f"Next: asta plan {resolved_path} --include-drafts {heal_res.draft_dir}  ->  "
                f"asta approve {resolved_path} --include-drafts {heal_res.draft_dir} --confirm-all"
            )

    finish_command(
        json_mode=json_mode,
        command="heal",
        status=heal_res.outcome.value,
        exit_code=exit_code,
        data=payload,
    )
