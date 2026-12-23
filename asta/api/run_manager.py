"""Single-host background run coordinator and WAL SSE stream emitter (M4b)."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from fastapi import Request

from asta.api.errors import ApiError
from asta.capability import CapabilityRegistry
from asta.models import Project, validate_run_name_available
from asta.recommendation import RecommendationReviewWorkflow
from asta.schema import MAX_WORKERS_LIMIT
from asta.scope import normalize_scope_types
from asta.state_machine import RunState, RunStateMachine
from asta.worker.preflight import (
    BlockedExecutionError,
    PreflightError,
    validate_approval_and_execution_bindings,
)
from asta.worker.runner import WorkerRunner

logger = logging.getLogger(__name__)

TERMINAL_RUN_STATES = frozenset(
    {
        RunState.COMPLETED.value,
        RunState.FAILED.value,
        RunState.PARTIAL.value,
        RunState.BLOCKED.value,
        RunState.CANCELLED.value,
        RunState.NO_RESULT.value,
    }
)


class ApiRunManager:
    """Coordinates single-host background runs without bypassing M4a locks."""

    def __init__(self, workspace_path: Path, *, poll_interval_seconds: float = 0.5) -> None:
        self.workspace_path = Path(workspace_path)
        self.poll_interval_seconds = poll_interval_seconds
        self._slot_lock = threading.Lock()
        self._active_run_id: str | None = None
        self._startup_errors: dict[str, str] = {}
        self._run_projects: dict[str, str] = {}

    @property
    def db_path(self) -> Path:
        return self.workspace_path / ".asta" / "asta.db"

    def resolve_project_id(self, run_id: str) -> str | None:
        """Resolve a run's owning project_id from memory (while starting) or WAL SQLite."""
        with self._slot_lock:
            cached = self._run_projects.get(run_id)
            if cached is not None:
                return cached
        if self.db_path.is_file():
            row = RunStateMachine(self.db_path).engine.get_run_state(run_id)
            if row is not None and row.get("project_id"):
                return str(row["project_id"])
        for entry in Project.get_runs(self.workspace_path):
            if entry.get("run_id") == run_id and entry.get("project_id"):
                return str(entry["project_id"])
        return None

    def _has_active_db_run(self) -> bool:
        if not self.db_path.is_file():
            return False
        return RunStateMachine(self.db_path).engine.has_any_active_run()

    def is_busy(self) -> bool:
        with self._slot_lock:
            if self._active_run_id is not None:
                return True
        return self._has_active_db_run()

    def get_startup_error(self, run_id: str) -> str | None:
        with self._slot_lock:
            return self._startup_errors.get(run_id)

    def start_run(
        self,
        *,
        project: Project,
        selected_types: list[str] | None,
        plan_selector: str | None = None,
        run_name: str | None = None,
        fail_fast: bool = False,
        timeout_override: int | None = None,
        keep_artifacts_on_fail: bool = False,
        max_workers: int | None = None,
        prior_run_id: str | None = None,
        flake_check: bool = False,
        explicit_check_keys: set[str] | None = None,
    ) -> dict[str, Any]:
        """Validate synchronously (IF-API-002), reserve coordinator slot, and spawn run thread."""
        if project.status == "archived":
            raise ApiError(
                "project_archived",
                f"Project '{project.name}' is archived and cannot execute runs.",
                status_code=409,
            )

        effective_max_workers = (
            max_workers if max_workers is not None else project.config.max_workers
        )
        if (
            isinstance(effective_max_workers, bool)
            or not isinstance(effective_max_workers, int)
            or effective_max_workers < 1
            or effective_max_workers > MAX_WORKERS_LIMIT
        ):
            raise ApiError(
                "validation_error",
                f"max_workers must be an integer between 1 and {MAX_WORKERS_LIMIT}.",
                status_code=422,
                details=[{"field": "max_workers", "message": "Out of allowed range."}],
            )

        plan = project.get_plan(self.workspace_path, plan_selector)
        if plan is None:
            raise ApiError(
                "plan_not_found",
                (
                    f"Plan '{plan_selector}' not found."
                    if plan_selector is not None
                    else "No saved plan found. Create and approve a plan before running."
                ),
                status_code=404 if plan_selector is not None else 409,
            )

        eff_types = (
            normalize_scope_types(selected_types)
            if selected_types
            else list(plan.scope_types or project.scope.types)
        )
        if not eff_types:
            raise ApiError(
                "missing_scope",
                "No test scope is selected for execution.",
                status_code=422,
                details=[{"field": "types", "message": "At least one test type is required."}],
            )

        try:
            normalized_run_name = validate_run_name_available(
                self.workspace_path, project, run_name
            )
        except ValueError as exc:
            raise ApiError("run_name_conflict", str(exc), status_code=409) from exc

        runner = WorkerRunner(self.workspace_path)
        workflow = RecommendationReviewWorkflow(CapabilityRegistry(), self.workspace_path)
        binding = workflow.binding_manager.get_binding_for_plan(
            project.name, plan.plan_revision, plan.content_hash
        )
        try:
            validate_approval_and_execution_bindings(
                project=project,
                plan=plan,
                binding=binding,
                selected_types=eff_types,
                adapter_registry=runner.adapter_registry,
                plan_override_explicit=plan_selector is not None,
            )
        except PreflightError as exc:
            raise ApiError("approval_invalid", str(exc), status_code=409) from exc

        # Atomically reserve single-host coordinator slot BEFORE spawning thread.
        with self._slot_lock:
            if self._active_run_id is not None or self._has_active_db_run():
                raise ApiError(
                    "run_in_progress",
                    "Another test run is already active on this workspace.",
                    status_code=409,
                )
            run_id = f"run_{uuid.uuid4().hex[:12]}"
            self._active_run_id = run_id
            self._run_projects[run_id] = project.id

        def _execute() -> None:
            try:
                runner.execute_run(
                    project=project,
                    selected_types=eff_types,
                    fail_fast=fail_fast,
                    timeout_override=timeout_override,
                    keep_artifacts_on_fail=keep_artifacts_on_fail,
                    plan_selector=plan_selector,
                    run_name=normalized_run_name,
                    explicit_check_keys=explicit_check_keys,
                    prior_run_id=prior_run_id,
                    flake_check=flake_check,
                    max_workers=effective_max_workers,
                    run_id=run_id,
                )
            except (PreflightError, BlockedExecutionError) as exc:
                logger.warning("Background run %s stopped: %s", run_id, exc)
                with self._slot_lock:
                    self._startup_errors[run_id] = str(exc)
            except Exception as exc:
                logger.exception("Unexpected error in background run %s: %s", run_id, exc)
                with self._slot_lock:
                    self._startup_errors[run_id] = "Run failed unexpectedly."
            finally:
                with self._slot_lock:
                    if self._active_run_id == run_id:
                        self._active_run_id = None

        thread = threading.Thread(
            target=_execute,
            name=f"asta-api-run-{run_id}",
            daemon=True,
        )
        thread.start()

        return {
            "run_id": run_id,
            "project_id": project.id,
            "plan_revision": plan.plan_revision,
            "run_name": normalized_run_name,
            "status": "initializing",
            "max_workers": effective_max_workers,
            "stream_url": f"/api/v1/runs/{run_id}/events",
        }

    async def stream_run_events(
        self, run_id: str, request: Request
    ) -> AsyncIterator[dict[str, str]]:
        """Yield diffed SSE frames by polling WAL SQLite run/check/lease tables."""
        last_run_payload: str | None = None
        last_checks_payload: dict[str, str] = {}
        last_leases_payload: str | None = None
        last_heartbeat = time.monotonic()

        while True:
            if await request.is_disconnected():
                return

            if self.db_path.is_file():
                sm = RunStateMachine(self.db_path).engine
                run_row = sm.get_run_state(run_id)
                if run_row is not None:
                    run_state = str(run_row.get("state") or "")
                    run_event = {
                        "run_id": run_id,
                        "project_id": run_row.get("project_id"),
                        "state": run_state,
                        "checks_total": run_row.get("checks_total", 0),
                        "checks_completed": run_row.get("checks_completed", 0),
                        "checks_failed": run_row.get("checks_failed", 0),
                        "checks_blocked": run_row.get("checks_blocked", 0),
                        "checks_unsupported": run_row.get("checks_unsupported", 0),
                        "partial_reason": run_row.get("partial_reason"),
                        "updated_at": run_row.get("updated_at"),
                    }
                    run_json = json.dumps(run_event, sort_keys=True)
                    if run_json != last_run_payload:
                        last_run_payload = run_json
                        yield {"event": "run_state", "data": run_json}

                    for check in sm.get_checks_for_run(run_id):
                        cid = str(check.get("check_id") or "")
                        check_event = {
                            "run_id": run_id,
                            "check_id": cid,
                            "check_key": check.get("check_key"),
                            "capability_id": check.get("capability_id"),
                            "state": check.get("state"),
                            "attempt_count": check.get("attempt_count", 0),
                            "worker_id": check.get("worker_id"),
                            "error_message": check.get("error_message"),
                            "completed_at": check.get("completed_at"),
                        }
                        check_json = json.dumps(check_event, sort_keys=True)
                        if last_checks_payload.get(cid) != check_json:
                            last_checks_payload[cid] = check_json
                            yield {"event": "check_updated", "data": check_json}

                    leases = sm.list_active_leases(run_id)
                    leases_json = json.dumps({"run_id": run_id, "leases": leases}, sort_keys=True)
                    if leases_json != last_leases_payload:
                        last_leases_payload = leases_json
                        yield {"event": "lease_updated", "data": leases_json}

                    if run_state in TERMINAL_RUN_STATES:
                        yield {"event": "run_finished", "data": run_json}
                        return
                else:
                    err = self.get_startup_error(run_id)
                    if err is not None:
                        payload = json.dumps(
                            {"run_id": run_id, "state": "failed", "error": err},
                            sort_keys=True,
                        )
                        yield {"event": "run_finished", "data": payload}
                        return
            else:
                err = self.get_startup_error(run_id)
                if err is not None:
                    payload = json.dumps(
                        {"run_id": run_id, "state": "failed", "error": err},
                        sort_keys=True,
                    )
                    yield {"event": "run_finished", "data": payload}
                    return

            now = time.monotonic()
            if now - last_heartbeat >= 10.0:
                last_heartbeat = now
                yield {"comment": "ping"}

            await asyncio.sleep(self.poll_interval_seconds)
