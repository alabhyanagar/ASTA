#!/usr/bin/env python3
"""ASTA planning command."""

import hashlib
import json
from pathlib import Path
from urllib.parse import urlsplit

import click
import yaml

from asta.commands.common import (
    EXIT_BLOCKED_OR_INVALID,
    EXIT_SUCCESS,
    AstaCliError,
    ensure_project_mutable,
    finish_command,
    resolve_changed_since,
    resolve_project_for_cli,
)
from asta.configuration import load_project_configuration
from asta.inspection import inspect_project
from asta.models import resolve_workspace_path
from asta.persistence import PersistenceManager
from asta.planner import create_plan
from asta.scope import normalize_scope_types, propose_scope_from_nl

MAX_OPENAPI_BYTES = 2 * 1024 * 1024
ALLOWED_SERVICE_SIDECARS = ("postgres", "redis", "mysql", "kafka")


def normalize_service_sidecars(values: tuple[str, ...] | list[str]) -> list[str]:
    """Validate and deterministically order requested service sidecar names."""
    resolved: list[str] = []
    for raw in values or ():
        for part in str(raw).split(","):
            name = part.strip().lower()
            if not name:
                continue
            if name not in ALLOWED_SERVICE_SIDECARS:
                raise click.ClickException(
                    f"Unsupported service sidecar {name!r}. Choose from: {', '.join(ALLOWED_SERVICE_SIDECARS)}"
                )
            if name not in resolved:
                resolved.append(name)
    return sorted(resolved)


def _resolve_auth_plan_inputs(config_auth: dict, api_config: dict) -> dict | None:
    """Build the reference-only auth_session binding from [auth]/[api] config.

    Returns None when no [auth] block is configured (existing static-header
    behavior is preserved byte-for-byte, including approval hashes).
    """
    if not config_auth:
        return None
    mode = config_auth.get("mode") or "header_token"
    result: dict = {
        "mode": mode,
        "credential_reference": config_auth.get("credential_reference")
        or api_config.get("credential_reference"),
        "header": config_auth.get("header") or api_config.get("credential_header", "Authorization"),
        "prefix": config_auth.get("prefix")
        if config_auth.get("prefix") is not None
        else api_config.get("credential_prefix", "Bearer "),
    }
    if config_auth.get("login_path"):
        result["login_path"] = config_auth["login_path"]
    if config_auth.get("token_field"):
        result["token_field"] = config_auth["token_field"]
    if config_auth.get("storage_state_ref"):
        result["storage_state_ref"] = config_auth["storage_state_ref"]
    return {k: v for k, v in result.items() if v is not None}


