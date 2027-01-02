"""ASTA understand/usecases commands (G1): index + use-case review."""

from __future__ import annotations

from pathlib import Path

import click

from asta.commands.common import (
    EXIT_BLOCKED_OR_INVALID,
    EXIT_SUCCESS,
    AstaCliError,
    ensure_project_mutable,
    finish_command,
    maybe_init_llm_client_with_consent,
    resolve_project_for_cli,
)
from asta.models import Project, resolve_workspace_path
from asta.understand.service import (
    approve_all_use_cases,
    set_use_case_status,
    understand_project,
)
from asta.understand.storage import load_use_cases


def _resolve(path: str | None, workspace: Path, *, json_mode: bool, command: str,
             confirm_ownership: bool = False) -> tuple[Project, str]:
    try:
        return resolve_project_for_cli(
            path, workspace, json_mode=json_mode, command=command
        )
    except AstaCliError:
        if confirm_ownership and path and Path(path).is_dir():
            from asta.models import project_add_command

            project = project_add_command(
                path, workspace_path=workspace, confirm_ownership=True
            )
            return project, str(Path(project.source_path).resolve())
        raise


def _print_bundle(bundle, *, show_evidence: bool = False) -> None:  # type: ignore[no-untyped-def]
    if bundle.notice:
        click.echo(bundle.notice)
    click.echo(
        f"Use cases: {len(bundle.use_cases)} "
        f"({sum(1 for u in bundle.use_cases if u.status == 'approved')} approved, "
        f"mode={bundle.mode})"
    )
    for case in bundle.use_cases:
        stale = " [stale: evidence changed, re-review]" if case.stale else ""
        click.echo(
            f"  {case.id} [{case.status}/{case.confidence}/{case.source}] "
            f"{case.title}{stale}"
        )
        if show_evidence:
            for ev in case.evidence:
                click.echo(f"      evidence: {ev.citation()}")


@click.command(
    "understand",
    help="Index codebase and extract use cases with evidence citations",
)
@click.argument("path", type=str, required=False)
@click.option("--spec", "spec_files", multiple=True, type=click.Path(exists=True),
              help="PRD/user-story/OpenAPI spec file(s) to include (repeatable).")
@click.option("--rebuild", is_flag=True, help="Full re-index instead of incremental.")
@click.option("--confirm-ownership", is_flag=True,
              help="Register the local project first if not yet added.")
@click.option("--ai/--no-ai", "ai_enabled", default=None,
              help="AI use-case enrichment (default: auto when .asta/ai.toml enabled).")
@click.option("--model", "model_override", type=str, default=None,
              help="Override configured AI model for this command.")
@click.option("--yes", "confirm_remote_ai", is_flag=True,
              help="Confirm remote AI payload preview non-interactively.")
@click.option("--json", "json_mode", is_flag=True, help="Output structured JSON.")
def sta_understand(
    path: str | None,
    spec_files: tuple[str, ...] = (),
    rebuild: bool = False,
    confirm_ownership: bool = False,
    ai_enabled: bool | None = None,
    model_override: str | None = None,
    confirm_remote_ai: bool = False,
    json_mode: bool = False,
) -> None:
    workspace = resolve_workspace_path()
    project, resolved = _resolve(
        path, workspace, json_mode=json_mode, command="understand",
        confirm_ownership=confirm_ownership,
    )
    ensure_project_mutable(project, command="understand", action="understand")
    llm_client, effective_ai, confirm_cb = maybe_init_llm_client_with_consent(
        workspace,
        Path(resolved),
        ai_enabled=ai_enabled,
        json_mode=json_mode,
        purpose="AI use-case enrichment",
        model_override=model_override,
        confirm_remote_ai=confirm_remote_ai,
    )
    try:
        index, bundle = understand_project(
            workspace,
            project,
            spec_files=[Path(p) for p in spec_files],
            rebuild=rebuild,
            llm_client=llm_client if effective_ai else None,
            confirm_remote_cb=confirm_cb,
        )
    except Exception as exc:
        raise AstaCliError(
            f"Understand failed: {exc}",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="understand_failed",
            error_code="understand_failed",
            command="understand",
        ) from exc
    from asta.protocols.discovery import aggregate_signals, signal_summary

    _signals = aggregate_signals(index)
    data = {
        "project_id": project.id,
        "protocol_async": signal_summary(_signals),
        "project_name": project.name,
        "index": {
            "index_hash": index.index_hash,
            "truncated": index.truncated,
            "omitted_files": index.omitted_files,
            **index.stats.model_dump(),
        },
        **bundle.to_dict(),
    }
    if json_mode:
        finish_command(json_mode=True, command="understand", status="completed",
                       exit_code=EXIT_SUCCESS, data=data)
        return
    s = index.stats
    click.echo(f"Indexed {project.name}: {s.files_indexed} files "
               f"(+{s.files_added} added, {s.files_changed} changed, "
               f"{s.files_removed} removed, {s.files_reused} reused), "
               f"{s.symbols} symbols, {s.routes} routes, {s.tests} existing tests")
    if index.truncated:
        click.echo(f"Warning: index truncated; {len(index.omitted_files)} file(s) omitted.")
    if _signals:
        click.echo(f"Protocol/async/M5d evidence: {len(_signals)} signal(s)")
        for signal in _signals[:20]:
            click.echo(
                f"  [{signal['group']}/{signal['kind']}] "
                f"{signal['name'] or '-'} ({signal['citation']})"
            )
        click.echo(
            "Design checks with: asta cases <project> --types api "
            "--techniques protocol (or integration/async, db_migration, authz, iac)"
        )
    _print_bundle(bundle)
    click.echo("Review with: asta usecases <project> --show UC-001 | --approve-all")
    finish_command(json_mode=False, command="understand", status="completed",
                   exit_code=EXIT_SUCCESS, data=data)


