"""ASTA cases command (G2): design/review structured test cases."""

from __future__ import annotations

from pathlib import Path

import click

from asta.cases.models import Selection, TestCaseBundle
from asta.cases.selection import parse_csv
from asta.cases.service import (
    approve_all_cases,
    export_cases,
    generate_case_bundle,
    set_case_status,
)
from asta.cases.storage import load_cases
from asta.commands.common import (
    EXIT_BLOCKED_OR_INVALID,
    EXIT_SUCCESS,
    AstaCliError,
    ensure_project_mutable,
    finish_command,
    maybe_init_llm_client_with_consent,
    resolve_project_for_cli,
)
from asta.models import resolve_workspace_path


def _print_bundle(bundle: TestCaseBundle, *, show_notice: bool = False) -> None:
    # Generation notices (e.g. AI fallback) print only on the generating
    # invocation; review/list actions operate on the stored bundle and
    # must not replay them as if regeneration/AI ran again.
    if show_notice and bundle.notice:
        click.echo(bundle.notice)
    sel = bundle.selection
    click.echo(
        f"Test cases: {len(bundle.cases)} "
        f"({sum(1 for c in bundle.cases if c.status == 'approved')} approved, "
        f"{sum(1 for c in bundle.cases if c.execution == 'manual')} manual, "
        f"mode={bundle.mode})"
    )
    click.echo(
        f"Selection: types={','.join(sel.types)} "
        f"level={sel.level or 'per-type'} techniques={','.join(sel.techniques)}"
        f"{' (proposed by ASTA)' if sel.proposed else ''}"
    )
    for reason in sel.reasons:
        click.echo(f"  proposal: {reason}")
    if bundle.duplicates_skipped:
        click.echo(f"Duplicates skipped: {bundle.duplicates_skipped}")
    for case in sorted(bundle.cases, key=lambda c: c.id):
        stale = " [stale: use case changed, re-review]" if case.stale else ""
        inferred = " [expected: inferred]" if case.expected_source == "inferred" else ""
        if case.expected_confirmed:
            inferred += " [expected: user-confirmed]"
        click.echo(
            f"  {case.id} [{case.status}/{case.type}/{case.level}/"
            f"{case.technique}/{case.execution}] {case.title}{inferred}{stale}"
        )


@click.command(
    "cases",
    help="Design/review structured test cases from approved use cases",
)
@click.argument("path", type=str, required=False)
@click.option("--types", "types", multiple=True,
              help='Testing types, comma-separated (quote in PowerShell: --types "unit,api").')
@click.option("--level", type=str, default=None,
              help="Level: unit|integration|system|acceptance.")
@click.option("--techniques", multiple=True,
              help='Design techniques, comma-separated (quote in PowerShell).')
@click.option("--list", "list_only", is_flag=True,
              help="List existing cases without regenerating.")
@click.option("--show", "show_id", type=str, default=None)
@click.option("--approve", "approve_id", type=str, default=None)
@click.option("--reject", "reject_id", type=str, default=None)
@click.option("--approve-all", is_flag=True)
@click.option("--edit", "edit_id", type=str, default=None,
              help="Edit a case (with --title/--expected); marks it edited.")
@click.option("--title", type=str, default=None)
@click.option("--expected", type=str, default=None)
@click.option("--confirm-expected", is_flag=True,
              help="With --edit: vouch for the expected result as a "
                   "user-confirmed oracle (unlocks concrete codegen "
                   "assertions), e.g. --expected \"result == 5 for "
                   "a=2, b=3, operation=add\".")
@click.option("--status", "status_filter", type=str, default=None)
@click.option("--type", "type_filter", type=str, default=None)
@click.option("--technique", "technique_filter", type=str, default=None)
@click.option("--execution", "execution_filter", type=str, default=None,
              help="Filter: automated|manual.")
@click.option("--export", "export_fmt", type=str, default=None,
              help="Export cases: csv|md (printed to stdout).")
@click.option("--ai/--no-ai", "ai_enabled", default=None,
              help="AI case enrichment (default: auto when .asta/ai.toml enabled).")
@click.option("--model", "model_override", type=str, default=None)
@click.option("--yes", "confirm_remote_ai", is_flag=True,
              help="Confirm remote AI payload preview non-interactively.")
