#!/usr/bin/env python3
"""ASTA planning command."""

import hashlib
import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import click
import yaml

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
from asta.configuration import load_project_configuration
from asta.inspection import inspect_project
from asta.models import resolve_workspace_path, validate_user_label
from asta.persistence import PersistenceManager
from asta.planner import create_plan, observe_and_propose_next_plan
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


def _reject_openapi_remote_refs(value: Any) -> None:
    if isinstance(value, dict):
        ref = value.get("$ref")
        if isinstance(ref, str) and not ref.startswith("#/"):
            raise click.ClickException(
                "Remote and external OpenAPI $ref references are not allowed."
            )
        for child in value.values():
            _reject_openapi_remote_refs(child)
    elif isinstance(value, list):
        for child in value:
            _reject_openapi_remote_refs(child)


def _resolve_api_plan_inputs(
    source_root: Path,
    api_config: dict,
    target_option: str | None,
    spec_option: str | None,
    *,
    project_runs_dir: Path | None = None,
    black_box_mode: bool = False,
) -> tuple[dict, list[dict]]:
    """Resolve and validate API target/spec inputs without changing the source tree."""
    from asta.worker.egress import EgressPolicyValidator, NetworkPhase, TargetPolicy

    target_url = target_option or api_config.get("target_url")
    openapi_value = spec_option or api_config.get("openapi_spec")
    normalized_target = None
    allowed_targets: list[str] = []
    parsed_host = ""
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
        parsed_host = hostname
        host_display = f"[{hostname}]" if ":" in hostname else hostname
        default_port = 443 if parsed.scheme == "https" else 80
        netloc = host_display if not port or port == default_port else f"{host_display}:{port}"
        path = parsed.path or "/"
        normalized_target = f"{parsed.scheme}://{netloc}{path}"
        allowed_targets = [f"{parsed.scheme}://{netloc}"]

    is_loopback_target = parsed_host in {"localhost", "127.0.0.1", "::1", "host.docker.internal"}
    default_loopback = bool(is_loopback_target and (black_box_mode or target_option is not None))
    allow_loopback = bool(api_config.get("allow_loopback_targets", default_loopback))
    allow_private = bool(
        api_config.get("allow_private_targets", parsed_host == "host.docker.internal")
    )

    resolved_spec = None
    cached_spec_file = None
    spec_hash = None
    fact_list: list[dict] = []
    if openapi_value:
        spec_str = str(openapi_value).strip()
        is_remote_or_auto = spec_str.lower() == "auto" or spec_str.startswith(
            ("http://", "https://")
        )
        if is_remote_or_auto:
            is_auto = spec_str.lower() == "auto"
            if is_auto:
                if not normalized_target:
                    raise click.ClickException(
                        "--openapi-spec auto requires --target-url or a registered --black-box URL."
                    )
                base_origin = allowed_targets[0].rstrip("/")
                candidate_urls = [
                    base_origin + p
                    for p in ("/openapi.json", "/openapi.yaml", "/swagger.json", "/v3/api-docs")
                ]
            else:
                parsed_spec = urlsplit(spec_str)
                if (
                    parsed_spec.scheme not in {"http", "https"}
                    or not parsed_spec.hostname
                    or parsed_spec.username
                    or parsed_spec.password
                ):
                    raise click.ClickException(
                        "Remote OpenAPI URL must be an HTTP(S) URL without credentials."
                    )
                if not allowed_targets:
                    spec_port = parsed_spec.port
                    spec_def_port = 443 if parsed_spec.scheme == "https" else 80
                    spec_netloc = (
                        f"{parsed_spec.hostname.lower()}:{spec_port}"
                        if spec_port and spec_port != spec_def_port
                        else parsed_spec.hostname.lower()
                    )
                    allowed_targets = [f"{parsed_spec.scheme}://{spec_netloc}"]
                candidate_urls = [spec_str]

            for url_item in candidate_urls:
                spec_origin = f"{urlsplit(url_item).scheme}://{urlsplit(url_item).netloc}".lower()
                target_origins = {t.lower() for t in allowed_targets}
                if target_origins and spec_origin not in target_origins:
                    raise click.ClickException(
                        f"Remote OpenAPI URL origin '{spec_origin}' must match the authorized target origin."
                    )
            if project_runs_dir is None:
                raise click.ClickException(
                    "Project runs directory is required to cache remote OpenAPI specs."
                )
            validator = EgressPolicyValidator(
                TargetPolicy(
                    phase=NetworkPhase.EXECUTION,
                    network_enabled=True,
                    allowed_targets=tuple(allowed_targets),
                    allow_private_targets=allow_private,
                    allow_loopback_targets=allow_loopback,
                    allow_metadata_endpoints=False,
                    max_redirects=3,
                )
            )
            resp = None
            spec_url = candidate_urls[0]
            last_error: str | None = None
            for cand_url in candidate_urls:
                try:
                    cand_resp = validator.request_http_checked(
                        cand_url, timeout=10.0, max_response_bytes=MAX_OPENAPI_BYTES
                    )
                except Exception as exc:
                    last_error = f"{cand_url}: {exc}"
                    if not is_auto:
                        raise click.ClickException(
                            f"Failed to fetch OpenAPI specification from {cand_url}: {exc}"
                        ) from exc
                    continue
                if 200 <= cand_resp.status_code < 300 and cand_resp.body:
                    resp = cand_resp
                    spec_url = cand_url
                    break
                last_error = f"{cand_url}: HTTP {cand_resp.status_code}"
                if not is_auto:
                    if cand_resp.status_code < 200 or cand_resp.status_code >= 300:
                        raise click.ClickException(
                            f"Fetching OpenAPI specification from {cand_url} returned HTTP {cand_resp.status_code}."
                        )
                    break

            if resp is None:
                raise click.ClickException(
                    f"Failed to fetch OpenAPI specification ({last_error or spec_url})."
                )
            raw = resp.body
            if not raw or len(raw) > MAX_OPENAPI_BYTES:
                raise click.ClickException(
                    "Fetched OpenAPI specification is empty or exceeds 2 MiB."
                )
            try:
                text = raw.decode("utf-8-sig")  # tolerate BOM
                if spec_url.lower().endswith((".yaml", ".yml")):
                    document = yaml.safe_load(text)
                else:
                    try:
                        document = json.loads(text)
                    except json.JSONDecodeError:
                        document = yaml.safe_load(text)
            except (yaml.YAMLError, json.JSONDecodeError) as exc:
                raise click.ClickException(
                    f"Fetched OpenAPI specification is invalid: {exc}"
                ) from exc
            if not isinstance(document, dict) or not str(document.get("openapi", "")).startswith(
                ("3.0.", "3.1.")
            ):
                raise click.ClickException(
                    "Only valid OpenAPI 3.0.x and 3.1.x object documents are supported."
                )
            _reject_openapi_remote_refs(document)
            canonical_raw = json.dumps(document, sort_keys=True, separators=(",", ":")).encode("utf-8")
            spec_hash = hashlib.sha256(canonical_raw).hexdigest()
            project_runs_dir.mkdir(parents=True, exist_ok=True)
            cached_spec_file = f"openapi_cached_{spec_hash[:12]}.json"
            (project_runs_dir / cached_spec_file).write_bytes(canonical_raw)
            resolved_spec = spec_url
            fact_list.append(
                {
                    "category": "api_spec",
                    "name": "openapi_spec",
                    "value": f"OpenAPI {document.get('openapi', 'unknown')}",
                    "evidence": [spec_url],
                }
            )
        else:
            source = Path(source_root).resolve(strict=True)
            requested = Path(spec_str).expanduser()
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
                    yaml.safe_load(raw.decode("utf-8-sig"))
                    if resolved.suffix.lower() in {".yaml", ".yml"}
                    else json.loads(raw.decode("utf-8-sig"))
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
        "openapi_cached_file": cached_spec_file,
        "openapi_sha256": spec_hash,
        "assertions": api_config.get("assertions", []),
        "allow_private_targets": allow_private,
        "allow_loopback_targets": allow_loopback,
        "max_operations": api_config.get("max_operations", 20),
        "credential_reference": api_config.get("credential_reference"),
        "credential_header": api_config.get("credential_header", "Authorization"),
        "credential_prefix": api_config.get("credential_prefix", "Bearer "),
    }
    return api_execution, fact_list


