"""Shared Phase 2 Model Context Protocol (MCP) service & server (ASTA-223, IF-MCP-001).

Exposes inspect, plan, approve, run, status, cancel, report, and diff through
the official MIT-licensed ``mcp`` Python SDK without duplicating core logic
or bypassing ApprovalBinding / human confirmation / Docker isolation.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from mcp.server.mcpserver import MCPServer

from asta.audit import AuditActorType, AuditEventType, AuditFacade, AuditSeverity
from asta.commands.common import maybe_init_llm_client_with_consent
from asta.configuration import ProjectConfigurationError, load_project_configuration
from asta.inspection import extract_project_context, inspect_project
from asta.models import Project, resolve_workspace_path
from asta.oracle_extractor import extract_oracles_from_files, save_project_oracles
from asta.persistence import PersistenceManager
from asta.planner import create_plan, observe_and_propose_next_plan
from asta.recommendation import approve_command_impl
from asta.reporting import ReportComposer, ReportError
from asta.scope import normalize_scope_types, propose_scope_from_nl
from asta.state_machine import RunState, RunStateMachine
from asta.worker.docker_sandbox import DockerSandbox
from asta.worker.preflight import BlockedExecutionError, PreflightError
from asta.worker.runner import WorkerRunner


class AstaMCPService:
    """Thin MCP adapter over ASTA's single core domain services."""

    def __init__(self, workspace_path: Path | None = None) -> None:
        self.workspace_path = Path(workspace_path) if workspace_path else resolve_workspace_path()

    def _audit(self) -> AuditFacade:
        db_path = self.workspace_path / ".asta" / "asta.db"
        return AuditFacade(db_path)

    def inspect(
        self,
        path_or_url: str,
        *,
        spec_files: list[str] | None = None,
        include_context: bool = False,
        crawl: bool = False,
        max_pages: int = 15,
        max_depth: int = 2,
        no_ai: bool = False,
        model: str | None = None,
    ) -> dict[str, Any]:
        """Inspect a local directory or registered black-box project without executing code."""
        if not str(path_or_url or "").strip():
            return {
                "ok": False,
                "status": "invalid_usage",
                "error_code": "missing_argument",
                "error": "Project path or URL cannot be empty.",
            }
        if max_pages < 1 or max_pages > 100 or max_depth < 0 or max_depth > 10:
            return {
                "ok": False,
                "status": "invalid_usage",
                "error_code": "invalid_argument",
                "error": "max_pages must be 1-100 and max_depth 0-10.",
            }
        if crawl:
            _reg = Project.load(path_or_url, self.workspace_path)
            if _reg is None or not _reg.target_url:
                return {
                    "ok": False,
                    "status": "invalid_usage",
                    "error_code": "crawl_requires_black_box",
                    "error": "Live crawl requires a registered --black-box project with target_url.",
                }
        registered = Project.load(path_or_url, self.workspace_path)
        if registered is not None and registered.intake_mode == "black_box":
            target_path = Path(registered.source_path)
        elif path_or_url.lower().startswith(("http://", "https://")):
            return {
                "ok": False,
                "status": "not_found",
                "error": (
                    f"Black-box URL '{path_or_url}' is not registered in this workspace. "
                    "Register it first with asta_project_add or 'asta project add <url> --black-box --confirm-ownership'."
                ),
            }
        else:
            target_path = Path(path_or_url)
            if not target_path.exists() or not target_path.is_dir():
                return {
                    "ok": False,
                    "status": "not_found",
                    "error": f"Project path does not exist or is not a directory: {path_or_url}",
                }

        res = inspect_project(str(target_path))
        lang_facts = res.get_facts_by_category("language")
        primary = next((f for f in lang_facts if f.name == "primary"), None)
        payload: dict[str, Any] = {
            "ok": True,
            "status": "ok",
            "project_path": res.project_path,
            "intake_mode": registered.intake_mode if registered else "local",
            "target_url": registered.target_url if registered else None,
            "detected_type": primary.value if primary else "unknown",
            "frameworks": [f.name for f in res.get_facts_by_category("framework")],
            "manifests": [f.name for f in res.get_facts_by_category("manifest")],
            "test_commands": [f.name for f in res.get_facts_by_category("test_command")],
            "unknown_facts": [str(f) for f in res.unknown_facts],
        }
        if spec_files:
            paths = [Path(p) for p in spec_files]
            llm_client, effective_ai, confirm_cb = maybe_init_llm_client_with_consent(
                self.workspace_path,
                target_path,
                ai_enabled=(False if no_ai else None),
                json_mode=True,
                purpose="AI normalization",
                model_override=model,
            )
            try:
                oracle_bundle = extract_oracles_from_files(
                    paths,
                    llm_client=llm_client,
                    ai_enabled=effective_ai,
                    project_id=registered.id if registered else None,
                    confirm_remote_cb=confirm_cb,
                )
            except (ValueError, OSError, RuntimeError) as exc:
                return {
                    "ok": False,
                    "status": "invalid_spec",
                    "error_code": "oracle_extraction_failed",
                    "error": str(exc),
                }
            if registered is not None:
                save_project_oracles(self.workspace_path, registered.id, oracle_bundle)
            payload["oracles"] = oracle_bundle.model_dump()
        if crawl:
            if registered is None or not registered.target_url:
                return {
                    "ok": False,
                    "status": "invalid_usage",
                    "error": (
                        "Live crawl requires a registered --black-box project with target_url "
                        "(register via asta_project_add first)."
                    ),
                }
            from asta.adapters.playwright_crawler import BlackBoxCrawlConfig, crawl_black_box_target

            cfg_data = load_project_configuration(target_path) or {}
            api_cfg = cfg_data.get("api") or {}
            auth_cfg = cfg_data.get("auth") or {}
            host = (urlsplit(registered.target_url).hostname or "").lower()
            is_loopback = host in {"localhost", "127.0.0.1", "::1"}
            try:
                pages = crawl_black_box_target(
                    workspace_path=self.workspace_path,
                    project_id=registered.id,
                    config=BlackBoxCrawlConfig(
                        target_url=registered.target_url,
                        max_pages=max_pages,
                        max_depth=max_depth,
                        allow_private_targets=bool(
                            api_cfg.get("allow_private_targets", is_loopback)
                        ),
                        allow_loopback_targets=bool(
                            api_cfg.get("allow_loopback_targets", is_loopback)
                        ),
                        storage_state_ref=auth_cfg.get("storage_state_ref"),
                    ),
                )
            except Exception as exc:
                return {
                    "ok": False,
                    "status": "crawl_failed",
                    "error": f"Sandboxed Playwright crawl failed: {exc}",
                }
            payload["pages"] = [p.model_dump() for p in pages]
            from asta.adapters.playwright_crawler import crawl_failure_warning
            _crawl_warning = crawl_failure_warning(pages)
            if _crawl_warning:
                payload["crawl_warnings"] = [_crawl_warning]
        if include_context:
            from asta.adapters.playwright_crawler import load_page_contexts
            from asta.inspection import save_project_context

            stored_pages = (
                load_page_contexts(self.workspace_path, registered.id)
                if registered is not None
                else []
            )
            bundle = extract_project_context(
                str(target_path),
                project_id=registered.id if registered else None,
                pages=stored_pages,
            )
            if registered is not None:
                save_project_context(self.workspace_path, registered.id, bundle)
            payload["context_bundle"] = bundle.model_dump()
        return payload

    def plan(
        self,
        path_or_url: str,
        *,
        scope_types: list[str] | None = None,
        nl_request: str | None = None,
        confirm_nl_scope: bool = False,
        target_url: str | None = None,
        openapi_spec: str | None = None,
        changed_since: str | None = None,
        full_suite: bool = False,
        plan_name: str | None = None,
        risk_approval: str | None = None,
        sidecar: bool = False,
        start_cmd: str | None = None,
        health_url: str | None = None,
        sidecar_port: int = 8000,
        service_sidecars: list[str] | None = None,
        shard: str | None = None,
        import_specs: list[str] | None = None,
        include_drafts: str | None = None,
        propose_next: bool = False,
        from_run_id: str | None = None,
        no_ai: bool = False,
        model: str | None = None,
        browsers: list[str] | None = None,
        viewports: list[str] | None = None,
        themes: list[str] | None = None,
        responsive: bool | None = None,
        visual: bool | None = None,
        visual_threshold: float | None = None,
        techniques: list[str] | None = None,
        mutation_paths: list[str] | None = None,
        mutation_max_mutants: int = 200,
        mutation_timeout_seconds: int = 600,
        mutation_per_mutant_timeout_seconds: int = 60,
        requires_mocks: list[str] | None = None,
        mock_expect: list[str] | None = None,
        mock_runtime: str = "builtin",
        protocol_checks: list[str] | None = None,
        async_checks: list[str] | None = None,
        db_checks: list[str] | None = None,
        authz_checks: list[str] | None = None,
        load_checks: list[str] | None = None,
        dast_checks: list[str] | None = None,
        iac: bool = False,
        iac_checks: list[str] | None = None,
        mobile_checks: list[str] | None = None,
    ) -> dict[str, Any]:
        """Generate and persist a content-hashed test plan via DeterministicPlanner."""
        if from_run_id is not None and not propose_next:
            return {
                "ok": False,
                "status": "invalid_usage",
                "error": "from_run_id requires propose_next=True.",
            }
        project = Project.load(path_or_url, self.workspace_path)
        if project is None:
            return {
                "ok": False,
                "status": "not_found",
                "error": "Project not found. Register it first with 'asta project add'.",
            }
        if getattr(project, "status", "active") == "archived":
            return {
                "ok": False,
                "status": "blocked",
                "error": f"Project '{project.name}' is archived and read-only.",
            }

        try:
            config_data = load_project_configuration(Path(project.source_path)) or {}
        except ProjectConfigurationError as exc:
            return {"ok": False, "status": "invalid_config", "error": str(exc)}
        except ValueError as exc:
            return {"ok": False, "status": "invalid_usage", "error": str(exc)}

        llm_client, effective_ai, confirm_remote_cb = maybe_init_llm_client_with_consent(
            self.workspace_path,
            Path(project.source_path),
            ai_enabled=(False if no_ai else None),
            json_mode=True,
            purpose="AI plan enhancement",
            model_override=model,
        )

        try:
            if scope_types:
                project.scope.types = normalize_scope_types(scope_types)
            elif nl_request:
                proposal = propose_scope_from_nl(
                    nl_request,
                    llm_client=llm_client if effective_ai else None,
                    confirm_remote_cb=confirm_remote_cb,
                )
                proposed = list(proposal.get("proposed_types") or [])
                if not proposed:
                    return {
                        "ok": False,
                        "status": "clarification_required",
                        "proposal": proposal,
                    }
                if not confirm_nl_scope:
                    return {
                        "ok": False,
                        "status": "confirmation_required",
                        "error": "NL-proposed scope requires explicit human confirmation (confirm_nl_scope=true) or explicit scope_types.",
                        "proposal": proposal,
                        "cli_command": f'asta plan "{path_or_url}" --nl "{nl_request}"',
                    }
                project.scope.types = normalize_scope_types(proposed)
            elif not project.scope.types:
                cfg_types = (config_data.get("scope") or {}).get("types") or []
                if cfg_types:
                    project.scope.types = normalize_scope_types(cfg_types)
                else:
                    return {
                        "ok": False,
                        "status": "invalid_usage",
                        "error": "No test scope is selected; supply scope_types or confirmed nl_request.",
                    }

            if risk_approval is not None:
                norm_risk = risk_approval.strip().lower()
                if norm_risk not in {"low", "medium", "high", "critical"}:
                    raise ValueError(
                        f"Invalid risk_approval {risk_approval!r}. Choose from: low, medium, high, critical."
                    )
                project.scope.risk_approval = norm_risk
            elif (config_data.get("scope") or {}).get("risk_approval"):
                project.scope.risk_approval = config_data["scope"]["risk_approval"]
        except ValueError as exc:
            return {"ok": False, "status": "invalid_usage", "error": str(exc)}

        from asta.commands.plan import (
            ALLOWED_SERVICE_SIDECARS,
            _resolve_api_plan_inputs,
            _resolve_auth_plan_inputs,
        )

        resolved_service_sidecars: list[str] = []
        for raw in service_sidecars or ():
            for part in str(raw).split(","):
                name = part.strip().lower()
                if not name:
                    continue
                if name not in ALLOWED_SERVICE_SIDECARS:
                    return {
                        "ok": False,
                        "status": "invalid_usage",
                        "error": f"Unsupported service sidecar {name!r}. Choose from: {', '.join(ALLOWED_SERVICE_SIDECARS)}",
                    }
                if name not in resolved_service_sidecars:
                    resolved_service_sidecars.append(name)
        resolved_service_sidecars.sort()

        if sidecar or start_cmd:
            if not start_cmd:
                return {
                    "ok": False,
                    "status": "invalid_usage",
                    "error": "sidecar=True requires start_cmd.",
                }
            if sidecar_port < 1 or sidecar_port > 65535:
                return {
                    "ok": False,
                    "status": "invalid_usage",
                    "error": "sidecar_port must be between 1 and 65535.",
                }

        facts = inspect_project(str(Path(project.source_path).resolve()))
        eff_target = target_url or (
            project.target_url if getattr(project, "intake_mode", "local") == "black_box" else None
        )

        try:
            api_execution, api_facts = _resolve_api_plan_inputs(
                Path(project.source_path),
                config_data.get("api") or {},
                eff_target,
                openapi_spec,
                project_runs_dir=project.get_runs_dir(self.workspace_path),
                black_box_mode=(getattr(project, "intake_mode", "local") == "black_box"),
            )
        except Exception as exc:
            return {"ok": False, "status": "invalid_usage", "error": str(exc)}

        if sidecar or start_cmd:
            api_execution["sidecar"] = {
                "enabled": True,
                "start_cmd": start_cmd,
                "health_url": health_url or "/health",
                "port": int(sidecar_port),
            }
            if not api_execution.get("target_url"):
                origin = (
                    "http://sidecar"
                    if int(sidecar_port) == 80
                    else f"http://sidecar:{int(sidecar_port)}"
                )
                api_execution["target_url"] = f"{origin}/"
                api_execution["allowed_targets"] = [origin]
                api_execution["allowed_hosts"] = [origin]
                api_execution["allow_private_targets"] = True

        # Validate visual config before any side effects (spec import, AI advisory).
        from asta.planner_specs import resolve_visual_config

        try:
            visual_config = resolve_visual_config(
                config_data.get("visual"),
                browsers=browsers,
                viewports=viewports,
                themes=themes,
                responsive=responsive,
                visual=visual,
                visual_threshold=visual_threshold,
            )
        except ValueError as exc:
            return {"ok": False, "status": "invalid_usage", "error": str(exc)}

        from asta.adapters.playwright_crawler import (
            import_workspace_playwright_specs,
            prepare_black_box_plan_inputs,
        )

        if import_specs:
            try:
                import_workspace_playwright_specs(
                    self.workspace_path, project.id, [Path(p) for p in import_specs]
                )
            except (ValueError, OSError) as exc:
                return {"ok": False, "status": "invalid_usage", "error": str(exc)}

        bb_facts, bb_execution_cfg = prepare_black_box_plan_inputs(
            self.workspace_path, project, api_execution.get("target_url")
        )
        inspection_facts = list(facts.to_dict()["facts"]) + api_facts + bb_facts

        changed_mapping, changed_result = (None, None)
        if changed_since:
            from asta.inspection import inspect_git_diff, map_changed_files_to_tests

            try:
                changed_result = inspect_git_diff(Path(project.source_path), changed_since)
                changed_mapping = map_changed_files_to_tests(
                    Path(project.source_path), changed_result
                )
            except ValueError as exc:
                return {"ok": False, "status": "invalid_usage", "error": str(exc)}

        advisory_payload: dict[str, Any] | None = None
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
            stored_oracles = load_project_oracles(self.workspace_path, project.id)
            advisory = recommend_plan_with_ai(
                stacks=detected_stacks,
                oracles=stored_oracles.oracles if stored_oracles is not None else [],
                context_bundle=load_project_context(self.workspace_path, project.id),
                llm_client=llm_client,
                ai_enabled=True,
                confirm_remote_cb=confirm_remote_cb,
            )
            if advisory is not None:
                advisory_payload = advisory.model_dump()

        # M5b mutation + mocks plan options (same validation as CLI).
        mutation_manifest = None
        selected_techniques = [
            str(x).strip().lower() for x in (techniques or []) if str(x).strip()
        ]
        unknown_techniques = [
            t for t in selected_techniques
            if t not in {"mutation", "protocol", "async", "db_migration", "authz", "load", "dast", "iac", "mobile", "mobile_test"}
        ]
        if unknown_techniques:
            return {"ok": False, "status": "invalid_usage",
                    "error": "Valid plan techniques: mutation, protocol, async, db_migration, authz, load, dast, iac, mobile."}
        if protocol_checks and "protocol" not in selected_techniques:
            selected_techniques = [*selected_techniques, "protocol"]
        if async_checks and "async" not in selected_techniques:
            selected_techniques = [*selected_techniques, "async"]
        if "protocol" in selected_techniques and not protocol_checks:
            return {"ok": False, "status": "invalid_usage",
                    "error": "techniques=['protocol'] requires protocol_checks "
                             "(approved spec files inside the project)."}
        if "async" in selected_techniques and not async_checks:
            return {"ok": False, "status": "invalid_usage",
                    "error": "techniques=['async'] requires async_checks "
                             "(approved spec files inside the project)."}
        if "protocol" in selected_techniques and not (
                {"api", "integration", "system"} & set(project.scope.types)):
            return {"ok": False, "status": "invalid_usage",
                    "error": "Technique 'protocol' is valid for "
                             "api/integration/system only."}
        if "async" in selected_techniques and not (
                {"integration", "system"} & set(project.scope.types)):
            return {"ok": False, "status": "invalid_usage",
                    "error": "Technique 'async' is valid for "
                             "integration/system only."}
        protocol_manifest = None
        async_manifest = None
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
                        [load_protocol_spec_file(
                            Path(raw), source_root=Path(project.source_path))
                         for raw in protocol_checks], kind="protocol")
                if async_checks:
                    async_manifest = merge_spec_payloads(
                        [load_async_spec_file(
                            Path(raw), source_root=Path(project.source_path))
                         for raw in async_checks], kind="async")
                _sidecar_mode = bool(
                    (api_execution.get("sidecar") or {}).get("enabled"))
                validate_spec_targets(
                    protocol_manifest, kind="protocol",
                    allowed_targets=list(
                        api_execution.get("allowed_targets") or []),
                    sidecar_mode=_sidecar_mode)
                validate_spec_targets(
                    async_manifest, kind="async",
                    allowed_targets=list(
                        api_execution.get("allowed_targets") or []),
                    sidecar_mode=_sidecar_mode)
            except ValueError as exc:
                return {"ok": False, "status": "invalid_usage",
                        "error": str(exc)}

        m5d_manifest = None
        _m5d_inputs = {"db": db_checks, "authz": authz_checks, "load": load_checks,
                       "dast": dast_checks, "iac": iac_checks}
        _tech_kind = {"db_migration": "db", "authz": "authz", "load": "load",
                      "dast": "dast", "iac": "iac"}
        for tech, kind in _tech_kind.items():
            if _m5d_inputs[kind] and tech not in selected_techniques:
                selected_techniques = [*selected_techniques, tech]
            if tech in selected_techniques and not _m5d_inputs[kind] and not (kind == "iac" and iac):
                return {"ok": False, "status": "invalid_usage",
                        "error": f"techniques=['{tech}'] requires {kind}_checks spec files."}
        if any(_m5d_inputs.values()) or iac:
            from asta.m5d.models import load_m5d_spec_file, merge_m5d_payloads, validate_m5d_targets
            try:
                m5d_manifest = {}
                _sidecar = bool((api_execution.get("sidecar") or {}).get("enabled"))
                for kind, raws in _m5d_inputs.items():
                    if not raws:
                        continue
                    payload = merge_m5d_payloads(
                        [load_m5d_spec_file(Path(r), kind=kind,
                                            source_root=Path(project.source_path))
                         for r in raws], kind=kind)
                    if kind == "dast":
                        zap = [c for c in payload["checks"] if c.get("kind") == "zap"]
                        passive = [c for c in payload["checks"] if c.get("kind") != "zap"]
                        if passive:
                            m5d_manifest["dast"] = {**payload, "checks": passive}
                        if zap:
                            m5d_manifest["zap"] = {**payload, "kind": "zap", "checks": zap}
                    else:
                        m5d_manifest[kind] = payload
                if iac and "iac" not in m5d_manifest:
                    m5d_manifest["iac"] = {"kind": "iac", "enabled": True, "checks": [], "files": []}
                for kind, payload in m5d_manifest.items():
                    validate_m5d_targets(payload, kind=kind, sidecar_mode=_sidecar,
                                         target_url=api_execution.get("target_url"))
            except (ValueError, OSError) as exc:
                return {"ok": False, "status": "invalid_usage", "error": str(exc)}
        mobile_manifest = None
        if mobile_checks and not ({"mobile", "mobile_test"} & set(selected_techniques)):
            selected_techniques = [*selected_techniques, "mobile"]
        if {"mobile", "mobile_test"} & set(selected_techniques) and not mobile_checks:
            return {"ok": False, "status": "invalid_usage",
                    "error": "techniques=['mobile'] requires mobile_checks "
                             "(approved spec files inside the project)."}
        if mobile_checks:
            from asta.mobile.models import load_mobile_spec_file, merge_mobile_payloads
            try:
                mobile_manifest = merge_mobile_payloads(
                    [load_mobile_spec_file(Path(r), source_root=Path(project.source_path))
                     for r in mobile_checks])
            except (ValueError, OSError) as exc:
                return {"ok": False, "status": "invalid_usage", "error": str(exc)}
        if "mutation" in selected_techniques or mutation_paths:
            if "mutation" not in selected_techniques:
                return {"ok": False, "status": "invalid_usage",
                        "error": "mutation_paths requires techniques=['mutation']."}
            if not ({"unit", "integration"} & set(project.scope.types)):
                return {"ok": False, "status": "invalid_usage",
                        "error": "Technique 'mutation' is valid for unit/integration only."}
            from asta.mutation.models import MutationConfig

            try:
                mutation_manifest = MutationConfig(
                    enabled=True, techniques=["mutation"],
                    target_paths=list(mutation_paths or []),
                    max_mutants=mutation_max_mutants,
                    timeout_seconds=mutation_timeout_seconds,
                    per_mutant_timeout_seconds=mutation_per_mutant_timeout_seconds,
                ).model_dump()
            except ValueError as exc:
                return {"ok": False, "status": "invalid_usage", "error": str(exc)}
        mocks_manifest = None
        mock_services = sorted({
            str(s).strip().lower() for s in (requires_mocks or []) if str(s).strip()
        })
        if (mock_expect or mock_runtime == "wiremock") and not mock_services:
            return {"ok": False, "status": "invalid_usage",
                    "error": "mock_expect/mock_runtime require requires_mocks."}
        if mock_services:
            from asta.mocks.config import build_mock_plan_config, parse_expected_call
            from asta.mocks.models import dns_name_for_service
            from asta.mocks.storage import load_mocks

            try:
                mock_config = build_mock_plan_config(
                    load_mocks(self.workspace_path, project.id),
                    requires_mocks=mock_services, runtime=mock_runtime,
                    expected_calls=[
                        parse_expected_call(x, default_service=mock_services[0])
                        for x in (mock_expect or [])
                    ],
                    target_url=api_execution.get("target_url"),
                    allowed_targets=list(api_execution.get("allowed_targets") or []),
                )
            except ValueError as exc:
                return {"ok": False, "status": "invalid_usage", "error": str(exc)}
            mocks_manifest = mock_config.model_dump()
            if not api_execution.get("target_url"):
                origin = f"http://{dns_name_for_service(mock_services[0])}:8080"
                api_execution["target_url"] = f"{origin}/"
                api_execution["allowed_targets"] = [origin]
                api_execution["allowed_hosts"] = [origin]
                api_execution["allow_private_targets"] = True

        sec_cfg = config_data.get("security") or {}
        has_req_oracles = (
            registered_oracles := (
                self.workspace_path / ".asta" / "projects" / project.id / "context" / "oracles.json"
            )
        ).is_file()
        del registered_oracles
        auth_manifest = {
            "allowed_targets": list(api_execution.get("allowed_targets") or []),
            "api_assertions": list(api_execution.get("assertions") or []),
            "api_execution": api_execution,
            "black_box_execution": bb_execution_cfg,
            "service_sidecars": resolved_service_sidecars,
            "security_tools": sec_cfg.get("tools"),
            "security_fail_on_severity": sec_cfg.get("fail_on_severity", "high"),
            "auth_session": _resolve_auth_plan_inputs(
                config_data.get("auth") or {}, config_data.get("api") or {}
            ),
            "quality_gates": config_data.get("quality_gates") or {},
            "has_requirement_oracles": has_req_oracles,
            "playwright_shard": shard,
            **({"visual_config": visual_config} if visual_config is not None else {}),
            **(
                {"include_drafts": str(Path(include_drafts).resolve())}
                if include_drafts
                else {}
            ),
            **({"ai_advisory_used": True} if advisory_payload is not None else {}),
            **({"mutation": mutation_manifest} if mutation_manifest else {}),
            **({"mocks": mocks_manifest} if mocks_manifest else {}),
            **({"protocol": protocol_manifest}
               if protocol_manifest is not None else {}),
            **({"async_checks": async_manifest}
               if async_manifest is not None else {}),
            **({"m5d": m5d_manifest} if m5d_manifest is not None else {}),
            **({"mobile": mobile_manifest} if mobile_manifest is not None else {}),
        }

        existing_plans = project.list_plans(self.workspace_path)
        if plan_name is not None:
            from asta.models import validate_user_label

            try:
                norm_name = validate_user_label(
                    plan_name, kind="Plan name", disallow_digits_only=True
                )
            except ValueError as exc:
                return {"ok": False, "status": "invalid_usage", "error": str(exc)}
            if norm_name and any(
                (p.plan_name or "").lower() == norm_name.lower() for p in existing_plans
            ):
                return {
                    "ok": False,
                    "status": "duplicate_plan_name",
                    "error": f"Plan name '{norm_name}' already exists for project '{project.name}'.",
                }
            plan_name = norm_name

        prev = project.get_current_plan(self.workspace_path)
        rev = max((p.plan_revision for p in existing_plans), default=0) + 1
        proposed_recommendations: list[dict[str, Any]] = []
        follow_up_observations: dict[str, Any] | None = None
        try:
            if propose_next:
                plan, proposed_recommendations, follow_up_observations = (
                    observe_and_propose_next_plan(
                        workspace_path=self.workspace_path,
                        project=project,
                        inspection_facts=inspection_facts,
                        project_scope=project.scope,
                        authorization_manifest=auth_manifest,
                        plan_revision=rev,
                        previous_plan_hash=prev.content_hash if prev else None,
                        plan_name=plan_name,
                        from_run_id=from_run_id,
                        llm_client=llm_client if effective_ai else None,
                        ai_enabled=bool(effective_ai),
                        confirm_remote_cb=confirm_remote_cb,
                    )
                )
            else:
                plan = create_plan(
                    project,
                    inspection_facts,
                    project.scope,
                    auth_manifest,
                    plan_revision=rev,
                    previous_plan_hash=prev.content_hash if prev else None,
                    changed_mapping=changed_mapping,
                    changed_result=changed_result,
                    full_suite=full_suite,
                    plan_name=plan_name,
                )
        except ValueError as exc:
            err_lower = str(exc).lower()
            if propose_next and "not found" in err_lower:
                return {
                    "ok": False,
                    "status": "not_found",
                    "error_code": "run_not_found",
                    "error": str(exc),
                }
            if include_drafts or "draft" in err_lower:
                return {
                    "ok": False,
                    "status": "invalid_drafts",
                    "error_code": "draft_integrity_failed",
                    "error": str(exc),
                }
            return {
                "ok": False,
                "status": "invalid_usage",
                "error_code": "invalid_plan_input",
                "error": str(exc),
            }
        plan.save(self.workspace_path, project.id)
        project.selected_plan_revision = plan.plan_revision
        project.save(self.workspace_path)
        PersistenceManager(self.workspace_path).sync_project_record(project)

        self._audit().logger.log_event(
            event_type=AuditEventType.PLAN_REVISION_CREATED,
            severity=AuditSeverity.INFO,
            actor_type=AuditActorType.USER,
            actor_id="mcp-client",
            actor_source="mcp",
            entity_type="plan",
            entity_id=f"{project.id}:rev_{plan.plan_revision}",
            action="create_plan",
            reason="Plan created via MCP interface",
            metadata={"content_hash": plan.content_hash, "scope_types": list(plan.scope_types)},
        )
        return {
            "ok": True,
            "status": "ok",
            "project_id": project.id,
            "project_name": project.name,
            "plan_revision": plan.plan_revision,
            "plan_name": plan.plan_name,
            "content_hash": plan.content_hash,
            "scope_types": list(plan.scope_types),
            "ai_off": plan.ai_off,
            **(
                {
                    "draft_dir": plan.provenance.draft_dir,
                    "draft_bundle_sha256": plan.provenance.draft_bundle_sha256,
                }
                if getattr(plan.provenance, "draft_dir", None)
                else {}
            ),
            **({"ai_advisory": advisory_payload} if advisory_payload is not None else {}),
            "included_checks": [c.capability_id for c in plan.get_included_checks()],
            "excluded_checks": [c.capability_id for c in plan.get_excluded_checks()],
            "blocked_checks": [c.capability_id for c in plan.get_blocked_checks()],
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

    def list_plans(self, path_or_url: str) -> dict[str, Any]:
        """List saved plan revisions and approval statuses for a project."""
        from asta.commands.plan import summarize_project_plans

        project = Project.load(path_or_url, self.workspace_path)
        if project is None:
            return {
                "ok": False,
                "status": "not_found",
                "error": "Project not found. Register it first with 'asta project add'.",
            }
        rows = summarize_project_plans(project, self.workspace_path)
        return {
            "ok": True,
            "status": "ok",
            "project_id": project.id,
            "project_name": project.name,
            "count": len(rows),
            "plans": rows,
        }

    def select_plan(self, path_or_url: str, plan_selector: str) -> dict[str, Any]:
        """Switch active selected plan revision and project scope."""
        project = Project.load(path_or_url, self.workspace_path)
        if project is None:
            return {
                "ok": False,
                "status": "not_found",
                "error": "Project not found. Register it first with 'asta project add'.",
            }
        if getattr(project, "status", "active") == "archived":
            return {
                "ok": False,
                "status": "blocked",
                "error": f"Project '{project.name}' is archived and read-only.",
            }
        try:
            selected = project.select_plan(self.workspace_path, plan_selector)
        except ValueError as exc:
            return {"ok": False, "status": "not_found", "error": str(exc)}
        PersistenceManager(self.workspace_path).sync_project_record(project)
        return {
            "ok": True,
            "status": "selected",
            "project_id": project.id,
            "project_name": project.name,
            "plan_revision": selected.plan_revision,
            "plan_name": selected.plan_name,
            "content_hash": selected.content_hash,
            "scope_types": list(selected.scope_types),
        }

    def approve(
        self,
        path_or_url: str,
        plan_hash: str,
        *,
        confirm_human_approval: bool = False,
        exclude_checks: list[str] | None = None,
        approve_recommendations: list[str] | None = None,
        decline_recommendations: list[str] | None = None,
        plan_selector: str | None = None,
        include_drafts: str | None = None,
    ) -> dict[str, Any]:
        """Record an ApprovalBinding only when explicit human confirmation + exact plan_hash match."""
        project = Project.load(path_or_url, self.workspace_path)
        if project is None:
            return {
                "ok": False,
                "status": "not_found",
                "error": "Project not found. Register it first with 'asta project add'.",
            }
        plan = project.get_plan(self.workspace_path, plan_selector)
        if plan is None:
            return {
                "ok": False,
                "status": "not_found",
                "error": (
                    f"Plan '{plan_selector}' not found."
                    if plan_selector is not None
                    else "No saved plan found. Run asta_plan first."
                ),
            }
        if plan.content_hash != plan_hash:
            return {
                "ok": False,
                "status": "stale_plan",
                "error": (
                    f"Provided plan_hash '{plan_hash}' does not match current plan hash "
                    f"'{plan.content_hash}'. Re-inspect the latest plan before approving."
                ),
            }
        if not confirm_human_approval:
            return {
                "ok": False,
                "status": "confirmation_required",
                "error": (
                    "Approval requires explicit human confirmation (IF-MCP-001). "
                    "Pass confirm_human_approval=true after user confirmation or use CLI approval."
                ),
                "cli_command": f'asta approve "{path_or_url}"',
            }

        res = approve_command_impl(
            path=project.source_path,
            confirm_all=True,
            show_plan=False,
            workspace_path=self.workspace_path,
            exclude_checks=exclude_checks or [],
            approve_recommendations=approve_recommendations or [],
            decline_recommendations=decline_recommendations or [],
            non_interactive=True,
            quiet=True,
            plan_selector=plan_selector,
            include_drafts=include_drafts,
            actor_id="mcp-client",
            actor_source="mcp",
        )
        return dict(res)

    def run(
        self,
        path_or_url: str,
        *,
        types: list[str] | None = None,
        fail_fast: bool = False,
        timeout_override: int | None = None,
        plan_selector: str | None = None,
        run_name: str | None = None,
        keep_artifacts_on_fail: bool = False,
        ci_mode: bool = False,
        max_workers: int | None = None,
    ) -> dict[str, Any]:
        """Execute approved checks exclusively through WorkerRunner + DockerSandbox."""
        project = Project.load(path_or_url, self.workspace_path)
        if project is None:
            return {
                "ok": False,
                "status": "not_found",
                "error": "Project not found. Run 'asta project add' first.",
            }
        target_plan = project.get_plan(self.workspace_path, plan_selector)
        if plan_selector is not None and target_plan is None:
            return {
                "ok": False,
                "status": "not_found",
                "error": f"Plan '{plan_selector}' not found.",
            }
        fallback_scope = (
            list(target_plan.scope_types)
            if target_plan is not None
            else list(project.scope.types)
        )
        selected_types = normalize_scope_types(types) if types else fallback_scope
        if not selected_types:
            return {
                "ok": False,
                "status": "missing_scope",
                "error": "No test scope is selected for execution.",
            }
        runner = WorkerRunner(self.workspace_path)
        try:
            run_kwargs: dict[str, Any] = {
                "project": project,
                "selected_types": selected_types,
                "fail_fast": fail_fast,
                "timeout_override": timeout_override,
                "keep_artifacts_on_fail": keep_artifacts_on_fail,
            }
            if plan_selector is not None:
                run_kwargs["plan_selector"] = plan_selector
            if run_name is not None:
                run_kwargs["run_name"] = run_name
            if max_workers is not None:
                from asta.schema import MAX_WORKERS_LIMIT

                if (
                    isinstance(max_workers, bool)
                    or not isinstance(max_workers, int)
                    or max_workers < 1
                    or max_workers > MAX_WORKERS_LIMIT
                ):
                    return {
                        "ok": False,
                        "status": "invalid_usage",
                        "error_code": "invalid_max_workers",
                        "error": f"max_workers must be an integer between 1 and {MAX_WORKERS_LIMIT}.",
                    }
                run_kwargs["max_workers"] = max_workers
            summary = runner.execute_run(**run_kwargs)
        except PreflightError as exc:
            return {
                "ok": False,
                "status": "preflight_failed",
                "exit_code": exc.exit_code,
                "error": str(exc),
            }
        except BlockedExecutionError as exc:
            return {
                "ok": False,
                "status": "blocked",
                "exit_code": exc.exit_code,
                "run_id": exc.run_id,
                "error": str(exc),
            }
        result_payload = {"ok": summary.exit_code == 0, **summary.to_dict()}
        if ci_mode:
            from asta.commands.run import _generate_failure_bundle, _generate_pr_summary

            persistence = PersistenceManager(self.workspace_path)
            composer = ReportComposer(self.workspace_path)
            try:
                from asta.worker.result_parser import get_transient_run_canaries

                composer.generate(
                    summary=summary.to_dict(),
                    project=project.to_dict(),
                    report_format="all",
                    extra_canaries=get_transient_run_canaries(summary.run_id),
                )
                if summary.failed_count > 0 or summary.error_count > 0:
                    _generate_failure_bundle(persistence, summary, project, self.workspace_path)
                _generate_pr_summary(summary, self.workspace_path)
                result_payload["ci_mode"] = True
            except Exception as exc:
                result_payload["ci_mode"] = True
                result_payload["ci_artifacts_warning"] = str(exc)
        return result_payload

    def status(
        self,
        path_or_url: str | None = None,
        *,
        list_runs: bool = False,
        run_id: str | None = None,
    ) -> dict[str, Any]:
        """Return latest run/check status without starting any worker."""
        target_project = Project.load(path_or_url, self.workspace_path) if path_or_url else None
        if path_or_url and target_project is None:
            return {"ok": False, "status": "not_found", "error": "Project not found."}
        runs = Project.get_runs(self.workspace_path)
        if target_project is not None:
            runs = [r for r in runs if r.get("project_id") == target_project.id]

        # If run_id specified, return that specific run
        if run_id:
            for r in runs:
                if r.get("run_id") == run_id or r.get("run_name") == run_id:
                    return {
                        "ok": True,
                        "run_id": r.get("run_id"),
                        "run_name": r.get("run_name"),
                        "project_id": r.get("project_id"),
                        "project_name": r.get("project_name"),
                        "status": r.get("status"),
                        "verdict": r.get("verdict"),
                        "quality_disposition": r.get("quality_disposition"),
                        "plan_revision": r.get("plan_revision"),
                        "plan_name": r.get("plan_name"),
                        "checks_total": r.get("checks_total", 0),
                        "passed_count": r.get("passed_count", 0),
                        "failed_count": r.get("failed_count", 0),
                        "blocked_count": r.get("blocked_count", 0),
                    }
            return {"ok": False, "status": "not_found", "error": f"Run '{run_id}' not found."}

        if not runs:
            return {"ok": True, "status": "no_runs", "runs": []}

        if list_runs:
            return {
                "ok": True,
                "status": "ok",
                "runs": [
                    {
                        "run_id": r.get("run_id"),
                        "run_name": r.get("run_name"),
                        "project_id": r.get("project_id"),
                        "project_name": r.get("project_name"),
                        "status": r.get("status"),
                        "verdict": r.get("verdict"),
                        "quality_disposition": r.get("quality_disposition"),
                        "plan_revision": r.get("plan_revision"),
                        "plan_name": r.get("plan_name"),
                    }
                    for r in runs
                ],
            }

        latest = runs[-1]
        return {
            "ok": True,
            "run_id": latest.get("run_id"),
            "run_name": latest.get("run_name"),
            "project_id": latest.get("project_id"),
            "project_name": latest.get("project_name"),
            "status": latest.get("status"),
            "verdict": latest.get("verdict"),
            "quality_disposition": latest.get("quality_disposition"),
            "plan_revision": latest.get("plan_revision"),
            "plan_name": latest.get("plan_name"),
            "checks_total": latest.get("checks_total", 0),
            "passed_count": latest.get("passed_count", 0),
            "failed_count": latest.get("failed_count", 0),
            "blocked_count": latest.get("blocked_count", 0),
        }

    def cancel(self, path_or_url: str | None = None, *, run_id: str | None = None) -> dict[str, Any]:
        """Cancel the specified (or latest active) non-terminal run safely."""
        target_project = Project.load(path_or_url, self.workspace_path) if path_or_url else None
        if path_or_url and target_project is None:
            return {"ok": False, "status": "not_found", "error": "Project not found."}
        db_path = self.workspace_path / ".asta" / "asta.db"
        if not db_path.exists():
            return {"ok": False, "status": "not_found", "error": "No workspace run database found."}
        sm = RunStateMachine(db_path)
        terminal = {
            RunState.COMPLETED.value,
            RunState.FAILED.value,
            RunState.PARTIAL.value,
            RunState.BLOCKED.value,
            RunState.CANCELLED.value,
            RunState.NO_RESULT.value,
        }
        if run_id is not None:
            target_row = sm.engine.get_run_state(run_id)
            if target_row is None:
                return {"ok": False, "status": "not_found", "error": f"Run '{run_id}' not found."}
            if target_project is not None and target_row.get("project_id") != target_project.id:
                return {"ok": False, "status": "not_found", "error": f"Run '{run_id}' not found for project."}
            if target_row["state"] in terminal:
                return {
                    "ok": False,
                    "status": "already_terminal",
                    "error": f"Run '{run_id}' is already '{target_row['state']}'.",
                }
            target_run_id = run_id
        else:
            latest = sm.engine.get_latest_run(target_project.id if target_project else None)
            if not latest or latest["state"] in terminal:
                return {"ok": False, "status": "no_active_run", "error": "No active run to cancel."}
            target_run_id = latest["run_id"]

        import sqlite3
        from contextlib import closing

        from asta.sqlite_utils import connect_sqlite

        worker_pid = None
        with closing(connect_sqlite(db_path, row_factory=sqlite3.Row)) as conn:
            wrow = conn.execute(
                "SELECT pid FROM active_worker WHERE run_id = ?",
                (target_run_id,),
            ).fetchone()
            if wrow:
                worker_pid = wrow["pid"]

        ok, msg = sm.cancel_run(target_run_id, reason="Cancellation requested via MCP")
        if not ok:
            return {
                "ok": False,
                "status": "already_terminal",
                "run_id": target_run_id,
                "error": msg,
            }
        sm.snapshot(target_run_id)
        if worker_pid is not None:
            from asta.state_machine import _worker_process_is_alive

            if _worker_process_is_alive(int(worker_pid)):
                cleanup: dict[str, Any] = {"cleanup_ok": False, "cleanup_pending": True}
            else:
                cleanup = DockerSandbox.cleanup_by_run_id(target_run_id)
        else:
            cleanup = DockerSandbox.cleanup_by_run_id(target_run_id)
        self._audit().run_cancelled(target_run_id, "mcp-client", "mcp", "Cancelled via MCP interface")
        return {
            "ok": True,
            "status": "cancelled",
            "run_id": target_run_id,
            "message": msg,
            "cleanup": cleanup,
        }

    def report(
        self,
        path_or_url: str | None = None,
        *,
        run_id: str | None = None,
        report_format: str = "json",
        replay: bool = False,
        no_ai: bool = False,
        model: str | None = None,
    ) -> dict[str, Any]:
        """Generate reports deterministically from saved run evidence."""
        project_arg: Path | None = None
        if path_or_url is not None:
            proj = Project.load(path_or_url, self.workspace_path)
            if proj is None:
                return {"ok": False, "status": "not_found", "error": "Project not found."}
            project_arg = Path(proj.source_path)

        composer = ReportComposer(self.workspace_path)
        try:
            selected = composer.select_run(run_id=run_id, project_path=project_arg)
        except ReportError as exc:
            return {"ok": False, "status": "ambiguous", "error": str(exc)}
        if selected is None:
            return {"ok": False, "status": "not_found", "error": "No saved run found."}
        from asta.triage import build_triage_report

        summary, project = selected
        ai_diag_dict: dict[str, Any] | None = None
        ai_triage_dict: dict[str, Any] | None = None
        has_non_passing = any(
            (chk.get("status") if isinstance(chk, dict) else None)
            in {"Failed", "Flaky", "Blocked", "Error"}
            for chk in (summary.get("checks") or [])
        ) or any(
            int(summary.get(k, 0) or 0) > 0
            for k in ("failed_count", "flaky_count", "blocked_count", "error_count")
        )
        provisional = composer.build_report(
            summary,
            project,
            artifact_manager=PersistenceManager(self.workspace_path).artifact_manager,
        )
        det_triage = build_triage_report(provisional)
        final_triage = det_triage
        if not replay and not no_ai and has_non_passing:
            diag_project_path = (
                Path(project["source_path"])
                if project_arg is None and isinstance(project, dict) and project.get("source_path")
                else project_arg
            )
            llm_client, effective_ai, confirm_remote_cb = maybe_init_llm_client_with_consent(
                self.workspace_path,
                diag_project_path,
                ai_enabled=None,
                json_mode=True,
                purpose="AI failure diagnosis",
                model_override=model,
            )
            if effective_ai and llm_client is not None:
                from asta.ai.advisor import diagnose_report_with_ai

                diag = diagnose_report_with_ai(
                    provisional,
                    llm_client=llm_client,
                    ai_enabled=True,
                    confirm_remote_cb=confirm_remote_cb,
                )
                if diag is not None:
                    ai_diag_dict = diag.model_dump()
                if det_triage.clusters:
                    from asta.ai.triage import explain_triage_with_ai

                    final_triage = explain_triage_with_ai(
                        det_triage,
                        provisional,
                        llm_client=llm_client,
                        ai_enabled=True,
                        confirm_remote_cb=confirm_remote_cb,
                    )
                    ai_triage_dict = final_triage.model_dump()
        # G4: deterministic defect creation at report time (idempotent;
        # replay stays read-only), mirroring `asta report`, so API/MCP
        # generated reports link defect ids into per-case rows.
        if not replay and isinstance(summary.get("case_results"), dict):
            defect_project_id = summary.get("project_id") or (
                project.get("id") if isinstance(project, dict) else None)
            if defect_project_id:
                from asta.defects.service import sync_defects_from_report

                try:
                    sync_defects_from_report(
                        self.workspace_path, str(defect_project_id),
                        provisional, summary=summary)
                except ValueError as exc:
                    return {
                        "ok": False, "status": "defect_sync_failed",
                        "error": str(exc),
                    }
        try:
            generated = composer.generate(
                summary=summary,
                project=project,
                report_format=report_format,
                replay=replay,
                ai_diagnosis=ai_diag_dict,
                ai_triage=ai_triage_dict,
            )
            return {
                "ok": True,
                "status": "ok",
                "run_id": summary.get("run_id"),
                "run_name": summary.get("run_name"),
                **({"ai_diagnosis": ai_diag_dict} if ai_diag_dict is not None else {}),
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
                "reports": [
                    {
                        "format": getattr(r, "format", None) or getattr(r, "artifact_type", None),
                        "path": str(getattr(r, "path", "")),
                        "sha256": getattr(r, "sha256", None),
                        "artifact_id": getattr(r, "artifact_id", None),
                    }
                    for r in generated
                ],
            }
        except ReportError as exc:
            return {"ok": False, "status": "report_error", "error": str(exc)}

    def diff(
        self,
        run_a: str,
        run_b: str,
        *,
        path_or_url: str | None = None,
    ) -> dict[str, Any]:
        """Compare two saved runs deterministically."""
        from asta.commands.diff import _diff_runs, _load_run, _load_run_with_project

        composer = ReportComposer(self.workspace_path)
        project_arg: Path | None = None
        if path_or_url is not None:
            proj = Project.load(path_or_url, self.workspace_path)
            if proj is None:
                return {"ok": False, "status": "not_found", "error": "Project not found."}
            project_arg = Path(proj.source_path)

        try:
            data_a = _load_run(composer, run_a, project_arg)
            if data_a is None and path_or_url is None:
                data_a, _ = _load_run_with_project(composer, run_a)
            data_b = _load_run(composer, run_b, project_arg)
            if data_b is None and path_or_url is None:
                data_b, _ = _load_run_with_project(composer, run_b)
        except ReportError as exc:
            return {"ok": False, "status": "ambiguous", "error": str(exc)}
        if data_a is None or data_b is None:
            return {"ok": False, "status": "not_found", "error": "One or both run IDs were not found."}
        return {"ok": True, "status": "ok", **_diff_runs(data_a, data_b)}


    def understand(
        self,
        path_or_url: str,
        *,
        spec_files: list[str] | None = None,
        rebuild: bool = False,
        no_ai: bool = False,
        model: str | None = None,
    ) -> dict[str, Any]:
        """Index a registered project and extract evidence-cited use cases (G1)."""
        from asta.understand.service import understand_project

        project = Project.load(path_or_url, self.workspace_path)
        if project is None:
            return {"ok": False, "status": "not_found", "error": "Project not found. Run project add first."}
        if project.status == "archived":
            return {"ok": False, "status": "blocked", "error": "Project is archived and read-only."}
        llm_client, effective_ai, confirm_cb = maybe_init_llm_client_with_consent(
            self.workspace_path,
            Path(project.source_path),
            ai_enabled=(False if no_ai else None),
            json_mode=True,
            purpose="AI use-case enrichment",
            model_override=model,
        )
        try:
            index, bundle = understand_project(
                self.workspace_path,
                project,
                spec_files=[Path(p) for p in (spec_files or [])],
                rebuild=rebuild,
                llm_client=llm_client if effective_ai else None,
                confirm_remote_cb=confirm_cb,
            )
        except Exception as exc:
            return {"ok": False, "status": "understand_failed", "error": str(exc)}
        return {
            "ok": True,
            "status": "ok",
            "project_id": project.id,
            "project_name": project.name,
            "index": {"index_hash": index.index_hash, **index.stats.model_dump()},
            **bundle.to_dict(),
        }

    def list_use_cases(self, path_or_url: str) -> dict[str, Any]:
        """List extracted use cases for a registered project (G1)."""
        from asta.understand.storage import load_use_cases

        project = Project.load(path_or_url, self.workspace_path)
        if project is None:
            return {"ok": False, "status": "not_found", "error": "Project not found."}
        bundle = load_use_cases(self.workspace_path, project.id)
        if bundle is None:
            return {
                "ok": True, "status": "ok", "project_id": project.id,
                "project_name": project.name, "count": 0, "use_cases": [],
                "notice": "No use cases yet. Run understand first.",
            }
        return {"ok": True, "status": "ok", "project_name": project.name, **bundle.to_dict()}

    def list_cases(self, path_or_url: str) -> dict[str, Any]:
        """List structured test cases for a registered project (G2)."""
        from asta.cases.storage import load_cases

        project = Project.load(path_or_url, self.workspace_path)
        if project is None:
            return {"ok": False, "status": "not_found", "error": "Project not found."}
        bundle = load_cases(self.workspace_path, project.id)
        if bundle is None:
            return {
                "ok": True, "status": "ok", "project_id": project.id,
                "project_name": project.name, "count": 0, "cases": [],
                "notice": "No test cases yet. Generate from approved use cases first.",
            }
        return {"ok": True, "status": "ok", "project_name": project.name, **bundle.to_dict()}

    def generate_cases(
        self,
        path_or_url: str,
        *,
        types: list[str] | None = None,
        level: str | None = None,
        techniques: list[str] | None = None,
    ) -> dict[str, Any]:
        """Generate deterministic test cases from approved use cases (G2).

        Deterministic only: AI enrichment consent is a CLI interaction
        (`asta cases`); manual cases are never fake-automated.
        """
        from asta.cases.models import Selection
        from asta.cases.selection import parse_csv
        from asta.cases.service import generate_case_bundle

        project = Project.load(path_or_url, self.workspace_path)
        if project is None:
            return {"ok": False, "status": "not_found", "error": "Project not found. Run project add first."}
        if project.status == "archived":
            return {"ok": False, "status": "blocked", "error": "Project is archived and read-only."}
        selection = None
        if types or techniques or level:
            selection = Selection(
                types=parse_csv(types or []), level=level,
                techniques=parse_csv(techniques or []),
            )
            if selection.types and not selection.techniques:
                selection.techniques = ["use_case_scenario"]
            if selection.techniques and not selection.types:
                selection.types = ["system"]
        try:
            bundle = generate_case_bundle(
                self.workspace_path, project, selection=selection
            )
        except ValueError as exc:
            return {"ok": False, "status": "invalid_usage", "error": str(exc)}
        return {"ok": True, "status": "ok", "project_name": project.name, **bundle.to_dict()}


    def list_generated(self, path_or_url: str) -> dict[str, Any]:
        """List generated tests awaiting review for a registered project (G3).

        Read-only: refreshes staleness against current cases, never
        regenerates, never writes into the target repo.
        """
        from asta.codegen.service import bundle_diff, load_review_bundle
        from asta.codegen.storage import load_codegen

        project = Project.load(path_or_url, self.workspace_path)
        if project is None:
            return {"ok": False, "status": "not_found", "error": "Project not found."}
        if load_codegen(self.workspace_path, project.id) is None:
            return {
                "ok": True, "status": "ok", "project_id": project.id,
                "project_name": project.name, "count": 0, "tests": [],
                "declined": [], "diff": "",
                "notice": "No generated tests yet. Approve test cases first, "
                          "then generate code from them.",
            }
        bundle = load_review_bundle(self.workspace_path, project.id)
        diff, _files, label = bundle_diff(bundle, Path(project.source_path))
        return {
            "ok": True, "status": "ok", "project_name": project.name,
            **bundle.to_dict(), "diff": diff, "diff_label": label,
        }

    def generate_code(self, path_or_url: str) -> dict[str, Any]:
        """Generate deterministic test code from approved cases (G3).

        Deterministic only: AI generation consent is a CLI interaction
        (`asta codegen --ai`). Generation writes only under `.asta/`;
        applying generated tests into the target repo is never done via
        MCP — it requires explicit human approval in the CLI
        (`asta codegen --apply`) or the Web UI Generated Tests page.
        """
        from asta.codegen.service import generate_codegen_bundle

        project = Project.load(path_or_url, self.workspace_path)
        if project is None:
            return {"ok": False, "status": "not_found", "error": "Project not found. Run project add first."}
        if project.status == "archived":
            return {"ok": False, "status": "blocked", "error": "Project is archived and read-only."}
        try:
            bundle = generate_codegen_bundle(self.workspace_path, project)
        except ValueError as exc:
            return {"ok": False, "status": "invalid_usage", "error": str(exc)}
        return {"ok": True, "status": "ok", "project_name": project.name, **bundle.to_dict()}

    def list_defects(
        self, path_or_url: str, *, status: str | None = None
    ) -> dict[str, Any]:
        """List case-linked defect reports for a project (G4). Read-only.

        Stored defects only: this never creates, closes, or re-severities
        a defect. Defects are created deterministically when a report is
        generated, `asta defects`/the Web UI syncs the latest run, or a
        retest runs; closing/confirming severity stays a user action in
        the CLI/Web UI, and retest stays CLI-only.
        """
        from asta.defects.models import DEFECT_STATUSES
        from asta.defects.service import list_defects as _list_defects
        from asta.defects.service import render_defect_markdown

        if status is not None and status not in DEFECT_STATUSES:
            return {
                "ok": False, "status": "invalid_usage",
                "error": f"status must be one of {', '.join(DEFECT_STATUSES)}.",
            }
        project = Project.load(path_or_url, self.workspace_path)
        if project is None:
            return {"ok": False, "status": "not_found", "error": "Project not found."}
        defects = _list_defects(self.workspace_path, project.id, status=status)
        return {
            "ok": True, "status": "ok",
            "project_id": project.id, "project_name": project.name,
            "count": len(defects),
            "defects": [
                {**d.to_dict(), "markdown": render_defect_markdown(d)}
                for d in defects
            ],
            "notice": (
                None if defects else
                "No defects recorded yet. Generate a report or run "
                "`asta defects` to sync defects from the latest run; "
                "this tool is read-only and never creates defects."),
        }

    def mutation_results(
        self, path_or_url: str, *, run_id: str | None = None
    ) -> dict[str, Any]:
        """Mutation results/survivors for a project or run (M5b). Read-only.

        Never runs mutation; score is 'not measured' until a real
        mutation run produced killed/survived mutants.
        """
        from asta.api.routers.mocks import mutation_payload

        project = Project.load(path_or_url, self.workspace_path)
        if project is None:
            return {"ok": False, "status": "not_found", "error": "Project not found."}
        return {"ok": True, "status": "ok",
                **mutation_payload(self.workspace_path, project, run_id=run_id)}

    def protocol_results(
        self, path_or_url: str, *, run_id: str | None = None
    ) -> dict[str, Any]:
        """Protocol results for a project or run (M5c). Read-only.

        Never executes checks or approves specs via MCP.
        """
        from asta.api.routers.protocols import discovery_payload, protocol_payload

        project = Project.load(path_or_url, self.workspace_path)
        if project is None:
            return {"ok": False, "status": "not_found", "error": "Project not found."}
        return {"ok": True, "status": "ok",
                **protocol_payload(self.workspace_path, project, run_id=run_id),
                "discovery": discovery_payload(self.workspace_path, project)}

    def async_results(
        self, path_or_url: str, *, run_id: str | None = None
    ) -> dict[str, Any]:
        """Async results for a project or run (M5c). Read-only.

        Never executes checks or approves specs via MCP.
        """
        from asta.api.routers.protocols import async_payload, discovery_payload

        project = Project.load(path_or_url, self.workspace_path)
        if project is None:
            return {"ok": False, "status": "not_found", "error": "Project not found."}
        return {"ok": True, "status": "ok",
                **async_payload(self.workspace_path, project, run_id=run_id),
                "discovery": discovery_payload(self.workspace_path, project)}


    def m5d_results(self, path_or_url: str, *, run_id: str | None = None,
                    kind: str | None = None) -> dict[str, Any]:
        """DB/AuthZ/load/DAST/IaC results (M5d). Read-only.

        Never executes load/active scans or approves specs via MCP.
        """
        from asta.api.routers.protocols import discovery_payload, m5d_payload

        project = Project.load(path_or_url, self.workspace_path)
        if project is None:
            return {"ok": False, "status": "not_found", "error": "Project not found."}
        return {"ok": True, "status": "ok",
                **m5d_payload(self.workspace_path, project, run_id=run_id, kind=kind),
                "discovery": discovery_payload(self.workspace_path, project)}

    def mobile_results(self, path_or_url: str, *, run_id: str | None = None,
                       ) -> dict[str, Any]:
        """Mobile (Android/iOS) results (M6a). Read-only.

        Never executes emulator flows or approves specs via MCP.
        """
        from asta.api.routers.protocols import discovery_payload, mobile_payload

        project = Project.load(path_or_url, self.workspace_path)
        if project is None:
            return {"ok": False, "status": "not_found", "error": "Project not found."}
        return {"ok": True, "status": "ok",
                **mobile_payload(self.workspace_path, project, run_id=run_id),
                "discovery": discovery_payload(self.workspace_path, project)}

    def list_mocks(self, path_or_url: str) -> dict[str, Any]:
        """List mock stubs for a project (M5b). Read-only.

        Never generates/approves stubs via MCP; approval stays a user
        action in the CLI (`asta mocks`) or Web UI Mocks page.
        """
        from asta.mocks.storage import load_mocks

        project = Project.load(path_or_url, self.workspace_path)
        if project is None:
            return {"ok": False, "status": "not_found", "error": "Project not found."}
        bundle = load_mocks(self.workspace_path, project.id)
        if bundle is None:
            return {"ok": True, "status": "ok", "project_id": project.id,
                    "project_name": project.name, "count": 0,
                    "approved_count": 0, "services": [], "stubs": [],
                    "notice": "No mock stubs yet. Generate/approve via "
                              "`asta mocks` CLI or the Web UI."}
        return {"ok": True, "status": "ok",
                "project_name": project.name, **bundle.to_dict()}

    def case_report(
        self, path_or_url: str, *, run_id: str | None = None
    ) -> dict[str, Any]:
        """Per-test-case report rows for a run (G4). Read-only.

        Latest run by default. Every approved case appears with
        expected vs actual, verdict, weak/inferred flags, reasons for
        pending/manual/not_executed cases, and the linked defect id
        when one is stored. Nothing is created or changed.
        """
        from asta.defects.service import case_report_payload

        project = Project.load(path_or_url, self.workspace_path)
        if project is None:
            return {"ok": False, "status": "not_found", "error": "Project not found."}
        try:
            payload = case_report_payload(
                self.workspace_path, project_id=project.id,
                project_name=project.name,
                source_path=str(project.source_path), run_id=run_id)
        except ReportError as exc:
            return {"ok": False, "status": "ambiguous", "error": str(exc)}
        if payload is None:
            return {
                "ok": False, "status": "not_found",
                "error": "No saved run found for this project.",
            }
        return {"ok": True, "status": "ok", **payload}

def create_mcp_server(workspace_path: Path | None = None) -> MCPServer:
    """Construct an official MCP v2 server exposing shared ASTA operations."""
    service = AstaMCPService(workspace_path=workspace_path)
    mcp = MCPServer(
        "asta",
        instructions="ASTA local-first deterministic software testing platform (IF-MCP-001).",
    )

    @mcp.tool()
    def asta_inspect(
        path_or_url: str,
        spec_files: list[str] | None = None,
        include_context: bool = False,
        crawl: bool = False,
        max_pages: int = 15,
        max_depth: int = 2,
        no_ai: bool = False,
        model: str | None = None,
    ) -> dict[str, Any]:
        """Inspect a local repository or registered black-box URL cleanly without executing target code."""
        return service.inspect(
            path_or_url,
            spec_files=spec_files,
            include_context=include_context,
            crawl=crawl,
            max_pages=max_pages,
            max_depth=max_depth,
            no_ai=no_ai,
            model=model,
        )

    @mcp.tool()
    def asta_plan(
        path_or_url: str,
        scope_types: list[str] | None = None,
        nl_request: str | None = None,
        confirm_nl_scope: bool = False,
        target_url: str | None = None,
        openapi_spec: str | None = None,
        changed_since: str | None = None,
        full_suite: bool = False,
        plan_name: str | None = None,
        risk_approval: str | None = None,
        sidecar: bool = False,
        start_cmd: str | None = None,
        health_url: str | None = None,
        sidecar_port: int = 8000,
        service_sidecars: list[str] | None = None,
        shard: str | None = None,
        import_specs: list[str] | None = None,
        include_drafts: str | None = None,
        propose_next: bool = False,
        from_run_id: str | None = None,
        no_ai: bool = False,
        model: str | None = None,
        browsers: list[str] | None = None,
        viewports: list[str] | None = None,
        themes: list[str] | None = None,
        responsive: bool | None = None,
        visual: bool | None = None,
        visual_threshold: float | None = None,
        techniques: list[str] | None = None,
        mutation_paths: list[str] | None = None,
        mutation_max_mutants: int = 200,
        mutation_timeout_seconds: int = 600,
        mutation_per_mutant_timeout_seconds: int = 60,
        requires_mocks: list[str] | None = None,
        mock_expect: list[str] | None = None,
        mock_runtime: str = "builtin",
        protocol_checks: list[str] | None = None,
        async_checks: list[str] | None = None,
        db_checks: list[str] | None = None,
        authz_checks: list[str] | None = None,
        load_checks: list[str] | None = None,
        dast_checks: list[str] | None = None,
        iac: bool = False,
        iac_checks: list[str] | None = None,
        mobile_checks: list[str] | None = None,
    ) -> dict[str, Any]:
        """Create and persist a deterministic content-hashed test plan."""
        return service.plan(
            path_or_url,
            scope_types=scope_types,
            nl_request=nl_request,
            confirm_nl_scope=confirm_nl_scope,
            target_url=target_url,
            openapi_spec=openapi_spec,
            changed_since=changed_since,
            full_suite=full_suite,
            plan_name=plan_name,
            risk_approval=risk_approval,
            sidecar=sidecar,
            start_cmd=start_cmd,
            health_url=health_url,
            sidecar_port=sidecar_port,
            service_sidecars=service_sidecars,
            shard=shard,
            import_specs=import_specs,
            include_drafts=include_drafts,
            propose_next=propose_next,
            from_run_id=from_run_id,
            no_ai=no_ai,
            model=model,
            browsers=browsers,
            viewports=viewports,
            themes=themes,
            responsive=responsive,
            visual=visual,
            visual_threshold=visual_threshold,
            techniques=techniques,
            mutation_paths=mutation_paths,
            mutation_max_mutants=mutation_max_mutants,
            mutation_timeout_seconds=mutation_timeout_seconds,
            mutation_per_mutant_timeout_seconds=(
                mutation_per_mutant_timeout_seconds),
            requires_mocks=requires_mocks,
            mock_expect=mock_expect,
            mock_runtime=mock_runtime,
            protocol_checks=protocol_checks,
            async_checks=async_checks,
            db_checks=db_checks, authz_checks=authz_checks,
            load_checks=load_checks, dast_checks=dast_checks,
            iac=iac, iac_checks=iac_checks, mobile_checks=mobile_checks,
        )

    @mcp.tool()
    def asta_list_plans(path_or_url: str) -> dict[str, Any]:
        """List saved plan revisions and approval status for a project."""
        return service.list_plans(path_or_url)

    @mcp.tool()
    def asta_select_plan(path_or_url: str, plan_selector: str) -> dict[str, Any]:
        """Switch active selected plan revision or plan name for a project."""
        return service.select_plan(path_or_url, plan_selector)

    @mcp.tool()
    def asta_approve(
        path_or_url: str,
        plan_hash: str,
        confirm_human_approval: bool = False,
        exclude_checks: list[str] | None = None,
        approve_recommendations: list[str] | None = None,
        decline_recommendations: list[str] | None = None,
        plan_selector: str | None = None,
        include_drafts: str | None = None,
    ) -> dict[str, Any]:
        """Approve a specific plan_hash; refuses silently bypassing human confirmation."""
        return service.approve(
            path_or_url,
            plan_hash,
            confirm_human_approval=confirm_human_approval,
            exclude_checks=exclude_checks,
            approve_recommendations=approve_recommendations,
            decline_recommendations=decline_recommendations,
            plan_selector=plan_selector,
            include_drafts=include_drafts,
        )

    @mcp.tool()
    def asta_run(
        path_or_url: str,
        types: list[str] | None = None,
        fail_fast: bool = False,
        timeout_override: int | None = None,
        plan_selector: str | None = None,
        run_name: str | None = None,
        keep_artifacts_on_fail: bool = False,
        ci_mode: bool = False,
        max_workers: int | None = None,
    ) -> dict[str, Any]:
        """Execute approved checks exclusively inside isolated DockerSandbox containers."""
        return service.run(
            path_or_url,
            types=types,
            fail_fast=fail_fast,
            timeout_override=timeout_override,
            plan_selector=plan_selector,
            run_name=run_name,
            keep_artifacts_on_fail=keep_artifacts_on_fail,
            ci_mode=ci_mode,
            max_workers=max_workers,
        )

    @mcp.tool()
    def asta_status(
        path_or_url: str | None = None,
        list_runs: bool = False,
        run_id: str | None = None,
    ) -> dict[str, Any]:
        """Get persisted run status (or list runs) for the workspace or project."""
        return service.status(path_or_url, list_runs=list_runs, run_id=run_id)

    @mcp.tool()
    def asta_cancel(path_or_url: str | None = None) -> dict[str, Any]:
        """Cancel an active test run and trigger Docker sandbox cleanup."""
        return service.cancel(path_or_url)

    @mcp.tool()
    def asta_report(
        path_or_url: str | None = None,
        run_id: str | None = None,
        report_format: str = "json",
        replay: bool = False,
        no_ai: bool = False,
        model: str | None = None,
    ) -> dict[str, Any]:
        """Generate reports deterministically from saved run evidence."""
        return service.report(
            path_or_url,
            run_id=run_id,
            report_format=report_format,
            replay=replay,
            no_ai=no_ai,
            model=model,
        )

    @mcp.tool()
    def asta_diff(
        run_a: str,
        run_b: str,
        path_or_url: str | None = None,
    ) -> dict[str, Any]:
        """Compare two persisted ASTA runs deterministically."""
        return service.diff(run_a, run_b, path_or_url=path_or_url)

    @mcp.tool()
    def asta_project_add(
        path_or_url: str,
        scope_types: list[str] | None = None,
        risk_approval: str | None = None,
        confirm_ownership: bool = False,
        black_box: bool = False,
        storage_state_ref: str | None = None,
    ) -> dict[str, Any]:
        """Register a local project folder or black-box URL."""
        from asta.models import (
            ConfirmationRequiredError,
            UnsupportedIntakeError,
            project_add_command,
        )
        try:
            project = project_add_command(
                path_or_url,
                scope_types=scope_types or [],
                risk_approval=risk_approval or "high",
                confirm_ownership=confirm_ownership,
                black_box=black_box,
                workspace_path=service.workspace_path,
                storage_state_ref=storage_state_ref,
            )
            return {
                "ok": True,
                "status": "ok",
                "project_id": project.id,
                "project_name": project.name,
                "source_path": project.source_path,
                "intake_mode": project.intake_mode,
                "target_url": project.target_url,
            }
        except ConfirmationRequiredError as exc:
            return {"ok": False, "status": "confirmation_required", "error": str(exc)}
        except UnsupportedIntakeError as exc:
            return {"ok": False, "status": "unsupported_intake", "error": str(exc)}
        except ValueError as exc:
            return {"ok": False, "status": "invalid_usage", "error": str(exc)}

    @mcp.tool()
    def asta_project_list() -> dict[str, Any]:
        """List all registered projects."""
        from asta.models import Project
        projects = Project.list_all(service.workspace_path)
        return {
            "ok": True,
            "projects": [
                {
                    "id": p.id,
                    "name": p.name,
                    "source_path": p.source_path,
                    "status": p.status,
                    "intake_mode": p.intake_mode,
                    "target_url": p.target_url,
                }
                for p in projects
            ],
        }

    @mcp.tool()
    def asta_project_update(
        path_or_url: str,
        scope_types: list[str] | None = None,
        risk_approval: str | None = None,
        status: str | None = None,
        storage_state_ref: str | None = None,
    ) -> dict[str, Any]:
        """Update project configuration."""
        project = Project.load(path_or_url, service.workspace_path)
        if project is None:
            return {"ok": False, "status": "not_found", "error": "Project not found."}
        reactivating = status is not None and status.strip().lower() == "active"
        if getattr(project, "status", "active") == "archived" and not reactivating:
            return {
                "ok": False,
                "status": "blocked",
                "error_code": "project_archived",
                "error": f"Project '{project.name}' is archived and read-only; pass status='active' to reactivate.",
            }
        material_change = False
        if status is not None:
            norm_status = status.strip().lower()
            if norm_status not in {"active", "archived"}:
                return {
                    "ok": False,
                    "status": "invalid_usage",
                    "error": f"Invalid status {status!r}. Choose from: active, archived.",
                }
            project.status = norm_status
            if norm_status == "active":
                project.archived_at = None
            elif not getattr(project, "archived_at", None):
                project.archived_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        if scope_types is not None:
            from asta.scope import normalize_scope_types

            try:
                new_types = normalize_scope_types(scope_types)
            except ValueError as exc:
                return {"ok": False, "status": "invalid_usage", "error": str(exc)}
            if new_types != project.scope.types:
                material_change = True
            project.scope.types = new_types
        if risk_approval is not None:
            norm_risk = risk_approval.strip().lower()
            if norm_risk not in {"low", "medium", "high", "critical"}:
                return {
                    "ok": False,
                    "status": "invalid_usage",
                    "error": f"Invalid risk_approval {risk_approval!r}. Choose from: low, medium, high, critical.",
                }
            if norm_risk != project.scope.risk_approval:
                material_change = True
            project.scope.risk_approval = norm_risk
        if storage_state_ref is not None:
            from asta.models import save_project_storage_state_ref

            try:
                save_project_storage_state_ref(project, storage_state_ref)
                material_change = True
            except ValueError as exc:
                return {"ok": False, "status": "invalid_usage", "error": str(exc)}
        project.updated_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        project.save(service.workspace_path)
        PersistenceManager(service.workspace_path).sync_project_record(project)
        if material_change:
            from asta.capability import CapabilityRegistry
            from asta.recommendation import RecommendationReviewWorkflow

            wf = RecommendationReviewWorkflow(CapabilityRegistry(), service.workspace_path)
            for b in wf.binding_manager.bindings.values():
                if b.project_name == project.name and b.valid:
                    wf.binding_manager.invalidate_binding(
                        b.binding_id, "Project scope/risk/auth updated via MCP"
                    )
            wf._save_to_workspace()
        service._audit().logger.log_event(
            event_type=AuditEventType.PROJECT_UPDATED,
            severity=AuditSeverity.INFO,
            actor_type=AuditActorType.USER,
            actor_id="mcp-client",
            actor_source="mcp",
            entity_type="project",
            entity_id=project.id,
            action="update_project",
            reason="Project configuration updated via MCP",
            metadata={"material_change": material_change, "status": project.status},
        )
        return {
            "ok": True,
            "status": "ok",
            "project_id": project.id,
            "project_name": project.name,
            "project_status": project.status,
        }

    @mcp.tool()
    def asta_project_archive(
        path_or_url: str,
    ) -> dict[str, Any]:
        """Archive a project."""
        project = Project.load(path_or_url, service.workspace_path)
        if project is None:
            return {"ok": False, "status": "not_found", "error": "Project not found."}
        db_path = service.workspace_path / ".asta" / "asta.db"
        if db_path.exists():
            pm = PersistenceManager(service.workspace_path)
            if pm.has_active_run_for_project(project.id):
                return {
                    "ok": False,
                    "status": "blocked",
                    "error": "Cannot archive project while an active run is in progress.",
                }
        project.status = "archived"
        project.archived_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        project.updated_at = project.archived_at
        project.save(service.workspace_path)
        PersistenceManager(service.workspace_path).sync_project_record(project)
        service._audit().logger.log_event(
            event_type=AuditEventType.PROJECT_ARCHIVED,
            severity=AuditSeverity.INFO,
            actor_type=AuditActorType.USER,
            actor_id="mcp-client",
            actor_source="mcp",
            entity_type="project",
            entity_id=project.id,
            action="archive_project",
            reason="Project archived via MCP",
        )
        return {"ok": True, "status": "ok", "project_id": project.id, "project_name": project.name}

    @mcp.tool()
    def asta_project_delete(
        path_or_url: str,
        confirm_delete: bool = False,
    ) -> dict[str, Any]:
        """Delete all ASTA-owned project state, runs, reports, and bindings without modifying target source."""
        project = Project.load(path_or_url, service.workspace_path)
        if project is None:
            return {"ok": False, "status": "not_found", "error": "Project not found."}
        if not confirm_delete:
            return {
                "ok": False,
                "status": "confirmation_required",
                "error": (
                    "Deleting ASTA project state is destructive. Pass confirm_delete=true after explicit confirmation."
                ),
                "project_id": project.id,
                "project_name": project.name,
            }
        from asta.commands.project_lifecycle import delete_project_state

        try:
            deleted = delete_project_state(
                project,
                service.workspace_path,
                actor_id="mcp-client",
                actor_source="mcp",
            )
        except RuntimeError as exc:
            return {"ok": False, "status": "blocked", "error": str(exc)}
        return {"ok": True, "status": "deleted", **deleted}

    @mcp.tool()
    def asta_init(
        path: str = ".",
        output_format: str = "toml",
        output_path: str | None = None,
    ) -> dict[str, Any]:
        """Generate schema-v1 configuration from project inspection without touching stray files."""
        import json as _json
        import tomllib

        import jsonschema
        import yaml

        from asta.commands.test import _build_config_from_inspection, _render_asta_toml
        from asta.schema import ASTA_TOML_SCHEMA

        target_path = Path(path).resolve()
        if not target_path.exists() or not target_path.is_dir():
            return {
                "ok": False,
                "status": "not_found",
                "error": f"Path does not exist or is not a directory: {path}",
            }

        fmt = output_format.strip().lower()
        if fmt not in {"toml", "json", "yaml"}:
            return {
                "ok": False,
                "status": "invalid_usage",
                "error": f"Unsupported output_format {output_format!r}. Choose from: toml, json, yaml.",
            }

        inspection = inspect_project(str(target_path))
        config = _build_config_from_inspection(inspection)
        scope_types = config.get("scope", {}).get("types", ["unit", "integration"])
        risk_approval = config.get("scope", {}).get("risk_approval", "low")
        timeout_seconds = config.get("execution", {}).get("timeout_seconds", 300)
        max_workers = config.get("execution", {}).get("max_workers", 1)

        if fmt == "toml":
            content = _render_asta_toml(target_path.name, scope_types)
            parsed = tomllib.loads(content)
            try:
                jsonschema.validate(instance=parsed, schema=ASTA_TOML_SCHEMA)
            except jsonschema.ValidationError as exc:
                return {"ok": False, "status": "invalid_config", "error": str(exc.message)}
        else:
            schema_v1 = {
                "schema_version": 1,
                "project": {"name": target_path.name, "source": "."},
                "scope": {"types": scope_types, "risk_approval": risk_approval},
                "execution": {
                    "timeout_seconds": timeout_seconds,
                    "max_workers": max_workers,
                },
            }
            try:
                jsonschema.validate(instance=schema_v1, schema=ASTA_TOML_SCHEMA)
            except jsonschema.ValidationError as exc:
                return {"ok": False, "status": "invalid_config", "error": str(exc.message)}
            if fmt == "json":
                content = _json.dumps(schema_v1, indent=2)
            else:
                content = yaml.dump(schema_v1, sort_keys=False, default_flow_style=False)

        written_path: str | None = None
        if output_path is not None:
            raw_dest = Path(output_path).expanduser()
            if raw_dest.is_symlink():
                return {"ok": False, "status": "invalid_usage", "error": "output_path cannot be a symlink."}
            dest = raw_dest.resolve()
            if not (
                dest.is_relative_to(service.workspace_path.resolve())
                or dest.is_relative_to(target_path)
            ):
                return {
                    "ok": False,
                    "status": "invalid_usage",
                    "error_code": "invalid_output_path",
                    "error": "output_path must stay inside workspace_path or target project directory.",
                }
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8")
            written_path = str(dest)

        return {
            "ok": True,
            "status": "ok",
            "format": fmt,
            "content": content,
            "output_path": written_path,
            "stacks": config.get("stacks", []),
        }

    @mcp.tool()
    def asta_rerun(
        path_or_url: str,
        types: list[str] | None = None,
        flake_check: bool = False,
        plan_selector: str | None = None,
        run_name: str | None = None,
        max_workers: int | None = None,
    ) -> dict[str, Any]:
        """Rerun checks while preserving prior attempts."""
        project = Project.load(path_or_url, service.workspace_path)
        if project is None:
            return {"ok": False, "status": "not_found", "error": "Project not found."}
        if max_workers is not None:
            from asta.schema import MAX_WORKERS_LIMIT

            if (
                isinstance(max_workers, bool)
                or not isinstance(max_workers, int)
                or max_workers < 1
                or max_workers > MAX_WORKERS_LIMIT
            ):
                return {
                    "ok": False,
                    "status": "invalid_usage",
                    "error_code": "invalid_max_workers",
                    "error": f"max_workers must be an integer between 1 and {MAX_WORKERS_LIMIT}.",
                }
        runner = WorkerRunner(service.workspace_path)
        try:
            summary = runner.rerun_project(
                project=project,
                selected_types=types or project.scope.types,
                flake_check=flake_check,
                plan_selector=plan_selector,
                run_name=run_name,
                max_workers=max_workers,
            )
            return {"ok": summary.exit_code == 0, **summary.to_dict()}
        except Exception as exc:
            return {"ok": False, "status": "error", "error": str(exc)}

    @mcp.tool()
    def asta_suggest(
        path_or_url: str,
        no_ai: bool = False,
        model: str | None = None,
    ) -> dict[str, Any]:
        """Suggest uncovered test capabilities."""
        from asta.adapters.playwright_crawler import load_page_contexts
        from asta.ai.gap_analysis import analyze_test_gaps
        from asta.inspection import load_project_context
        from asta.oracle_extractor import load_project_oracles

        project = Project.load(path_or_url, service.workspace_path)
        if project is None:
            return {"ok": False, "status": "not_found", "error": "Project not found."}
        page_contexts = load_page_contexts(service.workspace_path, project.id)
        oracle_bundle = load_project_oracles(service.workspace_path, project.id)
        oracles = oracle_bundle.oracles if oracle_bundle is not None else []
        context_bundle = load_project_context(service.workspace_path, project.id)
        llm_client, effective_ai, confirm_remote_cb = maybe_init_llm_client_with_consent(
            service.workspace_path,
            Path(project.source_path),
            ai_enabled=(False if no_ai else None),
            json_mode=True,
            purpose="AI gap analysis",
            model_override=model,
        )
        result = analyze_test_gaps(
            str(project.source_path),
            oracles=oracles,
            page_contexts=page_contexts,
            context_bundle=context_bundle,
            intake_mode=getattr(project, "intake_mode", "local"),
            target_url=getattr(project, "target_url", None),
            llm_client=llm_client,
            ai_enabled=effective_ai,
            confirm_remote_cb=confirm_remote_cb,
        )
        return {
            "ok": True,
            "status": "ok",
            "project_id": project.id,
            "intake_mode": getattr(project, "intake_mode", "local"),
            "target_url": getattr(project, "target_url", None),
            **result.to_dict(),
        }

    @mcp.tool()
    def asta_draft(
        path_or_url: str,
        output_dir: str | None = None,
        spec_files: list[str] | None = None,
        import_specs: list[str] | None = None,
        no_ai: bool = False,
        model: str | None = None,
        focus: str | None = None,
        max_files: int = 5,
        auto_heal: bool = False,
        max_heal_attempts: int = 3,
        allow_assertion_update: bool = False,
    ) -> dict[str, Any]:
        """Draft test scaffolding safely inside .asta/."""
        from asta.adapters.playwright_crawler import (
            import_workspace_playwright_specs,
            load_page_contexts,
        )
        from asta.ai.generator import DraftGenerator
        from asta.ai.healer import SelfHealingEngine
        from asta.draft_manifest import load_and_verify_draft_dir
        from asta.inspection import load_project_context
        from asta.oracle_extractor import load_project_oracles

        project = Project.load(path_or_url, service.workspace_path)
        if project is None:
            return {"ok": False, "status": "not_found", "error": "Project not found."}

        llm_client, effective_ai, confirm_remote_cb = maybe_init_llm_client_with_consent(
            service.workspace_path,
            Path(project.source_path),
            ai_enabled=(False if no_ai else None),
            json_mode=True,
            purpose="AI enhancement",
            model_override=model,
        )

        oracles = []
        if spec_files:
            try:
                bundle = extract_oracles_from_files(
                    [Path(p) for p in spec_files],
                    llm_client=llm_client,
                    ai_enabled=effective_ai,
                    project_id=project.id,
                    confirm_remote_cb=confirm_remote_cb,
                )
                save_project_oracles(service.workspace_path, project.id, bundle)
                oracles = bundle.oracles
            except Exception as exc:
                return {
                    "ok": False,
                    "status": "invalid_usage",
                    "error": f"Spec oracle extraction failed: {exc}",
                }
        else:
            existing_bundle = load_project_oracles(service.workspace_path, project.id)
            if existing_bundle is not None:
                oracles = existing_bundle.oracles

        imported_specs: list[str] = []
        if import_specs:
            try:
                imported_specs = import_workspace_playwright_specs(
                    service.workspace_path, project.id, [Path(p) for p in import_specs]
                )
            except (ValueError, OSError) as exc:
                return {"ok": False, "status": "invalid_usage", "error": str(exc)}

        page_contexts = load_page_contexts(service.workspace_path, project.id)
        context_bundle = load_project_context(service.workspace_path, project.id)
        default_out = (
            service.workspace_path / ".asta" / "projects" / project.id / "drafts"
            if getattr(project, "intake_mode", "local") == "black_box"
            else Path(project.source_path) / ".asta" / "drafts"
        )
        if output_dir is not None:
            raw_out = Path(output_dir).expanduser()
            if raw_out.is_symlink():
                return {"ok": False, "status": "invalid_usage", "error": "output_dir cannot be a symlink."}
            resolved_out = raw_out.resolve()
            ws_asta = (service.workspace_path / ".asta").resolve()
            proj_asta = (Path(project.source_path) / ".asta").resolve()
            if not (resolved_out.is_relative_to(ws_asta) or resolved_out.is_relative_to(proj_asta)):
                return {
                    "ok": False,
                    "status": "invalid_usage",
                    "error_code": "invalid_output_dir",
                    "error": "output_dir must stay inside workspace .asta/ or project .asta/.",
                }
            effective_base = resolved_out
        else:
            effective_base = default_out
        cur_plan = project.get_current_plan(service.workspace_path)
        plan_hash = cur_plan.content_hash[:12] if cur_plan is not None else "unplanned"
        raw_allowed = list((load_project_configuration(Path(project.source_path)) or {}).get("api", {}).get("allowed_targets") or [])
        if getattr(project, "target_url", None):
            raw_allowed.append(str(project.target_url))
        try:
            gap_analysis, manifest, bundle_dir = DraftGenerator().run_four_step_pipeline(
                project_path=Path(project.source_path),
                workspace_path=service.workspace_path,
                output_base_dir=effective_base,
                project_id=project.id,
                oracles=oracles,
                page_contexts=page_contexts,
                context_bundle=context_bundle,
                allowed_targets=raw_allowed or None,
                plan_hash=plan_hash,
                focus=focus,
                max_files=max(1, min(50, int(max_files))),
                model_override=model,
                llm_client=llm_client,
                ai_enabled=effective_ai,
                confirm_remote_cb=confirm_remote_cb,
                intake_mode=getattr(project, "intake_mode", "local"),
                target_url=getattr(project, "target_url", None),
                ai_sub_dir=bool(
                    (effective_ai or focus is not None or model is not None)
                    and output_dir is None
                ),
            )
        except Exception as exc:
            return {
                "ok": False,
                "status": "generation_failed",
                "error_code": "draft_generation_failed",
                "error": f"Draft generation failed: {exc}",
            }
        heal_payload: dict[str, Any] | None = None
        if auto_heal:
            heal_res = SelfHealingEngine(service.workspace_path).heal_draft_bundle(
                project=project,
                draft_dir=bundle_dir,
                max_attempts=max(1, min(5, int(max_heal_attempts))),
                allow_assertion_update=allow_assertion_update,
                llm_client=llm_client,
                ai_enabled=effective_ai,
                confirm_remote_cb=confirm_remote_cb,
            )
            heal_payload = heal_res.model_dump(mode="json")
            if heal_res.bundle_sha256_after != manifest.bundle_sha256:
                manifest = load_and_verify_draft_dir(bundle_dir)
        draft_items = [
            {
                "type": entry.test_type,
                "file": entry.path,
                "stack": entry.stack,
                "description": (
                    f"{entry.stack} {entry.test_type} draft ({entry.assertion_count} assertions)"
                ),
                "sha256": entry.sha256,
                "size_bytes": entry.size_bytes,
                "assertion_count": entry.assertion_count,
                "synthetic_data_used": entry.synthetic_data_used,
            }
            for entry in manifest.files
        ]
        return {
            "ok": True,
            "status": "ok",
            "output_dir": str(bundle_dir),
            "draft_dir": str(bundle_dir),
            "bundle_sha256": manifest.bundle_sha256,
            "manifest": manifest.model_dump(),
            "oracles_count": len(oracles),
            "page_contexts_count": len(page_contexts),
            "imported_specs": imported_specs,
            "gap_analysis": gap_analysis.to_dict(),
            "drafts": {
                "project_path": str(project.source_path),
                "drafts": draft_items,
            },
            **({"heal": heal_payload} if heal_payload is not None else {}),
        }

    @mcp.tool()
    def asta_heal(
        path_or_url: str,
        draft_dir: str | None = None,
        output_dir: str | None = None,
        max_attempts: int = 3,
        max_wall_clock_seconds: int = 180,
        max_tokens: int | None = None,
        allow_assertion_update: bool = False,
        no_ai: bool = False,
        model: str | None = None,
    ) -> dict[str, Any]:
        """Run bounded ERROR-only self-healing on a draft bundle inside DockerSandbox."""
        from asta.ai.healer import HealOutcome, SelfHealingEngine
        from asta.commands.heal import _resolve_default_draft_dir
        from asta.draft_manifest import DRAFT_MANIFEST_FILENAME

        project = Project.load(path_or_url, service.workspace_path)
        if project is None:
            return {"ok": False, "status": "not_found", "error": "Project not found."}

        cur_plan = project.get_current_plan(service.workspace_path)
        plan_hash = cur_plan.content_hash[:12] if cur_plan is not None else None
        ws_asta = (service.workspace_path / ".asta").resolve()
        proj_asta = (Path(project.source_path) / ".asta").resolve()
        if draft_dir is not None:
            dd_raw = Path(draft_dir).expanduser()
            if dd_raw.is_symlink():
                return {"ok": False, "status": "invalid_usage", "error": "draft_dir cannot be a symlink."}
            dd_res = dd_raw.resolve()
            if not (dd_res.is_relative_to(ws_asta) or dd_res.is_relative_to(proj_asta)):
                return {
                    "ok": False,
                    "status": "invalid_usage",
                    "error_code": "invalid_draft_dir",
                    "error": "draft_dir must stay inside workspace .asta/ or project .asta/.",
                }
            target_draft_dir = dd_res
        else:
            target_draft_dir = _resolve_default_draft_dir(
                service.workspace_path,
                Path(project.source_path),
                project.id,
                plan_hash,
                getattr(project, "intake_mode", "local"),
            )
        if output_dir is not None:
            od_raw = Path(output_dir).expanduser()
            if od_raw.is_symlink():
                return {"ok": False, "status": "invalid_usage", "error": "output_dir cannot be a symlink."}
            od_res = od_raw.resolve()
            if not (od_res.is_relative_to(ws_asta) or od_res.is_relative_to(proj_asta)):
                return {
                    "ok": False,
                    "status": "invalid_usage",
                    "error_code": "invalid_output_dir",
                    "error": "output_dir must stay inside workspace .asta/ or project .asta/.",
                }
        if not (target_draft_dir / DRAFT_MANIFEST_FILENAME).is_file():
            return {
                "ok": False,
                "status": "invalid_usage",
                "error_code": "draft_not_found",
                "error": f"Draft manifest not found under {target_draft_dir}.",
            }

        llm_client, effective_ai, confirm_remote_cb = maybe_init_llm_client_with_consent(
            service.workspace_path,
            Path(project.source_path),
            ai_enabled=(False if no_ai else None),
            json_mode=True,
            purpose="self-healing test drafts",
            model_override=model,
        )
        try:
            heal_res = SelfHealingEngine(service.workspace_path).heal_draft_bundle(
                project=project,
                draft_dir=target_draft_dir,
                output_dir=Path(output_dir) if output_dir else None,
                max_attempts=max(1, min(5, int(max_attempts))),
                max_wall_clock_seconds=max(5, min(900, int(max_wall_clock_seconds))),
                max_tokens=max_tokens,
                allow_assertion_update=allow_assertion_update,
                llm_client=llm_client,
                ai_enabled=effective_ai,
                confirm_remote_cb=confirm_remote_cb,
            )
        except (ValueError, OSError) as exc:
            return {
                "ok": False,
                "status": "invalid_drafts",
                "error_code": "draft_integrity_failed",
                "error": str(exc),
            }

        payload = heal_res.model_dump(mode="json")
        ok = heal_res.outcome in (HealOutcome.HEALED, HealOutcome.ALREADY_PASSING)
        return {
            "ok": ok,
            "status": heal_res.outcome.value,
            **payload,
        }

    @mcp.tool()
    def asta_explore(
        path_or_url: str,
        target_url: str | None = None,
        max_steps: int = 10,
        max_wall_clock_seconds: int = 120,
        max_files: int = 3,
        focus: str | None = None,
        output_dir: str | None = None,
        sidecar: bool = False,
        start_cmd: str | None = None,
        health_url: str | None = None,
        sidecar_port: int = 8000,
        allow_loopback: bool = False,
        confirm_sidecar_cmd: bool = False,
        no_ai: bool = False,
        model: str | None = None,
    ) -> dict[str, Any]:
        """Run bounded exploratory Playwright agent in Docker and emit signed candidate drafts."""
        from asta.ai.explorer import ExploratoryBrowserAgent, ExploreOutcome
        from asta.commands.explore import build_explore_config
        from asta.configuration import load_project_configuration

        project = Project.load(path_or_url, service.workspace_path)
        if project is None:
            return {"ok": False, "status": "not_found", "error": "Project not found."}
        if getattr(project, "status", "active") == "archived":
            return {
                "ok": False,
                "status": "blocked",
                "error_code": "project_archived",
                "error": f"Project '{project.name}' is archived and read-only.",
            }
        if start_cmd:
            cfg_data = load_project_configuration(Path(project.source_path)) or {}
            configured_cmd = (cfg_data.get("sidecar") or {}).get("start_cmd")
            if not confirm_sidecar_cmd and start_cmd != configured_cmd:
                return {
                    "ok": False,
                    "status": "confirmation_required",
                    "error_code": "sidecar_cmd_confirmation_required",
                    "error": (
                        "Arbitrary sidecar start_cmd must match configured [sidecar].start_cmd "
                        "or pass confirm_sidecar_cmd=true."
                    ),
                }

        try:
            config = build_explore_config(
                project=project,
                resolved_path=Path(project.source_path),
                target_url=target_url,
                max_steps=max(1, min(30, int(max_steps))),
                max_wall_clock=max(15, min(600, int(max_wall_clock_seconds))),
                max_files=max(1, min(10, int(max_files))),
                focus=focus,
                output_dir=Path(output_dir) if output_dir else None,
                sidecar=sidecar,
                start_cmd=start_cmd,
                health_url=health_url,
                sidecar_port=sidecar_port,
                allow_loopback=allow_loopback,
            )
        except (ValueError, ProjectConfigurationError) as exc:
            return {
                "ok": False,
                "status": "invalid_usage",
                "error_code": "invalid_explore_target",
                "error": str(exc),
            }

        llm_client, effective_ai, confirm_remote_cb = maybe_init_llm_client_with_consent(
            service.workspace_path,
            Path(project.source_path),
            ai_enabled=(False if no_ai else None),
            json_mode=True,
            purpose="exploratory browser testing",
            model_override=model,
        )
        report = ExploratoryBrowserAgent(service.workspace_path).explore(
            project=project,
            config=config,
            llm_client=llm_client,
            ai_enabled=effective_ai,
            confirm_remote_cb=confirm_remote_cb,
        )
        return {
            "ok": report.outcome == ExploreOutcome.COMPLETED,
            "status": report.outcome.value,
            **report.model_dump(mode="json"),
        }

    @mcp.tool()
    def asta_fix(
        path_or_url: str,
        allow_source_fix: bool = False,
        run_id: str | None = None,
        bug_id: str | None = None,
        selectors: list[str] | None = None,
        export_path: str | None = None,
        max_wall_clock_seconds: int = 180,
        no_ai: bool = False,
        model: str | None = None,
    ) -> dict[str, Any]:
        """Draft & Docker-verify minimal APP_BUG patch on an isolated branch copy (opt-in)."""
        from asta.ai.fixer import FixOutcome, SourceFixConfig, SourceFixEngine

        project = Project.load(path_or_url, service.workspace_path)
        if project is None:
            return {"ok": False, "status": "not_found", "error": "Project not found."}
        if getattr(project, "status", "active") == "archived":
            return {
                "ok": False,
                "status": "blocked",
                "error_code": "project_archived",
                "error": f"Project '{project.name}' is archived and read-only.",
            }
        if not allow_source_fix:
            return {
                "ok": False,
                "status": FixOutcome.OPT_IN_REQUIRED.value,
                "error_code": "opt_in_required",
                "error": (
                    "Source fix mode is disabled by default (ASTA-307). "
                    "Pass allow_source_fix=true to explicitly opt in."
                ),
                "export_allowed": False,
            }

        llm_client, effective_ai, confirm_remote_cb = maybe_init_llm_client_with_consent(
            service.workspace_path,
            Path(project.source_path),
            ai_enabled=(False if no_ai else None),
            json_mode=True,
            purpose="branch-isolated source patching",
            model_override=model,
        )
        try:
            manifest = SourceFixEngine(service.workspace_path).propose_and_verify_fix(
                project=project,
                config=SourceFixConfig(
                    allow_source_fix=True,
                    run_id=run_id,
                    bug_id=bug_id,
                    selectors=list(selectors or []),
                    export_path=Path(export_path) if export_path else None,
                    max_wall_clock_seconds=max(15, min(600, int(max_wall_clock_seconds))),
                ),
                llm_client=llm_client,
                ai_enabled=effective_ai,
                confirm_remote_cb=confirm_remote_cb,
                actor_id="mcp-client",
                actor_source="mcp",
                export_allowed_roots=(service.workspace_path / ".asta" / "fixes",),
            )
        except ValueError as exc:
            return {
                "ok": False,
                "status": "invalid_usage",
                "error_code": "invalid_export_path",
                "error": str(exc),
            }
        return {
            "ok": manifest.outcome == FixOutcome.VERIFIED_READY,
            "status": manifest.outcome.value,
            **manifest.model_dump(mode="json"),
        }

    @mcp.tool()
    def asta_test(
        path_or_url: str,
        types: list[str] | None = None,
        include_drafts: str | None = None,
        generate_drafts: bool = False,
        allow_ai_drafts: bool = False,
        focus: str | None = None,
        max_files: int = 5,
        no_ai: bool = False,
        model: str | None = None,
        confirm_human_approval: bool = False,
        expected_plan_hash: str | None = None,
        expected_draft_bundle_sha256: str | None = None,
        fail_fast: bool = False,
        timeout_override: int | None = None,
        run_name: str | None = None,
        max_workers: int | None = None,
    ) -> dict[str, Any]:
        """Unified workflow: optional draft synthesis, plan, human-confirmed approve, and Docker run."""
        if include_drafts is not None and not allow_ai_drafts:
            return {
                "ok": False,
                "status": "blocked",
                "error_code": "ai_draft_approval_required",
                "error": "--include-drafts requires explicit allow_ai_drafts=true.",
            }
        project = Project.load(path_or_url, service.workspace_path)
        if project is None:
            return {"ok": False, "status": "not_found", "error": "Project not found."}

        effective_include = include_drafts
        drafts_generated: dict[str, Any] | None = None
        if generate_drafts:
            draft_res = asta_draft(
                path_or_url,
                no_ai=no_ai,
                model=model,
                focus=focus,
                max_files=max_files,
            )
            if not draft_res.get("ok"):
                return draft_res
            drafts_generated = {
                "draft_dir": draft_res.get("draft_dir"),
                "bundle_sha256": draft_res.get("bundle_sha256"),
                "executed": bool(allow_ai_drafts),
            }
            if allow_ai_drafts and effective_include is None:
                effective_include = draft_res.get("draft_dir")

        plan_res = service.plan(
            path_or_url,
            scope_types=types,
            include_drafts=effective_include,
            no_ai=no_ai,
            model=model,
        )
        if not plan_res.get("ok"):
            return plan_res
        if not plan_res.get("included_checks") and drafts_generated is not None and not allow_ai_drafts:
            return {
                "ok": True,
                "status": "drafts_generated",
                "plan_revision": plan_res.get("plan_revision"),
                "drafts_generated": drafts_generated,
                "draft_dir": drafts_generated.get("draft_dir"),
                "executed": False,
            }
        if not confirm_human_approval:
            return {
                "ok": False,
                "status": "confirmation_required",
                "error": "Executing tests requires confirm_human_approval=true against the plan content_hash.",
                "plan_revision": plan_res.get("plan_revision"),
                "content_hash": plan_res.get("content_hash"),
                **(
                    {"draft_bundle_sha256": plan_res.get("draft_bundle_sha256")}
                    if plan_res.get("draft_bundle_sha256")
                    else {}
                ),
                **({"drafts_generated": drafts_generated} if drafts_generated else {}),
            }

        plan_hash_actual = str(plan_res.get("content_hash") or "")
        draft_sha_actual = plan_res.get("draft_bundle_sha256")
        if expected_plan_hash != plan_hash_actual or (
            draft_sha_actual is not None and expected_draft_bundle_sha256 != draft_sha_actual
        ):
            return {
                "ok": False,
                "status": "confirmation_required",
                "error": (
                    "Refusing to auto-approve a freshly generated plan/draft bundle. "
                    "Review and re-invoke with matching expected_plan_hash"
                    + (" and expected_draft_bundle_sha256." if draft_sha_actual is not None else ".")
                ),
                "plan_revision": plan_res.get("plan_revision"),
                "content_hash": plan_hash_actual,
                **(
                    {"draft_bundle_sha256": draft_sha_actual}
                    if draft_sha_actual is not None
                    else {}
                ),
                **({"drafts_generated": drafts_generated} if drafts_generated else {}),
            }

        approve_res = service.approve(
            path_or_url,
            plan_hash_actual,
            confirm_human_approval=True,
            include_drafts=effective_include,
        )
        if not approve_res.get("ok"):
            return approve_res

        run_res = service.run(
            path_or_url,
            types=types,
            fail_fast=fail_fast,
            timeout_override=timeout_override,
            run_name=run_name,
            max_workers=max_workers,
        )
        if drafts_generated is not None:
            run_res["drafts_generated"] = drafts_generated
        if effective_include is not None:
            run_res["draft_dir"] = str(effective_include)
        if not no_ai and run_res.get("run_id") and any(
            int(run_res.get(k, 0) or 0) > 0
            for k in ("failed_count", "flaky_count", "blocked_count", "error_count")
        ):
            rep_res = service.report(
                path_or_url,
                run_id=str(run_res["run_id"]),
                report_format="all",
                replay=False,
                no_ai=no_ai,
                model=model,
            )
            if rep_res.get("ai_diagnosis") is not None:
                run_res["ai_diagnosis"] = rep_res["ai_diagnosis"]
        return run_res


    @mcp.tool()
    def asta_understand(
        path_or_url: str,
        spec_files: list[str] | None = None,
        rebuild: bool = False,
        no_ai: bool = False,
        model: str | None = None,
    ) -> dict[str, Any]:
        """Index codebase and extract use cases with evidence citations (G1)."""
        return service.understand(
            path_or_url, spec_files=spec_files, rebuild=rebuild, no_ai=no_ai, model=model
        )

    @mcp.tool()
    def asta_list_use_cases(path_or_url: str) -> dict[str, Any]:
        """List extracted use cases awaiting review (G1)."""
        return service.list_use_cases(path_or_url)

    @mcp.tool()
    def asta_list_cases(path_or_url: str) -> dict[str, Any]:
        """List structured test cases awaiting review (G2)."""
        return service.list_cases(path_or_url)

    @mcp.tool()
    def asta_generate_cases(
        path_or_url: str,
        types: list[str] | None = None,
        level: str | None = None,
        techniques: list[str] | None = None,
    ) -> dict[str, Any]:
        """Generate deterministic test cases from approved use cases (G2)."""
        return service.generate_cases(
            path_or_url, types=types, level=level, techniques=techniques
        )

    @mcp.tool()
    def asta_list_generated(path_or_url: str) -> dict[str, Any]:
        """List generated tests awaiting review, with diff (G3). Read-only."""
        return service.list_generated(path_or_url)

    @mcp.tool()
    def asta_generate_code(path_or_url: str) -> dict[str, Any]:
        """Generate deterministic test code from approved cases (G3).

        Writes only under .asta/. Applying into the target repo is never
        done via MCP; it needs explicit human approval via CLI/Web UI.
        """
        return service.generate_code(path_or_url)

    @mcp.tool()
    def asta_list_defects(
        path_or_url: str, status: str | None = None
    ) -> dict[str, Any]:
        """List case-linked defect reports (G4). Read-only.

        Never creates/closes defects or confirms severity — those stay
        user actions in the CLI (`asta defects`) or Web UI Defects page.
        """
        return service.list_defects(path_or_url, status=status)

    @mcp.tool()
    def asta_mutation_results(
        path_or_url: str, run_id: str | None = None
    ) -> dict[str, Any]:
        """Mutation score/survivors for a project or run (M5b). Read-only.

        Never runs mutation; 'not measured' until a real mutation run.
        """
        return service.mutation_results(path_or_url, run_id=run_id)

    @mcp.tool()
    def asta_protocol_results(
        path_or_url: str, run_id: str | None = None
    ) -> dict[str, Any]:
        """Protocol (GraphQL/WebSocket/SOAP/gRPC) results (M5c). Read-only.

        Never executes checks or approves specs via MCP.
        """
        return service.protocol_results(path_or_url, run_id=run_id)

    @mcp.tool()
    def asta_async_results(
        path_or_url: str, run_id: str | None = None
    ) -> dict[str, Any]:
        """Async trigger/poll/assert results (M5c). Read-only.

        Never executes checks or approves specs via MCP.
        """
        return service.async_results(path_or_url, run_id=run_id)


    @mcp.tool()
    def asta_authz_results(path_or_url: str, run_id: str | None = None) -> dict[str, Any]:
        """AuthZ matrix/IDOR results (M5d). Read-only; never executes checks."""
        return service.m5d_results(path_or_url, run_id=run_id, kind="authz")

    @mcp.tool()
    def asta_load_results(path_or_url: str, run_id: str | None = None) -> dict[str, Any]:
        """Bounded load results (M5d). Read-only; never runs load via MCP."""
        return service.m5d_results(path_or_url, run_id=run_id, kind="load")

    @mcp.tool()
    def asta_iac_findings(path_or_url: str, run_id: str | None = None) -> dict[str, Any]:
        """IaC findings (M5d). Read-only."""
        return service.m5d_results(path_or_url, run_id=run_id, kind="iac")

    @mcp.tool()
    def asta_mobile_results(path_or_url: str, run_id: str | None = None) -> dict[str, Any]:
        """Mobile Android/iOS results (M6a). Read-only; never runs emulator flows."""
        return service.mobile_results(path_or_url, run_id=run_id)

    @mcp.tool()
    def asta_list_mocks(path_or_url: str) -> dict[str, Any]:
        """List mock stubs awaiting review (M5b). Read-only.

        Never generates/approves stubs; approval stays a user action.
        """
        return service.list_mocks(path_or_url)

    @mcp.tool()
    def asta_case_report(
        path_or_url: str, run_id: str | None = None
    ) -> dict[str, Any]:
        """Per-test-case expected-vs-actual report for a run (G4). Read-only."""
        return service.case_report(path_or_url, run_id=run_id)

    return mcp