@click.command("usecases", help="List/review extracted use cases")
@click.argument("path", type=str, required=False)
@click.option("--show", "show_id", type=str, default=None, help="Show one use case in detail.")
@click.option("--approve", "approve_id", type=str, default=None)
@click.option("--reject", "reject_id", type=str, default=None)
@click.option("--approve-all", is_flag=True)
@click.option("--edit", "edit_id", type=str, default=None,
              help="Edit a use case (with --title/--goal); marks it edited.")
@click.option("--title", type=str, default=None)
@click.option("--goal", type=str, default=None)
@click.option("--status", "status_filter", type=str, default=None,
              help="Filter by status (proposed/approved/rejected/edited).")
@click.option("--json", "json_mode", is_flag=True, help="Output structured JSON.")
def sta_usecases(
    path: str | None,
    show_id: str | None = None,
    approve_id: str | None = None,
    reject_id: str | None = None,
    approve_all: bool = False,
    edit_id: str | None = None,
    title: str | None = None,
    goal: str | None = None,
    status_filter: str | None = None,
    json_mode: bool = False,
) -> None:
    workspace = resolve_workspace_path()
    project, _resolved = _resolve(
        path, workspace, json_mode=json_mode, command="usecases"
    )
    try:
        if approve_all:
            ensure_project_mutable(project, command="usecases", action="approve use cases")
            bundle = approve_all_use_cases(workspace, project.id)
        elif approve_id:
            ensure_project_mutable(project, command="usecases", action="approve use cases")
            bundle = set_use_case_status(workspace, project.id, approve_id, "approved")
        elif reject_id:
            ensure_project_mutable(project, command="usecases", action="reject use cases")
            bundle = set_use_case_status(workspace, project.id, reject_id, "rejected")
        elif edit_id:
            ensure_project_mutable(project, command="usecases", action="edit use cases")
            bundle = set_use_case_status(
                workspace, project.id, edit_id, "edited", title=title, goal=goal
            )
        else:
            bundle = load_use_cases(workspace, project.id)
            if bundle is None:
                raise AstaCliError(
                    "No use cases yet. Run 'asta understand <project>' first.",
                    exit_code=EXIT_BLOCKED_OR_INVALID,
                    status="not_found",
                    error_code="usecases_not_found",
                    command="usecases",
                )
    except ValueError as exc:
        raise AstaCliError(
            str(exc), exit_code=EXIT_BLOCKED_OR_INVALID, status="invalid_usage",
            error_code="usecase_not_found", command="usecases",
        ) from exc

    cases = bundle.use_cases
    if status_filter:
        cases = [c for c in cases if c.status == status_filter]
    if show_id:
        cases = [c for c in cases if c.id == show_id]
        if not cases:
            raise AstaCliError(
                f"Use case '{show_id}' not found.",
                exit_code=EXIT_BLOCKED_OR_INVALID, status="not_found",
                error_code="usecase_not_found", command="usecases",
            )
    from asta.protocols.discovery import aggregate_signals, signal_summary
    from asta.understand.storage import load_index

    _stored_index = load_index(workspace, project.id)
    _signals = aggregate_signals(_stored_index) if _stored_index else []
    data = {
        "project_id": project.id,
        "protocol_async": signal_summary(_signals),
        "project_name": project.name,
        "mode": bundle.mode,
        "notice": bundle.notice,
        "count": len(cases),
        "use_cases": [c.to_dict() for c in cases],
    }
    if json_mode:
        finish_command(json_mode=True, command="usecases", status="completed",
                       exit_code=EXIT_SUCCESS, data=data)
        return
    if show_id:
        case = cases[0]
        click.echo(f"{case.id}: {case.title}")
        click.echo(f"  Actor: {case.actor} | Status: {case.status} | "
                   f"Confidence: {case.confidence} | Source: {case.source}"
                   f"{' | STALE' if case.stale else ''}")
        click.echo(f"  Goal: {case.goal}")
        for flow in case.flows:
            click.echo(f"  Flow: {flow}")
        for flow in case.alternate_flows:
            click.echo(f"  Alternate: {flow}")
        for pre in case.preconditions:
            click.echo(f"  Precondition: {pre}")
        for ev in case.evidence:
            click.echo(f"  Evidence: {ev.citation()}"
                       f"{f' ({ev.symbol})' if ev.symbol else ''}")
    else:
        view = bundle.model_copy(update={"use_cases": cases})
        _print_bundle(view)
    finish_command(json_mode=False, command="usecases", status="completed",
                   exit_code=EXIT_SUCCESS, data=data)
