"""Output parsing, coverage parsing, and run-summary persistence helpers for WorkerRunner.

This module must never import or invoke any AI/LLM module.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import jsonschema

from asta.adapters.manifest import AdapterRegistry
from asta.adapters.pytest_adapter import PytestAdapter
from asta.coverage import (
    CoverageReport,
    parse_go_coverprofile,
    parse_jest_coverage_summary,
    parse_pytest_cov_json,
)
from asta.evaluator import AssertionAnalysisResult, analyze_executed_pytest_assertions
from asta.models import Project
from asta.planner import PlanCheck

COVERAGE_OUTPUT_FILES: dict[str, str] = {
    "pytest_adapter": "coverage.json",
    "jest_adapter": "coverage/coverage-summary.json",
    "go_test_adapter": "coverage.out",
}


def merge_axe_reports(contents: list[bytes]) -> bytes:
    """Merge every axe JSON report so no spec file's violations are masked."""
    violations: list[Any] = []
    malformed = 0
    for content in contents:
        try:
            data = json.loads(content.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            malformed += 1
            continue
        if isinstance(data, dict) and isinstance(data.get("violations"), list):
            violations.extend(data["violations"])
        else:
            malformed += 1
    if malformed:
        violations.append(
            {
                "id": "asta-axe-report-malformed",
                "impact": "serious",
                "help": f"{malformed} axe report(s) were malformed and could not be verified",
                "nodes": [],
            }
        )
    return json.dumps({"violations": violations}).encode("utf-8")


def parse_coverage_bytes(adapter_id: str, content: bytes) -> CoverageReport | None:
    """Parse a coverage artifact host-side; malformed input is never measured."""
    try:
        if adapter_id == "pytest_adapter":
            return parse_pytest_cov_json(json.loads(content.decode("utf-8")))
        if adapter_id == "jest_adapter":
            return parse_jest_coverage_summary(json.loads(content.decode("utf-8")))
        if adapter_id == "go_test_adapter":
            return parse_go_coverprofile(content.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return None


@dataclass
class RunExecutionSummary:
    """Structured summary returned by WorkerRunner and persisted to run_<n>.json."""

    run_id: str
    project_id: str
    project_name: str
    plan_revision: int
    content_hash: str
    binding_id: str
    status: str
    verdict: str
    quality_disposition: str
    started_at: str
    completed_at: str
    scope_types: list[str]
    checks_total: int
    passed_count: int
    failed_count: int
    flaky_count: int
    skipped_count: int
    blocked_count: int
    unsupported_count: int
    inconclusive_count: int
    error_count: int
    source_hash_before: str
    source_hash_after: str
    source_unchanged: bool
    worker_started: bool
    cleanup: dict[str, Any]
    unmeasured: dict[str, str]
    checks: list[dict[str, Any]] = field(default_factory=list)
    excluded_checks: list[str] = field(default_factory=list)
    quality_reason: str | None = None
    partial_reason: str | None = None
    exit_code: int = 0
    coverage: dict[str, Any] | None = None
    quality_gates: dict[str, Any] | None = None
    security_findings: list[dict[str, Any]] = field(default_factory=list)
    run_name: str | None = None
    prior_run_id: str | None = None
    flake_check: bool = False
    # G3: per-case results keyed by case id via generated node mapping
    # (plan provenance test_cases.generated); None for non-case plans.
    case_results: dict[str, Any] | None = None
    # G4 step 5: retest provenance {source_run_id, case_ids, defect_ids}
    # when this run is a scoped retest; None for ordinary runs.
    retest: dict[str, Any] | None = None
    # M5b: normalized mutation aggregate; None unless a real mutation
    # run produced scored mutants (score then recomputed, never stored
    # as a bare number).
    mutation: dict[str, Any] | None = None
    # M5b: mock journal verification; None for non-mock plans.
    mocks: dict[str, Any] | None = None
    # M5c: protocol/async results aggregate; None for non-M5c plans.
    protocol_async: dict[str, Any] | None = None
    # M5d aggregate; None for non-M5d plans.
    m5d: dict[str, Any] | None = None
    # M6a mobile aggregate; None for non-mobile plans.
    mobile: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


_TRANSIENT_RUN_CANARIES: dict[str, tuple[str, ...]] = {}


def set_transient_run_canaries(run_id: str, canaries: tuple[str, ...]) -> None:
    """Keep ephemeral in-process run canaries outside RunExecutionSummary.__dict__."""
    cleaned = tuple(c for c in canaries if c)
    if not cleaned:
        _TRANSIENT_RUN_CANARIES.pop(run_id, None)
        return
    if len(_TRANSIENT_RUN_CANARIES) >= 64:
        oldest_key = next(iter(_TRANSIENT_RUN_CANARIES))
        _TRANSIENT_RUN_CANARIES.pop(oldest_key, None)
    _TRANSIENT_RUN_CANARIES[run_id] = cleaned


def get_transient_run_canaries(run_id: str) -> tuple[str, ...]:
    """Return ephemeral in-process canaries recorded for ``run_id``."""
    return _TRANSIENT_RUN_CANARIES.get(run_id, ())


def serialize_adapter_output(adapter_output: Any) -> dict[str, Any] | None:
    """Serialize supported adapter result contracts for persisted attempts."""
    if adapter_output is None:
        return None
    if hasattr(adapter_output, "to_dict"):
        return adapter_output.to_dict()
    if isinstance(adapter_output, dict):
        return dict(adapter_output)
    raise TypeError(
        "Adapter output must implement to_dict(), be a validated result dictionary, or None; "
        f"got {type(adapter_output).__name__}"
    )


def write_run_json_summary(workspace_path: Path, project: Project, summary: dict[str, Any]) -> Path:
    """Atomically persist run summary JSON alongside SQLite state."""
    runs_dir = project.get_runs_dir(workspace_path)
    runs_dir.mkdir(parents=True, exist_ok=True)
    run_id = summary["run_id"]
    existing_files = sorted(runs_dir.glob("run_*.json"))
    target = None
    for path in existing_files:
        try:
            if json.loads(path.read_text(encoding="utf-8")).get("run_id") == run_id:
                target = path
                break
        except Exception:
            pass
    if target is None:
        next_idx = 1
        for path in existing_files:
            stem = path.stem
            if stem.startswith("run_") and stem[4:].isdigit():
                next_idx = max(next_idx, int(stem[4:]) + 1)
        target = runs_dir / f"run_{next_idx}.json"

    import time

    tmp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(json.dumps(summary, indent=2, sort_keys=True), encoding="utf-8")
        for replace_attempt in range(5):
            try:
                os.replace(tmp, target)
                break
            except PermissionError:
                if replace_attempt == 4:
                    raise
                time.sleep(0.03 * (replace_attempt + 1))
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    return target


def analyze_pytest_assertions(
    *,
    source_path: Path,
    check_details: list[dict[str, Any]],
    extra_roots: Sequence[str | Path] = (),
) -> AssertionAnalysisResult | None:
    """Analyze executed pytest cases statically to detect assertion-free tests."""
    pytest_cases: list[dict[str, Any]] = []
    for detail in check_details:
        for attempt in reversed(detail.get("attempts") or []):
            output = attempt.get("adapter_output")
            if isinstance(output, dict) and output.get("adapter_id") == "pytest_adapter":
                cases = output.get("cases") or []
                if cases:
                    pytest_cases.extend(cases)
                break
    if not pytest_cases:
        return None
    resolved_extras = tuple(Path(r) for r in extra_roots if r)
    return analyze_executed_pytest_assertions(
        source_path, pytest_cases, extra_roots=resolved_extras
    )


def parse_non_api_adapter_output(
    *,
    pytest_adapter: PytestAdapter,
    plan_check: PlanCheck,
    exit_code: int,
    duration_seconds: float,
    stdout: str,
    stderr: str,
    junit_xml_bytes: bytes | None,
    timed_out: bool,
    killed: bool,
    cancelled: bool,
    worker_meta_bytes: bytes | None,
    artifact_refs: dict[str, Any],
    axe_json_bytes: bytes | None = None,
    scan_json_bytes: bytes | None = None,
    jest_json_bytes: bytes | None = None,
    mutation_json_bytes: bytes | None = None,
) -> Any:
    """Dispatch raw execution evidence to the approved non-API language/security adapter."""
    adapter_id = plan_check.adapter_id
    spec = plan_check.execution_spec or {}
    if adapter_id == "jest_adapter":
        from asta.adapters.jest_adapter import JestAdapter

        return JestAdapter().parse_output(
            exit_code=exit_code,
            duration_seconds=duration_seconds,
            stdout=stdout,
            stderr=stderr,
            junit_xml_bytes=junit_xml_bytes,
            jest_json_bytes=jest_json_bytes,
            timed_out=timed_out,
            killed=killed,
            cancelled=cancelled,
            worker_meta_bytes=worker_meta_bytes,
            artifact_refs=artifact_refs,
            runner=spec.get("runner"),
        )
    if adapter_id == "go_test_adapter":
        from asta.adapters.go_test_adapter import GoTestAdapter

        return GoTestAdapter().parse_output(
            exit_code=exit_code,
            duration_seconds=duration_seconds,
            stdout=stdout,
            stderr=stderr,
            output_json_bytes=stdout.encode("utf-8") if stdout.strip() else None,
            timed_out=timed_out,
            killed=killed,
            cancelled=cancelled,
            worker_meta_bytes=worker_meta_bytes,
            artifact_refs=artifact_refs,
        )
    if adapter_id == "junit_adapter":
        from asta.adapters.junit_adapter import JUnitAdapter

        return JUnitAdapter().parse_output(
            exit_code=exit_code,
            duration_seconds=duration_seconds,
            stdout=stdout,
            stderr=stderr,
            junit_xml_bytes=junit_xml_bytes,
            timed_out=timed_out,
            killed=killed,
            cancelled=cancelled,
            worker_meta_bytes=worker_meta_bytes,
            artifact_refs=artifact_refs,
        )
    if adapter_id == "dotnet_test_adapter":
        from asta.adapters.dotnet_test_adapter import DotNetTestAdapter

        return DotNetTestAdapter().parse_output(
            exit_code=exit_code,
            duration_seconds=duration_seconds,
            stdout=stdout,
            stderr=stderr,
            junit_xml_bytes=junit_xml_bytes,
            timed_out=timed_out,
            killed=killed,
            cancelled=cancelled,
            worker_meta_bytes=worker_meta_bytes,
            artifact_refs=artifact_refs,
        )
    if adapter_id == "playwright_adapter":
        from asta.adapters.playwright_adapter import PlaywrightAdapter

        return PlaywrightAdapter().parse_output(
            exit_code=exit_code,
            duration_seconds=duration_seconds,
            stdout=stdout,
            stderr=stderr,
            junit_xml_bytes=junit_xml_bytes,
            timed_out=timed_out,
            killed=killed,
            cancelled=cancelled,
            worker_meta_bytes=worker_meta_bytes,
            artifact_refs=artifact_refs,
            axe_json_bytes=axe_json_bytes,
            axe_required=plan_check.capability_id == "playwright_accessibility",
        )
    if adapter_id == "security_adapter":
        from asta.adapters.security_adapter import SecurityAdapter

        return SecurityAdapter().parse_output(
            tool=str(spec.get("tool") or ""),
            exit_code=exit_code,
            duration_seconds=duration_seconds,
            stdout=stdout,
            stderr=stderr,
            scan_json_bytes=scan_json_bytes,
            timed_out=timed_out,
            killed=killed,
            cancelled=cancelled,
            worker_meta_bytes=worker_meta_bytes,
            artifact_refs=artifact_refs,
            fail_on_severity=str(spec.get("fail_on_severity") or "high"),
        )
    if adapter_id == "mutmut_adapter":
        from asta.adapters.mutmut_adapter import MutmutAdapter

        return MutmutAdapter().parse_output(
            exit_code=exit_code,
            duration_seconds=duration_seconds,
            stdout=stdout,
            stderr=stderr,
            mutation_json_bytes=mutation_json_bytes,
            timed_out=timed_out,
            killed=killed,
            cancelled=cancelled,
            worker_meta_bytes=worker_meta_bytes,
            artifact_refs=artifact_refs,
        )
    if adapter_id == "stryker_adapter":
        from asta.adapters.stryker_adapter import StrykerAdapter

        return StrykerAdapter().parse_output(
            exit_code=exit_code,
            duration_seconds=duration_seconds,
            stdout=stdout,
            stderr=stderr,
            mutation_json_bytes=mutation_json_bytes,
            timed_out=timed_out,
            killed=killed,
            cancelled=cancelled,
            worker_meta_bytes=worker_meta_bytes,
            artifact_refs=artifact_refs,
        )
    if adapter_id == "pytest_adapter":
        return pytest_adapter.parse_output(
            exit_code=exit_code,
            duration_seconds=duration_seconds,
            stdout=stdout,
            stderr=stderr,
            junit_xml_bytes=junit_xml_bytes,
            timed_out=timed_out,
            killed=killed,
            cancelled=cancelled,
            worker_meta_bytes=worker_meta_bytes,
            artifact_refs=artifact_refs,
        )
    raise ValueError(f"Unknown adapter_id in approved plan: {adapter_id!r}")


def parse_api_adapter_output(
    *,
    adapter_registry: AdapterRegistry,
    plan_check: PlanCheck,
    exit_code: int,
    stdout: str,
    stderr: str = "",
    duration_seconds: float,
    timed_out: bool,
    killed: bool,
    cancelled: bool,
    artifact_refs: dict[str, Any],
) -> dict[str, Any]:
    """Parse and validate the fixed API worker's JSON result contract."""
    adapter_id = plan_check.adapter_id
    if cancelled:
        raw_outcome = "cancelled"
        reason = "API worker cancelled"
    elif timed_out:
        raw_outcome = "timed_out"
        reason = "API worker exceeded its configured execution timeout"
    elif killed:
        raw_outcome = "resource_killed"
        reason = "API worker was killed by a resource limit"
    else:
        try:
            payload = json.loads(stdout)
            manifest = adapter_registry.get(adapter_id)
            if manifest is None:
                raise ValueError(f"Adapter '{adapter_id}' is not registered")
            if not isinstance(payload, dict) or payload.get("adapter_id") != adapter_id:
                raise ValueError(
                    "API worker output adapter identity does not match the approved plan"
                )
            if payload.get("exit_code") != exit_code:
                raise ValueError(
                    "API worker output exit code does not match the container exit code"
                )
            jsonschema.validate(payload, manifest.output_schema)
            payload = dict(payload)
            payload["artifact_refs"] = artifact_refs
            return payload
        except Exception as exc:
            raw_outcome = "malformed_output"
            reason = f"Invalid API adapter output: {type(exc).__name__}: {exc}"
            # Surface the worker's own (already redacted) stderr tail:
            # an import-time crash otherwise hides behind JSONDecodeError.
            tail = " ".join((stderr or "").strip().splitlines()[-3:])[:500]
            if tail:
                reason = f"{reason}; worker stderr: {tail}"

    manifest = adapter_registry.get(adapter_id)
    tool_version = manifest.tool_version if manifest is not None else "unknown"
    tool_name = manifest.tool_name if manifest is not None else adapter_id
    return {
        "adapter_id": adapter_id,
        "adapter_version": "1.0.0",
        "tool_name": tool_name,
        "tool_version": tool_version,
        "exit_code": exit_code,
        "duration_seconds": max(float(duration_seconds), 0.0),
        "raw_outcome": raw_outcome,
        "tests_total": 0,
        "tests_executed": 0,
        "passed_count": 0,
        "failed_count": 0,
        "error_count": 1,
        "skipped_count": 0,
        "junit_valid": False,
        "failure_reason": reason,
        "cases": [],
        "artifact_refs": artifact_refs,
    }


def attach_case_results(summary: RunExecutionSummary, plan: Any) -> None:
    """Key run results to approved case ids (G3 step 6, feeds G4)."""
    provenance = getattr(plan, "provenance", None)
    payload = (
        provenance.get("test_cases")
        if isinstance(provenance, dict)
        else getattr(provenance, "test_cases", None)
    )
    if not payload:
        return
    from asta.cases.plan import summarize_case_results

    retest = getattr(summary, "retest", None) or {}
    if retest.get("case_ids") is not None:
        summary.case_results = summarize_case_results(
            payload,
            summary.checks,
            selected_case_ids=list(retest["case_ids"]),
            not_selected_reason=(
                "not selected for retest (only failed/error cases of "
                f"run {retest.get('source_run_id') or 'the source run'} "
                "were rerun)"
            ),
        )
    else:
        summary.case_results = summarize_case_results(payload, summary.checks)
