"""Shared Phase 2 Model Context Protocol (MCP) service & server (ASTA-223, IF-MCP-001).

Exposes inspect, plan, approve, run, status, cancel, report, and diff through
the official MIT-licensed ``mcp`` Python SDK without duplicating core logic
or bypassing ApprovalBinding / human confirmation / Docker isolation.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer

from asta.audit import AuditActorType, AuditEventType, AuditFacade, AuditSeverity
from asta.commands.diff import _diff_runs, _load_run, _load_run_with_project
from asta.commands.plan import _resolve_api_plan_inputs, _resolve_auth_plan_inputs
from asta.configuration import load_project_configuration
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
    ) -> dict[str, Any]:
        """Inspect a local directory or registered black-box project without executing code."""
        registered = Project.load(path_or_url, self.workspace_path)
        target_path = Path(registered.source_path) if registered is not None else Path(path_or_url)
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

        config_data = load_project_configuration(Path(project.source_path)) or {}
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

        facts = inspect_project(str(Path(project.source_path).resolve()))
        eff_target = target_url or (
            project.target_url if getattr(project, "intake_mode", "local") == "black_box" else None
        )
        api_execution, api_facts = _resolve_api_plan_inputs(
            Path(project.source_path),
            config_data.get("api") or {},
            eff_target,
            openapi_spec,
            project_runs_dir=project.get_runs_dir(self.workspace_path),
            black_box_mode=(getattr(project, "intake_mode", "local") == "black_box"),
        )
        from asta.adapters.playwright_crawler import prepare_black_box_plan_inputs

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
            "api_execution": api_execution,
            "black_box_execution": bb_execution_cfg,
            "security_tools": sec_cfg.get("tools"),
            "security_fail_on_severity": sec_cfg.get("fail_on_severity", "high"),
            "auth_session": _resolve_auth_plan_inputs(
                config_data.get("auth") or {}, config_data.get("api") or {}
            ),
            "quality_gates": config_data.get("quality_gates") or {},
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
        return {"ok": summary.exit_code == 0, **summary.to_dict()}

    def status(self, path_or_url: str | None = None) -> dict[str, Any]:
        """Return latest run/check status without starting any worker."""
        target_project = Project.load(path_or_url, self.workspace_path) if path_or_url else None
        if path_or_url and target_project is None:
            return {"ok": False, "status": "not_found", "error": "Project not found."}
        runs = Project.get_runs(self.workspace_path)
        if target_project is not None:
            runs = [r for r in runs if r.get("project_id") == target_project.id]
        if not runs:
            return {"ok": True, "status": "no_runs", "runs": []}
        latest = runs[-1]
        return {
            "ok": True,
            "run_id": latest.get("run_id"),
            "project_id": latest.get("project_id"),
            "project_name": latest.get("project_name"),
            "status": latest.get("status"),
            "verdict": latest.get("verdict"),
            "quality_disposition": latest.get("quality_disposition"),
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
            out = composer.generate(
                summary=summary,
                project=project,
                report_format=report_format,
                replay=replay,
            )
            return {"ok": True, "status": "ok", "run_id": summary.get("run_id"), **out}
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
    ) -> dict[str, Any]:
        """Inspect a local repository or registered black-box URL cleanly without executing target code."""
        return service.inspect(path_or_url, spec_files=spec_files, include_context=include_context)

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
    ) -> dict[str, Any]:
        """Execute approved checks exclusively inside isolated DockerSandbox containers."""
        return service.run(
            path_or_url,
            types=types,
            fail_fast=fail_fast,
            timeout_override=timeout_override,
            plan_selector=plan_selector,
            run_name=run_name,
        )

    @mcp.tool()
    def asta_status(path_or_url: str | None = None) -> dict[str, Any]:
        """Get the latest persisted run status for the workspace or project."""
        return service.status(path_or_url)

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

    return mcp
