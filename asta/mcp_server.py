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
from asta.configuration import ProjectConfigurationError, load_project_configuration
from asta.inspection import extract_project_context, inspect_project
from asta.models import Project, resolve_workspace_path
from asta.oracle_extractor import extract_oracles_from_files, save_project_oracles
from asta.persistence import PersistenceManager
from asta.planner import create_plan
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
        max_pages: int = 10,
        max_depth: int = 2,
    ) -> dict[str, Any]:
        """Inspect a local directory or registered black-box project without executing code."""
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
        if include_context and (registered is None or registered.intake_mode != "black_box"):
            bundle = extract_project_context(
                str(target_path), project_id=registered.id if registered else None
            )
            payload["context_bundle"] = bundle.model_dump()
        if spec_files:
            paths = [Path(p) for p in spec_files]
            oracle_bundle = extract_oracles_from_files(
                paths, project_id=registered.id if registered else None
            )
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
            failed_pages = [p for p in pages if p.status_code is None or p.status_code >= 500]
            if failed_pages:
                sample = failed_pages[0]
                err_hint = f" ({sample.console_errors[0]})" if sample.console_errors else ""
                payload["crawl_warnings"] = [
                    f"{len(failed_pages)}/{len(pages)} crawled page(s) failed with HTTP "
                    f"{sample.status_code or 'error'}{err_hint}."
                ]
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
    ) -> dict[str, Any]:
        """Generate and persist a content-hashed test plan via DeterministicPlanner."""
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

        try:
            if scope_types:
                project.scope.types = normalize_scope_types(scope_types)
            elif nl_request:
                proposal = propose_scope_from_nl(nl_request)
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

            changed_result = inspect_git_diff(Path(project.source_path), changed_since)
            changed_mapping = map_changed_files_to_tests(Path(project.source_path), changed_result)

        sec_cfg = config_data.get("security") or {}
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
            "playwright_shard": shard,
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
            "included_checks": [c.capability_id for c in plan.get_included_checks()],
            "excluded_checks": [c.capability_id for c in plan.get_excluded_checks()],
            "blocked_checks": [c.capability_id for c in plan.get_blocked_checks()],
            "awaiting_authorization_checks": [
                c.capability_id for c in plan.get_awaiting_authorization_checks()
            ],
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
        plan_selector: str | None = None,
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
            non_interactive=True,
            quiet=True,
            plan_selector=plan_selector,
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
                composer.generate(
                    summary=summary.to_dict(),
                    project=project.to_dict(),
                    report_format="all",
                    extra_canaries=tuple(getattr(summary, "canaries", [])),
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

    def cancel(self, path_or_url: str | None = None) -> dict[str, Any]:
        """Cancel the active non-terminal run and run Docker cleanup."""
        target_project = Project.load(path_or_url, self.workspace_path) if path_or_url else None
        if path_or_url and target_project is None:
            return {"ok": False, "status": "not_found", "error": "Project not found."}
        db_path = self.workspace_path / ".asta" / "asta.db"
        if not db_path.exists():
            return {"ok": False, "status": "not_found", "error": "No workspace run database found."}
        sm = RunStateMachine(db_path)
        latest = sm.engine.get_latest_run(target_project.id if target_project else None)
        terminal = {
            RunState.COMPLETED.value,
            RunState.FAILED.value,
            RunState.PARTIAL.value,
            RunState.BLOCKED.value,
            RunState.CANCELLED.value,
            RunState.NO_RESULT.value,
        }
        if not latest or latest["state"] in terminal:
            return {"ok": False, "status": "no_active_run", "error": "No active run to cancel."}
        run_id = latest["run_id"]
        ok, msg = sm.cancel_run(run_id, reason="Cancellation requested via MCP")
        if ok:
            sm.snapshot(run_id)
        cleanup = DockerSandbox.cleanup_by_run_id(run_id)
        self._audit().run_cancelled(run_id, "mcp-client", "mcp", "Cancelled via MCP interface")
        return {
            "ok": ok,
            "status": "cancelled" if ok else "cancel_failed",
            "run_id": run_id,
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
        summary, project = selected
        try:
            generated = composer.generate(
                summary=summary,
                project=project,
                report_format=report_format,
                replay=replay,
            )
            return {
                "ok": True,
                "status": "ok",
                "run_id": summary.get("run_id"),
                "run_name": summary.get("run_name"),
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
            if data_a is None:
                data_a, _ = _load_run_with_project(composer, run_a)
            data_b = _load_run(composer, run_b, project_arg)
            if data_b is None:
                data_b, _ = _load_run_with_project(composer, run_b)
        except ReportError as exc:
            return {"ok": False, "status": "ambiguous", "error": str(exc)}
        if data_a is None or data_b is None:
            return {"ok": False, "status": "not_found", "error": "One or both run IDs were not found."}
        return {"ok": True, "status": "ok", **_diff_runs(data_a, data_b)}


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
        max_pages: int = 10,
        max_depth: int = 2,
    ) -> dict[str, Any]:
        """Inspect a local repository or registered black-box URL cleanly without executing target code."""
        return service.inspect(
            path_or_url,
            spec_files=spec_files,
            include_context=include_context,
            crawl=crawl,
            max_pages=max_pages,
            max_depth=max_depth,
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
        plan_selector: str | None = None,
    ) -> dict[str, Any]:
        """Approve a specific plan_hash; refuses silently bypassing human confirmation."""
        return service.approve(
            path_or_url,
            plan_hash,
            confirm_human_approval=confirm_human_approval,
            exclude_checks=exclude_checks,
            plan_selector=plan_selector,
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
    ) -> dict[str, Any]:
        """Generate reports deterministically from saved run evidence."""
        return service.report(
            path_or_url,
            run_id=run_id,
            report_format=report_format,
            replay=replay,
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
        confirm_ownership: bool = True,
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

            project.scope.types = normalize_scope_types(scope_types)
        if risk_approval is not None:
            project.scope.risk_approval = risk_approval
        if storage_state_ref is not None:
            from asta.models import save_project_storage_state_ref

            try:
                save_project_storage_state_ref(project, storage_state_ref)
            except ValueError as exc:
                return {"ok": False, "status": "invalid_usage", "error": str(exc)}
        project.save(service.workspace_path)
        PersistenceManager(service.workspace_path).sync_project_record(project)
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
        project.status = "archived"
        project.archived_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        project.save(service.workspace_path)
        return {"ok": True, "status": "ok", "project_id": project.id, "project_name": project.name}

    @mcp.tool()
    def asta_project_delete(
        path_or_url: str,
    ) -> dict[str, Any]:
        """Delete all ASTA-owned project state, runs, reports, and bindings without modifying target source."""
        project = Project.load(path_or_url, service.workspace_path)
        if project is None:
            return {"ok": False, "status": "not_found", "error": "Project not found."}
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
            dest = Path(output_path)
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
    ) -> dict[str, Any]:
        """Rerun checks while preserving prior attempts."""
        project = Project.load(path_or_url, service.workspace_path)
        if project is None:
            return {"ok": False, "status": "not_found", "error": "Project not found."}
        runner = WorkerRunner(service.workspace_path)
        try:
            summary = runner.rerun_project(
                project=project,
                selected_types=types or project.scope.types,
                flake_check=flake_check,
                plan_selector=plan_selector,
                run_name=run_name,
            )
            return {"ok": summary.exit_code == 0, **summary.to_dict()}
        except Exception as exc:
            return {"ok": False, "status": "error", "error": str(exc)}

    @mcp.tool()
    def asta_suggest(
        path_or_url: str,
    ) -> dict[str, Any]:
        """Suggest uncovered test capabilities."""
        from asta.adapters.playwright_crawler import load_page_contexts
        from asta.ai.gap_analysis import analyze_test_gaps

        project = Project.load(path_or_url, service.workspace_path)
        if project is None:
            return {"ok": False, "status": "not_found", "error": "Project not found."}
        page_contexts = load_page_contexts(service.workspace_path, project.id)
        result = analyze_test_gaps(str(project.source_path), page_contexts=page_contexts)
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
    ) -> dict[str, Any]:
        """Draft test scaffolding safely inside .asta/."""
        from asta.adapters.playwright_crawler import (
            import_workspace_playwright_specs,
            load_page_contexts,
        )
        from asta.ai.gap_analysis import analyze_and_draft
        from asta.oracle_extractor import load_project_oracles

        project = Project.load(path_or_url, service.workspace_path)
        if project is None:
            return {"ok": False, "status": "not_found", "error": "Project not found."}

        oracles = []
        if spec_files:
            try:
                bundle = extract_oracles_from_files(
                    [Path(p) for p in spec_files], project_id=project.id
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
        default_out = (
            service.workspace_path / ".asta" / "projects" / project.id / "drafts"
            if getattr(project, "intake_mode", "local") == "black_box"
            else Path(project.source_path) / ".asta" / "drafts"
        )
        effective_out = str(output_dir or default_out)
        gap_analysis, draft_result = analyze_and_draft(
            str(project.source_path),
            effective_out,
            oracles=oracles,
            page_contexts=page_contexts,
        )
        return {
            "ok": True,
            "status": "ok",
            "output_dir": effective_out,
            "oracles_count": len(oracles),
            "page_contexts_count": len(page_contexts),
            "imported_specs": imported_specs,
            "gap_analysis": gap_analysis.to_dict(),
            "drafts": draft_result.to_dict(),
        }

    return mcp
