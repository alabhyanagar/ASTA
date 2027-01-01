"""ASTA retest command (G4 §3.5): scoped rerun of failed/error cases.

Retest reuses the rerun machinery (approval/policy revalidation,
Docker sandbox, attempt history) narrowed to the exact generated
nodes of the failed/error cases of a source run — or of one defect
with ``--defect``. Manual/pending/not_executed/skipped cases are
listed with reasons, never run. Outcomes are recorded against the
linked defects (``retest_passed`` / ``still_failing`` + history);
defects are never closed or re-severitised here (user actions only).

Approval: unchanged plan hash reuses the existing approval (same as
``rerun``). A changed plan whose selected generated nodes are
byte-identical executes under the current plan's approval, which the
runner validates (re-approve first if missing). A changed generated
node/file hash is stale: retest refuses, prints a re-plan notice, and
never executes stale nodes silently. Application-code changes (the
fix being retested) never block retest.

Exit codes: 0 = every retested case passed (or nothing to retest),
1 = at least one case still failed/error, 2 = blocked/invalid/stale
or a retested case produced no verdict.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import click

from asta.cases.retest import select_retest_cases, stale_generated_cases
from asta.commands.common import (
    EXIT_BLOCKED_OR_INVALID,
    EXIT_FAILED,
    EXIT_SUCCESS,
    AstaCliError,
    ensure_project_mutable,
    finish_command,
    prepare_run_scope,
    resolve_project_for_cli,
)
from asta.defects.service import (
    get_defect,
    list_defects,
    record_retest_result,
    sync_defects_from_report,
)
from asta.models import resolve_workspace_path
from asta.persistence import PersistenceManager
from asta.reporting import ReportComposer, ReportError
from asta.worker.runner import BlockedExecutionError, PreflightError, WorkerRunner


def _plan_payload(plan: Any) -> dict[str, Any]:
    provenance = getattr(plan, "provenance", None)
    payload = (
        provenance.get("test_cases")
        if isinstance(provenance, dict)
        else getattr(provenance, "test_cases", None)
    )
    return payload if isinstance(payload, dict) else {}


def _select_source_run(
    composer: ReportComposer,
    project: Any,
    run_id: str | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    try:
        selected = composer.select_run(
            run_id=run_id, project_path=Path(str(project.source_path)))
    except ReportError as exc:
        raise AstaCliError(
            str(exc), exit_code=EXIT_BLOCKED_OR_INVALID,
            status="ambiguous", error_code="ambiguous_run_reference",
            data={"run_id": run_id}, command="retest",
        ) from exc
    if selected is None:
        raise AstaCliError(
            (
                f"No saved run found with ID '{run_id}'."
                if run_id else
                "No prior runs found for this project. Run 'asta plan "
                "--from-cases', 'asta approve', and 'asta run' first."
            ),
            exit_code=EXIT_BLOCKED_OR_INVALID, status="not_found",
            error_code="run_not_found", data={"run_id": run_id},
            command="retest",
        )
    summary, project_dict = selected
    if str(summary.get("project_id") or project_dict.get("id")) != str(
        project.id
    ):
        raise AstaCliError(
            "Selected run belongs to a different project.",
            exit_code=EXIT_BLOCKED_OR_INVALID, status="not_found",
            error_code="run_not_found", data={"run_id": run_id},
            command="retest",
        )
    return summary, project_dict


def _sync_defects(
    workspace: Path,
    project: Any,
    composer: ReportComposer,
    summary: dict[str, Any],
    project_dict: dict[str, Any],
) -> None:
    report = composer.build_report(
        summary,
        project_dict,
        artifact_manager=PersistenceManager(workspace).artifact_manager,
    )
    sync_defects_from_report(workspace, str(project.id), report,
                             summary=summary)


@click.command(
    "retest",
    help="Rerun only failed/error test cases and update linked defects",
)
@click.argument("path", type=str, required=False)
@click.option("--run-id", type=str, default=None,
              help="Source run ID or name (default: latest run, or the "
                   "defect's last-seen run with --defect).")
@click.option("--defect", "defect_id", type=str, default=None,
              help="Retest only this defect's case, e.g. --defect DEF-001.")
@click.option("--name", "--run-name", "run_name", default=None,
              help="Optional unique label for the retest run.")
@click.option("--json", "json_mode", is_flag=True,
              help="Output structured JSON.")
def sta_retest(
    path: str | None,
    run_id: str | None = None,
    defect_id: str | None = None,
    run_name: str | None = None,
    json_mode: bool = False,
) -> None:
    workspace = resolve_workspace_path()
    project, resolved_path = resolve_project_for_cli(
        path, workspace, json_mode=json_mode, command="retest")
    ensure_project_mutable(project, command="retest",
                           action="retest failed cases")
    composer = ReportComposer(workspace)

    defect = None
    if defect_id:
        # Sync from the latest run first so a just-failed case has its
        # defect even if `asta report`/`asta defects` never ran.
        try:
            latest_summary, latest_project = _select_source_run(
                composer, project, None)
        except AstaCliError:
            latest_summary = None
        if latest_summary is not None and isinstance(
            latest_summary.get("case_results"), dict
        ):
            _sync_defects(workspace, project, composer,
                          latest_summary, latest_project)
        defect = get_defect(workspace, project.id, defect_id)
        if defect is None:
            raise AstaCliError(
                f"Defect {defect_id} not found for this project.",
                exit_code=EXIT_BLOCKED_OR_INVALID, status="not_found",
                error_code="defect_not_found",
                data={"defect_id": defect_id}, command="retest",
            )
        if run_id is None:
            run_id = defect.last_seen_run or None

    summary, project_dict = _select_source_run(composer, project, run_id)
    source_run_id = str(summary.get("run_id") or "")
    case_results = summary.get("case_results")
    if not isinstance(case_results, dict) or not case_results.get("results"):
        raise AstaCliError(
            f"Run {source_run_id} has no per-test-case results; retest "
            "needs a run of a case plan ('asta plan --from-cases').",
            exit_code=EXIT_BLOCKED_OR_INVALID, status="invalid_usage",
            error_code="no_case_results",
            data={"run_id": source_run_id}, command="retest",
        )
    if str(summary.get("status") or "").lower() == "paused":
        raise AstaCliError(
            f"Run {source_run_id} is paused; resume it with "
            "'asta rerun' before retesting its failures.",
            exit_code=EXIT_BLOCKED_OR_INVALID, status="blocked",
            error_code="source_run_paused",
            data={"run_id": source_run_id}, command="retest",
        )
    _sync_defects(workspace, project, composer, summary, project_dict)
    if defect_id:
        defect = get_defect(workspace, project.id, defect_id)

    selection = select_retest_cases(
        case_results,
        only_case_id=defect.case_id if defect is not None else None,
    )
    selected = selection["selected"]
    not_run = selection["not_run"]

    if defect is not None and not selected:
        entry = (case_results.get("results") or {}).get(defect.case_id) or {}
        raise AstaCliError(
            f"Defect {defect.id} case {defect.case_id} was "
            f"{entry.get('status') or 'absent'} in run {source_run_id}, "
            "not failed/error; nothing to retest for this defect. "
            "Pass --run-id for the run where it failed.",
            exit_code=EXIT_BLOCKED_OR_INVALID, status="invalid_usage",
            error_code="defect_not_failing",
            data={"defect_id": defect.id, "case_id": defect.case_id,
                  "run_id": source_run_id, "not_run": not_run},
            command="retest",
        )

    if not json_mode:
        click.echo("--- Retest ---")
        click.echo(f"  Project: {project.name}")
        click.echo(f"  Source run: {source_run_id}")
        if defect is not None:
            click.echo(
                f"  Defect: {defect.id} [{defect.status}] "
                f"case {defect.case_id}")
        for item in not_run:
            click.echo(
                f"  Not run: {item['case_id']} [{item['status']}] — "
                f"{item['reason']}")

    if not selected:
        blocked = any(
            item["status"] in ("failed", "error") for item in not_run)
        if not json_mode:
            click.echo(
                "  Nothing to retest: no failed/error cases with a "
                "generated node in the source run.")
        finish_command(
            json_mode=json_mode, command="retest",
            status="blocked" if blocked else "nothing_to_retest",
            exit_code=(
                EXIT_BLOCKED_OR_INVALID if blocked else EXIT_SUCCESS),
            data={
                "project_id": project.id,
                "source_run_id": source_run_id,
                "selected": [],
                "not_run": not_run,
            },
            error_message=(
                "Failed/error cases exist but none has a generated "
                "node to retest." if blocked and json_mode else None
            ),
            error_code="no_retestable_cases" if blocked else None,
        )
        return

    # Execution plan: current selected plan when it carries cases
    # (the re-planned state after a fix), else the source run's plan.
    source_plan = None
    if summary.get("plan_revision") is not None:
        source_plan = project.get_plan(
            workspace, summary["plan_revision"])
    current_plan = project.get_current_plan(workspace)
    execution_plan = (
        current_plan
        if current_plan is not None and _plan_payload(current_plan)
        else source_plan
    )
    if execution_plan is None or not _plan_payload(execution_plan):
        raise AstaCliError(
            "No case plan found to retest against. Re-plan with "
            "'asta plan <path> --from-cases', approve, then retest.",
            exit_code=EXIT_BLOCKED_OR_INVALID, status="not_found",
            error_code="plan_not_found",
            data={"source_run_id": source_run_id}, command="retest",
        )
    current_payload = _plan_payload(execution_plan)
    source_payload = _plan_payload(source_plan) if source_plan else {}
    source_generated = dict(source_payload.get("generated") or {})
    if not source_generated:
        # Source plan file gone: node ids from stored results are the
        # only source truth; file-hash comparison uses current bound.
        for item in selected:
            source_generated[item["case_id"]] = {"node_id": item["node_id"]}
    # Protocol/async spec cases carry no generated file; their spec
    # hash is bound in the approved plan hash, so only generated-node
    # cases participate in the stale-generated check.
    _spec_prefixes = ("graphql:", "websocket:", "soap:", "grpc:", "async:")
    stale = stale_generated_cases(
        project_path=Path(str(project.source_path)),
        source_generated=source_generated,
        current_generated=current_payload.get("generated") or {},
        case_ids=[
            item["case_id"] for item in selected
            if not str(item.get("node_id") or "").startswith(_spec_prefixes)
        ],
    )
    plan_changed = (
        execution_plan.content_hash != summary.get("content_hash"))
    if stale:
        notice = (
            "Generated test code changed since the source run; "
            "refusing to execute stale nodes under the old approval. "
            "Re-plan and re-approve, then retest: "
            f"asta plan \"{resolved_path}\" --from-cases, "
            f"asta approve \"{resolved_path}\" --confirm-all, "
            f"asta retest \"{resolved_path}\" --run-id {source_run_id}"
        )
        if not json_mode:
            click.echo(f"  Stale generated code: {notice}")
            for item in stale:
                for reason in item["reasons"]:
                    click.echo(f"    {item['case_id']}: {reason}")
        finish_command(
            json_mode=json_mode, command="retest", status="stale",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            data={
                "project_id": project.id,
                "source_run_id": source_run_id,
                "selected": selected,
                "not_run": not_run,
                "stale": stale,
                "replan_notice": notice,
            },
            error_message=notice if json_mode else None,
            error_code="stale_generated_code",
        )
        return
    if plan_changed and not json_mode:
        click.echo(
            "  Plan changed since the source run; selected generated "
            "nodes are unchanged, so retest executes under the "
            "current plan's approval (validated before execution; "
            "re-approve first if it is missing).")

    # Linked defects per selected case (open/still-failing, plus the
    # explicitly named defect whatever its status).
    all_defects = list_defects(workspace, project.id)
    linked: dict[str, list[Any]] = {}
    for item in selected:
        linked[item["case_id"]] = [
            d for d in all_defects
            if d.case_id == item["case_id"]
            and (
                d.status in ("open", "still_failing")
                or (defect is not None and d.id == defect.id)
            )
        ]

    selected_types = prepare_run_scope(
        project, resolved_path, (), command="retest",
        default_scope_types=list(execution_plan.scope_types),
    )
    retest_meta = {
        "source_run_id": source_run_id,
        "case_ids": [item["case_id"] for item in selected],
        "defect_ids": sorted(
            d.id for defects in linked.values() for d in defects),
    }
    runner = WorkerRunner(workspace)
    progress = None if json_mode else (lambda msg: click.echo(f"  {msg}"))
    try:
        run_summary = runner.rerun_project(
            project=project,
            selected_types=selected_types,
            prior_run_id=source_run_id,
            progress_cb=progress,
            plan_selector=execution_plan.plan_revision,
            run_name=run_name,
            case_node_selectors=[item["node_id"] for item in selected],
            retest=retest_meta,
        )
    except PreflightError as exc:
        raise AstaCliError(
            str(exc), exit_code=EXIT_BLOCKED_OR_INVALID,
            status="preflight_failed", error_code="preflight_failed",
            data={"source_run_id": source_run_id}, command="retest",
        ) from exc
    except BlockedExecutionError as exc:
        raise AstaCliError(
            f"Retest blocked (no worker started): {exc}",
            exit_code=EXIT_BLOCKED_OR_INVALID, status="blocked",
            error_code="execution_blocked",
            data={"run_id": getattr(exc, "run_id", None),
                  "source_run_id": source_run_id},
            command="retest",
        ) from exc

    new_results = (
        (getattr(run_summary, "case_results", None) or {}).get("results")
        or {}
    )
    rows: list[dict[str, Any]] = []
    transitions: list[dict[str, Any]] = []
    for item in selected:
        case_id = item["case_id"]
        after = str(
            (new_results.get(case_id) or {}).get("status")
            or "not_executed"
        ).lower()
        defect_statuses = []
        for linked_defect in linked.get(case_id, []):
            updated = record_retest_result(
                workspace, project.id, linked_defect.id,
                run_id=run_summary.run_id, verdict=after,
            )
            defect_statuses.append(
                {"defect_id": updated.id, "status": updated.status})
            transitions.append({
                "defect_id": updated.id, "case_id": case_id,
                "before": linked_defect.status,
                "after": updated.status, "verdict": after,
            })
        rows.append({
            "case_id": case_id,
            "node_id": item["node_id"],
            "before": item["before"],
            "after": after,
            "defects": defect_statuses,
        })

    # Capture a changed failure mode as its own defect (idempotent;
    # already-recorded retest verdicts do not duplicate history).
    try:
        _sync_defects(
            workspace, project, composer,
            run_summary.to_dict(), project.to_dict())
    except Exception as exc:  # defect sync must not mask verdicts
        if not json_mode:
            click.echo(f"  Warning: defect sync failed: {exc}")

    if not json_mode:
        click.echo(f"  Retest run: {run_summary.run_id}")
        click.echo("  Case | Before | After | Defect")
        for row in rows:
            defect_text = ", ".join(
                f"{d['defect_id']}={d['status']}" for d in row["defects"]
            ) or "-"
            click.echo(
                f"  {row['case_id']} | {row['before']} | {row['after']} "
                f"| {defect_text}")

    if any(row["after"] in ("failed", "error") for row in rows):
        status, exit_code = "still_failing", EXIT_FAILED
    elif any(row["after"] != "passed" for row in rows):
        status, exit_code = "inconclusive", EXIT_BLOCKED_OR_INVALID
    elif int(getattr(run_summary, "exit_code", 0) or 0) == 2:
        status, exit_code = "partial", EXIT_BLOCKED_OR_INVALID
    else:
        status, exit_code = "retest_passed", EXIT_SUCCESS
    finish_command(
        json_mode=json_mode, command="retest", status=status,
        exit_code=exit_code,
        data={
            "project_id": project.id,
            "source_run_id": source_run_id,
            "run_id": run_summary.run_id,
            "run_name": getattr(run_summary, "run_name", None),
            "plan_revision": execution_plan.plan_revision,
            "plan_changed_since_source": plan_changed,
            "selected": rows,
            "not_run": not_run,
            "transitions": transitions,
        },
        error_message=(
            f"Retest {status}: see selected case verdicts."
            if json_mode and exit_code != EXIT_SUCCESS else None
        ),
        error_code=status if exit_code != EXIT_SUCCESS else None,
    )
