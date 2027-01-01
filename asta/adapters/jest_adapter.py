"""Jest/Vitest adapter for JavaScript/TypeScript projects."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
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
    validate_draft_selector,
    validate_manifest,
    validate_marker_expression,
    validate_relative_selector,
)
from asta.audit import SecretRedactor

DOCTypes_OR_ENTITY_RE = re.compile(rb"<!\s*(DOCTYPE|ENTITY)\b", re.IGNORECASE)
MAX_CASE_TEXT_CHARS = 2000


class JUnitValidationError(ValueError):
    """Raised when JUnit XML is oversized, unsafe (DTD/XXE), or malformed."""


@dataclass(frozen=True)
class JUnitCaseResult:
    """Structured result for a single test case parsed from JUnit XML."""

    classname: str
    name: str
    outcome: str  # passed | failed | error | skipped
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
class JUnitSummary:
    """Validated summary parsed from JUnit XML."""

    tests_total: int
    failures_count: int
    errors_count: int
    skipped_count: int
    passed_count: int
    tests_executed: int
    cases: tuple = ()


@dataclass(frozen=True)
class JestExecutionOutput:
    """Schema-validated raw evidence returned by JestAdapter."""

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


def _parse_non_negative_int(raw: str | None, field_name: str) -> int:
    if raw is None:
        return 0
    try:
        value = int(raw)
    except ValueError as exc:
        raise JUnitValidationError(
            f"Invalid integer for JUnit attribute '{field_name}': {raw!r}"
        ) from exc
    if value < 0:
        raise JUnitValidationError(f"Negative JUnit count '{field_name}': {value}")
    return value


def _parse_non_negative_float(raw: str | None, field_name: str) -> float:
    if raw is None:
        return 0.0
    try:
        value = float(raw)
    except ValueError as exc:
        raise JUnitValidationError(
            f"Invalid float for JUnit attribute '{field_name}': {raw!r}"
        ) from exc
    if value < 0.0 or value != value or value in (float("inf"), float("-inf")):
        raise JUnitValidationError(f"Invalid JUnit duration '{field_name}': {value}")
    return value


def _redact_and_bound(text: str, extra_canaries: tuple = ()) -> str:
    """Redact secrets and bound text length."""
    redacted, _ = SecretRedactor.redact_text(text, extra_canaries=extra_canaries)
    if len(redacted) > MAX_CASE_TEXT_CHARS:
        return redacted[:MAX_CASE_TEXT_CHARS] + "...[TRUNCATED]"
    return redacted


def _first_failure_sample(cases) -> str:  # type: ignore[no-untyped-def]
    """First failed/error case as 'name: message' (bounded, redacted upstream)."""
    for case in cases or ():
        if getattr(case, "outcome", "") in ("failed", "error"):
            msg = " ".join(str(getattr(case, "message", "") or "").split())
            name = str(getattr(case, "name", "") or "test")
            return f" First failure: {name}: {msg[:300]}" if msg else f" First failure: {name}"
    return ""


def _output_tail(stdout: str, stderr: str, extra_canaries: tuple = ()) -> str:
    """Bounded redacted tail of tool output for missing-evidence errors."""
    text = "\n".join(part for part in (stdout or "", stderr or "") if part.strip())
    if not text.strip():
        return ""
    tail = _redact_and_bound(text.strip()[-600:], extra_canaries)
    return f" Tool output tail: {tail}"


def parse_junit_xml(
    xml_bytes: bytes,
    max_bytes: int = 5 * 1024 * 1024,
    extra_canaries: tuple = (),
) -> JUnitSummary:
    """Safely parse and validate JUnit XML bytes with XXE/DTD disabled and size limits."""
    if not isinstance(xml_bytes, (bytes, bytearray)) or not xml_bytes.strip():
        raise JUnitValidationError("JUnit XML output is empty or missing")
    if len(xml_bytes) > max_bytes:
        raise JUnitValidationError(
            f"JUnit XML exceeds size limit ({len(xml_bytes)} > {max_bytes} bytes)"
        )
    if DOCTypes_OR_ENTITY_RE.search(xml_bytes):
        raise JUnitValidationError("JUnit XML contains disallowed DOCTYPE or ENTITY declarations")

    try:
        xml_text = xml_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise JUnitValidationError(f"JUnit XML is not valid UTF-8: {exc}") from exc

    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise JUnitValidationError(f"Malformed JUnit XML: {exc}") from exc

    if root.tag == "testsuite":
        suites = [root]
    elif root.tag == "testsuites":
        suites = list(root.findall("testsuite"))
        if not suites:
            if root.get("tests") is not None and _parse_non_negative_int(root.get("tests"), "tests") == 0:
                return JUnitSummary(
                    tests_total=0,
                    failures_count=0,
                    errors_count=0,
                    skipped_count=0,
                    passed_count=0,
                    tests_executed=0,
                    cases=(),
                )
            raise JUnitValidationError("JUnit <testsuites> contains no <testsuite> elements")
    else:
        raise JUnitValidationError(f"Unexpected JUnit root element <{root.tag}>")

    total_attr_sum = 0
    failures_attr_sum = 0
    errors_attr_sum = 0
    skipped_attr_sum = 0
    cases: list[JUnitCaseResult] = []

    for suite in suites:
        if suite.get("tests") is None:
            raise JUnitValidationError("JUnit <testsuite> missing required 'tests' attribute")
        total_attr_sum += _parse_non_negative_int(suite.get("tests"), "tests")
        failures_attr_sum += _parse_non_negative_int(suite.get("failures"), "failures")
        errors_attr_sum += _parse_non_negative_int(suite.get("errors"), "errors")
        skipped_attr_sum += _parse_non_negative_int(suite.get("skipped"), "skipped")

        for tc in suite.findall("testcase"):
            name = tc.get("name") or ""
            classname = tc.get("classname") or ""
            if not name:
                raise JUnitValidationError("JUnit <testcase> missing required 'name' attribute")
            elapsed = _parse_non_negative_float(tc.get("time"), "time")

            failure_el = tc.find("failure")
            error_el = tc.find("error")
            skipped_el = tc.find("skipped")

            if failure_el is not None:
                outcome = "failed"
                msg = _redact_and_bound(failure_el.get("message") or "", extra_canaries)
                details = _redact_and_bound(failure_el.text or "", extra_canaries)
            elif error_el is not None:
                outcome = "error"
                msg = _redact_and_bound(error_el.get("message") or "", extra_canaries)
                details = _redact_and_bound(error_el.text or "", extra_canaries)
            elif skipped_el is not None:
                outcome = "skipped"
                msg = _redact_and_bound(skipped_el.get("message") or "", extra_canaries)
                details = _redact_and_bound(skipped_el.text or "", extra_canaries)
            else:
                outcome = "passed"
                msg = ""
                details = ""

            cases.append(
                JUnitCaseResult(
                    classname=classname,
                    name=name,
                    outcome=outcome,
                    time_seconds=elapsed,
                    message=msg,
                    details=details,
                )
            )

    if cases and len(cases) != total_attr_sum:
        raise JUnitValidationError(
            f"JUnit testcase count mismatch: suite tests={total_attr_sum}, testcase elements={len(cases)}"
        )

    if cases:
        _case_failures = sum(1 for c in cases if c.outcome == "failed")
        _case_errors = sum(1 for c in cases if c.outcome == "error")
        _case_skipped = sum(1 for c in cases if c.outcome == "skipped")
        if (_case_failures, _case_errors, _case_skipped) != (
            failures_attr_sum,
            errors_attr_sum,
            skipped_attr_sum,
        ):
            raise JUnitValidationError(
                "JUnit suite counts disagree with testcase outcomes: "
                f"attrs failures={failures_attr_sum} errors={errors_attr_sum} "
                f"skipped={skipped_attr_sum}, cases failures={_case_failures} "
                f"errors={_case_errors} skipped={_case_skipped}"
            )
    if failures_attr_sum + errors_attr_sum + skipped_attr_sum > total_attr_sum:
        raise JUnitValidationError("JUnit suite counts exceed total tests")
    passed_count = total_attr_sum - failures_attr_sum - errors_attr_sum - skipped_attr_sum
    tests_executed = max(0, total_attr_sum - skipped_attr_sum)
    return JUnitSummary(
        tests_total=total_attr_sum,
        failures_count=failures_attr_sum,
        errors_count=errors_attr_sum,
        skipped_count=skipped_attr_sum,
        passed_count=passed_count,
        tests_executed=tests_executed,
        cases=tuple(cases),
    )


def parse_jest_json(
    jest_json_bytes: bytes,
    max_bytes: int,
    extra_canaries: tuple[str, ...] = (),
) -> JUnitSummary | None:
    """Parse Jest --json output as fallback when JUnit XML is not available."""
    if not jest_json_bytes or len(jest_json_bytes) > max_bytes:
        return None
    try:
        data = json.loads(jest_json_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None

    if not isinstance(data, dict) or not isinstance(data.get("testResults"), list):
        return None

    test_results = data["testResults"]
    cases: list[JUnitCaseResult] = []

    for result in test_results:
        if not isinstance(result, dict):
            continue
        classname = str(result.get("name") or "unknown")
        assertions = result.get("assertionResults")
        if not isinstance(assertions, list) or not assertions:
            if str(result.get("status") or "").lower() == "failed":
                suite_msg = _redact_and_bound(
                    str(result.get("message") or "Test suite failed to run"),
                    extra_canaries,
                )
                cases.append(
                    JUnitCaseResult(
                        classname=classname,
                        name=Path(classname).name or classname,
                        outcome="failed",
                        time_seconds=0.0,
                        message=suite_msg,
                        details="",
                    )
                )
            continue

        for assertion in assertions:
            if not isinstance(assertion, dict):
                continue
            status = str(assertion.get("status") or "").lower()
            name = str(assertion.get("title") or assertion.get("fullName") or "unknown")
            raw_dur = assertion.get("duration")
            time_seconds = (
                float(raw_dur) / 1000.0
                if isinstance(raw_dur, (int, float)) and not isinstance(raw_dur, bool) and raw_dur >= 0
                else 0.0
            )
            message = ""

            if status == "passed":
                outcome = "passed"
            elif status == "failed":
                outcome = "failed"
                failure_messages = assertion.get("failureMessages") or []
                raw_msg = (
                    " | ".join(str(m) for m in failure_messages[:3])
                    if failure_messages
                    else "Test failed"
                )
                message = _redact_and_bound(raw_msg, extra_canaries)
            elif status in {"pending", "skipped", "todo", "disabled"}:
                outcome = "skipped"
            else:
                outcome = "error"
                message = f"Unknown Jest assertion status: {status or '<missing>'}"

            cases.append(
                JUnitCaseResult(
                    classname=classname,
                    name=name,
                    outcome=outcome,
                    time_seconds=time_seconds,
                    message=message,
                    details="",
                )
            )

    tests_total = len(cases)
    passed_count = sum(1 for c in cases if c.outcome == "passed")
    failed_count = sum(1 for c in cases if c.outcome == "failed")
    error_count = sum(1 for c in cases if c.outcome == "error")
    skipped_count = sum(1 for c in cases if c.outcome == "skipped")
    tests_executed = tests_total - skipped_count

    return JUnitSummary(
        tests_total=tests_total,
        failures_count=failed_count,
        errors_count=error_count,
        skipped_count=skipped_count,
        passed_count=passed_count,
        tests_executed=tests_executed,
        cases=tuple(cases),
    )


JEST_ADAPTER_MANIFEST = validate_manifest(
    {
        "adapter_id": "jest_adapter",
        "contract_version": "1.0.0",
        "adapter_version": "1.0.0",
        "capabilities": ("jest_unit", "jest_integration"),
        "taxonomy_tags": (
            ("test_levels", ("unit", "integration")),
            ("domains", ("frontend", "library")),
            ("techniques", ("unit_test", "integration_test")),
            ("validation_intents", ("functional_correctness", "regression_prevention")),
        ),
        "applicability_signals": (
            {
                "name": "js_manifest",
                "category": "manifest",
                "required": True,
                "description": "JavaScript/TypeScript project manifest (package.json)",
            },
            {
                "name": "jest_config",
                "category": "tool",
                "required": True,
                "description": "Jest/Vitest configuration (jest.config.js, vitest.config.ts)",
            },
            {
                "name": "test_files",
                "category": "test_file",
                "required": True,
                "description": "JavaScript/TypeScript test files matching Jest/Vitest conventions",
            },
        ),
        "support_state": "supported",
        "risk_class": "Safe",
        "prerequisites": ("docker-worker", "node>=18.0.0", "npm>=9.0.0 or pnpm>=8.0.0"),
        "tool_name": "npx",
        "tool_version": ">=9.0.0",
        "license": "MIT",
        "supported_os": ("linux",),
        "supported_runtime": "node>=18.0.0",
        "command_template": {
            "executable": "npx",
            "base_args": ["jest"],
            "allowed_flags": [
                "run",
                "--json",
                "--reporter=",
                "--reporters=",
                "--outputFile=",
                "--testPathPattern=",
                "--testNamePattern=",
                "--coverage",
                "--coverageDirectory=",
                "--coverageReporters=",
                "--coverage.reporter=",
                "--coverage.reportsDirectory=",
                "--coverage.enabled",
                "--testPathIgnorePatterns=",
                "--exclude=",
                "--maxWorkers=",

                "--detectOpenHandles",
                "--no-cache",

                "--bail",
                "--verbose",
                "--no-file-parallelism",
            ],
            "allow_shell": False,
        },
        "input_schema": {
            "type": "object",
            "required": ["flags", "output_path", "json_output_path"],
            "properties": {
                "selectors": {"type": "array", "minItems": 0, "items": {"type": "string"}},
                "draft_selectors": {"type": "array", "minItems": 0, "items": {"type": "string"}},
                "ignore_paths": {"type": "array", "items": {"type": "string"}},
                "marker": {"type": ["string", "null"]},
                "flags": {"type": "array", "items": {"type": "string"}},
                "runner": {"type": "string", "enum": ["jest", "vitest"]},
                "output_path": {"type": "string", "const": "/workspace/outputs/junit.xml"},
                "json_output_path": {"type": "string", "const": "/workspace/outputs/jest_results.json"},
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
                "adapter_id": {"type": "string", "const": "jest_adapter"},
                "adapter_version": {"type": "string"},
                "tool_name": {"type": "string", "enum": ["jest", "vitest"]},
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
            "malformed_or_missing_junit": "Error",
            "jest_internal_error": "Error",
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
            "No package.json found",
            "No Jest/Vitest configuration found",
            "No test files found",
            "Node.js version < 18.0.0",
            "Non-overlapping selector unavailable",
        ),
    }
)


class JestAdapter(BaseAdapter):
    """Adapter for running Jest/Vitest tests inside the isolated Docker worker."""

    def __init__(self, manifest: AdapterManifest = JEST_ADAPTER_MANIFEST) -> None:
        self._manifest = manifest

    @property
    def manifest(self) -> AdapterManifest:
        return self._manifest

    def is_applicable(self, signals: dict[str, Any]) -> bool:
        """Check if Jest adapter is applicable given the project signals."""
        return (
            signals.get("js_manifest", False)
            and signals.get("jest_config", False)
        )

    def detect(self, project_path: Path) -> bool:
        """Detect if this adapter is applicable to the project."""
        return (
            (project_path / "package.json").exists()
            and (
                (project_path / "jest.config.js").exists()
                or (project_path / "jest.config.ts").exists()
                or (project_path / "vitest.config.ts").exists()
                or (project_path / "vitest.config.js").exists()
            )
        )

    def build_input(
        self,
        selectors: list[str],
        ignore_paths: list[str] | None = None,
        marker: str | None = None,
        flags: list[str] | None = None,
        runner: str = "jest",
        draft_selectors: list[str] | None = None,
    ) -> dict[str, Any]:
        """Validate and normalize structured adapter inputs."""
        if not selectors and not draft_selectors:
            raise ManifestValidationError("At least one test selector or draft selector is required")
        checked_selectors = [validate_relative_selector(sel) for sel in selectors]
        checked_draft_selectors = [validate_draft_selector(sel) for sel in (draft_selectors or [])]
        checked_ignores = [validate_relative_selector(p) for p in (ignore_paths or [])]
        checked_marker = validate_marker_expression(marker) if marker else None
        checked_flags = list(flags) if flags is not None else []
        runner_mode = runner.strip().lower() if runner else "jest"

        payload: dict[str, Any] = {
            "selectors": checked_selectors,
            "draft_selectors": checked_draft_selectors,
            "ignore_paths": checked_ignores,
            "marker": checked_marker,
            "flags": checked_flags,
            "runner": runner_mode,
            "output_path": "/workspace/outputs/junit.xml",
            "json_output_path": "/workspace/outputs/jest_results.json",
        }
        try:
            jsonschema.validate(instance=payload, schema=self.manifest.input_schema)
        except jsonschema.ValidationError as exc:
            raise ManifestValidationError(f"Invalid Jest adapter input: {exc.message}") from exc
        return payload

    def build_command(
        self,
        selectors: list[str],
        ignore_paths: list[str] | None = None,
        marker: str | None = None,
        flags: list[str] | None = None,
        runner: str = "jest",
        coverage: bool = True,
        draft_selectors: list[str] | None = None,
    ) -> list[str]:
        """Build an allowlisted argv command (never shell strings)."""
        validated = self.build_input(
            selectors=selectors,
            ignore_paths=ignore_paths,
            marker=marker,
            flags=flags,
            runner=runner,
            draft_selectors=draft_selectors,
        )
        if validated["runner"] == "vitest":
            coverage_flags = (
                [
                    "--coverage.enabled",
                    "--coverage.reporter=json-summary",
                    "--coverage.reportsDirectory=/workspace/outputs/coverage",
                ]
                if coverage
                else []
            )
            argv = [
                self.manifest.command_template.executable,
                "vitest",
                "run",
                *validated["flags"],
                *coverage_flags,
                "--reporter=junit",
                f"--outputFile={validated['output_path']}",
            ]
            for rel in validated["ignore_paths"]:
                argv.append(f"--exclude={rel}")
            if validated["marker"]:
                argv.append(f"--testNamePattern={validated['marker']}")
        else:
            coverage_flags = (
                [
                    "--coverage",
                    "--coverageReporters=json-summary",
                    "--coverageDirectory=/workspace/outputs/coverage",
                ]
                if coverage
                else []
            )
            # Write Jest JSON results safely inside writable /workspace/outputs
            argv = [
                self.manifest.command_template.executable,
                *self.manifest.command_template.base_args,
                *validated["flags"],
                *coverage_flags,
                "--json",
                f"--outputFile={validated['json_output_path']}",
            ]
            for rel in validated["ignore_paths"]:
                argv.append(f"--testPathIgnorePatterns={rel}")
            if validated["marker"]:
                argv.append(f"--testNamePattern={validated['marker']}")
        argv.extend(validated["selectors"])
        argv.extend(validated.get("draft_selectors", []))
        return validate_command_args(self.manifest, argv, allow_draft_selectors=bool(validated.get("draft_selectors")))

    def extract_tool_version(
        self,
        stdout: str,
        worker_meta_bytes: bytes | None = None,
    ) -> str:
        """Extract exact Jest/Vitest version from worker metadata or output."""
        if worker_meta_bytes:
            try:
                meta = json.loads(worker_meta_bytes.decode("utf-8"))
                if not isinstance(meta, dict):
                    meta = {}
                ver = meta.get("jest_version") or meta.get("vitest_version")
                if isinstance(ver, str) and ver.strip():
                    return ver.strip()[:64]
            except (UnicodeDecodeError, json.JSONDecodeError):
                pass
        # Fallback: try to parse from stdout
        import re
        match = re.search(r"jest@(\d+\.\d+\.\d+)|vitest@(\d+\.\d+\.\d+)", stdout)
        if match:
            return match.group(1) or match.group(2)
        return self.manifest.tool_version

    def parse_output(
        self,
        *,
        exit_code: int,
        duration_seconds: float,
        stdout: str,
        stderr: str,
        junit_xml_bytes: bytes | None,
        timed_out: bool = False,
        killed: bool = False,
        cancelled: bool = False,
        worker_meta_bytes: bytes | None = None,
        artifact_refs: dict[str, Any] | None = None,
        extra_canaries: tuple = (),
        runner: str | None = None,
        jest_json_bytes: bytes | None = None,
    ) -> JestExecutionOutput:
        """Validate execution evidence and map deterministically to JestExecutionOutput."""
        tool_version = self.extract_tool_version(stdout, worker_meta_bytes)
        detected_tool = (
            runner
            if runner in {"jest", "vitest"}
            else ("vitest" if "vitest" in stdout.lower() else "jest")
        )
        refs = dict(artifact_refs or {})

        if cancelled:
            return JestExecutionOutput(
                adapter_id=self.manifest.adapter_id,
                adapter_version=self.manifest.adapter_version,
                tool_name=detected_tool,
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
            return JestExecutionOutput(
                adapter_id=self.manifest.adapter_id,
                adapter_version=self.manifest.adapter_version,
                tool_name=detected_tool,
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
            return JestExecutionOutput(
                adapter_id=self.manifest.adapter_id,
                adapter_version=self.manifest.adapter_version,
                tool_name=detected_tool,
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

        # Try to parse JUnit XML first
        summary = None
        if junit_xml_bytes is not None:
            try:
                summary = parse_junit_xml(
                    junit_xml_bytes,
                    max_bytes=self.manifest.limits.junit_max_bytes,
                    extra_canaries=extra_canaries,
                )
            except JUnitValidationError:
                # JUnit XML invalid, will try Jest JSON fallback
                pass

        # If JUnit XML not available or invalid, fall back to Jest --json results
        if summary is None and jest_json_bytes is not None:
            summary = parse_jest_json(
                jest_json_bytes,
                max_bytes=self.manifest.limits.junit_max_bytes,
                extra_canaries=extra_canaries,
            )

        if summary is None:
            # No valid JUnit XML or JSON fallback - return error
            return JestExecutionOutput(
                adapter_id=self.manifest.adapter_id,
                adapter_version=self.manifest.adapter_version,
                tool_name=detected_tool,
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
                failure_reason=(f"Required JUnit XML evidence is missing or invalid (exit_code={exit_code})"
                                + _output_tail(stdout, stderr, extra_canaries)),
                cases=[],
                artifact_refs=refs,
            )

        failure_reason: str | None = None
        if exit_code == 0:
            if summary.tests_total == 0:
                raw_outcome = "no_tests_collected"
                failure_reason = "No tests collected; cannot treat empty collection as passed"
            elif summary.failures_count > 0 or summary.errors_count > 0:
                raw_outcome = "malformed_output"
                failure_reason = "Exit code 0 conflicts with JUnit failure/error counts"
            elif summary.tests_executed == 0:
                raw_outcome = "all_skipped"
                failure_reason = "All collected tests were skipped; 0 assertions executed"
            else:
                raw_outcome = "passed"
        elif exit_code == 1:
            if summary.failures_count > 0:
                raw_outcome = "failed"
                failure_reason = (f"{summary.failures_count} test failure(s) reported"
                                  + _first_failure_sample(summary.cases))
            elif summary.errors_count > 0:
                raw_outcome = "error"
                failure_reason = (f"{summary.errors_count} test error(s) reported"
                                  + _first_failure_sample(summary.cases))
            elif summary.tests_total == 0:
                raw_outcome = "no_tests_collected"
                failure_reason = "No tests collected; cannot treat empty collection as passed"
            else:
                raw_outcome = "malformed_output"
                failure_reason = "Exit code 1 with zero failures and zero errors in JUnit XML"
        else:
            raw_outcome = "error"
            failure_reason = f"Jest/Vitest exited with code {exit_code}"

        return JestExecutionOutput(
            adapter_id=self.manifest.adapter_id,
            adapter_version=self.manifest.adapter_version,
            tool_name=detected_tool,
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
            junit_valid=True,
            failure_reason=failure_reason,
            cases=[case.to_dict() for case in summary.cases],
            artifact_refs=refs,
        )
