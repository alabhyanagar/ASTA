#!/usr/bin/env python3
"""ASTA test command: simplified all-in-one local runner for development."""

from __future__ import annotations

from pathlib import Path

import click

from asta.commands.common import (
    EXIT_BLOCKED_OR_INVALID,
    EXIT_SUCCESS,
    AstaCliError,
    finish_command,
    resolve_project_for_cli,
)
from asta.inspection import inspect_project
from asta.models import resolve_workspace_path
from asta.scope import normalize_scope_types


@click.command("test", help="All-in-one local test runner: inspect, plan, approve, and run")
@click.argument("path", type=str, required=False)
@click.option("--types", multiple=True, help="Test types to run (unit, integration, api, system, ui, regression)")
@click.option("--level", type=click.Choice(["unit", "integration", "regression", "system", "api", "ui", "accessibility"]), help="Single test level to run")
@click.option("--changed-since", help="Run tests affected by changes since git ref (e.g., main)")
@click.option("--sidecar/--no-sidecar", default=False, help="Start a sidecar service for API/system tests")
@click.option("--start-cmd", help="Command to start sidecar service")
@click.option("--health-url", help="Health check URL for sidecar readiness")
@click.option("--dry-run", is_flag=True, help="Show plan without executing")
@click.option("--fail-fast", is_flag=True, help="Stop on first failure")
@click.option("--timeout", type=int, help="Override timeout in seconds")
@click.option("--keep-artifacts-on-fail", is_flag=True, help="Preserve artifacts on failure")
@click.option("--verbose", "-v", is_flag=True, help="Verbose output")
@click.option("--json", "json_mode", is_flag=True, help="Output structured JSON")
def sta_test(
    path: str | None,
    types: tuple[str, ...],
    level: str | None,
    changed_since: str | None,
    sidecar: bool,
    start_cmd: str | None,
    health_url: str | None,
    dry_run: bool,
    fail_fast: bool,
    timeout: int | None,
    keep_artifacts_on_fail: bool,
    verbose: bool,
    json_mode: bool,
) -> None:
    """Run tests with a single command: inspect → plan → approve → run."""
    workspace_path = resolve_workspace_path()

    # Resolve project
    project, resolved_path = resolve_project_for_cli(
        path or ".", workspace_path, json_mode=json_mode, command="test"
    )

    if project is None:
        # No project exists, offer to initialize
        if not json_mode:
            click.echo("No ASTA project found. Initializing...")
        _auto_init(resolved_path, json_mode)
        project, resolved_path = resolve_project_for_cli(
            path or ".", workspace_path, json_mode=json_mode, command="test"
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
    from asta.capability import CapabilityRegistry
    from asta.persistence import PersistenceManager
    from asta.planner import create_plan
    from asta.models import ProjectScope

    # Convert inspection to facts format
    inspection_facts = [fact.to_dict() for fact in inspection.get_high_confidence_facts()]

    # Create project scope - use project's risk_approval
    project.scope.types = list(test_types)
    project_scope = ProjectScope(
        types=list(test_types),
        risk_approval=project.scope.risk_approval,
    )

    api_execution: dict[str, object] = {}
    if sidecar:
        api_execution["sidecar"] = {
            "enabled": True,
            "start_cmd": start_cmd,
            "health_url": health_url or "/health",
        }

    # Create authorization manifest
    authorization_manifest = {
        "allowed_targets": [],
        "api_execution": api_execution,
    }

    # Check if there's an existing plan that matches the current project scope
    existing_plan = project.get_current_plan(workspace_path)

    # Check if we need to create a new plan or can reuse existing
    if not sidecar and existing_plan and set(existing_plan.scope_types) == set(test_types):
        # Reuse existing plan
        plan = existing_plan
        plan_revision = plan.plan_revision
    else:
        # Create new plan
        plan_revision = existing_plan.plan_revision + 1 if existing_plan else 1

        plan = create_plan(
            project=project,
            inspection_facts=inspection_facts,
            project_scope=project_scope,
            authorization_manifest=authorization_manifest,
            plan_revision=plan_revision,
        )

    # Save project scope and plan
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

    from asta.worker.runner import BlockedExecutionError, PreflightError, WorkerRunner
    runner = WorkerRunner(workspace_path)
    progress = None if json_mode else (lambda msg: click.echo(f"  {msg}"))

    try:
        summary = runner.execute_run(
            project=project,
            selected_types=selected_types,
            progress_cb=progress,
        )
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

    # Generate report
    from asta.reporting import ReportComposer
    composer = ReportComposer(workspace_path)
    composer.generate(
        summary=summary.to_dict(),
        project={"name": project.name, "id": project.id},
        report_format="all",
    )

    if not json_mode:
        click.echo()
        click.echo("=== Test Summary ===")
        click.echo(f"  Run ID: {summary.run_id}")
        click.echo(f"  Status: {summary.status}")
        click.echo(f"  Verdict: {summary.verdict}")
        click.echo(f"  Counts: total={summary.checks_total}, passed={summary.passed_count}, failed={summary.failed_count}, flaky={summary.flaky_count}")

    finish_command(
        json_mode=json_mode,
        command="test",
        status="completed",
        exit_code=EXIT_SUCCESS,
        data={"run_id": summary.run_id},
    )


def _auto_init(project_path: Path, json_mode: bool) -> None:
    """Auto-initialize an ASTA project."""
    from click.testing import CliRunner

    from asta.commands.project_add import project_add

    runner = CliRunner()
    args = [str(project_path)] + (["--json"] if json_mode else [])
    result = runner.invoke(project_add, args)
    if result.exit_code != 0:
        raise RuntimeError(f"Auto-init failed: {result.output}")


@click.command("init", help="Generate declarative asta.yaml from project inspection")
@click.argument("path", type=str, required=False, default=".")
@click.option("--output", "-o", type=click.Path(path_type=Path), help="Output file path (default: asta.yaml)")
@click.option("--json", "json_mode", is_flag=True, help="Output JSON instead of YAML")
def sta_init(path: str, output: Path | None, json_mode: bool) -> None:
    """Create asta.yaml with detected stacks and configuration."""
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

    # Build configuration from inspection
    config = _build_config_from_inspection(inspection)

    output_path = output or project_path / "asta.yaml"

    import yaml
    if json_mode:
        import json
        output_path.write_text(json.dumps(config, indent=2))
    else:
        output_path.write_text(yaml.dump(config, sort_keys=False, default_flow_style=False))

    if not json_mode:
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
