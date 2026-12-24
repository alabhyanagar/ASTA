"""Bounded AI self-healing loop for test drafts (ASTA-301, ASTA-302, ADR-039)."""

from __future__ import annotations

import logging
import shutil
import tempfile
import time
import uuid
from collections.abc import Callable
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from asta.adapters.pytest_adapter import PytestExecutionOutput
from asta.ai.generator import validate_generated_draft
from asta.ai.prompts import HealPatchPayload, build_heal_error_prompts
from asta.ai.provider import (
    AIGatewayDisabledError,
    AIGatewayError,
    AITask,
    TokenBudgetExceededError,
)
from asta.audit import AuditActorType, AuditEventType, AuditFacade, AuditSeverity, SecretRedactor
from asta.draft_manifest import (
    DRAFT_MANIFEST_FILENAME,
    DraftManifest,
    load_and_verify_draft_dir,
    resign_draft_dir,
    utc_now_iso,
)
from asta.evaluator import extract_sut_module_names, validate_heal_patch_ast
from asta.inspection import load_project_context
from asta.models import Project
from asta.worker.runner import DraftDiagnosticResult, WorkerRunner, compute_source_tree_hash

logger = logging.getLogger(__name__)


class HealOutcome(StrEnum):
    """Canonical outcome of a bounded M3a self-healing run."""

    HEALED = "healed"
    ALREADY_PASSING = "already_passing"
    HALTED_APP_BUG = "halted_app_bug"
    GUARDRAIL_REJECTED = "guardrail_rejected"
    BUDGET_EXHAUSTED = "budget_exhausted"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    DOCKER_UNAVAILABLE = "docker_unavailable"
    AI_DISABLED = "ai_disabled"
    UNSUPPORTED_ONLY = "unsupported_only"


class HealAppBugFinding(BaseModel):
    """Structured finding emitted when healing halts on an application bug (never mutates tests)."""

    model_config = ConfigDict(extra="forbid")

    classname: str = ""
    test_name: str = ""
    message: str = ""
    details: str = ""
    origin: Literal["assertion_failure", "sut_exception"] = "assertion_failure"


class HealAttemptRecord(BaseModel):
    """Auditable per-iteration record stored inside `.asta/projects/<id>/heals/`."""

    model_config = ConfigDict(extra="forbid")

    attempt: int
    stage: Literal["diagnostic", "patch_applied", "guardrail_rejected", "app_bug_halted", "budget_stopped", "provider_unavailable"]
    raw_outcome: str
    classification: Literal["HEALED", "APP_BUG", "TEST_ERROR", "UNSUPPORTED", "LIMIT"]
    duration_seconds: float = 0.0
    guardrail_violations: list[dict[str, str]] = Field(default_factory=list)
    patched_files: list[str] = Field(default_factory=list)
    tokens_used_delta: int = 0
    note: str = ""


class HealResult(BaseModel):
    """Persisted summary of a single `SelfHealingEngine.heal_draft_bundle()` execution."""

    model_config = ConfigDict(extra="forbid")

    heal_id: str
    project_id: str
    outcome: HealOutcome
    converged: bool
    attempts_used: int
    max_attempts: int
    tokens_used: int
    duration_seconds: float
    draft_dir: str
    bundle_sha256_before: str
    bundle_sha256_after: str
    source_unchanged: bool
    skipped_non_python: list[str] = Field(default_factory=list)
    app_bug_findings: list[HealAppBugFinding] = Field(default_factory=list)
    attempts: list[HealAttemptRecord] = Field(default_factory=list)
    message: str = ""
    healed_at: str = Field(default_factory=utc_now_iso)


def _extract_app_bug_findings(output: PytestExecutionOutput) -> list[HealAppBugFinding]:
    findings: list[HealAppBugFinding] = []
    for case in output.cases:
        if not isinstance(case, dict):
            continue
        if str(case.get("outcome", "")).lower() != "failed":
            continue
        msg = str(case.get("message") or "")
        details = str(case.get("details") or "")
        origin: Literal["assertion_failure", "sut_exception"] = (
            "assertion_failure"
            if "AssertionError" in msg or "AssertionError" in details or "assert " in details
            else "sut_exception"
        )
        findings.append(
            HealAppBugFinding(
                classname=str(case.get("classname") or ""),
                test_name=str(case.get("name") or ""),
                message=msg[:500],
                details=details[:1000],
                origin=origin,
            )
        )
    if not findings:
        findings.append(
            HealAppBugFinding(
                classname="",
                test_name="pytest",
                message=output.failure_reason or "Draft assertions failed during execution",
                origin="assertion_failure",
            )
        )
    return findings


