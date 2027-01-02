"""Generate deterministic Markdown and versioned JSON reports from saved runs."""

from __future__ import annotations

from pathlib import Path

import click

from asta.commands.common import (
    EXIT_BLOCKED_OR_INVALID,
    EXIT_SUCCESS,
    AstaCliError,
    finish_command,
    maybe_init_llm_client_with_consent,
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
    help="Report format(s): all, markdown, json, html, junit, sarif, csv, pdf, bug-cards (comma-separated allowed).",
)
@click.option("--output-dir", type=click.Path(file_okay=False, path_type=Path), default=None)
@click.option(
    "--replay",
    is_flag=True,
    help="Rebuild reports from saved results and verify stored evidence; never starts a worker.",
)
@click.option(
    "--ai/--no-ai",
    "ai_enabled",
    default=None,
    help="Enable or disable AI failure diagnosis when failures exist; explicit --ai also enables the advisory per-case narrative (forced OFF on --replay).",
)
@click.option(
    "--model",
    "model_override",
    type=str,
    default=None,
    help="Override configured AI model for this command.",
)
@click.option("--json", "json_mode", is_flag=True, help="Output structured JSON.")
def sta_report(
    path: str | None,
    run_id: str | None,
    report_format: str,
    output_dir: Path | None,
    replay: bool,
    json_mode: bool,
    ai_enabled: bool | None = None,
    model_override: str | None = None,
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

    allowed_formats = {
        "all",
        "markdown",
        "json",
        "html",
        "junit",
        "sarif",
        "csv",
        "pdf",
        "bug-cards",
        "bug_cards",
    }
    requested_formats = [
        "bug_cards" if item.strip().lower() == "bug-cards" else item.strip().lower()
        for item in report_format.split(",")
        if item.strip()
    ]
    if not requested_formats or any(fmt not in allowed_formats for fmt in requested_formats):
        raise AstaCliError(
            f"Invalid --format '{report_format}'. Choose from: {', '.join(sorted(allowed_formats))}.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="invalid_usage",
            error_code="invalid_format",
            command="report",
        )

    from asta.persistence import PersistenceManager
    from asta.triage import build_triage_report

    summary, project = selected
    ai_diagnosis_dict: dict | None = None
    ai_triage_dict: dict | None = None
    ai_case_narrative_dict: dict | None = None
    has_non_passing = any(
        (chk.get("status") if isinstance(chk, dict) else None)
        in {"Failed", "Flaky", "Blocked", "Error"}
        for chk in (summary.get("checks") or [])
    ) or any(
        int(summary.get(k, 0) or 0) > 0
        for k in ("failed_count", "flaky_count", "blocked_count", "error_count")
    )
    provisional_report: dict | None = None
    final_triage = None
    # G4 step 3: the advisory case narrative is opt-in only — explicit
    # --ai (never the config-auto default) and a case-plan run.
    want_case_narrative = (
        not replay and ai_enabled is True
        and isinstance(summary.get("case_results"), dict)
    )
    if not replay and ai_enabled is not False and (
        has_non_passing or want_case_narrative
    ):
        diag_project_path = (
            Path(project["source_path"])
            if project_arg is None and isinstance(project, dict) and project.get("source_path")
            else project_arg
        )
        llm_client, effective_ai, confirm_remote_cb = maybe_init_llm_client_with_consent(
            workspace_path,
            diag_project_path,
            ai_enabled=ai_enabled,
            json_mode=json_mode,
            purpose="AI failure diagnosis",
            model_override=model_override,
        )
        if effective_ai and llm_client is not None:
            from asta.ai.advisor import (
                diagnose_report_with_ai,
                narrate_case_results_with_ai,
            )

            provisional_report = composer.build_report(
                summary,
                project,
                artifact_manager=PersistenceManager(workspace_path).artifact_manager,
            )
            det_triage = build_triage_report(provisional_report)
            final_triage = det_triage
            if has_non_passing:
                diag = diagnose_report_with_ai(
                    provisional_report,
                    llm_client=llm_client,
                    ai_enabled=True,
                    confirm_remote_cb=confirm_remote_cb,
                )
                if diag is not None:
                    ai_diagnosis_dict = diag.model_dump()
            if want_case_narrative:
                ai_case_narrative_dict = narrate_case_results_with_ai(
                    provisional_report,
                    llm_client=llm_client,
                    ai_enabled=True,
                    confirm_remote_cb=confirm_remote_cb,
                )
            if has_non_passing and det_triage.clusters:
                from asta.ai.triage import explain_triage_with_ai

                final_triage = explain_triage_with_ai(
                    det_triage,
                    provisional_report,
                    llm_client=llm_client,
                    ai_enabled=True,
                    confirm_remote_cb=confirm_remote_cb,
                )
                ai_triage_dict = final_triage.model_dump()

    # G4 step 4: deterministic defect creation from stored case
    # results at report time (idempotent; replay stays read-only).
    # Runs before generation so defect ids link into the report rows.
    if not replay and isinstance(summary.get("case_results"), dict):
        defect_project_id = summary.get("project_id") or (
            project.get("id") if isinstance(project, dict) else None)
        if defect_project_id:
            from asta.defects.service import sync_defects_from_report

            defect_source = provisional_report or composer.build_report(
                summary,
                project,
                artifact_manager=PersistenceManager(
                    workspace_path).artifact_manager,
            )
            sync_defects_from_report(
                workspace_path, str(defect_project_id),
                defect_source, summary=summary)
            # Force the generation report to rebuild so defect ids
            # link into its per-case rows.
            provisional_report = None

    try:
        artifact_manager = PersistenceManager(workspace_path).artifact_manager
        report_for_generation = (
            provisional_report
            if provisional_report is not None
            and ai_diagnosis_dict is None
            and ai_triage_dict is None
            and ai_case_narrative_dict is None
            else composer.build_report(
                summary,
                project,
                artifact_manager=artifact_manager,
                ai_diagnosis=None if replay else ai_diagnosis_dict,
                ai_triage=None if replay else ai_triage_dict,
                ai_case_narrative=(
                    None if replay else ai_case_narrative_dict),
            )
        )
        generated = composer.generate(
            summary,
            project,
            report_formats=requested_formats,
            output_dir=output_dir,
            ai_diagnosis=ai_diagnosis_dict,
            ai_triage=ai_triage_dict,
            ai_case_narrative=ai_case_narrative_dict,
            replay=replay,
            prebuilt_report=report_for_generation,
        )
        if final_triage is None:
            final_triage = build_triage_report(report_for_generation)
    except (ReportError, OSError, ValueError, RuntimeError) as exc:
        raise AstaCliError(
            str(exc),
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="report_error",
            error_code="report_error",
            data={"run_id": summary.get("run_id")},
            command="report",
        ) from exc

    unmeasured = dict(summary.get("unmeasured") or {})
    unmeasured.setdefault("mutation_score", "not measured")
    # Carry measured coverage into the summary instead of parroting the
    # stored "not measured" placeholder (manual-testing bug: 66.5% run
    # reported as coverage=not measured).
    from asta.coverage import normalize_coverage_dict

    measured_coverage = normalize_coverage_dict(summary.get("coverage"))
    if measured_coverage is not None:
        unmeasured.pop("coverage", None)
        coverage_label = (
            f"{float(measured_coverage['line_rate']) * 100:.1f}% line "
            f"({measured_coverage.get('tool', 'measured')})"
        )
    else:
        unmeasured.setdefault("coverage", "not measured")
        coverage_label = "not measured"
    from asta.mutation.models import validate_mutation_summary

    measured_mutation = validate_mutation_summary(summary.get("mutation"))
    if measured_mutation is not None:
        unmeasured.pop("mutation_score", None)
        counts = measured_mutation.get("counts") or {}
        mutation_label = (
            f"{float(measured_mutation['mutation_score']) * 100:.1f}% "
            f"(killed={counts.get('killed', 0)}, survived={counts.get('survived', 0)})"
        )
    else:
        mutation_label = "not measured"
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
        **({"coverage": measured_coverage} if measured_coverage is not None else {}),
        **({"mutation": measured_mutation} if measured_mutation is not None else {}),
        **(
            {"protocol_async": summary.get("protocol_async")}
            if summary.get("protocol_async") else {}
        ),
        **({"m5d": summary.get("m5d")} if summary.get("m5d") else {}),
        **({"mobile": summary.get("mobile")} if summary.get("mobile") else {}),
        **(
            {
                "triage": {
                    "cluster_count": final_triage.cluster_count,
                    "deduplicated_count": final_triage.deduplicated_count,
                    "bug_card_count": len(final_triage.bug_cards),
                    "rejected_ai_explanations": final_triage.rejected_ai_explanations,
                },
                "bug_cards": [c.model_dump() for c in final_triage.bug_cards],
            }
            if final_triage.clusters
            else {}
        ),
        **({"ai_diagnosis": ai_diagnosis_dict} if ai_diagnosis_dict is not None else {}),
        **(
            {"ai_case_narrative": ai_case_narrative_dict}
            if ai_case_narrative_dict is not None else {}
        ),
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
            f"Measurements: coverage={coverage_label}; "
            f"mutation_score={mutation_label}"
        )
        _pa = summary.get("protocol_async")
        if isinstance(_pa, dict):
            for line in _pa.get("summary_lines") or []:
                click.echo(line)
        _m5d = summary.get("m5d")
        if isinstance(_m5d, dict):
            for line in _m5d.get("summary_lines") or []:
                click.echo(line)
        _mobile = summary.get("mobile")
        if isinstance(_mobile, dict):
            for line in _mobile.get("summary_lines") or []:
                click.echo(line)
        click.echo("Generated reports:")
        for item in generated:
            click.echo(f"  {item.path}  SHA-256: {item.sha256}  Artifact: {item.artifact_id}")
        if final_triage.clusters:
            click.echo()
            click.echo(
                f"--- Root-Cause Triage ({final_triage.cluster_count} cluster(s), "
                f"{final_triage.deduplicated_count} deduplicated) ---"
            )
            for card in final_triage.bug_cards[:8]:
                click.echo(
                    f"  [{card.severity.upper()}] {card.bug_id} ({card.category}): {card.title}"
                )
        if ai_case_narrative_dict is not None:
            click.echo()
            if ai_case_narrative_dict.get("status") == "accepted":
                click.echo(
                    "--- AI Case Narrative (Inferred — Non-Authoritative) ---")
                click.echo(f"  {ai_case_narrative_dict.get('narrative', '')}")
            else:
                click.echo(f"  {ai_case_narrative_dict.get('notice', '')}")
        if ai_diagnosis_dict is not None:
            click.echo()
            click.echo("--- AI Failure Diagnosis (Inferred — Non-Authoritative) ---")
            click.echo(f"  Summary: {ai_diagnosis_dict.get('executive_summary', '')}")
            for cause in ai_diagnosis_dict.get("likely_root_causes") or []:
                click.echo(f"  Likely cause: {cause}")
            for action in ai_diagnosis_dict.get("next_actions") or []:
                click.echo(f"  Next action: {action}")

    finish_command(
        json_mode=json_mode,
        command="report",
        status="ok",
        exit_code=EXIT_SUCCESS,
        data=data,
    )