def summarize_project_plans(project: Any, workspace_path: Path) -> list[dict[str, Any]]:
    """Return structured metadata for all saved plans of a project."""
    from asta.capability import CapabilityRegistry
    from asta.recommendation import RecommendationReviewWorkflow

    plans = project.list_plans(workspace_path)
    if not plans:
        return []
    current = project.get_current_plan(workspace_path)
    active_rev = current.plan_revision if current else None
    workflow = RecommendationReviewWorkflow(CapabilityRegistry(), workspace_path)

    rows: list[dict] = []
    for p in plans:
        binding = workflow.binding_manager.get_binding_for_plan(
            project.name, p.plan_revision, p.content_hash
        )
        approval_status = "pending"
        binding_id = None
        if binding is not None:
            is_valid, _ = workflow.binding_manager.validate_binding(binding, p)
            if is_valid:
                approval_status = "approved"
                binding_id = binding.binding_id
            elif not binding.valid:
                approval_status = "invalidated"
            else:
                approval_status = "stale"

        rows.append(
            {
                "plan_revision": p.plan_revision,
                "plan_name": p.plan_name,
                "active": p.plan_revision == active_rev,
                "scope_types": list(p.scope_types),
                "risk_approval": p.risk_approval,
                "content_hash": p.content_hash,
                "generated_at": p.generated_at,
                "included_count": len(p.get_included_checks()),
                "approval_status": approval_status,
                "binding_id": binding_id,
            }
        )
    return rows


def _render_plan_list(project: Any, rows: list[dict[str, Any]]) -> None:
    import io
    import sys

    from rich.console import Console
    from rich.table import Table

    if not rows:
        click.echo(f"No saved plans found for '{project.name}'.")
        click.echo(f'Create one with: asta plan "{project.source_path}" --types unit,integration')
        return

    table = Table(
        title=f"Saved Plans for '{project.name}' ({len(rows)})",
        show_header=True,
        header_style="bold cyan",
    )
    table.add_column("Active", justify="center")
    table.add_column("Rev", justify="right")
    table.add_column("Name", overflow="fold")
    table.add_column("Scope")
    table.add_column("Checks", justify="right")
    table.add_column("Approval")
    table.add_column("Hash")
    table.add_column("Generated")

    for row in rows:
        table.add_row(
            "*" if row["active"] else "",
            str(row["plan_revision"]),
            row["plan_name"] or "-",
            ", ".join(row["scope_types"]) or "-",
            str(row["included_count"]),
            row["approval_status"],
            row["content_hash"][:12],
            row["generated_at"],
        )

    buf = io.StringIO()
    is_tty = sys.stdout.isatty()
    console = Console(file=buf, force_terminal=is_tty, no_color=not is_tty, width=160)
    console.print(table)
    click.echo(buf.getvalue().rstrip())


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
@click.option(
    "--name",
    "plan_name",
    default=None,
    help="Optional label for the new plan revision (e.g. smoke-unit, pr-full).",
)
@click.option(
    "--list",
    "list_plans_mode",
    is_flag=True,
    default=False,
    help="List all saved plan revisions and exit.",
)
@click.option(
    "--select",
    "select_plan_selector",
    default=None,
    help="Switch active plan selection to an existing revision number or plan name.",
)
@click.option(
    "--import-spec",
    "import_specs",
    multiple=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="Import manual/codegen Playwright .spec.ts/.spec.js file(s) into workspace black-box specs (repeatable).",
)
@click.option(
    "--include-drafts",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    default=None,
    help="Bind verified draft bundle directory (.asta/drafts[/<hash>]) into plan checks.",
)
@click.option(
    "--propose-next",
    "propose_next",
    is_flag=True,
    default=False,
    help="Observe prior run/exploration evidence and propose follow-up checks as pending recommendations.",
)
@click.option(
    "--from-run",
    "from_run_id",
    type=str,
    default=None,
    help="Specific run ID or run name to observe when --propose-next is set.",
)
@click.option(
    "--ai/--no-ai",
    "ai_enabled",
    default=None,
    help="Enable or disable AI plan advisory and NL scope normalization (default: auto when .asta/ai.toml is enabled).",
)
@click.option(
    "--model",
    "model_override",
    type=str,
    default=None,
    help="Override configured AI model for this command.",
)
@click.option(
    "--from-cases",
    "from_cases",
    is_flag=True,
    default=False,
    help="Compose plan from approved test cases (asta cases); cases lead, checks are execution detail.",
)
@click.option(
    "--regression",
    "regression",
    is_flag=True,
    default=False,
    help="With --from-cases and --changed-since <ref>: select cases "
         "impacted by changed files plus previously failed / open-defect "
         "cases, with per-case reasons; unselected cases are listed "
         "not_selected. --changed-since is required (no silent base ref).",
)
@click.option(
    "--techniques",
    "techniques",
    multiple=True,
    help="Design/execution technique(s), repeatable or comma-separated. "
         "mutation (unit/integration), protocol (api/integration/system, "
         "needs --protocol-check), async (integration/system, needs "
         "--async-check).",
)
@click.option(
    "--mutation-paths",
    "mutation_paths",
    multiple=True,
    help="Mutation target file/dir inside the project (repeatable or comma-separated). "
         "Default: discovered non-test Python/JS/TS source files.",
)
@click.option(
    "--mutation-max-mutants",
    "mutation_max_mutants",
    type=int,
    default=200,
    show_default=True,
    help="Maximum mutants selected per mutation check (approval-bound cap).",
)
@click.option(
    "--mutation-timeout-seconds",
    "mutation_timeout_seconds",
    type=int,
    default=600,
    show_default=True,
    help="Total wall-clock cap per mutation check in seconds (approval-bound).",
)
@click.option(
    "--mutation-per-mutant-timeout-seconds",
    "mutation_per_mutant_timeout_seconds",
    type=int,
    default=60,
    show_default=True,
    help="Per-mutant timeout budget in seconds (approval-bound).",
)
@click.option(
    "--requires-mocks", "requires_mocks", multiple=True,
    help="Approved mock service(s) for integration/API checks, repeatable "
         "or comma-separated (sandbox-only, egress disabled, hash-bound).",
)
@click.option(
    "--mock-expect", "mock_expect", multiple=True,
    help='Expected mock call, repeatable: "[service] METHOD /path [xN]", '
         'e.g. --mock-expect "GET /health". Journal-verified after run.',
)
@click.option(
    "--mock-runtime", "mock_runtime",
    type=click.Choice(["builtin", "wiremock"]), default="builtin",
    show_default=True,
    help="Mock runtime: builtin stub server, or wiremock (opt-in, "
         "pre-pull wiremock/wiremock:3.9.1, not verified live by ASTA).",
)
@click.option(
    "--protocol-check", "protocol_checks", multiple=True,
    help="Approved protocol spec file (JSON/YAML inside the project, "
         "hash-bound), repeatable: GraphQL/WebSocket/SOAP/gRPC checks. "
         "Implies --techniques protocol.",
)
@click.option(
    "--async-check", "async_checks", multiple=True,
    help="Approved async spec file (JSON/YAML inside the project, "
         "hash-bound), repeatable: trigger -> poll -> outcome checks. "
         "Implies --techniques async.",
)
@click.option("--db-check", "db_checks", multiple=True,
    help="Approved DB spec file (hash-bound): migration/rollback/constraint/seed checks. Sandbox postgres only.")
