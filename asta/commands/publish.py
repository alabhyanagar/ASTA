"""ASTA publish command: explicit opt-in PR comments and issue-tracker sync (M4c, ASTA-405/406)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import click

from asta.audit import AuditActorType, AuditEventType, AuditFacade, AuditSeverity
from asta.commands.common import (
    EXIT_BLOCKED_OR_INVALID,
    EXIT_SUCCESS,
    AstaCliError,
    finish_command,
)
from asta.configuration import ProjectConfigurationError, load_project_configuration
from asta.integrations.git_pr import publish_pr_feedback
from asta.integrations.issues import sync_bug_cards
from asta.integrations.ledger import PublishLedger
from asta.integrations.policy import (
    PublishPolicyError,
    build_http_client,
    resolve_integration_token,
    validate_publish_target,
)
from asta.integrations.redaction import redact_outbound_text
from asta.models import Project, resolve_workspace_path
from asta.persistence import PersistenceManager
from asta.reporting import ReportComposer, ReportError


def _load_run_and_report(
    workspace: Path, run_id: str, project_arg: str | None
) -> tuple[dict[str, Any], Project]:
    composer = ReportComposer(workspace)
    proj_path_arg: Path | None = None
    if project_arg:
        proj = Project.load(project_arg, workspace)
        if proj is None:
            raise AstaCliError(
                f"Project '{project_arg}' not found.",
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="not_found",
                error_code="project_not_found",
                command="publish",
            )
        proj_path_arg = Path(proj.source_path)
    try:
        selected = composer.select_run(run_id=run_id, project_path=proj_path_arg)
    except ReportError as exc:
        raise AstaCliError(
            str(exc),
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="ambiguous",
            error_code="ambiguous_run_reference",
            command="publish",
        ) from exc
    if selected is None:
        raise AstaCliError(
            f"Run '{run_id}' not found.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="not_found",
            error_code="run_not_found",
            command="publish",
        )
    summary, proj_dict = selected
    project = Project.load(str(proj_dict.get("id") or proj_dict.get("source_path") or ""), workspace)
    if project is None:
        raise AstaCliError(
            "Owning project could not be loaded for this run.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="not_found",
            error_code="project_not_found",
            command="publish",
        )
    report = composer.build_report(
        summary=summary,
        project=project.to_dict(),
        artifact_manager=PersistenceManager(workspace).artifact_manager,
    )
    return report, project


def _load_integrations_cfg(project: Project) -> dict[str, Any]:
    try:
        cfg = load_project_configuration(Path(project.source_path)) or {}
    except ProjectConfigurationError as exc:
        raise AstaCliError(
            str(exc),
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="invalid_config",
            error_code="invalid_config",
            command="publish",
        ) from exc
    integ = cfg.get("integrations")
    return dict(integ) if isinstance(integ, dict) else {}


def _load_pr_markdown(workspace: Path, run_id: str, report: dict[str, Any]) -> str:
    md_path = workspace / "reports" / run_id / "pr_summary.md"
    if md_path.is_file():
        return redact_outbound_text(md_path.read_text(encoding="utf-8"))
    lines = [
        f"## ASTA Test Results: {run_id}",
        f"**Project:** {report['project']['name']}",
        f"**Verdict:** {report['verdict']}",
        f"**Quality:** {report['quality_disposition']}",
        "",
        "| Status | Count |",
        "|--------|-------|",
    ]
    for status, count in (report.get("status_counts") or {}).items():
        lines.append(f"| {status} | {count} |")
    return redact_outbound_text("\n".join(lines))


@click.group("publish", help="Publish redacted PR feedback or sync bug tickets (explicit opt-in)")
def sta_publish() -> None:
    """Publish test feedback to external Git/issue-tracker providers."""


@sta_publish.command("pr", help="Post or update a deduplicated PR summary comment and status gate")
@click.option("--provider", type=click.Choice(["github", "gitlab"]), required=True)
@click.option("--target", required=True, help="Repository slug (e.g. owner/repo or group/project).")
@click.option("--pr", "pr_number", type=click.IntRange(1), required=True, help="PR / MR number.")
@click.option("--run-id", required=True, help="Saved run ID or run name.")
@click.option("--project", "project_arg", default=None, help="Project path/name/ID (optional).")
@click.option("--sha", "commit_sha", default=None, help="Commit SHA (required for --annotations / --status-gate).")
@click.option("--credential-ref", default=None, help="Credential reference (env:VAR, os-keyring:svc:acct, file:PATH).")
@click.option("--api-base", default=None, help="Override provider REST API base URL (HTTPS required).")
@click.option("--allow-loopback-http", is_flag=True, help="Allow http://localhost or 127.0.0.1 API base for local tests.")
@click.option("--annotations", "post_annotations", is_flag=True, help="Post inline file/line annotations for eligible BugCards.")
@click.option("--status-gate", "post_status_gate", is_flag=True, help="Post commit status gate matching deterministic verdict.")
@click.option("--report-base-url", default=None, help="Optional base URL to link reports in PR comments.")
@click.option("--publish", is_flag=True, help="Explicit opt-in required to send outbound HTTP requests.")
@click.option("--allow-target", is_flag=True, help="One-off override when target is not yet in asta.toml [integrations].")
@click.option("--dry-run", is_flag=True, help="Preview redacted actions with zero outbound HTTP calls.")
@click.option("--json", "json_mode", is_flag=True, help="Output structured JSON.")
def publish_pr(
    provider: str,
    target: str,
    pr_number: int,
    run_id: str,
    project_arg: str | None,
    commit_sha: str | None,
    credential_ref: str | None,
    api_base: str | None,
    allow_loopback_http: bool,
    post_annotations: bool,
    post_status_gate: bool,
    report_base_url: str | None,
    publish: bool,
    allow_target: bool,
    dry_run: bool,
    json_mode: bool,
) -> None:
    """Publish deduplicated PR feedback behind explicit opt-in and allowlist checks."""
    if not dry_run and not publish:
        raise AstaCliError(
            "External PR publishing requires explicit --publish opt-in (or pass --dry-run to preview).",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="blocked",
            error_code="publish_opt_in_required",
            command="publish pr",
        )

    workspace = resolve_workspace_path()
    report, project = _load_run_and_report(workspace, run_id, project_arg)
    integ_cfg = _load_integrations_cfg(project)
    resolved_run_id = str(report["run_id"])
    ledger = PublishLedger(workspace / ".asta" / "asta.db")
    summary_md = _load_pr_markdown(workspace, resolved_run_id, report)

    effective_dry_run = bool(dry_run)
    resolved_api_base = api_base or (
        integ_cfg.get("github_api_base") if provider == "github" else integ_cfg.get("gitlab_api_base")
    )
    default_bases = {"github": "https://api.github.com", "gitlab": "https://gitlab.com/api/v4"}
    if (
        not effective_dry_run
        and not api_base
        and resolved_api_base
        and resolved_api_base.rstrip("/") != default_bases[provider]
        and not allow_target
    ):
        raise AstaCliError(
            "asta.toml overrides the provider API base URL. Pass --api-base or --allow-target to confirm sending tokens there.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="blocked",
            error_code="publish_policy_denied",
            command="publish pr",
        )
    resolved_cred_ref = credential_ref or integ_cfg.get("credential_ref")

    try:
        if not effective_dry_run:
            validate_publish_target(
                target=target,
                allowlist=integ_cfg.get("allowed_repos") or [],
                allow_override=allow_target,
            )
            token = resolve_integration_token(resolved_cred_ref)
            with build_http_client() as client:
                result = publish_pr_feedback(
                    provider=provider,  # type: ignore[arg-type]
                    project_id=project.id,
                    repo=target,
                    pr_number=pr_number,
                    run_id=resolved_run_id,
                    verdict=str(report["verdict"]),
                    summary_markdown=summary_md,
                    ledger=ledger,
                    client=client,
                    api_base=resolved_api_base,
                    token=token,
                    commit_sha=commit_sha,
                    bug_cards=list(report.get("bug_cards") or []),
                    post_annotations=post_annotations,
                    post_status_gate=post_status_gate,
                    report_base_url=report_base_url,
                    dry_run=False,
                    allow_loopback_http=allow_loopback_http,
                )
        else:
            result = publish_pr_feedback(
                provider=provider,  # type: ignore[arg-type]
                project_id=project.id,
                repo=target,
                pr_number=pr_number,
                run_id=resolved_run_id,
                verdict=str(report["verdict"]),
                summary_markdown=summary_md,
                ledger=ledger,
                commit_sha=commit_sha,
                bug_cards=list(report.get("bug_cards") or []),
                post_annotations=post_annotations,
                post_status_gate=post_status_gate,
                report_base_url=report_base_url,
                dry_run=True,
                allow_loopback_http=allow_loopback_http,
            )
    except PublishPolicyError as exc:
        raise AstaCliError(
            str(exc),
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="blocked",
            error_code="publish_policy_denied",
            command="publish pr",
        ) from exc

    AuditFacade(workspace / ".asta" / "asta.db").logger.log_event(
        event_type=AuditEventType.INTEGRATION_PUBLISHED,
        severity=AuditSeverity.WARNING if result.errors else AuditSeverity.INFO,
        actor_type=AuditActorType.USER,
        actor_id="cli-user",
        actor_source="cli",
        entity_type="run",
        entity_id=resolved_run_id,
        action="publish_pr",
        reason="PR feedback publish completed" if not effective_dry_run else "PR feedback dry-run",
        metadata={
            "provider": provider,
            "target": target,
            "pr_number": pr_number,
            "dry_run": effective_dry_run,
            "error_count": len(result.errors),
        },
    )

    if not json_mode:
        click.echo(f"PR Publish ({provider} {target}#{pr_number}, dry_run={effective_dry_run})")
        for item in result.results:
            click.echo(f"  - {item.kind}: {item.action} {item.remote_url or item.detail}")
    exit_code = EXIT_BLOCKED_OR_INVALID if result.errors else EXIT_SUCCESS
    finish_command(
        json_mode=json_mode,
        command="publish pr",
        status="partial" if result.errors else "completed",
        exit_code=exit_code,
        data=result.model_dump(),
        error_message="; ".join(result.errors) if result.errors and json_mode else None,
        error_code="publish_partial_failure" if result.errors else None,
    )


@sta_publish.command("issues", help="Create or update deduplicated bug tickets from ASTA-306 BugCards")
@click.option("--provider", type=click.Choice(["github", "jira", "linear"]), required=True)
@click.option("--target", required=True, help="Repo slug (GitHub), project key (Jira), or team ID (Linear).")
@click.option("--run-id", required=True, help="Saved run ID or run name.")
@click.option("--project", "project_arg", default=None, help="Project path/name/ID (optional).")
@click.option("--credential-ref", default=None, help="Credential reference (env:VAR, os-keyring:svc:acct, file:PATH).")
@click.option("--api-base", default=None, help="Override provider REST/GraphQL base URL (HTTPS required).")
@click.option("--allow-loopback-http", is_flag=True, help="Allow http://localhost or 127.0.0.1 API base for local tests.")
@click.option("--min-severity", type=click.Choice(["low", "medium", "high", "critical"]), default="low", show_default=True)
@click.option("--reopen", is_flag=True, help="Reopen previously closed matching tickets instead of skipping.")
@click.option("--report-base-url", default=None, help="Optional base URL to link reports inside bug tickets.")
@click.option("--publish", is_flag=True, help="Explicit opt-in required to send outbound HTTP requests.")
@click.option("--allow-target", is_flag=True, help="One-off override when target is not yet in asta.toml [integrations].")
@click.option("--dry-run", is_flag=True, help="Preview redacted ticket actions with zero outbound HTTP calls.")
@click.option("--json", "json_mode", is_flag=True, help="Output structured JSON.")
def publish_issues(
    provider: str,
    target: str,
    run_id: str,
    project_arg: str | None,
    credential_ref: str | None,
    api_base: str | None,
    allow_loopback_http: bool,
    min_severity: str,
    reopen: bool,
    report_base_url: str | None,
    publish: bool,
    allow_target: bool,
    dry_run: bool,
    json_mode: bool,
) -> None:
    """Sync deduplicated bug tickets behind explicit opt-in and allowlist checks."""
    if not dry_run and not publish:
        raise AstaCliError(
            "External issue sync requires explicit --publish opt-in (or pass --dry-run to preview).",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="blocked",
            error_code="publish_opt_in_required",
            command="publish issues",
        )

    workspace = resolve_workspace_path()
    report, project = _load_run_and_report(workspace, run_id, project_arg)
    integ_cfg = _load_integrations_cfg(project)
    resolved_run_id = str(report["run_id"])
    bug_cards = list(report.get("bug_cards") or [])
    ledger = PublishLedger(workspace / ".asta" / "asta.db")
    effective_dry_run = bool(dry_run)

    cfg_base_map = {
        "github": integ_cfg.get("github_api_base"),
        "jira": integ_cfg.get("jira_base_url"),
        "linear": integ_cfg.get("linear_api_base"),
    }
    resolved_api_base = api_base or cfg_base_map.get(provider)
    default_issue_bases = {
        "github": "https://api.github.com",
        "linear": "https://api.linear.app/graphql",
    }
    if (
        not effective_dry_run
        and not api_base
        and resolved_api_base
        and provider in default_issue_bases
        and resolved_api_base.rstrip("/") != default_issue_bases[provider]
        and not allow_target
    ):
        raise AstaCliError(
            "asta.toml overrides the provider API base URL. Pass --api-base or --allow-target to confirm sending tokens there.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="blocked",
            error_code="publish_policy_denied",
            command="publish issues",
        )
    resolved_cred_ref = credential_ref or integ_cfg.get("credential_ref")

    try:
        if not effective_dry_run:
            validate_publish_target(
                target=target,
                allowlist=integ_cfg.get("allowed_issue_projects") or [],
                allow_override=allow_target,
            )
            token = resolve_integration_token(resolved_cred_ref)
            with build_http_client() as client:
                result = sync_bug_cards(
                    provider=provider,  # type: ignore[arg-type]
                    project_id=project.id,
                    target=target,
                    run_id=resolved_run_id,
                    bug_cards=bug_cards,
                    ledger=ledger,
                    client=client,
                    api_base=resolved_api_base,
                    token=token,
                    min_severity=min_severity,
                    reopen=reopen,
                    report_base_url=report_base_url,
                    dry_run=False,
                    allow_loopback_http=allow_loopback_http,
                )
        else:
            result = sync_bug_cards(
                provider=provider,  # type: ignore[arg-type]
                project_id=project.id,
                target=target,
                run_id=resolved_run_id,
                bug_cards=bug_cards,
                ledger=ledger,
                min_severity=min_severity,
                reopen=reopen,
                report_base_url=report_base_url,
                dry_run=True,
                allow_loopback_http=allow_loopback_http,
            )
    except PublishPolicyError as exc:
        raise AstaCliError(
            str(exc),
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="blocked",
            error_code="publish_policy_denied",
            command="publish issues",
        ) from exc

    AuditFacade(workspace / ".asta" / "asta.db").logger.log_event(
        event_type=AuditEventType.INTEGRATION_PUBLISHED,
        severity=AuditSeverity.WARNING if result.errors else AuditSeverity.INFO,
        actor_type=AuditActorType.USER,
        actor_id="cli-user",
        actor_source="cli",
        entity_type="run",
        entity_id=resolved_run_id,
        action="publish_issues",
        reason="Issue sync completed" if not effective_dry_run else "Issue sync dry-run",
        metadata={
            "provider": provider,
            "target": target,
            "dry_run": effective_dry_run,
            "item_count": len(result.results),
            "error_count": len(result.errors),
        },
    )

    if not json_mode:
        click.echo(f"Issue Sync ({provider} {target}, dry_run={effective_dry_run})")
        for item in result.results:
            click.echo(f"  - {item.bug_id}: {item.action} {item.remote_url or item.detail}")
    exit_code = EXIT_BLOCKED_OR_INVALID if result.errors else EXIT_SUCCESS
    finish_command(
        json_mode=json_mode,
        command="publish issues",
        status="partial" if result.errors else "completed",
        exit_code=exit_code,
        data=result.model_dump(),
        error_message="; ".join(result.errors) if result.errors and json_mode else None,
        error_code="publish_partial_failure" if result.errors else None,
    )