def _classify_diagnostic_result(
    diag: DraftDiagnosticResult,
) -> tuple[Literal["HEALED", "APP_BUG", "TEST_ERROR", "UNSUPPORTED", "LIMIT"], str]:
    """Deterministically classify Docker diagnostic output without LLM judgement."""
    if not diag.docker_ready:
        return "LIMIT", diag.sandbox_error or "Docker worker unavailable"
    if diag.timed_out or diag.killed:
        return "LIMIT", "Diagnostic execution hit resource or timeout limit"
    out = diag.pytest_output
    if out is None:
        return "LIMIT", diag.sandbox_error or "Missing pytest execution output"
    if out.raw_outcome in ("timed_out", "resource_killed", "cancelled"):
        return "LIMIT", out.failure_reason or f"Execution {out.raw_outcome}"
    if out.raw_outcome == "passed" and out.exit_code == 0 and out.junit_valid and out.tests_executed > 0:
        return "HEALED", f"All {out.tests_executed} executed test(s) passed"
    # Collection/import/usage errors are test wiring, never an app bug —
    # check them before failed_count, which collection errors can inflate
    # (manual-testing bug: same ImportError halted as app bug, then TEST_ERROR).
    if (
        out.raw_outcome in ("error", "malformed_output")
        or out.error_count > 0
        or out.exit_code in (2, 3, 4)
    ):
        return "TEST_ERROR", out.failure_reason or f"Pytest error exit_code={out.exit_code}"
    if out.raw_outcome == "failed" or out.failed_count > 0:
        return "APP_BUG", out.failure_reason or "Application assertion or runtime failure detected"
    return "UNSUPPORTED", out.failure_reason or f"Unsupported diagnostic outcome: {out.raw_outcome}"


def _extract_junit_errors(output: PytestExecutionOutput | None) -> list[dict[str, str]]:
    if output is None:
        return []
    errors: list[dict[str, str]] = []
    for case in output.cases:
        if not isinstance(case, dict):
            continue
        if str(case.get("outcome", "")).lower() == "error":
            errors.append(
                {
                    "classname": str(case.get("classname") or ""),
                    "name": str(case.get("name") or ""),
                    "message": str(case.get("message") or "")[:500],
                    "details": str(case.get("details") or "")[:1200],
                }
            )
    return errors


