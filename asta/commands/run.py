#!/usr/bin/env python3
"""ASTA M1b run command: execute approved checks via verified Docker isolation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import click

from asta.commands.common import (
    EXIT_BLOCKED_OR_INVALID,
    AstaCliError,
    ensure_project_mutable,
    finish_command,
    prepare_run_scope,
    resolve_project_for_cli,
    run_summary_outcome,
)
from asta.models import resolve_workspace_path
from asta.persistence import PersistenceManager
from asta.reporting import ReportComposer
from asta.schema import MAX_WORKERS_LIMIT
from asta.worker.runner import BlockedExecutionError, PreflightError, WorkerRunner


@click.command("run", help="Run approved checks inside the isolated Docker worker")
@click.argument("path", type=str, required=False)
@click.option("--types", multiple=True, help="Select types from the saved project scope.")
@click.option("--json", "json_mode", is_flag=True, help="Output structured JSON.")
@click.option("--fail-fast", is_flag=True, help="Stop execution on first failure.")
@click.option("--timeout", type=int, help="Override timeout in seconds.")
@click.option(
    "--max-workers",
    type=click.IntRange(1, MAX_WORKERS_LIMIT),
    default=None,
    help=f"Maximum concurrent check workers (1..{MAX_WORKERS_LIMIT}; defaults to asta.toml max_workers or 1).",
)
@click.option("--keep-artifacts-on-fail", is_flag=True, help="Preserve artifacts on failure.")
@click.option("--ci-mode", is_flag=True, help="CI/CD mode: threshold-based exit codes, PR summaries.")
@click.option("--publish", is_flag=True, help="With --ci-mode, explicitly opt in to posting PR feedback externally.")
@click.option("--publish-provider", type=click.Choice(["github", "gitlab"]), default=None)
@click.option("--publish-target", default=None, help="Allowlisted repo slug for --ci-mode --publish.")
@click.option("--pr-number", type=click.IntRange(1), default=None, help="PR/MR number for --ci-mode --publish.")
@click.option("--commit-sha", default=None, help="Commit SHA for inline annotations/status gates.")
@click.option("--credential-ref", default=None, help="Credential ref (env:VAR, os-keyring:svc:acct, file:PATH).")
@click.option("--allow-target", is_flag=True, help="One-off override for [integrations].allowed_repos.")
@click.option("--publish-annotations", is_flag=True, help="Include inline file/line annotations when publishing.")
@click.option("--publish-status-gate", is_flag=True, help="Post commit status gate when publishing.")
@click.option(
    "--plan",
    "plan_selector",
    default=None,
    help="Target plan revision number or plan name (defaults to active selected plan).",
)
@click.option(
    "--name",
    "--run-name",
    "run_name",
    default=None,
    help="Optional unique label for this run (used with 'asta diff' / 'asta report').",
)
def sta_run(
    path: str | None,
    types: tuple[str, ...],
    json_mode: bool,
    fail_fast: bool,
    timeout: int | None,
    max_workers: int | None,
    keep_artifacts_on_fail: bool,
    ci_mode: bool,
    publish: bool,
    publish_provider: str | None,
    publish_target: str | None,
    pr_number: int | None,
    commit_sha: str | None,
    credential_ref: str | None,
    allow_target: bool,
    publish_annotations: bool,
    publish_status_gate: bool,
    plan_selector: str | None,
    run_name: str | None,
) -> None:
    """Validate plan, approval, scope, and worker isolation, then execute approved checks."""
    if publish:
        if not ci_mode:
            raise AstaCliError(
                "--publish requires --ci-mode.",
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="invalid_usage",
                error_code="publish_requires_ci_mode",
                command="run",
            )
        if not publish_provider or not publish_target or pr_number is None:
            raise AstaCliError(
                "--publish with --ci-mode requires --publish-provider, --publish-target, and --pr-number.",
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="invalid_usage",
                error_code="publish_args_missing",
                command="run",
            )
    workspace_path = resolve_workspace_path()
    project, resolved_path = resolve_project_for_cli(
        path, workspace_path, json_mode=json_mode, command="run"
    )
    ensure_project_mutable(project, command="run", action="execute checks")
    default_scope: list[str] | None = None
    if plan_selector is not None:
        target_plan = project.get_plan(workspace_path, plan_selector)
        if target_plan is None:
            raise AstaCliError(
                f"Plan '{plan_selector}' not found for project '{project.name}'. Run 'asta plan --list' to inspect plans.",
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="not_found",
                error_code="plan_not_found",
                command="run",
            )
        default_scope = list(target_plan.scope_types)
    selected_types = prepare_run_scope(
        project,
        resolved_path,
        types,
        command="run",
        default_scope_types=default_scope,
    )

    runner = WorkerRunner(workspace_path)
    progress = None if json_mode else (lambda msg: click.echo(f"  {msg}"))
    try:
        run_kwargs: dict[str, Any] = {
            "project": project,
            "selected_types": selected_types,
            "progress_cb": progress,
            "fail_fast": fail_fast,
            "timeout_override": timeout,
            "keep_artifacts_on_fail": keep_artifacts_on_fail,
        }
        if plan_selector is not None:
            run_kwargs["plan_selector"] = plan_selector
        if run_name is not None:
            run_kwargs["run_name"] = run_name
        if max_workers is not None:
            run_kwargs["max_workers"] = max_workers
        summary = runner.execute_run(**run_kwargs)
    except PreflightError as exc:
        raise AstaCliError(
            str(exc),
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="preflight_failed",
            error_code="preflight_failed",
            command="run",
        ) from exc
    except BlockedExecutionError as exc:
        raise AstaCliError(
            f"Execution blocked (no worker started): {exc}",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="blocked",
            error_code="execution_blocked",
            data={"run_id": getattr(exc, "run_id", None)},
            command="run",
        ) from exc

    # Auto-generate reports only if runner did not already produce them (preserves runner canary redactions).
    if not json_mode or ci_mode:
        try:
            persistence = PersistenceManager(workspace_path)
            report_json_file = workspace_path / "reports" / summary.run_id / "report.json"
            if not report_json_file.is_file():
                from asta.worker.result_parser import get_transient_run_canaries

                composer = ReportComposer(workspace_path)
                composer.generate(
                    summary=summary.to_dict(),
                    project=project.to_dict(),
                    report_format="all",
                    extra_canaries=get_transient_run_canaries(summary.run_id),
                )
            # Generate failure reproduction bundle if any failures
            if summary.failed_count > 0 or summary.error_count > 0:
                _generate_failure_bundle(persistence, summary, project, workspace_path)
        except Exception as exc:
            if not json_mode:
                click.echo(f"Warning: Report generation failed: {exc}")

    if not json_mode:
        click.echo("--- Execution Summary ---")
        if summary.run_name:
            click.echo(f"  Run Name: {summary.run_name}")
        click.echo(f"  Run ID: {summary.run_id}")
        click.echo(f"  Project: {summary.project_name}")
        click.echo(f"  Status: {summary.status}")
        click.echo(f"  Overall Verdict: {summary.verdict}")
        click.echo(f"  Quality Disposition: {summary.quality_disposition}")
        if summary.quality_reason:
            click.echo(f"  Quality Reason: {summary.quality_reason}")
        if summary.partial_reason:
            click.echo(f"  Partial Reason: {summary.partial_reason}")
        click.echo(f"  Tested Scope: {', '.join(summary.scope_types)}")
        if summary.excluded_checks:
            click.echo(f"  Excluded Checks: {', '.join(summary.excluded_checks)}")
        click.echo(
            f"  Counts: total={summary.checks_total}, passed={summary.passed_count}, "
            f"failed={summary.failed_count}, flaky={summary.flaky_count}, "
            f"skipped={summary.skipped_count}, blocked={summary.blocked_count}, "
            f"unsupported={summary.unsupported_count}, inconclusive={summary.inconclusive_count}, "
            f"error={summary.error_count}"
        )
        click.echo(
            f"  Source Unchanged: {summary.source_unchanged} (sha256={summary.source_hash_after[:12]}...)"
        )
        click.echo(f"  Cleanup Verified: {summary.cleanup.get('cleanup_ok', False)}")
        mutation = getattr(summary, "mutation", None)
        if isinstance(mutation, dict) and mutation.get("measured"):
            counts = mutation.get("counts") or {}
            mutation_label = (
                f"{float(mutation['mutation_score']) * 100:.1f}% "
                f"(killed={counts.get('killed', 0)}, survived={counts.get('survived', 0)})"
            )
        else:
            mutation_label = "not measured"
        if getattr(summary, "coverage", None):
            click.echo(
                f"  Coverage: {summary.coverage['line_rate'] * 100:.1f}% line "
                f"({summary.coverage.get('tool', 'unknown')}), "
                f"mutation_score={mutation_label}"
            )
        else:
            click.echo(
                f"  Unmeasured: coverage={summary.unmeasured.get('coverage')}, "
                f"mutation_score={mutation_label}"
            )
        protocol_async = getattr(summary, "protocol_async", None)
        if isinstance(protocol_async, dict):
            for line in protocol_async.get("summary_lines") or []:
                click.echo(f"  {line}")
        m5d_summary = getattr(summary, "m5d", None)
        if isinstance(m5d_summary, dict):
            for line in m5d_summary.get("summary_lines") or []:
                click.echo(f"  {line}")
        mobile_summary = getattr(summary, "mobile", None)
        if isinstance(mobile_summary, dict):
            for line in mobile_summary.get("summary_lines") or []:
                click.echo(f"  {line}")
        mocks = getattr(summary, "mocks", None)
        if isinstance(mocks, dict):
            journal = mocks.get("journal") or []
            click.echo(
                f"  Mocks ({mocks.get('runtime_label', mocks.get('runtime'))}): "
                f"journal={len(journal)} call(s), "
                f"unstubbed={len(mocks.get('unstubbed') or [])}, "
                f"verified={mocks.get('verified')}"
            )
            for finding in mocks.get("findings") or []:
                click.echo(f"  Mock finding: {finding}")
        if isinstance(getattr(summary, "quality_gates", None), dict):
            for _detail in summary.quality_gates.get("details") or []:
                if isinstance(_detail, dict) and _detail.get("warning"):
                    click.echo(f"  Warning ({_detail.get('gate', 'gate')}): {_detail['warning']}")
        for chk in summary.checks:
            click.echo(f"  - {chk['capability_id']}: {chk['status']} ({chk['reason']})")
        case_results = getattr(summary, "case_results", None)
        if case_results:
            counts = case_results.get("counts") or {}
            click.echo(
                "  Test Cases: "
                + ", ".join(f"{k}={v}" for k, v in sorted(counts.items()) if v)
            )
            for case_id in sorted(case_results.get("results") or {}):
                entry = case_results["results"][case_id]
                node = f" ({entry['node_id']})" if entry.get("node_id") else ""
                msg = entry.get("message") or ""
                suffix = f" — {msg}" if msg and entry["status"] in {
                    "pending", "not_executed"
                } else ""
                click.echo(f"    {case_id}: {entry['status']}{node}{suffix}")
        run_ref = summary.run_name or summary.run_id
        click.echo(f"  Inspect/Diff: asta report --run-id {run_ref} | asta diff <baseline> {run_ref}")

    # CI/CD mode: threshold-based exit codes (preserve ci_mode exit_code, don't let run_summary_outcome overwrite)
    ci_exit_code = 0
    if ci_mode:
        if summary.status == "cancelled":
            ci_exit_code = 3
        elif summary.status == "partial":
            ci_exit_code = 2
        elif summary.failed_count > 0:
            ci_exit_code = 1
        elif summary.flaky_count > 0 or summary.error_count > 0 or summary.inconclusive_count > 0:
            ci_exit_code = 2
        elif summary.blocked_count > 0 or summary.unsupported_count > 0:
            ci_exit_code = 3
        # Quality gate breach also forces exit 1 (handled by runner summary.exit_code)
        if getattr(summary, "exit_code", 0) == 1:
            ci_exit_code = 1
        # Generate PR summary (redacted)
        _generate_pr_summary(summary, workspace_path)
        if publish:
            from asta.audit import AuditActorType, AuditEventType, AuditFacade, AuditSeverity
            from asta.configuration import load_project_configuration
            from asta.integrations.git_pr import publish_pr_feedback
            from asta.integrations.ledger import PublishLedger
            from asta.integrations.policy import (
                PublishPolicyError,
                build_http_client,
                resolve_integration_token,
                validate_publish_target,
            )

            integ_cfg = (load_project_configuration(Path(project.source_path)) or {}).get("integrations") or {}
            bug_cards: list[dict[str, Any]] = []
            report_json_file = workspace_path / "reports" / summary.run_id / "report.json"
            if report_json_file.is_file():
                try:
                    rep_obj = json.loads(report_json_file.read_text(encoding="utf-8"))
                    if isinstance(rep_obj.get("bug_cards"), list):
                        bug_cards = rep_obj["bug_cards"]
                except Exception:
                    pass
            try:
                validate_publish_target(
                    target=publish_target or "",
                    allowlist=integ_cfg.get("allowed_repos") or [],
                    allow_override=allow_target,
                )
                token = resolve_integration_token(credential_ref or integ_cfg.get("credential_ref"))
                pr_md = (workspace_path / "reports" / summary.run_id / "pr_summary.md").read_text(encoding="utf-8")
                with build_http_client() as client:
                    pub_res = publish_pr_feedback(
                        provider=publish_provider,  # type: ignore[arg-type]
                        project_id=project.id,
                        repo=publish_target or "",
                        pr_number=pr_number or 1,
                        run_id=summary.run_id,
                        verdict=summary.verdict,
                        summary_markdown=pr_md,
                        ledger=PublishLedger(workspace_path / ".asta" / "asta.db"),
                        client=client,
                        api_base=integ_cfg.get("github_api_base" if publish_provider == "github" else "gitlab_api_base"),
                        token=token,
                        commit_sha=commit_sha,
                        bug_cards=bug_cards,
                        post_annotations=publish_annotations,
                        post_status_gate=publish_status_gate,
                        dry_run=False,
                    )
                AuditFacade(workspace_path / ".asta" / "asta.db").logger.log_event(
                    event_type=AuditEventType.INTEGRATION_PUBLISHED,
                    severity=AuditSeverity.WARNING if pub_res.errors else AuditSeverity.INFO,
                    actor_type=AuditActorType.USER,
                    actor_id="cli-user",
                    actor_source="cli",
                    entity_type="run",
                    entity_id=summary.run_id,
                    action="ci_publish_pr",
                    reason="CI PR feedback publish completed",
                    metadata={
                        "provider": publish_provider,
                        "target": publish_target,
                        "pr_number": pr_number,
                        "error_count": len(pub_res.errors),
                    },
                )
                if pub_res.errors:
                    if not json_mode:
                        for err in pub_res.errors:
                            click.echo(f"Warning (publish): {err}")
                    if ci_exit_code == 0:
                        ci_exit_code = EXIT_BLOCKED_OR_INVALID
            except PublishPolicyError as exc:
                raise AstaCliError(
                    str(exc),
                    exit_code=EXIT_BLOCKED_OR_INVALID,
                    status="blocked",
                    error_code="publish_policy_denied",
                    command="run",
                ) from exc

    status, outcome_exit_code, error_message, error_code = run_summary_outcome(summary)
    if ci_mode:
        exit_code = ci_exit_code
    else:
        exit_code = outcome_exit_code
    finish_command(
        json_mode=json_mode,
        command="run",
        status=status,
        exit_code=exit_code,
        data=summary.to_dict(),
        error_message=error_message if json_mode else None,
        error_code=error_code,
    )


def _generate_failure_bundle(
    persistence: PersistenceManager,
    summary,
    project,
    workspace_path: Path,
) -> None:
    """Generate one-line failure reproduction bundle."""
    run_id = summary.run_id
    bundle = {
        "run_id": run_id,
        "project": project.name,
        "timestamp": summary.completed_at,
        "failures": [],
    }

    for check in summary.checks:
        if check["status"] in ("Failed", "Error"):
            attempt = check["attempts"][-1] if check["attempts"] else {}
            bundle["failures"].append({
                "check_key": check["check_key"],
                "capability_id": check["capability_id"],
                "test_type": check["test_type"],
                "exit_code": attempt.get("exit_code"),
                "duration_seconds": attempt.get("duration_seconds"),
                "reason": attempt.get("reason", check.get("reason")),
                "stdout_artifact": attempt.get("artifacts", {}).get("stdout"),
                "stderr_artifact": attempt.get("artifacts", {}).get("stderr"),
                "junit_xml_artifact": attempt.get("artifacts", {}).get("junit_xml"),
                "screenshot_artifact": attempt.get("artifacts", {}).get("screenshot"),
                "trace_artifact": attempt.get("artifacts", {}).get("trace"),
                "video_artifact": attempt.get("artifacts", {}).get("video"),
                "axe_results_artifact": attempt.get("artifacts", {}).get("axe_results"),
                "pw_artifacts": {
                    key: value
                    for key, value in attempt.get("artifacts", {}).items()
                    if key.startswith(
                        (
                            "screenshot",
                            "trace",
                            "video",
                            "axe",
                            "visual_diff",
                            "visual_baseline",
                            "layout_audit",
                        )
                    )
                },
            })

    # Store as artifact
    import base64
    bundle_json = json.dumps(bundle, indent=2)
    persistence.artifact_manager.store_run_artifact(
        run_id, "failure_bundle", bundle_json.encode("utf-8"), redaction_state="checked_clean"
    )

    # Write to reports directory for easy access
    reports_dir = workspace_path / "reports" / summary.run_id
    reports_dir.mkdir(parents=True, exist_ok=True)
    (reports_dir / "failure_bundle.json").write_text(bundle_json)
    (reports_dir / "failure_bundle.json.b64").write_text(base64.b64encode(bundle_json.encode()).decode())


def _generate_pr_summary(summary, workspace_path: Path) -> None:
    """Generate redacted PR summary for CI/CD integration."""
    from asta.integrations.redaction import redact_outbound_text, redact_pr_summary

    reports_dir = workspace_path / "reports" / summary.run_id
    reports_dir.mkdir(parents=True, exist_ok=True)

    pr_summary = redact_pr_summary(
        {
            "run_id": summary.run_id,
            "project": summary.project_name,
            "verdict": summary.verdict,
            "quality_disposition": summary.quality_disposition,
            "summary": {
                "total": summary.checks_total,
                "passed": summary.passed_count,
                "failed": summary.failed_count,
                "flaky": summary.flaky_count,
                "skipped": summary.skipped_count,
                "blocked": summary.blocked_count,
                "unsupported": summary.unsupported_count,
                "inconclusive": summary.inconclusive_count,
                "error": summary.error_count,
            },
            "failed_checks": [
                {
                    "check_key": c["check_key"],
                    "capability_id": c["capability_id"],
                    "reason": c["reason"],
                }
                for c in summary.checks
                if c["status"] in ("Failed", "Error")
            ],
        }
    )

    (reports_dir / "pr_summary.json").write_text(json.dumps(pr_summary, indent=2), encoding="utf-8")

    # Markdown format for PR comments (redacted)
    md_lines = [
        f"## ASTA Test Results: {summary.run_id}",
        f"**Project:** {pr_summary['project']}",
        f"**Verdict:** {pr_summary['verdict']}",
        f"**Quality:** {pr_summary['quality_disposition']}",
        "",
        "| Status | Count |",
        "|--------|-------|",
    ]
    for status in ["Passed", "Failed", "Flaky", "Skipped", "Blocked", "Unsupported", "Inconclusive", "Error"]:
        count = getattr(summary, f"{status.lower()}_count", 0)
        md_lines.append(f"| {status} | {count} |")

    if pr_summary["failed_checks"]:
        md_lines.extend(["", "### Failed Checks", ""])
        for c in pr_summary["failed_checks"]:
            md_lines.append(f"- **{c['check_key']}** ({c['capability_id']}): {c['reason']}")

    (reports_dir / "pr_summary.md").write_text(redact_outbound_text("\n".join(md_lines)), encoding="utf-8")