@click.option("--json", "json_mode", is_flag=True, help="Output structured JSON.")
def sta_cases(
    path: str | None,
    types: tuple[str, ...] = (),
    level: str | None = None,
    techniques: tuple[str, ...] = (),
    list_only: bool = False,
    show_id: str | None = None,
    approve_id: str | None = None,
    reject_id: str | None = None,
    approve_all: bool = False,
    edit_id: str | None = None,
    title: str | None = None,
    expected: str | None = None,
    confirm_expected: bool = False,
    status_filter: str | None = None,
    type_filter: str | None = None,
    technique_filter: str | None = None,
    execution_filter: str | None = None,
    export_fmt: str | None = None,
    ai_enabled: bool | None = None,
    model_override: str | None = None,
    confirm_remote_ai: bool = False,
    json_mode: bool = False,
) -> None:
    workspace = resolve_workspace_path()
    project, resolved = resolve_project_for_cli(
        path, workspace, json_mode=json_mode, command="cases"
    )
    review = approve_all or approve_id or reject_id or edit_id
    if confirm_expected and not edit_id:
        raise AstaCliError(
            "--confirm-expected requires --edit TC-xxx.",
            exit_code=EXIT_BLOCKED_OR_INVALID, status="invalid_usage",
            error_code="cases_invalid", command="cases",
        )
    generated = False
    try:
        if approve_all:
            ensure_project_mutable(project, command="cases", action="approve cases")
            bundle = approve_all_cases(workspace, project.id)
        elif approve_id:
            ensure_project_mutable(project, command="cases", action="approve cases")
            bundle = set_case_status(workspace, project.id, approve_id, "approved")
        elif reject_id:
            ensure_project_mutable(project, command="cases", action="reject cases")
            bundle = set_case_status(workspace, project.id, reject_id, "rejected")
        elif edit_id:
            ensure_project_mutable(project, command="cases", action="edit cases")
            bundle = set_case_status(
                workspace, project.id, edit_id, "edited",
                title=title, expected_result=expected,
                confirm_expected=confirm_expected,
            )
        elif list_only or show_id or export_fmt:
            existing = load_cases(workspace, project.id)
            if existing is None:
                raise AstaCliError(
                    "No test cases yet. Run 'asta cases <project>' first "
                    "(approved use cases required).",
                    exit_code=EXIT_BLOCKED_OR_INVALID, status="not_found",
                    error_code="cases_not_found", command="cases",
                )
            bundle = existing
        else:
            ensure_project_mutable(project, command="cases", action="design cases")
            selection = None
            if types or techniques or level:
                selection = Selection(
                    types=parse_csv(list(types)),
                    level=level.lower() if level else None,
                    techniques=parse_csv(list(techniques)),
                )
                if selection.types and not selection.techniques:
                    selection.techniques = ["use_case_scenario"]
                if selection.techniques and not selection.types:
                    selection.types = ["system"]
            llm_client, effective_ai, confirm_cb = maybe_init_llm_client_with_consent(
                workspace,
                Path(resolved),
                ai_enabled=ai_enabled,
                json_mode=json_mode,
                purpose="AI test-case enrichment",
                model_override=model_override,
                confirm_remote_ai=confirm_remote_ai,
            )
            bundle = generate_case_bundle(
                workspace, project, selection=selection,
                llm_client=llm_client if effective_ai else None,
                confirm_remote_cb=confirm_cb,
            )
            generated = True
    except ValueError as exc:
        raise AstaCliError(
            str(exc), exit_code=EXIT_BLOCKED_OR_INVALID, status="invalid_usage",
            error_code="cases_invalid", command="cases",
        ) from exc

    if export_fmt and not json_mode:
        try:
            click.echo(export_cases(bundle, export_fmt.lower()))
        except ValueError as exc:
            raise AstaCliError(
                str(exc), exit_code=EXIT_BLOCKED_OR_INVALID,
                status="invalid_usage", error_code="cases_invalid", command="cases",
            ) from exc
        finish_command(json_mode=False, command="cases", status="completed",
                       exit_code=EXIT_SUCCESS, data=bundle.to_dict())
        return

    cases = bundle.cases
    if status_filter:
        cases = [c for c in cases if c.status == status_filter]
    if type_filter:
        cases = [c for c in cases if c.type == type_filter]
    if technique_filter:
        cases = [c for c in cases if c.technique == technique_filter]
    if execution_filter:
        cases = [c for c in cases if c.execution == execution_filter]
    if show_id:
        cases = [c for c in cases if c.id == show_id]
        if not cases:
            raise AstaCliError(
                f"Test case '{show_id}' not found.",
                exit_code=EXIT_BLOCKED_OR_INVALID, status="not_found",
                error_code="case_not_found", command="cases",
            )
    data = {
        "project_id": project.id,
        "project_name": project.name,
        **bundle.to_dict(),
        "cases": [c.to_dict() for c in cases],
        "count": len(cases),
    }
    if json_mode:
        finish_command(json_mode=True, command="cases", status="completed",
                       exit_code=EXIT_SUCCESS, data=data)
        return
    if show_id:
        case = cases[0]
        click.echo(f"{case.id}: {case.title}")
        click.echo(
            f"  Use case: {case.use_case_id} | Type: {case.type} | "
            f"Level: {case.level} | Technique: {case.technique} | "
            f"{case.box}-box | {case.execution} | Status: {case.status}"
            f"{' | STALE' if case.stale else ''}"
        )
        for pre in case.preconditions:
            click.echo(f"  Precondition: {pre}")
        for i, step in enumerate(case.steps, start=1):
            suffix = f" — input: {step.input}" if step.input else ""
            click.echo(f"  {i}. {step.action}{suffix}")
        inferred = " (inferred — verify before approving)" if (
            case.expected_source == "inferred"
        ) else f" ({case.expected_source})"
        click.echo(f"  Expected: {case.expected_result}{inferred}")
        for ev in case.evidence:
            click.echo(f"  Evidence: {ev.citation()}"
                       f"{f' ({ev.symbol})' if ev.symbol else ''}")
    else:
        view = bundle.model_copy(update={"cases": cases})
        _print_bundle(view, show_notice=generated)
        if not review:
            click.echo(
                "Review with: asta cases <project> --show TC-001 | --approve-all"
            )
    finish_command(json_mode=False, command="cases", status="completed",
                   exit_code=EXIT_SUCCESS, data=data)