@click.option("--authz-check", "authz_checks", multiple=True,
    help="Approved AuthZ spec file (hash-bound): persona x resource allow/deny matrix. Sandbox sidecar only.")
@click.option("--load-check", "load_checks", multiple=True,
    help="Approved load spec file (hash-bound, HIGH RISK): bounded <=50 users/<=200 RPS/<=120s, sandbox only.")
@click.option("--dast-check", "dast_checks", multiple=True,
    help="Approved DAST spec file (hash-bound): passive checks, or kind=zap active (extra gate). Sandbox only.")
@click.option("--iac", "iac_enabled", is_flag=True, default=False,
    help="Enable IaC/container config checks (deterministic rules, SARIF).")
@click.option("--iac-check", "iac_checks", multiple=True,
    help="Approved IaC spec file (hash-bound): rule selection/waivers/max_findings.")
@click.option("--mobile-check", "mobile_checks", multiple=True,
    help="Approved mobile spec file (hash-bound): Android emulator flows "
         "(Maestro, APK in project) and/or iOS checks (host-gated "
         "unsupported without macOS + Xcode). Implies --techniques mobile.")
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
    plan_name: str | None,
    list_plans_mode: bool,
    select_plan_selector: str | None,
    import_specs: tuple[Path, ...],
    json_mode: bool,
    include_drafts: Path | None = None,
    propose_next: bool = False,
    from_run_id: str | None = None,
    ai_enabled: bool | None = None,
    model_override: str | None = None,
    browsers: tuple[str, ...] = (),
    viewports: tuple[str, ...] = (),
    themes: tuple[str, ...] = (),
    responsive: bool | None = None,
    visual: bool | None = None,
    visual_threshold: float | None = None,
    from_cases: bool = False,
    regression: bool = False,
    techniques: tuple[str, ...] = (),
    mutation_paths: tuple[str, ...] = (),
    mutation_max_mutants: int = 200,
    mutation_timeout_seconds: int = 600,
    mutation_per_mutant_timeout_seconds: int = 60,
    requires_mocks: tuple[str, ...] = (),
    mock_expect: tuple[str, ...] = (),
    mock_runtime: str = "builtin",
    protocol_checks: tuple[str, ...] = (),
    async_checks: tuple[str, ...] = (),
    db_checks: tuple[str, ...] = (),
    authz_checks: tuple[str, ...] = (),
    load_checks: tuple[str, ...] = (),
    dast_checks: tuple[str, ...] = (),
    iac_enabled: bool = False,
    iac_checks: tuple[str, ...] = (),
    mobile_checks: tuple[str, ...] = (),
) -> None:
    """Create and persist a versioned plan from the explicit project scope."""
    workspace_path = resolve_workspace_path()
    project, resolved_path = resolve_project_for_cli(
        path, workspace_path, json_mode=json_mode, command="plan"
    )

    if regression and not from_cases:
        raise AstaCliError(
            "Option --regression requires --from-cases.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="invalid_usage",
            error_code="conflicting_options",
            command="plan",
        )
    if regression and not changed_since:
        raise AstaCliError(
            "Option --regression requires --changed-since <git-ref> "
            "(explicit base ref; ASTA never guesses the regression base).",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="invalid_usage",
            error_code="missing_changed_since",
            command="plan",
        )
    if regression and propose_next:
        raise AstaCliError(
            "Options --regression and --propose-next cannot be combined.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="invalid_usage",
            error_code="conflicting_options",
            command="plan",
        )
    if regression and full_suite:
        raise AstaCliError(
            "Options --regression and --full-suite cannot be combined.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="invalid_usage",
            error_code="conflicting_options",
            command="plan",
        )

    if from_run_id is not None and not propose_next:
        raise AstaCliError(
            "Option --from-run requires --propose-next.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="invalid_usage",
            error_code="conflicting_options",
            command="plan",
        )

    if list_plans_mode and select_plan_selector is not None:
        raise AstaCliError(
            "Options --list and --select cannot be combined.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="invalid_usage",
            error_code="conflicting_options",
            command="plan",
        )

    if list_plans_mode:
        rows = summarize_project_plans(project, workspace_path)
        if not json_mode:
            _render_plan_list(project, rows)
        finish_command(
            json_mode=json_mode,
            command="plan.list",
            status="ok",
            exit_code=EXIT_SUCCESS,
            data={
                "project_id": project.id,
                "project_name": project.name,
                "active_plan_revision": next(
                    (r["plan_revision"] for r in rows if r["active"]), None
                ),
                "count": len(rows),
                "plans": rows,
            },
        )
        return

    if select_plan_selector is not None:
        ensure_project_mutable(project, command="plan", action="switch selected plan")
        old_scope_types = list(project.scope.types)
        try:
            selected = project.select_plan(workspace_path, select_plan_selector)
        except ValueError as exc:
            raise AstaCliError(
                str(exc),
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="not_found",
                error_code="plan_not_found",
                command="plan",
            ) from exc

        project.checks_included = [c.capability_id for c in selected.get_included_checks()]
        project.checks_excluded = [c.capability_id for c in selected.get_excluded_checks()]
        project.checks_blocked = [c.capability_id for c in selected.get_blocked_checks()]
        project.checks_unsupported = [c.capability_id for c in selected.get_unsupported_checks()]
        project.checks_awaiting_authorization = [
            c.capability_id for c in selected.get_awaiting_authorization_checks()
        ]
        project.save(workspace_path)
        PersistenceManager(workspace_path).sync_project_record(project)

        from asta.capability import CapabilityRegistry
        from asta.recommendation import RecommendationReviewWorkflow

        wf = RecommendationReviewWorkflow(CapabilityRegistry(), workspace_path)
        sel_binding = wf.binding_manager.get_binding_for_plan(
            project.name, selected.plan_revision, selected.content_hash
        )
        sel_approved = bool(
            sel_binding and wf.binding_manager.validate_binding(sel_binding, selected)[0]
        )

        if old_scope_types != list(selected.scope_types):
            from asta.audit import AuditFacade

            AuditFacade(workspace_path / ".asta" / "asta.db").scope_modified(
                actor_id="cli-user",
                actor_source="cli",
                plan_id=f"{project.id}:{selected.plan_revision}",
                old_scope=old_scope_types,
                new_scope=list(selected.scope_types),
                reason=f"Switched active plan to revision {selected.plan_revision}.",
            )

        if not json_mode:
            label = f" ({selected.plan_name})" if selected.plan_name else ""
            click.echo(
                f"Selected Plan Revision {selected.plan_revision}{label} for '{project.name}'."
            )
            click.echo(f"  Scope Types: {', '.join(selected.scope_types)}")
            click.echo(f"  Content Hash: {selected.content_hash[:12]}...")
            click.echo(f"  Approval Status: {'approved' if sel_approved else 'pending'}")

        finish_command(
            json_mode=json_mode,
            command="plan.select",
            status="selected",
            exit_code=EXIT_SUCCESS,
            data={
                "project_id": project.id,
                "project_name": project.name,
                "plan_revision": selected.plan_revision,
                "plan_name": selected.plan_name,
                "content_hash": selected.content_hash,
                "scope_types": list(selected.scope_types),
                "approved": sel_approved,
            },
        )
        return

    ensure_project_mutable(project, command="plan", action="create a new plan revision")

    case_bundle = None
    case_payload = None
    codegen_bundle = None
    changed_mapping = None
    changed_result = None
    if from_cases:
        from asta.cases.plan import case_plan_payload, scope_types_from_cases
        from asta.cases.storage import load_cases

        case_bundle = load_cases(workspace_path, project.id)
        if case_bundle is None:
            raise AstaCliError(
                "No test cases yet. Run 'asta cases <project>' and approve cases first.",
                exit_code=EXIT_BLOCKED_OR_INVALID, status="not_found",
                error_code="cases_not_found", command="plan",
            )
        # G3: bind approved/applied generated nodes + file hashes.
        from asta.codegen.service import load_review_bundle
        from asta.codegen.storage import load_codegen

        if load_codegen(workspace_path, project.id) is not None:
            codegen_bundle = load_review_bundle(workspace_path, project.id)
        try:
            case_payload = case_plan_payload(
                case_bundle, codegen_bundle, Path(resolved_path)
            )
        except ValueError as exc:
            raise AstaCliError(
                str(exc), exit_code=EXIT_BLOCKED_OR_INVALID,
                status="invalid_usage", error_code="no_approved_cases",
                command="plan",
            ) from exc
        if regression:
            # G4 §3.6: changed-file impact + previously failed + open
            # defects, recorded hash-bound in the payload.
            changed_mapping, changed_result = resolve_changed_since(
                Path(project.source_path), changed_since, command="plan"
            )
            previously_failed: dict[str, str] = {}
            try:
                from asta.reporting import ReportComposer

                latest = ReportComposer(workspace_path).select_run(
                    project_path=Path(str(project.source_path)))
            except Exception:
                latest = None
            if latest is not None:
                latest_summary, _latest_project = latest
                if str(latest_summary.get("project_id") or "") in (
                    "", str(project.id),
                ):
                    for cid, entry in (
                        (latest_summary.get("case_results") or {})
                        .get("results") or {}
                    ).items():
                        if isinstance(entry, dict) and entry.get(
                            "status"
                        ) in ("failed", "error"):
                            previously_failed[str(cid)] = str(
                                latest_summary.get("run_id") or "latest run")
            open_defects: dict[str, list[str]] = {}
            from asta.defects.service import list_defects

            for defect in list_defects(workspace_path, project.id):
                if defect.status in ("open", "still_failing"):
                    open_defects.setdefault(defect.case_id, []).append(
                        defect.id)
            graph = None
            from asta.understand.storage import load_index

            index = load_index(workspace_path, project.id)
            if index is not None:
                from asta.understand.graph import build_graph

                graph = build_graph(index)
            from asta.cases.regression import select_regression_cases

            regression_selection = select_regression_cases(
                case_payload["cases"],
                case_payload.get("generated") or {},
                changed_since=str(changed_since),
                resolved_ref=(
                    changed_result.resolved_ref if changed_result else None),
                changed_files=(
                    list(changed_result.changed_files)
                    if changed_result else []),
                impacted_files=(
                    list(changed_mapping.impacted_files)
                    if changed_mapping else []),
                uncertain_files=(
                    list(changed_mapping.uncertain_files)
                    if changed_mapping else []),
                graph=graph,
                previously_failed=previously_failed,
                open_defects=open_defects,
            )
            case_payload = case_plan_payload(
                case_bundle, codegen_bundle, Path(resolved_path),
                regression=regression_selection,
            )
        if not scope_types:
            derived = scope_types_from_cases(
                    case_bundle, codegen_bundle, Path(resolved_path)
                )
            if derived:
                scope_types = tuple(derived)

    old_scope_types = list(project.scope.types)
    llm_client, effective_ai, confirm_remote_cb = maybe_init_llm_client_with_consent(
        workspace_path,
        Path(resolved_path),
        ai_enabled=ai_enabled,
        json_mode=json_mode,
        purpose="AI plan enhancement",
        model_override=model_override,
    )
    try:
        config_data = load_project_configuration(Path(resolved_path)) or {}
        configured_scope = config_data.get("scope", {})
        if scope_types:
            project.scope.types = normalize_scope_types(list(scope_types))
        elif nl_scope:
            proposal = propose_scope_from_nl(
                nl_scope,
                llm_client=llm_client if effective_ai else None,
                confirm_remote_cb=confirm_remote_cb,
            )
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
        Path(project.source_path),
        config_data.get("api", {}),
        effective_target_url,
        openapi_spec,
        project_runs_dir=project.get_runs_dir(workspace_path),
        black_box_mode=(getattr(project, "intake_mode", "local") == "black_box"),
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

    # Validate visual config before any side effects (spec import, AI advisory).
    from asta.planner_specs import resolve_visual_config

    try:
        visual_config = resolve_visual_config(
            config_data.get("visual"),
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
            command="plan",
        ) from exc

    from asta.adapters.playwright_crawler import (
        import_workspace_playwright_specs,
        prepare_black_box_plan_inputs,
    )
    from asta.oracle_extractor import load_project_oracles

    if import_specs:
        try:
            import_workspace_playwright_specs(workspace_path, project.id, import_specs)
        except ValueError as exc:
            raise AstaCliError(
                str(exc),
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="invalid_usage",
                error_code="invalid_playwright_spec",
                command="plan",
            ) from exc

    bb_facts, bb_execution_cfg = prepare_black_box_plan_inputs(
        workspace_path, project, api_execution.get("target_url")
    )
    oracle_bundle = load_project_oracles(workspace_path, project.id)
    has_requirement_oracles = bool(oracle_bundle and oracle_bundle.oracles)

    inspection_facts = list(facts.to_dict()["facts"]) + api_facts + bb_facts
    # --full-suite takes precedence over --changed-since when both are given.
    # Regression already resolved the diff for case selection; reuse it.
    if changed_since and not full_suite and changed_result is None:
        changed_mapping, changed_result = resolve_changed_since(
            Path(project.source_path), changed_since, command="plan"
        )
    elif changed_since and full_suite and changed_result is None:
        # Still resolve (validates the ref and records provenance) but do not narrow.
        changed_mapping, changed_result = resolve_changed_since(
            Path(project.source_path), changed_since, command="plan"
        )
    existing_plans = project.list_plans(workspace_path)
    normalized_plan_name = None
    if plan_name is not None:
        try:
            normalized_plan_name = validate_user_label(
                plan_name, kind="Plan name", disallow_digits_only=True
            )
        except ValueError as exc:
            raise AstaCliError(
                str(exc),
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="invalid_usage",
                error_code="invalid_plan_name",
                command="plan",
            ) from exc
        norm_plan_name = normalized_plan_name
        if norm_plan_name is not None and any(
            (p.plan_name or "").lower() == norm_plan_name.lower() for p in existing_plans
        ):
            raise AstaCliError(
                f"Plan name '{norm_plan_name}' already exists for project '{project.name}'.",
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="duplicate_plan_name",
                error_code="duplicate_plan_name",
                command="plan",
            )

    advisory_payload: dict | None = None
    if effective_ai and llm_client is not None:
        from asta.ai.advisor import recommend_plan_with_ai
        from asta.inspection import load_project_context
        from asta.oracle_extractor import load_project_oracles

        detected_stacks = list(
            dict.fromkeys(
                str(f.get("name") or "")
                for f in inspection_facts
                if f.get("category") in {"language", "framework"} and f.get("name")
            )
        )
        stored_oracles_bundle = load_project_oracles(workspace_path, project.id)
        stored_oracles = stored_oracles_bundle.oracles if stored_oracles_bundle is not None else []
        stored_context = load_project_context(workspace_path, project.id)
        advisory = recommend_plan_with_ai(
            stacks=detected_stacks,
            oracles=stored_oracles,
            context_bundle=stored_context,
            llm_client=llm_client,
            ai_enabled=True,
            confirm_remote_cb=confirm_remote_cb,
            intake_mode=getattr(project, "intake_mode", "local"),
        )
        if advisory is not None:
            advisory_payload = advisory.model_dump()

    previous_plan = project.get_current_plan(workspace_path)
    max_existing_rev = max((p.plan_revision for p in existing_plans), default=0)
    plan_revision = max_existing_rev + 1
    # M5b: mutation opt-in validation (technique + caps + paths).
    from asta.cases.selection import parse_csv as _parse_techniques

    selected_techniques = _parse_techniques(list(techniques))
    mutation_manifest: dict | None = None
    if selected_techniques:
        unknown = [
            t for t in selected_techniques
            if t not in {"mutation", "protocol", "async", "db_migration", "authz", "load", "dast", "iac", "mobile", "mobile_test"}
        ]
        if unknown:
            raise AstaCliError(
                f"Unknown plan technique(s): {', '.join(unknown)}. "
                "Valid plan techniques: mutation, protocol, async, db_migration, authz, load, dast, iac, mobile.",
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="invalid_usage",
                error_code="unknown_technique",
                command="plan",
            )
    if "mutation" in selected_techniques or mutation_paths:
        if "mutation" not in selected_techniques:
            raise AstaCliError(
                "--mutation-paths requires --techniques mutation.",
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="invalid_usage",
                error_code="missing_technique",
                command="plan",
            )
        if not ({"unit", "integration"} & set(project.scope.types)):
            raise AstaCliError(
                "Technique 'mutation' is valid for unit/integration only; "
                f"selected types: {', '.join(project.scope.types)}. "
                "Add --types unit or --types integration.",
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="invalid_usage",
                error_code="invalid_technique_combination",
                command="plan",
            )
        parsed_paths: list[str] = []
        for raw in mutation_paths:
            for part in str(raw).split(","):
                part = part.strip()
                if part and part not in parsed_paths:
                    parsed_paths.append(part)
        from asta.mutation.models import MutationConfig

        try:
            mutation_manifest = MutationConfig(
                enabled=True,
                techniques=["mutation"],
                target_paths=parsed_paths,
                max_mutants=mutation_max_mutants,
                timeout_seconds=mutation_timeout_seconds,
                per_mutant_timeout_seconds=mutation_per_mutant_timeout_seconds,
            ).model_dump()
        except ValueError as exc:
            raise AstaCliError(
                str(exc),
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="invalid_usage",
                error_code="invalid_mutation_config",
                command="plan",
            ) from exc
    elif (
        mutation_max_mutants != 200
        or mutation_timeout_seconds != 600
        or mutation_per_mutant_timeout_seconds != 60
    ):
        raise AstaCliError(
            "Mutation caps require --techniques mutation.",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="invalid_usage",
            error_code="missing_technique",
            command="plan",
        )

    # M5c protocol/async: approved spec files only, hash-bound.
    protocol_manifest: dict | None = None
    async_manifest: dict | None = None
    if protocol_checks and "protocol" not in selected_techniques:
        selected_techniques = [*selected_techniques, "protocol"]
    if async_checks and "async" not in selected_techniques:
        selected_techniques = [*selected_techniques, "async"]
    if "protocol" in selected_techniques and not protocol_checks:
        raise AstaCliError(
            "--techniques protocol requires --protocol-check <spec-file> "
            "(approved GraphQL/WebSocket/SOAP/gRPC checks).",
            exit_code=EXIT_BLOCKED_OR_INVALID, status="invalid_usage",
            error_code="missing_protocol_spec", command="plan",
        )
    if "async" in selected_techniques and not async_checks:
        raise AstaCliError(
            "--techniques async requires --async-check <spec-file> "
            "(approved trigger/outcome checks).",
            exit_code=EXIT_BLOCKED_OR_INVALID, status="invalid_usage",
            error_code="missing_async_spec", command="plan",
        )
    if "protocol" in selected_techniques and not (
        {"api", "integration", "system"} & set(project.scope.types)
    ):
        raise AstaCliError(
            "Technique 'protocol' is valid for api/integration/system only; "
            f"selected types: {', '.join(project.scope.types)}. "
            "Add --types api (or integration/system).",
            exit_code=EXIT_BLOCKED_OR_INVALID, status="invalid_usage",
            error_code="invalid_technique_combination", command="plan",
        )
    if "async" in selected_techniques and not (
        {"integration", "system"} & set(project.scope.types)
    ):
        raise AstaCliError(
            "Technique 'async' is valid for integration/system only; "
            f"selected types: {', '.join(project.scope.types)}. "
            "Add --types integration (or system).",
            exit_code=EXIT_BLOCKED_OR_INVALID, status="invalid_usage",
            error_code="invalid_technique_combination", command="plan",
        )
    if protocol_checks or async_checks:
        from asta.protocols.models import (
            load_async_spec_file,
            load_protocol_spec_file,
            merge_spec_payloads,
            validate_spec_targets,
        )

        try:
            if protocol_checks:
                protocol_manifest = merge_spec_payloads(
                    [
                        load_protocol_spec_file(
                            Path(raw), source_root=Path(project.source_path)
                        )
                        for raw in protocol_checks
                    ],
                    kind="protocol",
                )
            if async_checks:
                async_manifest = merge_spec_payloads(
                    [
                        load_async_spec_file(
                            Path(raw), source_root=Path(project.source_path)
                        )
                        for raw in async_checks
                    ],
                    kind="async",
                )
            _sidecar_mode = bool((api_execution.get("sidecar") or {}).get("enabled"))
            validate_spec_targets(
                protocol_manifest, kind="protocol",
                allowed_targets=list(api_execution.get("allowed_targets") or []),
                sidecar_mode=_sidecar_mode,
            )
            validate_spec_targets(
                async_manifest, kind="async",
                allowed_targets=list(api_execution.get("allowed_targets") or []),
                sidecar_mode=_sidecar_mode,
            )
        except ValueError as exc:
            raise AstaCliError(
                str(exc), exit_code=EXIT_BLOCKED_OR_INVALID,
                status="invalid_usage", error_code="invalid_protocol_spec",
                command="plan",
            ) from exc


    # M5d: approved spec files only, hash-bound, sandbox-only.
    m5d_manifest: dict | None = None
    _m5d_inputs = {"db": db_checks, "authz": authz_checks, "load": load_checks,
                   "dast": dast_checks, "iac": iac_checks}
    _tech_kind = {"db_migration": "db", "authz": "authz", "load": "load",
                  "dast": "dast", "iac": "iac"}
    for tech, kind in _tech_kind.items():
        if _m5d_inputs[kind] and tech not in selected_techniques:
            selected_techniques = [*selected_techniques, tech]
        if tech in selected_techniques and not _m5d_inputs[kind] and not (kind == "iac" and iac_enabled):
            raise AstaCliError(
                f"--techniques {tech} requires --{kind}-check <spec-file>"
                + (" or --iac." if kind == "iac" else " (approved checks)."),
                exit_code=EXIT_BLOCKED_OR_INVALID, status="invalid_usage",
                error_code=f"missing_{kind}_spec", command="plan")
    if any(_m5d_inputs.values()) or iac_enabled:
        from asta.m5d.models import load_m5d_spec_file, merge_m5d_payloads, validate_m5d_targets
        try:
            m5d_manifest = {}
            _sidecar = bool((api_execution.get("sidecar") or {}).get("enabled"))
            for kind, raws in _m5d_inputs.items():
                if not raws:
                    continue
                # DAST file may contain kind=zap checks: split by declared kind.
                if kind == "dast":
                    payload = merge_m5d_payloads(
                        [load_m5d_spec_file(Path(r), kind="dast",
                                            source_root=Path(project.source_path))
                         for r in raws], kind="dast")
                    zap = [c for c in payload["checks"] if c.get("kind") == "zap"]
                    passive = [c for c in payload["checks"] if c.get("kind") != "zap"]
                    if passive:
                        m5d_manifest["dast"] = {**payload, "checks": passive}
                    if zap:
                        m5d_manifest["zap"] = {**payload, "kind": "zap", "checks": zap}
                else:
                    m5d_manifest[kind] = merge_m5d_payloads(
                        [load_m5d_spec_file(Path(r), kind=kind,
                                            source_root=Path(project.source_path))
                         for r in raws], kind=kind)
            if iac_enabled and "iac" not in m5d_manifest:
                m5d_manifest["iac"] = {"kind": "iac", "enabled": True, "checks": [], "files": []}
            for kind, payload in m5d_manifest.items():
                validate_m5d_targets(payload, kind=kind, sidecar_mode=_sidecar,
                                     target_url=api_execution.get("target_url"))
        except (ValueError, OSError) as exc:
            raise AstaCliError(str(exc), exit_code=EXIT_BLOCKED_OR_INVALID,
                status="invalid_usage", error_code="invalid_m5d_spec", command="plan") from exc

    # M6a mobile: approved spec files only, hash-bound, emulator-only.
    mobile_manifest: dict | None = None
    if mobile_checks and not ({"mobile", "mobile_test"} & set(selected_techniques)):
        selected_techniques = [*selected_techniques, "mobile"]
    if {"mobile", "mobile_test"} & set(selected_techniques) and not mobile_checks:
        raise AstaCliError(
            "--techniques mobile requires --mobile-check <spec-file> "
            "(approved Android/iOS checks).",
            exit_code=EXIT_BLOCKED_OR_INVALID, status="invalid_usage",
            error_code="missing_mobile_spec", command="plan")
    if mobile_checks:
        from asta.mobile.models import load_mobile_spec_file, merge_mobile_payloads
        try:
            mobile_manifest = merge_mobile_payloads(
                [load_mobile_spec_file(Path(r), source_root=Path(project.source_path))
                 for r in mobile_checks])
        except (ValueError, OSError) as exc:
            raise AstaCliError(str(exc), exit_code=EXIT_BLOCKED_OR_INVALID,
                status="invalid_usage", error_code="invalid_mobile_spec",
                command="plan") from exc

    # M5b mocks: approved stubs only, sandbox-only, hash-bound.
    mocks_manifest: dict | None = None
    mock_services: list[str] = []
    for raw in requires_mocks:
        for part in str(raw).split(","):
            if part.strip() and part.strip().lower() not in mock_services:
                mock_services.append(part.strip().lower())
    if mock_expect and not mock_services:
        raise AstaCliError(
            "--mock-expect requires --requires-mocks <service>.",
            exit_code=EXIT_BLOCKED_OR_INVALID, status="invalid_usage",
            error_code="missing_requires_mocks", command="plan",
        )
    if mock_runtime == "wiremock" and not mock_services:
        raise AstaCliError(
            "--mock-runtime wiremock requires --requires-mocks <service>.",
            exit_code=EXIT_BLOCKED_OR_INVALID, status="invalid_usage",
            error_code="missing_requires_mocks", command="plan",
        )
    if mock_services:
        from asta.mocks.config import build_mock_plan_config, parse_expected_call
        from asta.mocks.storage import load_mocks

        try:
            expected = [
                parse_expected_call(text, default_service=mock_services[0])
                for text in mock_expect
            ]
            mock_config = build_mock_plan_config(
                load_mocks(workspace_path, project.id),
                requires_mocks=mock_services,
                runtime=mock_runtime,
                expected_calls=expected,
                target_url=api_execution.get("target_url"),
                allowed_targets=list(api_execution.get("allowed_targets") or []),
            )
        except ValueError as exc:
            raise AstaCliError(
                str(exc), exit_code=EXIT_BLOCKED_OR_INVALID,
                status="invalid_usage", error_code="invalid_mocks_config",
                command="plan",
            ) from exc
        mocks_manifest = mock_config.model_dump()
        # API checks in mock mode target the internal mock service.
        if not api_execution.get("target_url"):
            from asta.mocks.models import dns_name_for_service

            origin = f"http://{dns_name_for_service(mock_services[0])}:8080"
            api_execution["target_url"] = f"{origin}/"
            api_execution["allowed_targets"] = [origin]
            api_execution["allowed_hosts"] = [origin]
            api_execution["allow_private_targets"] = True

    auth_manifest = {
        "allowed_targets": api_execution["allowed_targets"],
        "authorized_risks": [],
        "api_assertions": api_execution["assertions"],
        "api_execution": api_execution,
        "black_box_execution": bb_execution_cfg,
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
        "has_requirement_oracles": has_requirement_oracles,
        **({"visual_config": visual_config} if visual_config is not None else {}),
        **({"include_drafts": str(include_drafts.resolve())} if include_drafts is not None else {}),
        **({"ai_advisory_used": True} if advisory_payload is not None else {}),
        **({"test_cases": case_payload} if case_payload is not None else {}),
        **({"mutation": mutation_manifest} if mutation_manifest is not None else {}),
        **({"mocks": mocks_manifest} if mocks_manifest is not None else {}),
        **({"protocol": protocol_manifest} if protocol_manifest is not None else {}),
        **({"async_checks": async_manifest} if async_manifest is not None else {}),
        **({"m5d": m5d_manifest} if m5d_manifest is not None else {}),
        **({"mobile": mobile_manifest} if mobile_manifest is not None else {}),
        **(
            {"regression": case_payload["regression"]}
            if case_payload and case_payload.get("regression") else {}
        ),
    }
    proposed_recommendations: list[dict[str, Any]] = []
    follow_up_observations: dict[str, Any] | None = None
    try:
        if propose_next:
            plan, proposed_recommendations, follow_up_observations = observe_and_propose_next_plan(
                workspace_path=workspace_path,
                project=project,
                inspection_facts=inspection_facts,
                project_scope=project.scope,
                authorization_manifest=auth_manifest,
                plan_revision=plan_revision,
                previous_plan_hash=previous_plan.content_hash if previous_plan else None,
                plan_name=normalized_plan_name,
                from_run_id=from_run_id,
                llm_client=llm_client if effective_ai else None,
                ai_enabled=bool(effective_ai),
                confirm_remote_cb=confirm_remote_cb,
            )
        else:
            plan = create_plan(
                project,
                inspection_facts,
                project.scope,
                auth_manifest,
                plan_revision=plan_revision,
                previous_plan_hash=previous_plan.content_hash if previous_plan else None,
                changed_mapping=changed_mapping,
                changed_result=changed_result,
                full_suite=full_suite,
                plan_name=normalized_plan_name,
            )
    except ValueError as exc:
        if propose_next and "not found" in str(exc).lower():
            raise AstaCliError(
                str(exc),
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="not_found",
                error_code="run_not_found",
                command="plan",
            ) from exc
        if "mock" in str(exc).lower():
            raise AstaCliError(
                str(exc), exit_code=EXIT_BLOCKED_OR_INVALID,
                status="invalid_usage", error_code="invalid_mocks_config",
                command="plan",
            ) from exc
        if any(k in str(exc).lower() for k in ("protocol", "async", "schema_file", "wsdl_file", "proto_file")):
            raise AstaCliError(
                str(exc), exit_code=EXIT_BLOCKED_OR_INVALID,
                status="invalid_usage", error_code="invalid_protocol_spec",
                command="plan",
            ) from exc
        if "mutation" in str(exc).lower():
            raise AstaCliError(
                str(exc),
                exit_code=EXIT_BLOCKED_OR_INVALID,
                status="invalid_usage",
                error_code="invalid_mutation_config",
                command="plan",
            ) from exc
        raise AstaCliError(
            f"Draft bundle verification failed while creating plan: {exc}",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="invalid_drafts",
            error_code="draft_integrity_failed",
            command="plan",
        ) from exc

    # Persist selected scope, active revision selection, and the exact plan to review.
    project.selected_plan_revision = plan.plan_revision
    project.save(workspace_path)
    PersistenceManager(workspace_path).sync_project_record(project)
    plan.save(workspace_path, project.id)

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
        if plan.plan_name:
            click.echo(f"Plan Name: {plan.plan_name}")
        click.echo(f"Content Hash: {plan.content_hash[:12]}...")
        click.echo(f"Generated: {plan.generated_at}")
        click.echo(f"Scope Types: {', '.join(plan.scope_types)}")
        click.echo(f"Risk Approval: {plan.risk_approval}")
        click.echo(
            "Execution: deterministic (AI never decides pass/fail); "
            f"AI advisory: {'on' if advisory_payload is not None else ('enabled, no advisory' if effective_ai else 'off')}; "
            f"AI drafts bound: {not plan.ai_off}"
        )
        click.echo("")

        if case_bundle is not None:
            from asta.cases.plan import map_cases_to_checks

            regression_info = (case_payload or {}).get("regression")
            mapping = map_cases_to_checks(
                case_bundle, plan.get_included_checks(), plan.checks,
                codegen_bundle, Path(resolved_path),
                regression=regression_info,
            )
            click.echo("--- Test Cases (approved) ---")
            if isinstance(regression_info, dict):
                click.echo(
                    "Regression selection: changed since "
                    f"{regression_info.get('changed_since')}; selected "
                    f"{len(regression_info.get('selected_case_ids') or [])}, "
                    "not selected "
                    f"{len(regression_info.get('not_selected') or [])}"
                    + (
                        f"; {regression_info['fallback_reason']}"
                        if regression_info.get("fallback_reason") else ""
                    )
                )
            for entry in sorted(
                (case_payload or {}).get("cases", []), key=lambda e: e["id"]
            ):
                checks = mapping["mapping"].get(entry["id"], [])
                node = mapping.get("generated_nodes", {}).get(entry["id"])
                if entry["id"] in mapping.get("not_selected_case_ids", []):
                    detail = mapping.get("reasons", {}).get(
                        entry["id"], "not selected for regression")
                elif entry["execution"] == "manual":
                    detail = "manual checklist"
                elif checks and node:
                    detail = f"generated {node} -> " + ", ".join(checks)
                elif checks:
                    detail = "checks: " + ", ".join(checks)
                else:
                    detail = mapping.get("reasons", {}).get(
                        entry["id"], "pending (no executable check yet)"
                    )
                click.echo(
                    f"  {entry['id']} [{entry['type']}/{entry['level']}/"
                    f"{entry['technique']}] {entry['title']} — {detail}"
                )
                for reason in mapping.get(
                    "selection_reasons", {}
                ).get(entry["id"], []):
                    click.echo(f"    selected because: {reason}")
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

        pending_rec_checks = plan.get_pending_recommendation_checks()
        if pending_rec_checks:
            click.echo("--- Pending Recommendations (Approval Required) ---")
            for check in pending_rec_checks:
                click.echo(
                    f"  [PENDING] {check.capability_id}: {check.title} (risk={check.risk_level})"
                )
                click.echo(f"    Reason: {check.reason}")
                if check.evidence:
                    click.echo(f"    Evidence: {', '.join(check.evidence[:3])}")
            click.echo(
                '  Hint: Run `asta approve "<path>" --approve-recommendation <capability_id>` to promote.'
            )
            click.echo("")

        click.echo("--- Plan Provenance ---")
        click.echo(f"  Generated: {plan.provenance.generated_at}")
        click.echo(f"  Scope: {plan.provenance.scope_types}")
        click.echo(f"  Plan revision: {plan.provenance.plan_revision}")
        click.echo(f"  Content hash: {plan.provenance.content_hash}")
        click.echo(f"  AI drafts bound: {not plan.provenance.ai_off} (execution deterministic)")
        if plan.provenance.draft_dir:
            click.echo(f"  Draft dir: {plan.provenance.draft_dir}")
            if plan.provenance.draft_bundle_sha256:
                click.echo(f"  Draft SHA-256: {plan.provenance.draft_bundle_sha256[:12]}...")
        if advisory_payload is not None:
            click.echo("")
            click.echo("--- AI Plan Advisory (Inferred) ---")
            if advisory_payload.get("recommended_scope_types"):
                click.echo(
                    "  Recommended types: "
                    + ", ".join(str(t) for t in advisory_payload["recommended_scope_types"])
                )
            if advisory_payload.get("recommended_focus"):
                click.echo(f"  Recommended focus: {advisory_payload['recommended_focus']}")
            if advisory_payload.get("rationale"):
                click.echo(f"  Rationale: {advisory_payload['rationale']}")
            for item in advisory_payload.get("priorities") or []:
                click.echo(
                    f"  - [{item.get('risk_level', 'low')}] {item.get('capability_id', '')}: "
                    f"{item.get('title', '')} — {item.get('rationale', '')}"
                )

    data = {
        "project_id": project.id,
        "project_name": plan.project_name,
        "plan_revision": plan.plan_revision,
        "plan_name": plan.plan_name,
        "content_hash": plan.content_hash,
        "generated_at": plan.generated_at,
        "scope_types": list(plan.scope_types),
        "risk_approval": plan.risk_approval,
        "ai_off": plan.ai_off,
        **(
            {
                "draft_dir": plan.provenance.draft_dir,
                "draft_bundle_sha256": plan.provenance.draft_bundle_sha256,
            }
            if plan.provenance.draft_dir
            else {}
        ),
        **({"ai_advisory": advisory_payload} if advisory_payload is not None else {}),
        **({"test_cases": case_payload} if case_payload is not None else {}),
        **(
            {"protocol_checks": [c["id"] for c in protocol_manifest["checks"]]}
            if protocol_manifest else {}
        ),
        **(
            {"async_checks": [c["id"] for c in async_manifest["checks"]]}
            if async_manifest else {}
        ),
        **(
            {"regression": case_payload["regression"]}
            if case_payload and case_payload.get("regression") else {}
        ),
        "included_checks": [c.capability_id for c in plan.get_included_checks()],
        "excluded_checks": [c.capability_id for c in plan.get_excluded_checks()],
        "blocked_checks": [c.capability_id for c in plan.get_blocked_checks()],
        "unsupported_checks": [c.capability_id for c in plan.get_unsupported_checks()],
        "pending_recommendations": [
            c.capability_id for c in plan.get_pending_recommendation_checks()
        ],
        "awaiting_authorization_checks": [
            c.capability_id for c in plan.get_awaiting_authorization_checks()
        ],
        **(
            {
                "proposed_recommendations": proposed_recommendations,
                "observations": follow_up_observations,
            }
            if propose_next
            else {}
        ),
    }
    finish_command(
        json_mode=json_mode,
        command="plan",
        status="created",
        exit_code=EXIT_SUCCESS,
        data=data,
    )