class SelfHealingEngine:
    """Orchestrates bounded `ERROR`-only healing for AI/deterministic draft bundles."""

    def __init__(self, workspace_path: Path) -> None:
        self.workspace_path = Path(workspace_path)
        self.worker_runner = WorkerRunner(self.workspace_path)
        self.audit = AuditFacade(self.worker_runner.persistence.db_path)

    def heal_draft_bundle(
        self,
        *,
        project: Project,
        draft_dir: Path,
        output_dir: Path | None = None,
        max_attempts: int = 3,
        max_wall_clock_seconds: int = 180,
        max_tokens: int | None = None,
        allow_assertion_update: bool = False,
        keep_partial: bool = False,
        llm_client: Any = None,
        ai_enabled: bool = False,
        confirm_remote_cb: Callable[[Any], bool] | None = None,
    ) -> HealResult:
        """Verify and repair Python `AttemptStatus.ERROR` issues in a signed draft bundle."""
        started = time.monotonic()
        heal_id = f"heal_{uuid.uuid4().hex[:12]}"
        src_root = Path(project.source_path).resolve()
        source_hash_before = compute_source_tree_hash(src_root)
        draft_input = Path(draft_dir)
        if draft_input.is_symlink():
            raise ValueError(f"Draft directory cannot be a symlink: {draft_dir}")
        raw_draft = draft_input.resolve()
        if output_dir is not None:
            out_input = Path(output_dir)
            if out_input.is_symlink():
                raise ValueError(f"Output directory cannot be a symlink: {output_dir}")
            dest_dir = out_input.resolve()
            if dest_dir != raw_draft and (
                dest_dir.is_relative_to(raw_draft) or raw_draft.is_relative_to(dest_dir)
            ):
                raise ValueError(
                    f"Output directory '{dest_dir}' cannot overlap or contain draft directory '{raw_draft}'"
                )
        else:
            dest_dir = raw_draft
        written_dir = raw_draft
        bounded_attempts = max(1, min(5, int(max_attempts)))

        manifest = load_and_verify_draft_dir(raw_draft)
        bundle_before = manifest.bundle_sha256

        python_files: list[str] = []
        skipped_non_python: list[str] = []
        for entry in manifest.files:
            rel = entry.path.replace("\\", "/")
            if entry.stack.lower() == "python" or rel.endswith(".py"):
                python_files.append(rel)
            else:
                skipped_non_python.append(rel)

        if not python_files:
            source_hash_after = compute_source_tree_hash(src_root)
            res = HealResult(
                heal_id=heal_id,
                project_id=project.id,
                outcome=HealOutcome.UNSUPPORTED_ONLY,
                converged=False,
                attempts_used=0,
                max_attempts=bounded_attempts,
                tokens_used=0,
                duration_seconds=round(time.monotonic() - started, 3),
                draft_dir=str(dest_dir),
                bundle_sha256_before=bundle_before,
                bundle_sha256_after=bundle_before,
                source_unchanged=source_hash_after == source_hash_before,
                skipped_non_python=skipped_non_python,
                message="No Python pytest draft files found in bundle; Phase 1 healing skipped.",
            )
            self._persist_heal_result(project.id, res)
            return res

        baseline_contents: dict[str, str] = {
            rel: (raw_draft / rel).read_text(encoding="utf-8", errors="replace")
            for rel in python_files
        }
        sut_modules = extract_sut_module_names(src_root)
        context_bundle = load_project_context(self.workspace_path, project.id)
        t_url = getattr(project, "target_url", None)
        allowed_targets: list[str] | None = (
            [str(t_url)] if isinstance(t_url, str) and t_url else None
        )

        initial_tokens = int(getattr(llm_client, "tokens_used", 0) or 0)
        attempts: list[HealAttemptRecord] = []

        def _finalize(
            *,
            outcome: HealOutcome,
            converged: bool,
            attempts_used: int,
            bundle_after: str,
            message: str,
            app_bugs: list[HealAppBugFinding] | None = None,
        ) -> HealResult:
            after_src = compute_source_tree_hash(src_root)
            if after_src != source_hash_before:
                raise RuntimeError(
                    "Self-healing violated read-only SUT invariant: project source tree modified"
                )
            used_tokens = max(0, int(getattr(llm_client, "tokens_used", 0) or 0) - initial_tokens)
            res = HealResult(
                heal_id=heal_id,
                project_id=project.id,
                outcome=outcome,
                converged=converged,
                attempts_used=attempts_used,
                max_attempts=bounded_attempts,
                tokens_used=used_tokens,
                duration_seconds=round(time.monotonic() - started, 3),
                draft_dir=str(written_dir),
                bundle_sha256_before=bundle_before,
                bundle_sha256_after=bundle_after,
                source_unchanged=True,
                skipped_non_python=skipped_non_python,
                app_bug_findings=app_bugs or [],
                attempts=attempts,
                message=message,
            )
            self._persist_heal_result(project.id, res)
            self.audit.logger.log_event(
                event_type=AuditEventType.AI_MODEL_INVOKED
                if used_tokens > 0
                else AuditEventType.ARTIFACT_CREATED,
                severity=AuditSeverity.WARNING if app_bugs or not converged else AuditSeverity.INFO,
                actor_type=AuditActorType.AI_PROVIDER if used_tokens > 0 else AuditActorType.SYSTEM,
                actor_id="self_healing_engine",
                actor_source="asta.ai.healer",
                entity_type="draft_bundle",
                entity_id=project.id,
                action="heal_draft_bundle",
                reason=message,
                outcome=outcome.value,
                metadata={
                    "heal_id": heal_id,
                    "attempts_used": attempts_used,
                    "tokens_used": used_tokens,
                    "bundle_sha256_after": bundle_after,
                },
            )
            return res

        # Baseline Docker diagnostic before calling any AI repair
        allowed_dest_roots: tuple[Path, ...] = (
            (src_root / ".asta" / "drafts").resolve(),
            (self.workspace_path / ".asta" / "projects" / project.id / "drafts").resolve(),
            *((dest_dir,) if output_dir is not None else ()),
        )
        diag_timeout = max(5, min(120, int(max_wall_clock_seconds)))
        current_diag = self.worker_runner.execute_draft_diagnostic(
            project=project,
            draft_dir=raw_draft,
            draft_file_paths=python_files,
            timeout_seconds=diag_timeout,
        )
        cls, cls_reason = _classify_diagnostic_result(current_diag)

        if not current_diag.docker_ready:
            return _finalize(
                outcome=HealOutcome.DOCKER_UNAVAILABLE,
                converged=False,
                attempts_used=0,
                bundle_after=bundle_before,
                message=cls_reason,
            )

        if cls == "HEALED":
            analysis = current_diag.assertion_analysis
            if analysis is not None and analysis.status in ("assertion_free", "uncertain"):
                return _finalize(
                    outcome=HealOutcome.GUARDRAIL_REJECTED,
                    converged=False,
                    attempts_used=0,
                    bundle_after=bundle_before,
                    message=f"Baseline draft failed assertion verification: {analysis.reason}",
                )
            for rel, content in baseline_contents.items():
                guard = validate_heal_patch_ast(
                    rel_path=rel,
                    baseline_content=content,
                    patched_content=content,
                    sut_modules=sut_modules,
                    allow_assertion_update=allow_assertion_update,
                )
                if not guard.passed:
                    return _finalize(
                        outcome=HealOutcome.GUARDRAIL_REJECTED,
                        converged=False,
                        attempts_used=0,
                        bundle_after=bundle_before,
                        message=guard.violations[0].detail,
                    )
            if dest_dir != raw_draft:
                final_manifest = self._write_bundle_copy(
                    src_dir=raw_draft,
                    dest_dir=dest_dir,
                    manifest=manifest,
                    python_updates={},
                    heal_id=heal_id,
                    heal_attempts=0,
                    allowed_roots=allowed_dest_roots,
                    expected_project_id=project.id,
                )
                written_dir = dest_dir
                after_sha = final_manifest.bundle_sha256
            else:
                after_sha = bundle_before
            return _finalize(
                outcome=HealOutcome.ALREADY_PASSING,
                converged=True,
                attempts_used=0,
                bundle_after=after_sha,
                message="Draft tests already execute cleanly without errors.",
            )

        if cls == "APP_BUG" and current_diag.pytest_output is not None:
            bugs = _extract_app_bug_findings(current_diag.pytest_output)
            attempts.append(
                HealAttemptRecord(
                    attempt=1,
                    stage="app_bug_halted",
                    raw_outcome=current_diag.pytest_output.raw_outcome,
                    classification="APP_BUG",
                    duration_seconds=current_diag.duration_seconds,
                    note=cls_reason,
                )
            )
            return _finalize(
                outcome=HealOutcome.HALTED_APP_BUG,
                converged=False,
                attempts_used=0,
                bundle_after=bundle_before,
                message="Halted on application assertion/runtime failure without altering test assertions.",
                app_bugs=bugs,
            )

        if cls != "TEST_ERROR":
            return _finalize(
                outcome=HealOutcome.BUDGET_EXHAUSTED if cls == "LIMIT" else HealOutcome.GUARDRAIL_REJECTED,
                converged=False,
                attempts_used=0,
                bundle_after=bundle_before,
                message=cls_reason,
            )

        if not ai_enabled or llm_client is None:
            return _finalize(
                outcome=HealOutcome.AI_DISABLED,
                converged=False,
                attempts_used=0,
                bundle_after=bundle_before,
                message="AI healing is disabled or unconfigured; broken test errors remain unpatched.",
            )

        working_contents = dict(baseline_contents)
        previous_guardrail_errors: list[str] = []
        last_rejections_only = False
        patched_any = False

        def _commit_partial_or_current(attempts_count: int) -> str:
            nonlocal written_dir
            if not patched_any:
                return bundle_before
            # Never overwrite raw_draft in place on unconverged outcomes unless keep_partial=True.
            if dest_dir == raw_draft and not keep_partial:
                return bundle_before
            committed = self._write_bundle_copy(
                src_dir=raw_draft,
                dest_dir=dest_dir,
                manifest=manifest,
                python_updates=working_contents,
                heal_id=heal_id,
                heal_attempts=attempts_count,
                allowed_roots=allowed_dest_roots,
                expected_project_id=project.id,
            )
            written_dir = dest_dir
            return committed.bundle_sha256

        for attempt_idx in range(1, bounded_attempts + 1):
            elapsed = time.monotonic() - started
            remaining_sec = int(max_wall_clock_seconds - elapsed)
            if remaining_sec <= 1:
                return _finalize(
                    outcome=HealOutcome.BUDGET_EXHAUSTED,
                    converged=False,
                    attempts_used=attempt_idx - 1,
                    bundle_after=_commit_partial_or_current(attempt_idx - 1),
                    message=f"Heal wall-clock budget ({max_wall_clock_seconds}s) exhausted.",
                )

            tokens_delta = max(0, int(getattr(llm_client, "tokens_used", 0) or 0) - initial_tokens)
            if max_tokens is not None and tokens_delta >= max_tokens:
                return _finalize(
                    outcome=HealOutcome.BUDGET_EXHAUSTED,
                    converged=False,
                    attempts_used=attempt_idx - 1,
                    bundle_after=_commit_partial_or_current(attempt_idx - 1),
                    message=f"Heal token budget ({max_tokens}) exhausted.",
                )

            prompt_spec = build_heal_error_prompts(
                failing_files=working_contents,
                stderr=current_diag.stderr,
                stdout=current_diag.stdout,
                junit_errors=_extract_junit_errors(current_diag.pytest_output),
                context_bundle=context_bundle,
                previous_guardrail_errors=previous_guardrail_errors,
            )
            tokens_before_call = int(getattr(llm_client, "tokens_used", 0) or 0)
            try:
                ai_res = llm_client.generate_structured(
                    task=AITask.HEAL_ERROR,
                    system_prompt=prompt_spec.system_prompt,
                    user_prompt=prompt_spec.user_prompt,
                    response_model=HealPatchPayload,
                    untrusted_context=prompt_spec.untrusted_context,
                    confirm_remote_cb=confirm_remote_cb,
                )
            except (TokenBudgetExceededError, AIGatewayDisabledError) as exc:
                is_disabled = isinstance(exc, AIGatewayDisabledError)
                return _finalize(
                    outcome=HealOutcome.AI_DISABLED if is_disabled else HealOutcome.BUDGET_EXHAUSTED,
                    converged=False,
                    attempts_used=attempt_idx - 1,
                    bundle_after=_commit_partial_or_current(attempt_idx - 1),
                    message=str(exc),
                )
            except AIGatewayError as exc:
                attempts.append(
                    HealAttemptRecord(
                        attempt=attempt_idx,
                        stage="provider_unavailable",
                        raw_outcome="error",
                        classification="TEST_ERROR",
                        note=f"AI provider unavailable: {exc}",
                    )
                )
                return _finalize(
                    outcome=HealOutcome.PROVIDER_UNAVAILABLE,
                    converged=False,
                    attempts_used=attempt_idx,
                    bundle_after=_commit_partial_or_current(attempt_idx),
                    message=f"AI provider unavailable; heal not attempted: {exc}",
                )

            call_tokens = max(
                0, int(getattr(llm_client, "tokens_used", 0) or 0) - tokens_before_call
            )
            payload: HealPatchPayload = (
                ai_res.parsed
                if isinstance(ai_res.parsed, HealPatchPayload)
                else HealPatchPayload.model_validate(ai_res.parsed)
            )
            if payload.suspected_cause == "app_bug" and not payload.patches:
                bugs = (
                    _extract_app_bug_findings(current_diag.pytest_output)
                    if current_diag.pytest_output is not None
                    else [
                        HealAppBugFinding(
                            test_name="pytest",
                            message=payload.diagnosis_summary or "Detected application bug",
                        )
                    ]
                )
                attempts.append(
                    HealAttemptRecord(
                        attempt=attempt_idx,
                        stage="app_bug_halted",
                        raw_outcome=current_diag.pytest_output.raw_outcome
                        if current_diag.pytest_output
                        else "error",
                        classification="APP_BUG",
                        tokens_used_delta=call_tokens,
                        note=payload.diagnosis_summary,
                    )
                )
                return _finalize(
                    outcome=HealOutcome.HALTED_APP_BUG,
                    converged=False,
                    attempts_used=attempt_idx,
                    bundle_after=_commit_partial_or_current(attempt_idx),
                    message="Halted: error trace stems from application defect rather than test wiring.",
                    app_bugs=bugs,
                )

            # Validate candidate patches strictly before staging/Docker trial
            candidate_updates: dict[str, str] = {}
            guard_violations: list[dict[str, str]] = []
            for patch in payload.patches:
                norm_rel = patch.path.replace("\\", "/").strip()
                if norm_rel not in working_contents:
                    guard_violations.append(
                        {
                            "code": "out_of_bundle_path",
                            "file": norm_rel,
                            "function_name": "<file>",
                            "detail": f"Heal patch targeted file not in Python draft manifest: {norm_rel}",
                        }
                    )
                    continue
                scrubbed, _ = SecretRedactor.redact_text(patch.content)
                valid_fr, _, fr_errors = validate_generated_draft(
                    norm_rel,
                    scrubbed,
                    stack="python",
                    allowed_targets=allowed_targets,
                    is_ai_generated=True,
                )
                if not valid_fr:
                    for err in fr_errors:
                        guard_violations.append(
                            {
                                "code": "fr_gen_003_rejected",
                                "file": norm_rel,
                                "function_name": "<file>",
                                "detail": err,
                            }
                        )
                    continue

                ast_guard = validate_heal_patch_ast(
                    rel_path=norm_rel,
                    baseline_content=baseline_contents[norm_rel],
                    patched_content=scrubbed,
                    sut_modules=sut_modules,
                    allow_assertion_update=allow_assertion_update,
                )
                if not ast_guard.passed:
                    guard_violations.extend(v.to_dict() for v in ast_guard.violations)
                    continue
                candidate_updates[norm_rel] = scrubbed

            if guard_violations or not candidate_updates:
                last_rejections_only = bool(guard_violations)
                if not guard_violations:
                    guard_violations.append(
                        {
                            "code": "empty_patch",
                            "file": "<bundle>",
                            "function_name": "<module>",
                            "detail": "AI returned zero applicable Python patches.",
                        }
                    )
                previous_guardrail_errors = [v["detail"] for v in guard_violations]
                attempts.append(
                    HealAttemptRecord(
                        attempt=attempt_idx,
                        stage="guardrail_rejected",
                        raw_outcome=current_diag.pytest_output.raw_outcome
                        if current_diag.pytest_output
                        else "error",
                        classification="TEST_ERROR",
                        guardrail_violations=guard_violations,
                        tokens_used_delta=call_tokens,
                        note=guard_violations[0]["detail"],
                    )
                )
                continue

            # Stage and execute trial Docker diagnostic before touching destination draft_dir
            last_rejections_only = False
            with tempfile.TemporaryDirectory(prefix="asta-heal-stage-") as stage_tmp:
                stage_dir = Path(stage_tmp) / "bundle"
                stage_manifest = self._write_bundle_copy(
                    src_dir=raw_draft,
                    dest_dir=stage_dir,
                    manifest=manifest,
                    python_updates={**working_contents, **candidate_updates},
                    heal_id=heal_id,
                    heal_attempts=attempt_idx,
                )
                trial_diag = self.worker_runner.execute_draft_diagnostic(
                    project=project,
                    draft_dir=stage_dir,
                    draft_file_paths=python_files,
                    timeout_seconds=max(5, min(120, remaining_sec)),
                    prepare_env=True,
                )

                trial_cls, trial_reason = _classify_diagnostic_result(trial_diag)
                if not trial_diag.docker_ready:
                    return _finalize(
                        outcome=HealOutcome.DOCKER_UNAVAILABLE,
                        converged=False,
                        attempts_used=attempt_idx,
                        bundle_after=_commit_partial_or_current(attempt_idx - 1),
                        message=trial_reason,
                    )

                if trial_cls == "HEALED":
                    trial_ast = trial_diag.assertion_analysis
                    if trial_ast is not None and trial_ast.status in ("assertion_free", "uncertain"):
                        v_dict = {
                            "code": f"executed_{trial_ast.status}",
                            "file": "<executed>",
                            "function_name": "<suite>",
                            "detail": trial_ast.reason,
                        }
                        previous_guardrail_errors = [trial_ast.reason]
                        last_rejections_only = True
                        attempts.append(
                            HealAttemptRecord(
                                attempt=attempt_idx,
                                stage="guardrail_rejected",
                                raw_outcome="passed",
                                classification="TEST_ERROR",
                                duration_seconds=trial_diag.duration_seconds,
                                guardrail_violations=[v_dict],
                                patched_files=sorted(candidate_updates.keys()),
                                tokens_used_delta=call_tokens,
                                note=trial_ast.reason,
                            )
                        )
                        continue

                    working_contents.update(candidate_updates)
                    committed = self._write_bundle_copy(
                        src_dir=raw_draft,
                        dest_dir=dest_dir,
                        manifest=stage_manifest,
                        python_updates=working_contents,
                        heal_id=heal_id,
                        heal_attempts=attempt_idx,
                        allowed_roots=allowed_dest_roots,
                        expected_project_id=project.id,
                    )
                    written_dir = dest_dir
                    attempts.append(
                        HealAttemptRecord(
                            attempt=attempt_idx,
                            stage="patch_applied",
                            raw_outcome="passed",
                            classification="HEALED",
                            duration_seconds=trial_diag.duration_seconds,
                            patched_files=sorted(candidate_updates.keys()),
                            tokens_used_delta=call_tokens,
                            note=payload.diagnosis_summary,
                        )
                    )
                    return _finalize(
                        outcome=HealOutcome.HEALED,
                        converged=True,
                        attempts_used=attempt_idx,
                        bundle_after=committed.bundle_sha256,
                        message=(
                            f"Self-healing repaired {', '.join(sorted(candidate_updates.keys()))} "
                            f"and verified tests in {attempt_idx} attempt(s)."
                        ),
                    )

                if trial_cls == "APP_BUG" and trial_diag.pytest_output is not None:
                    # Only write unconverged wiring fix to a separate output_dir or when keep_partial=True.
                    working_contents.update(candidate_updates)
                    if dest_dir != raw_draft or keep_partial:
                        committed = self._write_bundle_copy(
                            src_dir=raw_draft,
                            dest_dir=dest_dir,
                            manifest=stage_manifest,
                            python_updates=working_contents,
                            heal_id=heal_id,
                            heal_attempts=attempt_idx,
                            allowed_roots=allowed_dest_roots,
                            expected_project_id=project.id,
                        )
                        written_dir = dest_dir
                        bug_bundle_after = committed.bundle_sha256
                    else:
                        bug_bundle_after = bundle_before
                    bugs = _extract_app_bug_findings(trial_diag.pytest_output)
                    attempts.append(
                        HealAttemptRecord(
                            attempt=attempt_idx,
                            stage="app_bug_halted",
                            raw_outcome=trial_diag.pytest_output.raw_outcome,
                            classification="APP_BUG",
                            duration_seconds=trial_diag.duration_seconds,
                            patched_files=sorted(candidate_updates.keys()),
                            tokens_used_delta=call_tokens,
                            note=trial_reason,
                        )
                    )
                    return _finalize(
                        outcome=HealOutcome.HALTED_APP_BUG,
                        converged=False,
                        attempts_used=attempt_idx,
                        bundle_after=bug_bundle_after,
                        message=(
                            "Repaired wiring error and halted on application assertion/runtime failure "
                            "without altering assertions."
                        ),
                        app_bugs=bugs,
                    )

                # Still TEST_ERROR or LIMIT: keep validated progress cleanly if still TEST_ERROR
                working_contents.update(candidate_updates)
                patched_any = True
                current_diag = trial_diag
                previous_guardrail_errors = []
                attempts.append(
                    HealAttemptRecord(
                        attempt=attempt_idx,
                        stage="patch_applied",
                        raw_outcome=trial_diag.pytest_output.raw_outcome
                        if trial_diag.pytest_output
                        else "error",
                        classification=trial_cls,
                        duration_seconds=trial_diag.duration_seconds,
                        patched_files=sorted(candidate_updates.keys()),
                        tokens_used_delta=call_tokens,
                        note=payload.diagnosis_summary,
                    )
                )

        if last_rejections_only and not patched_any:
            return _finalize(
                outcome=HealOutcome.GUARDRAIL_REJECTED,
                converged=False,
                attempts_used=bounded_attempts,
                bundle_after=bundle_before,
                message=(
                    previous_guardrail_errors[0]
                    if previous_guardrail_errors
                    else "All candidate heal patches were rejected by assertion-integrity guardrails."
                ),
            )

        final_after = _commit_partial_or_current(bounded_attempts)
        return _finalize(
            outcome=HealOutcome.BUDGET_EXHAUSTED,
            converged=False,
            attempts_used=bounded_attempts,
            bundle_after=final_after,
            message=f"Self-healing reached max_attempts={bounded_attempts} without full pass.",
        )

    def _write_bundle_copy(
        self,
        *,
        src_dir: Path,
        dest_dir: Path,
        manifest: DraftManifest,
        python_updates: dict[str, str],
        heal_id: str,
        heal_attempts: int,
        allowed_roots: tuple[Path, ...] | None = None,
        expected_project_id: str | None = None,
    ) -> DraftManifest:
        import os

        src_resolved = Path(src_dir).resolve()
        dest_raw = Path(dest_dir).expanduser()
        check = Path(os.path.normpath(str(dest_raw if dest_raw.is_absolute() else Path.cwd() / dest_raw)))
        anc = Path(check.anchor)
        for part in check.parts[1:]:
            anc = anc / part
            if anc.is_symlink():
                raise ValueError(f"Refusing to write healed bundle through symlink path: {dest_dir}")
        dest_resolved = dest_raw.resolve()
        if dest_resolved != src_resolved:
            if dest_resolved.is_relative_to(src_resolved) or src_resolved.is_relative_to(dest_resolved):
                raise ValueError(
                    f"Destination directory '{dest_resolved}' cannot overlap source '{src_resolved}'"
                )
            if dest_resolved.exists():
                if allowed_roots is not None and not any(
                    dest_resolved.is_relative_to(r) and dest_resolved != r
                    for r in allowed_roots
                ):
                    raise ValueError(
                        f"Refusing to overwrite directory outside allowlisted roots: {dest_resolved}"
                    )
                existing_manifest_path = dest_resolved / DRAFT_MANIFEST_FILENAME
                if any(dest_resolved.iterdir()):
                    if not existing_manifest_path.is_file():
                        raise ValueError(
                            f"Refusing to overwrite non-empty directory without {DRAFT_MANIFEST_FILENAME}: {dest_resolved}"
                        )
                    if expected_project_id is not None:
                        existing_m = DraftManifest.model_validate_json(
                            existing_manifest_path.read_text(encoding="utf-8")
                        )
                        if existing_m.project_id and existing_m.project_id != expected_project_id:
                            raise ValueError(
                                f"Refusing to overwrite draft bundle belonging to project '{existing_m.project_id}'."
                            )
                shutil.rmtree(dest_resolved)

            def _ignore_ext_symlinks(directory: str, names: list[str]) -> list[str]:
                ignored: list[str] = []
                for n in names:
                    p = Path(directory) / n
                    if p.is_symlink():
                        try:
                            if not p.resolve().is_relative_to(src_resolved):
                                ignored.append(n)
                        except (OSError, ValueError):
                            ignored.append(n)
                return ignored

            shutil.copytree(
                src_resolved,
                dest_resolved,
                ignore=_ignore_ext_symlinks,
                symlinks=True,
                ignore_dangling_symlinks=True,
            )
        for rel, content in python_updates.items():
            target = (dest_resolved / rel).resolve()
            target.relative_to(dest_resolved)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8", newline="\n")
        if not (dest_resolved / DRAFT_MANIFEST_FILENAME).exists():
            (dest_resolved / DRAFT_MANIFEST_FILENAME).write_text(
                manifest.model_dump_json(indent=2), encoding="utf-8", newline="\n"
            )
        return resign_draft_dir(
            dest_resolved,
            manifest=manifest,
            heal_id=heal_id,
            heal_attempts=heal_attempts,
        )

    def _persist_heal_result(self, project_id: str, result: HealResult) -> Path:
        heals_dir = self.workspace_path / ".asta" / "projects" / project_id / "heals"
        heals_dir.mkdir(parents=True, exist_ok=True)
        out_path = heals_dir / f"{result.heal_id}.json"
        out_path.write_text(result.model_dump_json(indent=2), encoding="utf-8", newline="\n")
        return out_path


__all__ = [
    "HealAppBugFinding",
    "HealAttemptRecord",
    "HealOutcome",
    "HealResult",
    "SelfHealingEngine",
]
