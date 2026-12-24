#!/usr/bin/env python3
"""ASTA test command: simplified all-in-one local runner for development."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import click

from asta.commands.common import (
    EXIT_BLOCKED_OR_INVALID,
    EXIT_SUCCESS,
    AstaCliError,
    ensure_project_mutable,
    finish_command,
    maybe_init_llm_client_with_consent,
    resolve_changed_since,
    resolve_project_for_cli,
)
from asta.inspection import inspect_project
from asta.models import resolve_workspace_path, validate_run_name_available
from asta.scope import normalize_scope_types


@click.command("test", help="All-in-one local test runner: inspect, plan, approve, and run")
@click.argument("path", type=str, required=False)
@click.option("--types", multiple=True, help="Test types to run (unit, integration, api, system, ui, regression)")
@click.option("--level", type=click.Choice(["unit", "integration", "regression", "system", "api", "ui", "accessibility"]), help="Single test level to run")
@click.option("--changed-since", help="Run tests affected by changes since git ref (e.g., main)")
@click.option("--full-suite", is_flag=True, default=False, help="Override --changed-since scoping and run the full selected suite")
@click.option("--shard", default=None, help="Playwright shard for batched suites, form current/total (e.g. 1/4)")
@click.option(
    "--browsers",
    "browsers",
    multiple=True,
    help="Playwright browser engine(s): chromium, firefox, webkit (comma-separated or repeatable).",
)
@click.option(
    "--viewports",
    "viewports",
    multiple=True,
    help="Viewport preset(s) or WxH (mobile, tablet, desktop, e.g. 1440x900).",
)
@click.option(
    "--themes",
    "themes",
    multiple=True,
    help="Color-scheme theme(s): light, dark (comma-separated or repeatable).",
)
@click.option(
    "--responsive/--no-responsive",
    "responsive",
    default=None,
    help="Enable or disable multi-viewport deterministic layout audit checks.",
)
@click.option(
    "--visual/--no-visual",
    "visual",
    default=None,
    help="Enable or disable visual regression diffing against approved baselines.",
)
@click.option(
    "--visual-threshold",
    "visual_threshold",
    type=float,
    default=None,
    help="Maximum allowed pixel diff ratio for visual regression checks (0.0..1.0).",
)
@click.option("--sidecar/--no-sidecar", default=False, help="Start a sidecar service for API/system tests")
@click.option("--start-cmd", help="Command to start sidecar service")
@click.option("--health-url", help="Health check URL for sidecar readiness")
@click.option("--sidecar-port", type=int, default=8000, show_default=True, help="Container TCP port exposed by the app sidecar service")
@click.option(
    "--service-sidecar",
    "service_sidecars",
    multiple=True,
    help="Ephemeral infra service sidecar(s): postgres, redis, mysql, kafka",
)
@click.option("--dry-run", is_flag=True, help="Show plan without executing")
@click.option("--fail-fast", is_flag=True, help="Stop on first failure")
@click.option("--timeout", type=int, help="Override timeout in seconds")
@click.option("--keep-artifacts-on-fail", is_flag=True, help="Preserve artifacts on failure")
@click.option(
    "--confirm-ownership",
    is_flag=True,
    help="Confirm project ownership/authorization when auto-initializing an unregistered folder.",
)
@click.option("--verbose", "-v", is_flag=True, help="Verbose output")
@click.option(
    "--name",
    "--run-name",
    "run_name",
    default=None,
    help="Optional unique label for this run (used with 'asta diff' / 'asta report').",
)
@click.option(
    "--ai/--no-ai",
    "ai_enabled",
    default=None,
    help="Enable or disable AI draft generation & failure diagnosis (default: auto when .asta/ai.toml is enabled).",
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
    help="Focus generated drafts on a specific module, route, or capability.",
)
@click.option(
    "--max-files",
    type=click.IntRange(1, 50),
    default=5,
    show_default=True,
    help="Maximum number of draft files to synthesize when --generate-drafts is set.",
)
@click.option(
    "--generate-drafts",
    is_flag=True,
    default=False,
    help="Generate test drafts into .asta/drafts/<plan_hash>/ before planning.",
)
@click.option(
    "--allow-ai-drafts",
    is_flag=True,
    default=False,
    help="Explicitly allow binding and executing verified drafts in /workspace/drafts:ro.",
)
@click.option(
    "--include-drafts",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    default=None,
    help="Bind and execute a verified draft bundle directory (requires --allow-ai-drafts).",
)
@click.option(
    "--max-workers",
    type=click.IntRange(1, 16),
    default=None,
    help="Maximum concurrent check workers (1..16; defaults to asta.toml max_workers or 1).",
)
@click.option("--json", "json_mode", is_flag=True, help="Output structured JSON")
def sta_test(
    path: str | None,
    types: tuple[str, ...],
    level: str | None,
    changed_since: str | None,
    full_suite: bool,
    shard: str | None,
    sidecar: bool,
    start_cmd: str | None,
    health_url: str | None,
    sidecar_port: int,
    service_sidecars: tuple[str, ...],
    dry_run: bool,
    fail_fast: bool,
    timeout: int | None,
    keep_artifacts_on_fail: bool,
    confirm_ownership: bool,
    verbose: bool,
    run_name: str | None,
    json_mode: bool,
    ai_enabled: bool | None = None,
    max_workers: int | None = None,
    model_override: str | None = None,
    focus: str | None = None,
    max_files: int = 5,
    generate_drafts: bool = False,
    allow_ai_drafts: bool = False,
    include_drafts: Path | None = None,
    browsers: tuple[str, ...] = (),
    viewports: tuple[str, ...] = (),
    themes: tuple[str, ...] = (),
    responsive: bool | None = None,
    visual: bool | None = None,
    visual_threshold: float | None = None,
) -> None:
    """Run tests with a single command: inspect → plan → approve → run."""
    if include_drafts is not None and not allow_ai_drafts:
        raise AstaCliError(
            "--include-drafts requires explicit --allow-ai-drafts opt-in before drafted tests can execute.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="blocked",
            error_code="ai_draft_approval_required",
            command="test",
        )
    workspace_path = resolve_workspace_path()

    # Resolve project (auto-initialize only when explicitly missing)
    try:
        project, resolved_path = resolve_project_for_cli(
            path or ".", workspace_path, json_mode=json_mode, command="test"
        )
    except AstaCliError as exc:
        if exc.error_code != "project_not_found":
            raise
        target_path = str(Path(path or ".").resolve())
        if not json_mode:
            click.echo("No ASTA project found. Initializing...")
        _auto_init(
            target_path,
            workspace_path=workspace_path,
            json_mode=json_mode,
            confirm_ownership=confirm_ownership,
        )
        project, resolved_path = resolve_project_for_cli(
            target_path, workspace_path, json_mode=json_mode, command="test"
        )

    ensure_project_mutable(project, command="test", action="plan and execute checks")

    llm_client, effective_ai, confirm_remote_cb = maybe_init_llm_client_with_consent(
        workspace_path,
        Path(resolved_path),
        ai_enabled=ai_enabled,
        json_mode=json_mode,
        purpose="AI test enhancement",
        model_override=model_override,
    )

    # Determine test types (supports both repeatable --types and comma-separated values)
    test_types = normalize_scope_types(types) if types else []
    if level and level not in test_types:
        test_types.append(level)
    if not test_types:
        test_types = ["unit", "integration"]

    if start_cmd and not sidecar:
        sidecar = True

    if sidecar and not start_cmd:
        raise AstaCliError(
            "--sidecar requires --start-cmd",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="invalid_usage",
            error_code="missing_start_cmd",
            command="test",
        )

    # Run the full pipeline
    if not json_mode:
        click.echo("=== ASTA Test Pipeline ===")
        click.echo(f"Project: {project.name}")
        click.echo(f"Scope: {', '.join(test_types)}")
        click.echo()

    # Step 1: Inspect
    if not json_mode:
        click.echo("Step 1/4: Inspecting project...")
    inspection = inspect_project(str(resolved_path))
    if verbose and not json_mode:
        for fact in inspection.get_high_confidence_facts():
            click.echo(f"  Found: {fact.category}={fact.name} ({fact.value or 'detected'})")

    # Step 2: Plan
    if not json_mode:
        click.echo("Step 2/4: Creating test plan...")

    # We need to call the plan command programmatically
    from asta.models import ProjectScope
    from asta.persistence import PersistenceManager
    from asta.planner import create_plan

    # Convert inspection to facts format
    inspection_facts = [fact.to_dict() for fact in inspection.get_high_confidence_facts()]

    # Create project scope - use project's risk_approval
    project.scope.types = list(test_types)
    project_scope = ProjectScope(
        types=list(test_types),
        risk_approval=project.scope.risk_approval,
    )

    # Load [security]/[api]/[auth] references (values never enter config here;
    # only credential references are bound by the planner).
    import hashlib
    import json

    from asta.commands.plan import (
        _resolve_api_plan_inputs,
        _resolve_auth_plan_inputs,
        normalize_service_sidecars,
    )
    from asta.configuration import ProjectConfigurationError, load_project_configuration

    try:
        _project_config = load_project_configuration(resolved_path) or {}
    except ProjectConfigurationError as exc:
        raise AstaCliError(
            str(exc),
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="invalid_config",
            error_code="invalid_config",
            command="test",
        ) from exc

    config_digest = (
        hashlib.sha256(
            json.dumps(_project_config, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        if _project_config
        else None
    )

    resolved_service_sidecars = normalize_service_sidecars(service_sidecars)
    eff_target = project.target_url if getattr(project, "intake_mode", "local") == "black_box" else None
    api_execution, api_facts = _resolve_api_plan_inputs(
        Path(project.source_path),
        _project_config.get("api") or {},
        eff_target,
        None,
        project_runs_dir=project.get_runs_dir(workspace_path),
        black_box_mode=(getattr(project, "intake_mode", "local") == "black_box"),
    )
    if api_facts:
        inspection_facts.extend(api_facts)
    if sidecar:
        origin = "http://sidecar" if int(sidecar_port) == 80 else f"http://sidecar:{int(sidecar_port)}"
        api_execution["sidecar"] = {
            "enabled": True,
            "start_cmd": start_cmd,
            "health_url": health_url or "/health",
            "port": int(sidecar_port),
        }
        if not api_execution.get("target_url"):
            api_execution["target_url"] = f"{origin}/"
            api_execution["allowed_targets"] = [origin]
            api_execution["allowed_hosts"] = [origin]
            api_execution["allow_private_targets"] = True

    _security_cfg = _project_config.get("security") or {}

    from asta.planner_specs import resolve_visual_config

    try:
        visual_config = resolve_visual_config(
            _project_config.get("visual"),
            browsers=list(browsers) if browsers else None,
            viewports=list(viewports) if viewports else None,
            themes=list(themes) if themes else None,
            responsive=responsive,
            visual=visual,
            visual_threshold=visual_threshold,
        )
    except ValueError as exc:
        raise AstaCliError(
            str(exc),
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="invalid_usage",
            error_code="invalid_config",
            command="test",
        ) from exc

    # Create authorization manifest
    authorization_manifest = {
        "allowed_targets": list(api_execution.get("allowed_targets") or []),
        "api_assertions": list(api_execution.get("assertions") or []),
        "api_execution": api_execution,
        "service_sidecars": resolved_service_sidecars,
        "security_tools": _security_cfg.get("tools"),
        "security_fail_on_severity": _security_cfg.get("fail_on_severity", "high"),
        "auth_session": _resolve_auth_plan_inputs(
            _project_config.get("auth") or {}, _project_config.get("api") or {}
        ),
        "quality_gates": _project_config.get("quality_gates") or {},
        "playwright_shard": shard,
        "config_digest": config_digest,
        **({"visual_config": visual_config} if visual_config is not None else {}),
    }

    # Resolve --changed-since scoping before planning (full-suite overrides).
    changed_mapping, changed_result = (None, None)
    if changed_since:
        changed_mapping, changed_result = resolve_changed_since(
            Path(project.source_path), changed_since, command="test"
        )
        if not json_mode:
            click.echo(
                f"Changed-since {changed_since}: "
                f"{len(changed_result.changed_files)} changed file(s), "
                f"{len(changed_mapping.impacted_files)} impacted test(s)"
                + (" (full suite override)" if full_suite else "")
            )

    # Optional M2d draft synthesis (--generate-drafts) / draft binding (--include-drafts)
    drafts_generated_info: dict[str, Any] | None = None
    effective_include_drafts: Path | None = (
        Path(include_drafts).resolve() if include_drafts is not None else None
    )
    drafts_skipped_dry_run = False
    if generate_drafts and dry_run:
        drafts_skipped_dry_run = True
        if not json_mode:
            click.echo("Dry-run mode: skipping draft file generation to avoid disk writes.")
    elif generate_drafts:
        from asta.adapters.playwright_crawler import load_page_contexts
        from asta.ai.generator import DraftGenerator
        from asta.inspection import load_project_context
        from asta.oracle_extractor import load_project_oracles

        seed_plan = create_plan(
            project=project,
            inspection_facts=inspection_facts,
            project_scope=project_scope,
            authorization_manifest=authorization_manifest,
            plan_revision=1,
            changed_mapping=changed_mapping,
            changed_result=changed_result,
            full_suite=full_suite,
        )
        oracle_bundle = load_project_oracles(workspace_path, project.id)
        oracles = oracle_bundle.oracles if oracle_bundle is not None else []
        page_contexts = load_page_contexts(workspace_path, project.id)
        context_bundle = load_project_context(workspace_path, project.id)
        _, draft_manifest, bundle_dir = DraftGenerator().run_four_step_pipeline(
            project_path=Path(resolved_path),
            workspace_path=workspace_path,
            output_base_dir=Path(resolved_path) / ".asta" / "drafts",
            project_id=project.id,
            oracles=oracles,
            page_contexts=page_contexts,
            context_bundle=context_bundle,
            plan_hash=seed_plan.content_hash[:12],
            focus=focus,
            max_files=max_files,
            model_override=model_override,
            llm_client=llm_client,
            ai_enabled=effective_ai,
            confirm_remote_cb=confirm_remote_cb,
            allowed_targets=authorization_manifest.get("allowed_targets"),
            intake_mode=getattr(project, "intake_mode", "local"),
            target_url=getattr(project, "target_url", None),
            ai_sub_dir=True,
        )
        if allow_ai_drafts and effective_include_drafts is None:
            effective_include_drafts = bundle_dir
        elif not allow_ai_drafts and not json_mode:
            click.echo(
                f"Warning: Generated {len(draft_manifest.files)} draft(s) in {bundle_dir}; "
                "pass --allow-ai-drafts to bind and execute them."
            )
        drafts_generated_info = {
            "draft_dir": str(bundle_dir),
            "bundle_sha256": draft_manifest.bundle_sha256,
            "generator_mode": draft_manifest.generator_mode,
            "files": [f.path for f in draft_manifest.files],
            "executed": bool(allow_ai_drafts),
        }

    if effective_include_drafts is not None:
        authorization_manifest["include_drafts"] = str(effective_include_drafts)

    # Check if there's an existing plan that matches the current project scope
    existing_plan = project.get_current_plan(workspace_path)
    existing_digest = None
    existing_draft_dir = None
    existing_scoping_mode = None
    if existing_plan is not None and existing_plan.provenance is not None:
        existing_digest = (
            existing_plan.provenance.get("config_digest")
            if isinstance(existing_plan.provenance, dict)
            else getattr(existing_plan.provenance, "config_digest", None)
        )
        existing_draft_dir = (
            existing_plan.provenance.get("draft_dir")
            if isinstance(existing_plan.provenance, dict)
            else getattr(existing_plan.provenance, "draft_dir", None)
        )
        existing_scoping_mode = (
            existing_plan.provenance.get("scoping_mode")
            if isinstance(existing_plan.provenance, dict)
            else getattr(existing_plan.provenance, "scoping_mode", None)
        )

    # Check if we need to create a new plan or can reuse existing.
    # Scoping/sidecar/config/draft changes must never be silently ignored by plan reuse.
    if (
        effective_include_drafts is None
        and not existing_draft_dir
        and not sidecar
        and not resolved_service_sidecars
        and not changed_since
        and not full_suite
        and not shard
        and not browsers
        and not viewports
        and not themes
        and responsive is None
        and visual is None
        and visual_threshold is None
        and not start_cmd
        and not health_url
        and sidecar_port == 8000
        and existing_plan
        and existing_scoping_mode == "full"
        and set(existing_plan.scope_types) == set(test_types)
        and existing_digest == config_digest
    ):
        # Reuse existing plan
        plan = existing_plan
        plan_revision = plan.plan_revision
    else:
        # Create new plan
        existing_plans = project.list_plans(workspace_path)
        plan_revision = max((p.plan_revision for p in existing_plans), default=0) + 1
        prev_plan = project.get_current_plan(workspace_path)

        try:
            plan = create_plan(
                project=project,
                inspection_facts=inspection_facts,
                project_scope=project_scope,
                authorization_manifest=authorization_manifest,
                plan_revision=plan_revision,
                previous_plan_hash=prev_plan.content_hash if prev_plan is not None else None,
                changed_mapping=changed_mapping,
                changed_result=changed_result,
                full_suite=full_suite,
            )
        except ValueError as exc:
            raise AstaCliError(
                f"Draft bundle verification failed while creating plan: {exc}",
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="invalid_drafts",
                error_code="draft_integrity_failed",
                command="test",
            ) from exc

    if dry_run:
        if not json_mode:
            click.echo("Plan preview (dry-run mode, not persisted or executed):")
            for check in plan.checks:
                click.echo(f"  - {check.capability_id}: {check.title}")
        finish_command(
            json_mode=json_mode,
            command="test",
            status="plan_created",
            exit_code=EXIT_SUCCESS,
            data={
                "plan_revision": plan.plan_revision,
                "dry_run": True,
                "persisted": False,
                **({"drafts_skipped_dry_run": True} if drafts_skipped_dry_run else {}),
                **({"drafts_generated": drafts_generated_info} if drafts_generated_info else {}),
            },
        )
        return

    # Save project scope and plan
    project.selected_plan_revision = plan.plan_revision
    persistence = PersistenceManager(workspace_path)
    project.save(workspace_path)
    persistence.sync_project_record(project)
    plan.save(workspace_path, project.id)

    if not plan.get_included_checks() and drafts_generated_info is not None and not allow_ai_drafts:
        if not json_mode:
            click.echo(
                f"No existing repository checks scheduled; drafts saved in {drafts_generated_info['draft_dir']}."
            )
            click.echo("Pass --allow-ai-drafts to bind and execute these drafts.")
        finish_command(
            json_mode=json_mode,
            command="test",
            status="drafts_generated",
            exit_code=EXIT_SUCCESS,
            data={
                "plan_revision": plan.plan_revision,
                "drafts_generated": drafts_generated_info,
                "draft_dir": drafts_generated_info["draft_dir"],
                "bundle_sha256": drafts_generated_info["bundle_sha256"],
                "executed": False,
            },
        )
        return

    # Step 3: Approve
    if not json_mode:
        click.echo("Step 3/4: Approving checks...")

    from asta.recommendation import approve_command

    approve_result = approve_command(
        path=str(resolved_path),
        confirm_all=True,
        workspace_path=workspace_path,
        non_interactive=True,
        quiet=True,
        include_drafts=effective_include_drafts,
    )
    if int(approve_result.get("exit_code", 1)) != 0:
        raise AstaCliError(
            approve_result.get("error") or "Approval failed.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status=approve_result.get("status", "approval_failed"),
            error_code="approval_failed",
            command="test",
        )

    # Step 4: Run
    if not json_mode:
        click.echo("Step 4/4: Running tests...")

    # Prepare run
    from asta.commands.common import prepare_run_scope
    selected_types = prepare_run_scope(project, resolved_path, tuple(test_types), command="test")

    if run_name is not None:
        try:
            validate_run_name_available(workspace_path, project, run_name)
        except ValueError as exc:
            raise AstaCliError(
                str(exc),
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="invalid_usage",
                error_code="invalid_run_name",
                command="test",
            ) from exc

    from asta.worker.runner import BlockedExecutionError, PreflightError, WorkerRunner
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
            command="test",
        ) from exc
    except BlockedExecutionError as exc:
        raise AstaCliError(
            f"Execution blocked (no worker started): {exc}",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="blocked",
            error_code="execution_blocked",
            data={"run_id": getattr(exc, "run_id", None)},
            command="test",
        ) from exc

    # Generate report with full project data and canaries
    from asta.commands.run import _generate_failure_bundle
    from asta.reporting import ReportComposer
    composer = ReportComposer(workspace_path)
    summary_dict = summary.to_dict()
    project_dict = project.to_dict()
    ai_diagnosis_dict: dict[str, Any] | None = None
    has_non_passing = any(
        int(summary_dict.get(k, 0) or 0) > 0
        for k in ("failed_count", "flaky_count", "blocked_count", "error_count")
    )
    from asta.worker.result_parser import get_transient_run_canaries

    transient_canaries = get_transient_run_canaries(summary.run_id)
    if effective_ai and llm_client is not None and has_non_passing:
        from asta.ai.advisor import diagnose_report_with_ai

        provisional_report = composer.build_report(
            summary_dict,
            project_dict,
            extra_canaries=transient_canaries,
            artifact_manager=PersistenceManager(workspace_path).artifact_manager,
        )
        diag = diagnose_report_with_ai(
            provisional_report,
            llm_client=llm_client,
            ai_enabled=True,
            confirm_remote_cb=confirm_remote_cb,
        )
        if diag is not None:
            ai_diagnosis_dict = diag.model_dump()
    report_json_file = workspace_path / "reports" / summary.run_id / "report.json"
    if ai_diagnosis_dict is not None or not report_json_file.is_file():
        composer.generate(
            summary=summary_dict,
            project=project_dict,
            report_format="all",
            extra_canaries=transient_canaries,
            ai_diagnosis=ai_diagnosis_dict,
        )
    # Generate failure reproduction bundle if any failures
    if summary.failed_count > 0 or summary.error_count > 0:
        try:
            persistence = PersistenceManager(workspace_path)
            _generate_failure_bundle(persistence, summary, project, workspace_path)
        except Exception:
            pass  # Failure bundle is supplementary

    if not json_mode:
        click.echo()
        click.echo("=== Test Summary ===")
        if summary.run_name:
            click.echo(f"  Run Name: {summary.run_name}")
        click.echo(f"  Run ID: {summary.run_id}")
        click.echo(f"  Status: {summary.status}")
        click.echo(f"  Verdict: {summary.verdict}")
        click.echo(f"  Counts: total={summary.checks_total}, passed={summary.passed_count}, failed={summary.failed_count}, flaky={summary.flaky_count}")
        qgates = getattr(summary, "quality_gates", None)
        if isinstance(qgates, dict):
            for _detail in qgates.get("details") or []:
                if isinstance(_detail, dict) and _detail.get("warning"):
                    click.echo(f"  Warning ({_detail.get('gate', 'gate')}): {_detail['warning']}")
        run_ref = summary.run_name or summary.run_id
        click.echo(f"  Inspect/Diff: asta report --run-id {run_ref} | asta diff <baseline> {run_ref}")

    from asta.commands.common import run_summary_outcome

    status, exit_code, error_message, error_code = run_summary_outcome(summary)
    finish_command(
        json_mode=json_mode,
        command="test",
        status=status,
        exit_code=exit_code,
        data={
            "run_id": summary.run_id,
            "run_name": summary.run_name,
            "verdict": summary.verdict,
            "exit_code": exit_code,
            **({"drafts_generated": drafts_generated_info} if drafts_generated_info else {}),
            **(
                {"draft_dir": str(effective_include_drafts)}
                if effective_include_drafts is not None
                else {}
            ),
            **({"ai_diagnosis": ai_diagnosis_dict} if ai_diagnosis_dict is not None else {}),
        },
        error_message=error_message if json_mode else None,
        error_code=error_code,
    )


def _auto_init(
    project_path: Path,
    *,
    workspace_path: Path,
    json_mode: bool,
    confirm_ownership: bool = False,
) -> None:
    """Auto-initialize an ASTA project with explicit ownership validation."""
    from asta.models import (
        ConfirmationRequiredError,
        UnsupportedIntakeError,
        project_add_command,
    )

    confirm_arg: bool | None = True if confirm_ownership else (False if json_mode else None)
    try:
        project_add_command(
            str(project_path),
            workspace_path=workspace_path,
            confirm_ownership=confirm_arg,
        )
    except ConfirmationRequiredError as exc:
        raise AstaCliError(
            str(exc),
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="confirmation_required",
            error_code="confirmation_required",
            command="test",
        ) from exc
    except UnsupportedIntakeError as exc:
        raise AstaCliError(
            str(exc),
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="unsupported",
            error_code="unsupported_intake",
            command="test",
        ) from exc
    except ValueError as exc:
        raise AstaCliError(
            str(exc),
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="invalid_usage",
            error_code="invalid_project",
            command="test",
        ) from exc


def _render_asta_toml(project_name: str, scope_types: list[str]) -> str:
    """Render a schema-v1 valid asta.toml document."""
    import json as _json

    quoted_name = _json.dumps(project_name)
    quoted_types = ", ".join(_json.dumps(t) for t in (scope_types or ["unit", "integration"]))
    return (
        "schema_version = 1\n\n"
        "[project]\n"
        f"name = {quoted_name}\n"
        'source = "."\n\n'
        "[scope]\n"
        f"types = [{quoted_types}]\n"
        'risk_approval = "low"\n\n'
        "[execution]\n"
        "timeout_seconds = 300\n"
        "max_workers = 1\n"
    )


@click.command("init", help="Generate schema-v1 asta.toml from project inspection")
@click.argument("path", type=str, required=False, default=".")
@click.option(
    "--output",
    "-o",
    type=click.Path(path_type=Path),
    help="Output file path (default: asta.toml, or asta.yaml with --format yaml)",
)
@click.option(
    "--format",
    "output_format",
    type=click.Choice(["toml", "yaml", "json"]),
    default="toml",
    show_default=True,
    help="Configuration format to generate.",
)
@click.option("--force", is_flag=True, help="Overwrite an existing output file.")
@click.option("--json", "json_mode", is_flag=True, help="Output structured JSON summary")
def sta_init(
    path: str,
    output: Path | None,
    output_format: str,
    force: bool,
    json_mode: bool,
) -> None:
    """Create asta.toml (default) or legacy YAML/JSON configuration from project inspection."""
    import json as _json

    project_path = Path(path).resolve()

    if not project_path.exists() or not project_path.is_dir():
        raise AstaCliError(
            f"Path does not exist or is not a directory: {path}",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="not_found",
            error_code="path_not_found",
            command="init",
        )

    inspection = inspect_project(str(project_path))
    config = _build_config_from_inspection(inspection)

    default_name = "asta.toml" if output_format == "toml" else (
        "asta.json" if output_format == "json" else "asta.yaml"
    )
    output_path = output or (project_path / default_name)
    if not output_path.parent.exists() or not output_path.parent.is_dir():
        raise AstaCliError(
            f"Output directory does not exist: {output_path.parent}",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="not_found",
            error_code="path_not_found",
            command="init",
        )
    if output_path.exists() and not force:
        raise AstaCliError(
            f"Refusing to overwrite existing file: {output_path} (use --force to overwrite)",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="already_exists",
            error_code="already_exists",
            command="init",
        )

    if output_format == "toml":
        scope_types = config.get("scope", {}).get("types", ["unit", "integration"])
        toml_text = _render_asta_toml(project_path.name, scope_types)
        import tempfile as _tempfile

        from asta.schema import load_toml

        with _tempfile.TemporaryDirectory() as _tmp:
            _probe = Path(_tmp) / "asta.toml"
            _probe.write_text(toml_text, encoding="utf-8")
            _, errors = load_toml(_probe)
        if errors:
            raise AstaCliError(
                "; ".join(errors),
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="invalid_config",
                error_code="invalid_generated_toml",
                command="init",
            )
        from asta.fs_utils import atomic_write_text

        atomic_write_text(output_path, toml_text)
    elif output_format == "json":
        # Generate schema v1 compatible JSON
        scope_types = config.get("scope", {}).get("types", ["unit", "integration"])
        risk_approval = config.get("scope", {}).get("risk_approval", "low")
        timeout_seconds = config.get("execution", {}).get("timeout_seconds", 300)
        max_workers = config.get("execution", {}).get("max_workers", 1)
        schema_v1 = {
            "schema_version": 1,
            "project": {"name": project_path.name, "source": "."},
            "scope": {"types": scope_types, "risk_approval": risk_approval},
            "execution": {"timeout_seconds": timeout_seconds, "max_workers": max_workers},
        }
        output_path.write_text(_json.dumps(schema_v1, indent=2), encoding="utf-8")
    else:
        import yaml

        # Generate schema v1 compatible YAML
        scope_types = config.get("scope", {}).get("types", ["unit", "integration"])
        risk_approval = config.get("scope", {}).get("risk_approval", "low")
        timeout_seconds = config.get("execution", {}).get("timeout_seconds", 300)
        max_workers = config.get("execution", {}).get("max_workers", 1)
        schema_v1 = {
            "schema_version": 1,
            "project": {"name": project_path.name, "source": "."},
            "scope": {"types": scope_types, "risk_approval": risk_approval},
            "execution": {"timeout_seconds": timeout_seconds, "max_workers": max_workers},
        }
        output_path.write_text(
            yaml.dump(schema_v1, sort_keys=False, default_flow_style=False),
            encoding="utf-8",
        )

    if json_mode:
        finish_command(
            json_mode=True,
            command="init",
            status="created",
            exit_code=EXIT_SUCCESS,
            data={
                "output_path": str(output_path),
                "format": output_format,
                "stacks": config.get("stacks", []),
            },
        )
        return

    click.echo(f"Created {output_path}")
    click.echo(f"Detected stacks: {', '.join(config.get('stacks', []))}")


def _build_config_from_inspection(inspection: Any) -> dict[str, Any]:
    """Build asta.yaml configuration from inspection results."""
    facts_by_cat: dict[str, list[Any]] = {}
    for fact in inspection.get_high_confidence_facts():
        if fact.category not in facts_by_cat:
            facts_by_cat[fact.category] = []
        facts_by_cat[fact.category].append(fact)

    stacks: list[str] = []
    test_cfg: dict[str, Any] = {}
    config: dict[str, Any] = {"version": "1.0", "stacks": stacks}

    # Detect Python stack
    if "language" in facts_by_cat:
        for fact in facts_by_cat["language"]:
            if fact.name == "python":
                stacks.append("python")
                break

    # Detect JavaScript/TypeScript stack
    if "language" in facts_by_cat:
        for fact in facts_by_cat["language"]:
            if fact.name in ("javascript", "typescript"):
                stacks.append(fact.name)
                break

    # Detect Go stack
    if "language" in facts_by_cat:
        for fact in facts_by_cat["language"]:
            if fact.name == "go":
                stacks.append("go")
                break

    # Detect Java stack
    if "language" in facts_by_cat:
        for fact in facts_by_cat["language"]:
            if fact.name == "java":
                stacks.append("java")
                break

    # Detect C#/.NET stack
    if "language" in facts_by_cat:
        for fact in facts_by_cat["language"]:
            if fact.name == "csharp":
                stacks.append("dotnet")
                break

    # Add test configuration per stack
    if "python" in stacks:
        test_cfg["python"] = {
            "unit": {"adapter": "pytest_adapter", "selectors": ["tests/unit"]},
            "integration": {"adapter": "pytest_adapter", "selectors": ["tests/integration"]},
        }

    if "javascript" in stacks or "typescript" in stacks:
        test_cfg["javascript"] = {
            "unit": {"adapter": "jest_adapter", "selectors": ["tests/unit"]},
            "integration": {"adapter": "jest_adapter", "selectors": ["tests/integration"]},
        }

    if "go" in stacks:
        test_cfg["go"] = {
            "unit": {"adapter": "go_test_adapter", "selectors": ["./..."]},
        }

    if "java" in stacks:
        test_cfg["java"] = {
            "unit": {"adapter": "junit_adapter", "selectors": ["src/test"]},
        }

    if "dotnet" in stacks:
        test_cfg["dotnet"] = {
            "unit": {"adapter": "dotnet_test_adapter", "selectors": ["Tests/"]},
        }

    if test_cfg:
        config["test"] = test_cfg
    return config
