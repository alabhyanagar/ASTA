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
    finish_command,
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
) -> None:
    """Run tests with a single command: inspect → plan → approve → run."""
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

    # Check if there's an existing plan that matches the current project scope
    existing_plan = project.get_current_plan(workspace_path)
    existing_digest = None
    if existing_plan is not None and existing_plan.provenance is not None:
        existing_digest = (
            existing_plan.provenance.get("config_digest")
            if isinstance(existing_plan.provenance, dict)
            else getattr(existing_plan.provenance, "config_digest", None)
        )

    # Check if we need to create a new plan or can reuse existing.
    # Scoping/sidecar/config changes must never be silently ignored by plan reuse.
    if (
        not sidecar
        and not resolved_service_sidecars
        and not changed_since
        and not full_suite
        and not shard
        and not start_cmd
        and not health_url
        and sidecar_port == 8000
        and existing_plan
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

        plan = create_plan(
            project=project,
            inspection_facts=inspection_facts,
            project_scope=project_scope,
            authorization_manifest=authorization_manifest,
            plan_revision=plan_revision,
            changed_mapping=changed_mapping,
            changed_result=changed_result,
            full_suite=full_suite,
        )

    # Save project scope and plan
    project.selected_plan_revision = plan.plan_revision
    persistence = PersistenceManager(workspace_path)
    project.save(workspace_path)
    persistence.sync_project_record(project)
    plan.save(workspace_path, project.id)

    if dry_run:
        if not json_mode:
            click.echo("Plan created (dry-run mode, not executing):")
            for check in plan.checks:
                click.echo(f"  - {check.capability_id}: {check.title}")
        finish_command(
            json_mode=json_mode,
            command="test",
            status="plan_created",
            exit_code=EXIT_SUCCESS,
            data={"plan_revision": plan.plan_revision},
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
    composer.generate(
        summary=summary.to_dict(),
        project=project.to_dict(),
        report_format="all",
        extra_canaries=tuple(getattr(summary, "canaries", [])),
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
        if isinstance(getattr(summary, "quality_gates", None), dict):
            for _detail in summary.quality_gates.get("details") or []:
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
@click.option("--json", "json_mode", is_flag=True, help="Output structured JSON summary")
def sta_init(
    path: str,
    output: Path | None,
    output_format: str,
    json_mode: bool,
) -> None:
    """Create asta.toml (default) or legacy YAML/JSON configuration from project inspection."""
    import json as _json

    project_path = Path(path).resolve()

    if not project_path.exists():
        raise AstaCliError(
            f"Path does not exist: {path}",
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

    if output_format == "toml":
        scope_types = config.get("scope", {}).get("types", ["unit", "integration"])
        toml_text = _render_asta_toml(project_path.name, scope_types)
        output_path.write_text(toml_text, encoding="utf-8")
        from asta.schema import load_toml

        _, errors = load_toml(output_path)
        if errors:
            raise AstaCliError(
                "; ".join(errors),
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="invalid_config",
                error_code="invalid_generated_toml",
                command="init",
            )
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


def _build_config_from_inspection(inspection) -> dict:
    """Build asta.yaml configuration from inspection results."""
    facts_by_cat = {}
    for fact in inspection.get_high_confidence_facts():
        if fact.category not in facts_by_cat:
            facts_by_cat[fact.category] = []
        facts_by_cat[fact.category].append(fact)

    stacks = []
    config = {"version": "1.0", "stacks": stacks}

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
        config.setdefault("test", {})["python"] = {
            "unit": {"adapter": "pytest_adapter", "selectors": ["tests/unit"]},
            "integration": {"adapter": "pytest_adapter", "selectors": ["tests/integration"]},
        }

    if "javascript" in stacks or "typescript" in stacks:
        config.setdefault("test", {})["javascript"] = {
            "unit": {"adapter": "jest_adapter", "selectors": ["tests/unit"]},
            "integration": {"adapter": "jest_adapter", "selectors": ["tests/integration"]},
        }

    if "go" in stacks:
        config.setdefault("test", {})["go"] = {
            "unit": {"adapter": "go_test_adapter", "selectors": ["./..."]},
        }

    if "java" in stacks:
        config.setdefault("test", {})["java"] = {
            "unit": {"adapter": "junit_adapter", "selectors": ["src/test"]},
        }

    if "dotnet" in stacks:
        config.setdefault("test", {})["dotnet"] = {
            "unit": {"adapter": "dotnet_test_adapter", "selectors": ["Tests/"]},
        }

    return config