def _resolve_api_plan_inputs(
    source_root: Path,
    api_config: dict,
    target_option: str | None,
    spec_option: str | None,
) -> tuple[dict, list[dict]]:
    """Resolve and validate API target/spec inputs without changing the source tree."""
    target_url = target_option or api_config.get("target_url")
    openapi_value = spec_option or api_config.get("openapi_spec")
    normalized_target = None
    allowed_targets: list[str] = []
    if target_url:
        parsed = urlsplit(target_url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise click.ClickException(
                "API target URL must be an absolute HTTP(S) base URL without credentials, query, or fragment."
            )
        try:
            port = parsed.port
        except ValueError as exc:
            raise click.ClickException(f"Invalid API target port: {exc}") from exc
        hostname = parsed.hostname.encode("idna").decode("ascii").lower()
        host_display = f"[{hostname}]" if ":" in hostname else hostname
        default_port = 443 if parsed.scheme == "https" else 80
        netloc = host_display if not port or port == default_port else f"{host_display}:{port}"
        path = parsed.path or "/"
        normalized_target = f"{parsed.scheme}://{netloc}{path}"
        allowed_targets = [f"{parsed.scheme}://{netloc}"]

    resolved_spec = None
    spec_hash = None
    fact_list: list[dict] = []
    if openapi_value:
        source = Path(source_root).resolve(strict=True)
        requested = Path(openapi_value).expanduser()
        candidate = requested if requested.is_absolute() else source / requested
        try:
            resolved = candidate.resolve(strict=True)
            relative = resolved.relative_to(source).as_posix()
        except (OSError, ValueError) as exc:
            raise click.ClickException(
                "OpenAPI specification must resolve to a readable file inside the project source directory."
            ) from exc
        if not resolved.is_file() or resolved.suffix.lower() not in {".json", ".yaml", ".yml"}:
            raise click.ClickException(
                "OpenAPI specification must be a .json, .yaml, or .yml file."
            )
        raw = resolved.read_bytes()
        if not raw or len(raw) > MAX_OPENAPI_BYTES:
            raise click.ClickException(
                "OpenAPI specification must be non-empty and no larger than 2 MiB."
            )
        try:
            document = (
                yaml.safe_load(raw)
                if resolved.suffix.lower() in {".yaml", ".yml"}
                else json.loads(raw)
            )
        except (yaml.YAMLError, json.JSONDecodeError) as exc:
            raise click.ClickException(f"OpenAPI specification is invalid: {exc}") from exc
        if not isinstance(document, dict) or not str(document.get("openapi", "")).startswith(
            ("3.0.", "3.1.")
        ):
            raise click.ClickException(
                "Only valid OpenAPI 3.0.x and 3.1.x object documents are supported."
            )
        resolved_spec = relative
        spec_hash = hashlib.sha256(raw).hexdigest()
        fact_list.append(
            {
                "category": "api_spec",
                "name": "openapi_spec",
                "value": f"OpenAPI {document.get('openapi', 'unknown')}",
                "evidence": [relative],
            }
        )

    api_execution = {
        "target_url": normalized_target,
        "allowed_targets": allowed_targets,
        "allowed_hosts": allowed_targets,
        "openapi_spec": resolved_spec,
        "openapi_sha256": spec_hash,
        "assertions": api_config.get("assertions", []),
        "allow_private_targets": bool(api_config.get("allow_private_targets", False)),
        "allow_loopback_targets": bool(api_config.get("allow_loopback_targets", False)),
        "max_operations": api_config.get("max_operations", 20),
        "credential_reference": api_config.get("credential_reference"),
        "credential_header": api_config.get("credential_header", "Authorization"),
        "credential_prefix": api_config.get("credential_prefix", "Bearer "),
    }
    return api_execution, fact_list


@click.command("plan", help="Present versioned plan with expectation provenance and limits")
@click.argument("path", type=str, required=False)
@click.option(
    "--risk-approval",
    type=click.Choice(["low", "medium", "high", "critical"]),
    help="Override configured risk approval level.",
)
@click.option(
    "--types",
    "scope_types",
    multiple=True,
    help="Select or replace test scope (repeat the option or use a comma-separated list).",
)
@click.option(
    "--target-url", default=None, help="Explicitly authorize an API target for this plan revision."
)
@click.option(
    "--openapi-spec", default=None, help="OpenAPI JSON/YAML file inside the project source tree."
)
@click.option(
    "--sidecar", is_flag=True, default=False, help="Start a sidecar service for local API/system testing."
)
@click.option(
    "--start-cmd", default=None, help="Command to start the sidecar service."
)
@click.option(
    "--health-url", default=None, help="Health check URL for sidecar readiness (e.g., /health)."
)
@click.option(
    "--sidecar-port",
    type=int,
    default=8000,
    show_default=True,
    help="Container TCP port exposed by the app sidecar service.",
)
@click.option(
    "--service-sidecar",
    "service_sidecars",
    multiple=True,
    help="Ephemeral infra service sidecar(s): postgres, redis, mysql, kafka.",
)
@click.option(
    "--changed-since",
    default=None,
    help="Scope plan to tests impacted by changes since <git-ref> (e.g. HEAD~1, main).",
)
@click.option(
    "--full-suite",
    is_flag=True,
    default=False,
    help="Override --changed-since scoping and plan the full selected suite.",
)
@click.option(
    "--shard",
    default=None,
    help="Playwright shard for batched suites, form current/total (e.g. 1/4).",
)
@click.option(
    "--nl",
    "nl_scope",
    default=None,
    help="Natural-language scope description normalized to proposed test types (requires confirmation).",
)
@click.option(
    "--confirm-scope",
    is_flag=True,
    default=False,
    help="Explicitly confirm NL-proposed test scope without interactive prompting.",
)
@click.option("--json", "json_mode", is_flag=True, help="Output structured JSON.")
def sta_plan(
    path: str | None,
    scope_types: tuple[str, ...],
    risk_approval: str | None,
    target_url: str | None,
    openapi_spec: str | None,
    sidecar: bool,
    start_cmd: str | None,
    health_url: str | None,
    sidecar_port: int,
    service_sidecars: tuple[str, ...],
    changed_since: str | None,
    full_suite: bool,
    shard: str | None,
    nl_scope: str | None,
    confirm_scope: bool,
    json_mode: bool,
) -> None:
    """Create and persist a versioned plan from the explicit project scope."""
    workspace_path = resolve_workspace_path()
    project, resolved_path = resolve_project_for_cli(
        path, workspace_path, json_mode=json_mode, command="plan"
    )
    ensure_project_mutable(project, command="plan", action="create a new plan revision")

    old_scope_types = list(project.scope.types)
    try:
        config_data = load_project_configuration(Path(resolved_path)) or {}
        configured_scope = config_data.get("scope", {})
        if scope_types:
            project.scope.types = normalize_scope_types(list(scope_types))
        elif nl_scope:
            from asta.ai.provider import AIConfig, LLMClient

            ai_cfg = AIConfig.from_project_config(config_data)
            llm_client = LLMClient(ai_cfg, db_path=workspace_path / ".asta" / "asta.db") if ai_cfg.enabled else None
            proposal = propose_scope_from_nl(nl_scope, llm_client=llm_client)
            proposed = list(proposal.get("proposed_types") or [])
            if not proposed:
                raise AstaCliError(
                    (proposal.get("clarification_questions") or ["Could not resolve NL test scope."])[0],
                    exit_code=EXIT_BLOCKED_OR_INVALID,
                    status="clarification_required",
                    error_code="nl_scope_unresolved",
                    data=proposal,
                    command="plan",
                )
            if not confirm_scope:
                if json_mode:
                    raise AstaCliError(
                        "Natural-language scope proposal requires explicit confirmation; re-run with --confirm-scope or --types.",
                        exit_code=EXIT_BLOCKED_OR_INVALID,
                        status="confirmation_required",
                        error_code="scope_confirmation_required",
                        data=proposal,
                        command="plan",
                    )
                click.echo(f"Proposed test types from NL request: {', '.join(proposed)}")
                for q in proposal.get("clarification_questions") or []:
                    click.echo(f"  Note: {q}")
                if not click.confirm("Confirm and bind this test scope?", default=True):
                    raise AstaCliError(
                        "NL test scope proposal declined by user.",
                        exit_code=EXIT_BLOCKED_OR_INVALID,
                        status="confirmation_required",
                        error_code="scope_confirmation_declined",
                        data=proposal,
                        command="plan",
                    )
            project.scope.types = normalize_scope_types(proposed)
        elif configured_scope.get("types"):
            project.scope.types = normalize_scope_types(configured_scope["types"])
        if risk_approval:
            project.scope.risk_approval = risk_approval
        elif configured_scope.get("risk_approval"):
            project.scope.risk_approval = configured_scope["risk_approval"]
        if config_data:
            execution = config_data.get("execution", {})
            project.config.timeout_seconds = execution.get(
                "timeout_seconds", project.config.timeout_seconds
            )
            project.config.max_workers = execution.get("max_workers", project.config.max_workers)
            project.name = config_data["project"]["name"]
    except ValueError as exc:
        raise AstaCliError(
            str(exc),
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="invalid_usage",
            error_code="invalid_config",
            command="plan",
        ) from exc

    if not project.scope.types:
        raise AstaCliError(
            "No test scope is selected. Use --types or configure [scope].types in asta.toml, "
            f'for example: asta plan "{resolved_path}" --types unit,integration',
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="invalid_usage",
            error_code="missing_scope",
            command="plan",
        )

    facts = inspect_project(resolved_path)
    effective_target_url = target_url or (
        project.target_url if getattr(project, "intake_mode", "local") == "black_box" else None
    )
    api_execution, api_facts = _resolve_api_plan_inputs(
        Path(project.source_path), config_data.get("api", {}), effective_target_url, openapi_spec
    )

    # Add sidecar and service-sidecar configuration
    resolved_service_sidecars = normalize_service_sidecars(service_sidecars)
    if sidecar:
        if not start_cmd:
            raise AstaCliError(
                "--sidecar requires --start-cmd",
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="invalid_usage",
                error_code="missing_start_cmd",
                command="plan",
            )
        if sidecar_port < 1 or sidecar_port > 65535:
            raise AstaCliError(
                "--sidecar-port must be between 1 and 65535",
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="invalid_usage",
                error_code="invalid_sidecar_port",
                command="plan",
            )
        api_execution["sidecar"] = {
            "enabled": True,
            "start_cmd": start_cmd,
            "health_url": health_url or "/health",
            "port": int(sidecar_port),
        }
        if not api_execution.get("target_url"):
            origin = "http://sidecar" if int(sidecar_port) == 80 else f"http://sidecar:{int(sidecar_port)}"
            api_execution["target_url"] = f"{origin}/"
            api_execution["allowed_targets"] = [origin]
            api_execution["allowed_hosts"] = [origin]
            api_execution["allow_private_targets"] = True

    inspection_facts = list(facts.to_dict()["facts"]) + api_facts
    # --full-suite takes precedence over --changed-since when both are given.
    changed_mapping, changed_result = (None, None)
    if changed_since and not full_suite:
        changed_mapping, changed_result = resolve_changed_since(
            Path(project.source_path), changed_since, command="plan"
        )
    elif changed_since and full_suite:
        # Still resolve (validates the ref and records provenance) but do not narrow.
        changed_mapping, changed_result = resolve_changed_since(
            Path(project.source_path), changed_since, command="plan"
        )
    previous_plan = project.get_current_plan(workspace_path)
    plan_revision = previous_plan.plan_revision + 1 if previous_plan else 1
    plan = create_plan(
        project,
        inspection_facts,
        project.scope,
        {
            "allowed_targets": api_execution["allowed_targets"],
            "authorized_risks": [],
            "api_assertions": api_execution["assertions"],
            "api_execution": api_execution,
            "service_sidecars": resolved_service_sidecars,
            "security_tools": (config_data.get("security") or {}).get("tools"),
            "security_fail_on_severity": (config_data.get("security") or {}).get(
                "fail_on_severity", "high"
            ),
            "auth_session": _resolve_auth_plan_inputs(
                config_data.get("auth") or {}, config_data.get("api") or {}
            ),
            "quality_gates": config_data.get("quality_gates") or {},
            "playwright_shard": shard,
        },
        plan_revision=plan_revision,
        previous_plan_hash=previous_plan.content_hash if previous_plan else None,
        changed_mapping=changed_mapping,
        changed_result=changed_result,
        full_suite=full_suite,
    )

    # Persist selected scope and the exact plan that will be reviewed.
    project.save(workspace_path)
    PersistenceManager(workspace_path).sync_project_record(project)
    plan.save(workspace_path, project.id)

    # Invalidate any prior approval binding if the plan materially changed.
    if previous_plan is not None:
        from asta.capability import CapabilityRegistry
        from asta.planner import PlanChangeDetector
        from asta.recommendation import RecommendationReviewWorkflow

        if (
            previous_plan.content_hash != plan.content_hash
            or PlanChangeDetector.is_material_change(previous_plan, plan)
        ):
            workflow = RecommendationReviewWorkflow(CapabilityRegistry(), workspace_path)
            latest_binding = workflow.binding_manager.get_latest_binding(project.name)
            if latest_binding and latest_binding.valid:
                workflow.binding_manager.invalidate_binding(
                    latest_binding.binding_id,
                    f"Plan updated to revision {plan.plan_revision} ({plan.content_hash[:12]}...)",
                )
                workflow._save_to_workspace()

    from asta.audit import AuditActorType, AuditEventType, AuditFacade, AuditSeverity

    audit = AuditFacade(workspace_path / ".asta" / "asta.db")
    if old_scope_types != list(project.scope.types):
        audit.scope_modified(
            actor_id="cli-user",
            actor_source="cli",
            plan_id=f"{project.id}:{plan.plan_revision}",
            old_scope=old_scope_types,
            new_scope=list(project.scope.types),
            reason="Scope selected for this plan revision.",
        )
    audit.logger.log_event(
        event_type=AuditEventType.PLAN_REVISION_CREATED,
        severity=AuditSeverity.INFO,
        actor_type=AuditActorType.USER,
        actor_id="cli-user",
        actor_source="cli",
        entity_type="plan",
        entity_id=f"{project.id}:{plan.plan_revision}",
        action="create_revision",
        reason="Deterministic plan generated and persisted for review.",
        metadata={
            "project_id": project.id,
            "plan_revision": plan.plan_revision,
            "content_hash": plan.content_hash,
            "scope_types": list(plan.scope_types),
            "ai_off": plan.ai_off,
        },
    )

    if not json_mode:
        click.echo("--- Testing Plan ---")
        click.echo(f"Project: {plan.project_name}")
        click.echo(f"Plan Revision: {plan.plan_revision}")
        click.echo(f"Content Hash: {plan.content_hash[:12]}...")
        click.echo(f"Generated: {plan.generated_at}")
        click.echo(f"Scope Types: {', '.join(plan.scope_types)}")
        click.echo(f"Risk Approval: {plan.risk_approval}")
        click.echo(f"AI-Off: {plan.ai_off}")
        click.echo("")

        click.echo("--- Included Checks ---")
        for check in plan.get_included_checks():
            risk_marker = " [HIGH RISK]" if check.risk_level in ["high", "critical"] else ""
            click.echo(f"  [INCLUDED] {check.key}: {check.title}{risk_marker}")
            click.echo(f"    Type: {check.test_type}")
            click.echo(f"    Risk: {check.risk_level}")
            if check.prerequisites:
                click.echo(f"    Prerequisites: {', '.join(check.prerequisites)}")
            if check.target:
                click.echo(f"    Target: {check.target}")
            if getattr(check, "execution_spec", None):
                spec = check.execution_spec
                click.echo(f"    Adapter: {spec.get('adapter_id')}@{spec.get('adapter_version')}")
                click.echo(f"    Selectors: {', '.join(spec.get('selectors', []))}")
                click.echo(f"    Command: {' '.join(spec.get('command_argv', []))}")
                click.echo(
                    f"    Network: {'enabled' if spec.get('network_policy', {}).get('enabled') else 'disabled (none)'}"
                )
                click.echo(f"    Expectation Source: {spec.get('expectation_source')}")
            click.echo("")

        click.echo("--- Excluded Checks ---")
        for check in plan.get_excluded_checks():
            click.echo(f"  [EXCLUDED] {check.key}: {check.title}")
            click.echo(f"    Reason: {check.reason}")
            click.echo("")

        click.echo("--- Blocked Checks ---")
        for check in plan.get_blocked_checks():
            click.echo(f"  [BLOCKED] {check.key}: {check.title}")
            click.echo(f"    Reason: {check.reason}")
            click.echo("")

        click.echo("--- Unsupported Checks ---")
        for check in plan.get_unsupported_checks():
            click.echo(f"  [UNSUPPORTED] {check.key}: {check.title}")
            click.echo(f"    Reason: {check.reason}")
            click.echo("")

        click.echo("--- Plan Provenance ---")
        click.echo(f"  Generated: {plan.provenance.generated_at}")
        click.echo(f"  Scope: {plan.provenance.scope_types}")
        click.echo(f"  Plan revision: {plan.provenance.plan_revision}")
        click.echo(f"  Content hash: {plan.provenance.content_hash}")
        click.echo(f"  AI-off: {plan.provenance.ai_off}")

    data = {
        "project_id": project.id,
        "project_name": plan.project_name,
        "plan_revision": plan.plan_revision,
        "content_hash": plan.content_hash,
        "generated_at": plan.generated_at,
        "scope_types": list(plan.scope_types),
        "risk_approval": plan.risk_approval,
        "ai_off": plan.ai_off,
        "included_checks": [c.capability_id for c in plan.get_included_checks()],
        "excluded_checks": [c.capability_id for c in plan.get_excluded_checks()],
        "blocked_checks": [c.capability_id for c in plan.get_blocked_checks()],
        "unsupported_checks": [c.capability_id for c in plan.get_unsupported_checks()],
        "awaiting_authorization_checks": [
            c.capability_id for c in plan.get_awaiting_authorization_checks()
        ],
    }
    finish_command(
        json_mode=json_mode,
        command="plan",
        status="created",
        exit_code=EXIT_SUCCESS,
        data=data,
    )
