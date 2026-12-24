"""Go test adapter for Go projects."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import jsonschema

from asta.adapters.base import BaseAdapter

# Import from manifest locally to avoid circular imports
from asta.adapters.manifest import (
    AdapterManifest,
    ManifestValidationError,
    validate_command_args,
    validate_manifest,
    validate_relative_selector,
)
from asta.audit import SecretRedactor
from asta.fs_utils import has_pruned_file


class GoTestValidationError(ValueError):
    """Raised when Go test output is malformed."""


@dataclass(frozen=True)
class GoTestCaseResult:
    """Structured result for a single test case parsed from Go test JSON output."""

    classname: str
    name: str
    outcome: str  # passed | failed | skipped
    time_seconds: float
    message: str = ""
    details: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "classname": self.classname,
            "name": self.name,
            "outcome": self.outcome,
            "time_seconds": self.time_seconds,
            "message": self.message,
            "details": self.details,
        }


@dataclass(frozen=True)
class GoTestSummary:
    """Validated summary parsed from Go test JSON output."""

    tests_total: int
    failures_count: int
    errors_count: int
    skipped_count: int
    passed_count: int
    tests_executed: int
    cases: tuple = ()


@dataclass(frozen=True)
class GoTestExecutionOutput:
    """Schema-validated raw evidence returned by GoTestAdapter."""

    adapter_id: str
    adapter_version: str
    tool_name: str
    tool_version: str
    exit_code: int
    duration_seconds: float
    raw_outcome: str
    tests_total: int
    tests_executed: int
    passed_count: int
    failed_count: int
    error_count: int
    skipped_count: int
    junit_valid: bool
    failure_reason: str | None = None
    cases: list[dict[str, Any]] = field(default_factory=list)
    artifact_refs: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


MAX_CASE_TEXT_CHARS = 2000


def _redact_and_bound(text: str, extra_canaries: tuple = ()) -> str:
    """Redact secrets and bound text length."""
    redacted, _ = SecretRedactor.redact_text(text, extra_canaries=extra_canaries)
    if len(redacted) > MAX_CASE_TEXT_CHARS:
        return redacted[:MAX_CASE_TEXT_CHARS] + "...[TRUNCATED]"
    return redacted


def parse_go_test_json(output: str, extra_canaries: tuple = ()) -> GoTestSummary:
    """Parse Go test JSON output (-json flag)."""
    results = {
        "tests_total": 0,
        "failures_count": 0,
        "errors_count": 0,
        "skipped_count": 0,
        "passed_count": 0,
        "tests_executed": 0,
        "cases": []
    }

    for line in output.strip().split('\n'):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
            if not isinstance(event, dict):
                continue
            action = event.get("Action", "")
            test = event.get("Test", "")

            if action == "pass" and test:
                results["passed_count"] += 1
                results["tests_total"] += 1
                results["tests_executed"] += 1
                results["cases"].append(
                    GoTestCaseResult(
                        classname=event.get("Package", ""),
                        name=test,
                        outcome="passed",
                        time_seconds=event.get("Elapsed", 0) if isinstance(event.get("Elapsed", 0), (int, float)) and event.get("Elapsed", 0) == event.get("Elapsed", 0) and abs(event.get("Elapsed", 0)) != float("inf") else 0,
                        message="",
                        details="",
                    )
                )
            elif action == "fail" and test:
                results["failures_count"] += 1
                results["tests_total"] += 1
                results["tests_executed"] += 1
                results["cases"].append(
                    GoTestCaseResult(
                        classname=event.get("Package", ""),
                        name=test,
                        outcome="failed",
                        time_seconds=event.get("Elapsed", 0) if isinstance(event.get("Elapsed", 0), (int, float)) and event.get("Elapsed", 0) == event.get("Elapsed", 0) and abs(event.get("Elapsed", 0)) != float("inf") else 0,
                        message=_redact_and_bound(event.get("Output", ""), extra_canaries),
                        details="",
                    )
                )
            elif action == "skip" and test:
                # Only count "skip" events when test: is truthy
                results["skipped_count"] += 1
                results["tests_total"] += 1
                # Do NOT increment tests_executed for skipped tests
                results["cases"].append(
                    GoTestCaseResult(
                        classname=event.get("Package", ""),
                        name=test,
                        outcome="skipped",
                        time_seconds=event.get("Elapsed", 0) if isinstance(event.get("Elapsed", 0), (int, float)) and event.get("Elapsed", 0) == event.get("Elapsed", 0) and abs(event.get("Elapsed", 0)) != float("inf") else 0,
                        message=_redact_and_bound("Test skipped", extra_canaries),
                        details="",
                    )
                )
        except json.JSONDecodeError:
            continue

    passed_count = results["passed_count"]
    tests_executed = results["tests_executed"]
    return GoTestSummary(
        tests_total=results["tests_total"],
        failures_count=results["failures_count"],
        errors_count=0,
        skipped_count=results["skipped_count"],
        passed_count=passed_count,
        tests_executed=tests_executed,
        cases=tuple(results["cases"]),
    )


GOTEST_ADAPTER_MANIFEST = validate_manifest(
    {
        "adapter_id": "go_test_adapter",
        "contract_version": "1.0.0",
        "adapter_version": "1.0.0",
        "capabilities": ("go_unit", "go_integration"),
        "taxonomy_tags": (
            ("test_levels", ("unit", "integration")),
            ("domains", ("backend", "library", "cli")),
            ("techniques", ("unit_test", "integration_test")),
            ("validation_intents", ("functional_correctness", "regression_prevention")),
        ),
        "applicability_signals": (
            {
                "name": "go_manifest",
                "category": "manifest",
                "required": True,
                "description": "Go module manifest (go.mod, go.sum)",
            },
            {
                "name": "go_test_files",
                "category": "test_file",
                "required": True,
                "description": "Go test files (*_test.go)",
            },
        ),
        "support_state": "supported",
        "risk_class": "Safe",
        "prerequisites": ("docker-worker", "go>=1.21.0"),
        "tool_name": "go",
        "tool_version": ">=1.21.0",
        "license": "MIT",
        "supported_os": ("linux",),
        "supported_runtime": "go>=1.21.0",
        "command_template": {
            "executable": "go",
            "base_args": ["test"],
            "allowed_flags": [
                "-v", "-race", "-cover", "-coverprofile=", "-json",
                "-run=", "-count=", "-timeout=", "-parallel=", "-p=",
                "-failfast", "-short", "-v", "-race", "-coverprofile=",
            ],
            "allow_shell": False,
        },
        "input_schema": {
            "type": "object",
            "required": ["selectors", "flags", "output_path"],
            "properties": {
                "selectors": {"type": "array", "minItems": 1, "items": {"type": "string"}},
                "ignore_paths": {"type": "array", "items": {"type": "string"}},
                "flags": {"type": "array", "items": {"type": "string"}},
                "output_path": {"type": "string", "const": "/workspace/outputs/go_test.json"},
            },
            "additionalProperties": False,
        },
        "output_schema": {
            "type": "object",
            "required": [
                "adapter_id", "adapter_version", "tool_name", "tool_version",
                "exit_code", "duration_seconds", "raw_outcome", "tests_total",
                "tests_executed", "passed_count", "failed_count", "error_count",
                "skipped_count", "junit_valid", "cases", "artifact_refs"
            ],
            "properties": {
                "adapter_id": {"type": "string", "const": "go_test_adapter"},
                "adapter_version": {"type": "string"},
                "tool_name": {"type": "string", "const": "go"},
                "tool_version": {"type": "string"},
                "exit_code": {"type": "integer"},
                "duration_seconds": {"type": "number", "minimum": 0},
                "raw_outcome": {"type": "string"},
                "tests_total": {"type": "integer", "minimum": 0},
                "tests_executed": {"type": "integer", "minimum": 0},
                "passed_count": {"type": "integer", "minimum": 0},
                "failed_count": {"type": "integer", "minimum": 0},
                "error_count": {"type": "integer", "minimum": 0},
                "skipped_count": {"type": "integer", "minimum": 0},
                "junit_valid": {"type": "boolean"},
                "failure_reason": {"type": ["string", "null"]},
                "cases": {"type": "array"},
                "artifact_refs": {"type": "object"},
            },
            "additionalProperties": False,
        },
        "evidence_mapping": {
            "passed_with_tests": "Passed",
            "failed_with_assertions": "Failed",
            "no_tests_collected": "Skipped",
            "all_tests_skipped": "Skipped",
            "malformed_or_missing_output": "Error",
            "go_internal_error": "Error",
            "timeout_default": "Error",
            "timeout_assertion": "Failed",
        },
        "limits": {
            "timeout_seconds": 300,
            "cpu_cores": 2.0,
            "memory_mb": 2048,
            "disk_mb": 512,
            "max_processes": 192,
            "output_mb": 5,
            "junit_max_bytes": 5 * 1024 * 1024,
        },
        "unsupported_conditions": (
            "No go.mod found",
            "No Go test files found",
            "Go version < 1.21.0",
            "Non-overlapping selector unavailable",
        ),
    }
)


class GoTestAdapter(BaseAdapter):
    """Adapter for running Go tests inside the isolated Docker worker."""

    def __init__(self, manifest: AdapterManifest = GOTEST_ADAPTER_MANIFEST) -> None:
        self._manifest = manifest

    @property
    def manifest(self) -> AdapterManifest:
        return self._manifest

    def is_applicable(self, signals: dict[str, Any]) -> bool:
        """Check if Go test adapter is applicable given the project signals."""
        return (
            signals.get("go_manifest", False)
            and signals.get("go_test_files", False)
        )

    def detect(self, project_path: Path) -> bool:
        """Detect if this adapter is applicable to the project."""
        return (
            (project_path / "go.mod").exists()
            and has_pruned_file(project_path, ("*_test.go",))
        )

    def build_input(
        self,
        selectors: list[str],
        ignore_paths: list[str] | None = None,
        flags: list[str] | None = None,
    ) -> dict[str, Any]:
        """Validate and normalize structured adapter inputs."""
        if not selectors:
            raise ManifestValidationError("At least one test selector is required")
        checked_selectors = [validate_relative_selector(sel) for sel in selectors]
        checked_ignores = [validate_relative_selector(p) for p in (ignore_paths or [])]
        checked_flags = list(flags) if flags is not None else []

        payload: dict[str, Any] = {
            "selectors": checked_selectors,
            "ignore_paths": checked_ignores,
            "flags": checked_flags,
            "output_path": "/workspace/outputs/go_test.json",
        }
        try:
            jsonschema.validate(instance=payload, schema=self.manifest.input_schema)
        except jsonschema.ValidationError as exc:
            raise ManifestValidationError(f"Invalid Go test adapter input: {exc.message}") from exc
        return payload

    def build_command(
        self,
        selectors: list[str],
        ignore_paths: list[str] | None = None,
        flags: list[str] | None = None,
    ) -> list[str]:
        """Build an allowlisted argv command (never shell strings)."""
        validated = self.build_input(
            selectors=selectors,
            ignore_paths=ignore_paths,
            flags=flags,
        )
        argv = [
            self.manifest.command_template.executable,
            *self.manifest.command_template.base_args,
            "-json",
            "-coverprofile=/workspace/outputs/coverage.out",
            *validated["flags"],
        ]
        argv.extend(validated["selectors"])
        return validate_command_args(self.manifest, argv)

    def extract_tool_version(
        self,
        stdout: str,
        worker_meta_bytes: bytes | None = None,
    ) -> str:
        """Extract exact Go version from worker metadata or output."""
        if worker_meta_bytes:
            try:
                meta = json.loads(worker_meta_bytes.decode("utf-8"))
                if not isinstance(meta, dict):
                    meta = {}
                ver = meta.get("go_version")
                if isinstance(ver, str) and ver.strip():
                    return ver.strip()[:64]
            except (UnicodeDecodeError, json.JSONDecodeError):
                pass
        # Fallback: try to parse from stdout
        import re
        match = re.search(r"go version go(\d+\.\d+(\.\d+)?)", stdout)
        if match:
            return match.group(1)
        return self.manifest.tool_version

    def parse_output(
        self,
        *,
        exit_code: int,
        duration_seconds: float,
        stdout: str,
        stderr: str,
        output_json_bytes: bytes | None,
        timed_out: bool = False,
        killed: bool = False,
        cancelled: bool = False,
        worker_meta_bytes: bytes | None = None,
        artifact_refs: dict[str, Any] | None = None,
        extra_canaries: tuple = (),
    ) -> GoTestExecutionOutput:
        """Validate execution evidence and map deterministically to GoTestExecutionOutput."""
        tool_version = self.extract_tool_version(stdout, worker_meta_bytes)
        refs = dict(artifact_refs or {})

        if cancelled:
            return GoTestExecutionOutput(
                adapter_id=self.manifest.adapter_id,
                adapter_version=self.manifest.adapter_version,
                tool_name=self.manifest.tool_name,
                tool_version=tool_version,
                exit_code=exit_code,
                duration_seconds=max(0.0, float(duration_seconds)),
                raw_outcome="cancelled",
                tests_total=0,
                tests_executed=0,
                passed_count=0,
                failed_count=0,
                error_count=0,
                skipped_count=0,
                junit_valid=False,
                failure_reason="Execution cancelled",
                cases=[],
                artifact_refs=refs,
            )

        if timed_out:
            return GoTestExecutionOutput(
                adapter_id=self.manifest.adapter_id,
                adapter_version=self.manifest.adapter_version,
                tool_name=self.manifest.tool_name,
                tool_version=tool_version,
                exit_code=exit_code,
                duration_seconds=max(0.0, float(duration_seconds)),
                raw_outcome="timed_out",
                tests_total=0,
                tests_executed=0,
                passed_count=0,
                failed_count=0,
                error_count=0,
                skipped_count=0,
                junit_valid=False,
                failure_reason="Execution exceeded timeout limit",
                cases=[],
                artifact_refs=refs,
            )

        if killed:
            return GoTestExecutionOutput(
                adapter_id=self.manifest.adapter_id,
                adapter_version=self.manifest.adapter_version,
                tool_name=self.manifest.tool_name,
                tool_version=tool_version,
                exit_code=exit_code,
                duration_seconds=max(0.0, float(duration_seconds)),
                raw_outcome="resource_killed",
                tests_total=0,
                tests_executed=0,
                passed_count=0,
                failed_count=0,
                error_count=0,
                skipped_count=0,
                junit_valid=False,
                failure_reason="Worker terminated for resource limit violation",
                cases=[],
                artifact_refs=refs,
            )

        # Parse Go test JSON output
        stdout_text = stdout
        if output_json_bytes:
            try:
                stdout_text = output_json_bytes.decode("utf-8")
            except UnicodeDecodeError:
                pass

        try:
            summary = parse_go_test_json(stdout_text, extra_canaries)
        except Exception as exc:
            return GoTestExecutionOutput(
                adapter_id=self.manifest.adapter_id,
                adapter_version=self.manifest.adapter_version,
                tool_name=self.manifest.tool_name,
                tool_version=tool_version,
                exit_code=exit_code,
                duration_seconds=max(0.0, float(duration_seconds)),
                raw_outcome="malformed_output",
                tests_total=0,
                tests_executed=0,
                passed_count=0,
                failed_count=0,
                error_count=0,
                skipped_count=0,
                junit_valid=False,
                failure_reason=f"Failed to parse Go test output: {exc}",
                cases=[],
                artifact_refs=refs,
            )

        failure_reason: str | None = None
        if exit_code == 0:
            if summary.tests_total == 0:
                raw_outcome = "no_tests_collected"
                failure_reason = "No tests collected; cannot treat empty collection as passed"
            elif summary.failures_count > 0:
                raw_outcome = "malformed_output"
                failure_reason = "Exit code 0 conflicts with failure count"
            elif summary.tests_executed == 0:
                raw_outcome = "all_skipped"
                failure_reason = "All collected tests were skipped; 0 assertions executed"
            else:
                raw_outcome = "passed"
        elif exit_code == 1:
            if summary.failures_count > 0:
                raw_outcome = "failed"
                failure_reason = f"{summary.failures_count} test failure(s) reported"
            elif summary.tests_total == 0:
                raw_outcome = "no_tests_collected"
                failure_reason = "No tests collected; cannot treat empty collection as passed"
            else:
                raw_outcome = "error"
                failure_reason = "Go test exited with code 1 and recorded 0 failures in JSON output"
        else:
            raw_outcome = "error"
            failure_reason = f"Go test exited with code {exit_code}"

        return GoTestExecutionOutput(
            adapter_id=self.manifest.adapter_id,
            adapter_version=self.manifest.adapter_version,
            tool_name=self.manifest.tool_name,
            tool_version=tool_version,
            exit_code=exit_code,
            duration_seconds=max(0.0, float(duration_seconds)),
            raw_outcome=raw_outcome,
            tests_total=summary.tests_total,
            tests_executed=summary.tests_executed,
            passed_count=summary.passed_count,
            failed_count=summary.failures_count,
            error_count=summary.errors_count,
            skipped_count=summary.skipped_count,
            junit_valid=raw_outcome in {"passed", "failed", "all_skipped"},
            failure_reason=failure_reason,
            cases=[case.to_dict() for case in summary.cases],
            artifact_refs=refs,
        )
