"""Playwright adapter for browser/UI testing with accessibility checks."""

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
from asta.fs_utils import has_pruned_file

DOCTypes_OR_ENTITY_RE = re.compile(rb"<!\s*(DOCTYPE|ENTITY)\b", re.IGNORECASE)
MAX_CASE_TEXT_CHARS = 2000
_AXE_IMPACTS = frozenset({"critical", "serious", "moderate", "minor"})
_SHARD_RE = re.compile(r"^(\d+)/(\d+)$")


def parse_axe_results(data: Any) -> list[dict[str, Any]]:
    """Normalize axe-core JSON results into deterministic violation records.

    Each violation keeps the axe rule id as ``rule_id`` and preserves the
    axe ``impact`` vocabulary (critical/serious/moderate/minor) as severity.
    """
    if not isinstance(data, dict):
        raise ValueError("axe results must be a JSON object")
    violations = data.get("violations", [])
    if not isinstance(violations, list):
        raise ValueError("axe results 'violations' must be an array")
    findings: list[dict[str, Any]] = []
    for item in violations:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        impact = str(item.get("impact") or "unknown").lower()
        severity = impact if impact in _AXE_IMPACTS else "unknown"
        nodes = item.get("nodes") if isinstance(item.get("nodes"), list) else []
        target: list[str] = []
        if nodes and isinstance(nodes[0], dict):
            raw_target = nodes[0].get("target") or []
            if isinstance(raw_target, list):
                for part in raw_target:
                    if isinstance(part, str):
                        target.append(part)
                    elif isinstance(part, list):
                        target.extend(str(p) for p in part if isinstance(p, str))
        findings.append(
            {
                "rule_id": str(item["id"]),
                "severity": severity,
                "description": str(item.get("description") or item.get("help") or ""),
                "help_url": str(item.get("helpUrl") or ""),
                "node_count": len(nodes),
                "target": target,
            }
        )
    findings.sort(key=lambda f: (-f["node_count"], f["rule_id"]))
    return findings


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
class PlaywrightExecutionOutput:
    """Schema-validated raw evidence returned by PlaywrightAdapter."""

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
    axe_violations: list[dict[str, Any]] = field(default_factory=list)
    accessibility_violations: int = 0
    layout_defects: list[dict[str, Any]] = field(default_factory=list)
    visual_diffs: list[dict[str, Any]] = field(default_factory=list)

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


def parse_junit_xml(
    xml_bytes: bytes,
    max_bytes: int = 10 * 1024 * 1024,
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


PLAYWRIGHT_ADAPTER_MANIFEST = validate_manifest(
    {
        "adapter_id": "playwright_adapter",
        "contract_version": "1.0.0",
        "adapter_version": "1.0.0",
        "capabilities": ("playwright_ui", "playwright_accessibility"),
        "taxonomy_tags": (
            ("test_levels", ("system", "ui", "accessibility")),
            ("domains", ("frontend", "ui")),
            ("techniques", ("browser_test", "accessibility_test", "e2e_test")),
            ("validation_intents", ("functional_correctness", "accessibility_compliance", "ui_regression")),
        ),
        "applicability_signals": (
            {
                "name": "playwright_config",
                "category": "tool",
                "required": True,
                "description": "Playwright configuration (playwright.config.ts, playwright.config.js)",
            },
            {
                "name": "ui_test_files",
                "category": "test_file",
                "required": True,
                "description": "Playwright test files (*.spec.ts, *.spec.js)",
            },
            {
                "name": "accessibility_check",
                "category": "accessibility",
                "required": False,
                "description": "axe-core accessibility testing enabled",
            },
        ),
        "support_state": "supported",
        "risk_class": "Safe",
        "prerequisites": ("docker-worker", "node>=18.0.0", "npm>=9.0.0", "playwright>=1.40.0"),
        "tool_name": "playwright",
        "tool_version": ">=1.40.0",
        "license": "MIT",
        "supported_os": ("linux",),
        "supported_runtime": "node>=18.0.0",
        "command_template": {
            "executable": "npx",
            "base_args": ["playwright", "test"],
            "allowed_flags": [
                "--reporter=", "--output=",
                "--project=", "--grep=", "--grep-invert=", "--retries=",
                "--workers=", "--timeout=", "--global-timeout=", "--max-failures=",
                "--update-snapshots", "--trace=", "--trace-dir=", "--screenshot=",
                "--video=", "--json", "--output-file=", "--shard=",
                "--ignore=",
            ],
            "allow_shell": False,
        },
        "input_schema": {
            "type": "object",
            "required": ["flags", "output_path"],
            "properties": {
                "selectors": {"type": "array", "minItems": 0, "items": {"type": "string"}},
                "draft_selectors": {"type": "array", "minItems": 0, "items": {"type": "string"}},
                "ignore_paths": {"type": "array", "items": {"type": "string"}},
                "marker": {"type": ["string", "null"]},
                "flags": {"type": "array", "items": {"type": "string"}},
                "output_path": {"type": "string", "const": "/workspace/outputs/junit.xml"},
                "accessibility": {"type": "boolean", "default": True},
                "viewport": {"type": "array", "items": {"type": "integer"}},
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
                "adapter_id": {"type": "string", "const": "playwright_adapter"},
                "adapter_version": {"type": "string"},
                "tool_name": {"type": "string", "const": "playwright"},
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
                "axe_violations": {"type": "array", "items": {"type": "object"}},
                "accessibility_violations": {"type": "integer", "minimum": 0},
                "layout_defects": {"type": "array", "items": {"type": "object"}},
                "visual_diffs": {"type": "array", "items": {"type": "object"}},
            },
            "additionalProperties": False,
        },
        "evidence_mapping": {
            "passed_with_tests": "Passed",
            "failed_with_assertions": "Failed",
            "no_tests_collected": "Skipped",
            "all_tests_skipped": "Skipped",
            "malformed_or_missing_junit": "Error",
            "playwright_internal_error": "Error",
            "timeout_default": "Error",
            "timeout_assertion": "Failed",
            "accessibility_violations": "Failed",
            "layout_defect": "Failed",
            "visual_regression": "Failed",
        },
        "limits": {
            "timeout_seconds": 600,
            "cpu_cores": 2.0,
            "memory_mb": 4096,
            "disk_mb": 2048,
            "max_processes": 256,
            "output_mb": 50,
            "junit_max_bytes": 10 * 1024 * 1024,
        },
        "unsupported_conditions": (
            "No playwright.config.ts/js found",
            "No Playwright test files found",
            "Node.js version < 18.0.0",
            "Playwright version < 1.40.0",
            "Non-overlapping selector unavailable",
        ),
    }
)


class PlaywrightAdapter(BaseAdapter):
    """Adapter for running Playwright tests with accessibility checks."""

    def __init__(self, manifest: AdapterManifest = PLAYWRIGHT_ADAPTER_MANIFEST) -> None:
        self._manifest = manifest

    @property
    def manifest(self) -> AdapterManifest:
        return self._manifest

    def is_applicable(self, signals: dict[str, Any]) -> bool:
        """Check if Playwright adapter is applicable given the project signals."""
        return (
            signals.get("playwright_config", False)
            and signals.get("ui_test_files", False)
        )

    def detect(self, project_path: Path) -> bool:
        """Detect if this adapter is applicable to the project."""
        return (
            (project_path / "playwright.config.ts").exists()
            or (project_path / "playwright.config.js").exists()
            or (project_path / "playwright.config.mjs").exists()
        ) and has_pruned_file(project_path, ("*.spec.ts", "*.spec.js"))

    def build_input(
        self,
        selectors: list[str],
        ignore_paths: list[str] | None = None,
        marker: str | None = None,
        flags: list[str] | None = None,
        accessibility: bool = True,
        viewport: list[int] | None = None,
        draft_selectors: list[str] | None = None,
    ) -> dict[str, Any]:
        """Validate and normalize structured adapter inputs.

        Note: ``accessibility`` defaults to ``True`` for backward compatibility;
        callers running non-accessibility checks must pass ``accessibility=False`` explicitly.
        """
        if not selectors and not draft_selectors:
            raise ManifestValidationError("At least one test selector or draft selector is required")
        checked_selectors = [validate_relative_selector(sel) for sel in selectors]
        checked_draft_selectors = [validate_draft_selector(sel) for sel in (draft_selectors or [])]
        checked_ignores = [validate_relative_selector(p) for p in (ignore_paths or [])]
        checked_marker = validate_marker_expression(marker) if marker else None
        checked_flags = list(flags) if flags is not None else []

        payload: dict[str, Any] = {
            "selectors": checked_selectors,
            "draft_selectors": checked_draft_selectors,
            "ignore_paths": checked_ignores,
            "marker": checked_marker,
            "flags": checked_flags,
            "output_path": "/workspace/outputs/junit.xml",
            "accessibility": accessibility,
            "viewport": viewport or [1280, 720],
        }
        try:
            jsonschema.validate(instance=payload, schema=self.manifest.input_schema)
        except jsonschema.ValidationError as exc:
            raise ManifestValidationError(f"Invalid Playwright adapter input: {exc.message}") from exc
        return payload

    def build_command(
        self,
        selectors: list[str],
        ignore_paths: list[str] | None = None,
        marker: str | None = None,
        flags: list[str] | None = None,
        accessibility: bool = True,
        viewport: list[int] | None = None,
        shard: str | None = None,
        draft_selectors: list[str] | None = None,
    ) -> list[str]:
        """Build an allowlisted argv command (never shell strings).

        Note: ``accessibility`` defaults to ``True`` for backward compatibility;
        callers running non-accessibility checks must pass ``accessibility=False`` explicitly.
        """
        validated = self.build_input(
            selectors=selectors,
            ignore_paths=ignore_paths,
            marker=marker,
            flags=flags,
            accessibility=accessibility,
            viewport=viewport,
            draft_selectors=draft_selectors,
        )
        if shard is not None:
            match = _SHARD_RE.match(shard)
            if not match:
                raise ManifestValidationError(f"Invalid Playwright shard: {shard!r}")
            current, total = int(match.group(1)), int(match.group(2))
            if total < 1 or current < 1 or current > total:
                raise ManifestValidationError(f"Invalid Playwright shard: {shard!r}")
        argv = [
            self.manifest.command_template.executable,
            *self.manifest.command_template.base_args,
            *validated["flags"],
            "--reporter=junit",
            "--output=/workspace/outputs/pw_artifacts",
            "--screenshot=only-on-failure",
            "--trace=retain-on-failure",
        ]
        if shard is not None:
            argv.append(f"--shard={shard}")
        for rel in validated["ignore_paths"]:
            argv.append(f"--ignore={rel}")
        if validated["marker"]:
            argv.append(f"--grep={validated['marker']}")
        # Wire accessibility flag
        if validated.get("accessibility"):
            argv.append("--grep=@accessibility")
        argv.extend(validated["selectors"])
        argv.extend(validated.get("draft_selectors", []))
        return validate_command_args(self.manifest, argv, allow_draft_selectors=bool(validated.get("draft_selectors")))

    def extract_tool_version(
        self,
        stdout: str,
        worker_meta_bytes: bytes | None = None,
    ) -> str:
        """Extract exact Playwright version from worker metadata or output."""
        if worker_meta_bytes:
            try:
                meta = json.loads(worker_meta_bytes.decode("utf-8"))
                if not isinstance(meta, dict):
                    meta = {}
                ver = meta.get("playwright_version")
                if isinstance(ver, str) and ver.strip():
                    return ver.strip()[:64]
            except (UnicodeDecodeError, json.JSONDecodeError):
                pass
        # Fallback: try to parse from stdout
        import re
        match = re.search(r"playwright@(\d+\.\d+\.\d+)|Playwright\s+v?(\d+\.\d+\.\d+)", stdout)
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
        axe_json_bytes: bytes | None = None,
        axe_required: bool = False,
    ) -> PlaywrightExecutionOutput:
        """Validate execution evidence and map deterministically to PlaywrightExecutionOutput."""
        tool_version = self.extract_tool_version(stdout, worker_meta_bytes)
        refs = dict(artifact_refs or {})
        axe_violations: list[dict[str, Any]] = []
        axe_parse_failed = False
        if axe_json_bytes:
            try:
                axe_violations = parse_axe_results(
                    json.loads(axe_json_bytes.decode("utf-8"))
                )
            except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError):
                axe_violations = []
                axe_parse_failed = True  # malformed axe evidence never changes the JUnit verdict (unless required)

        if cancelled:
            return PlaywrightExecutionOutput(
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
            return PlaywrightExecutionOutput(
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
            return PlaywrightExecutionOutput(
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

        if junit_xml_bytes is None:
            return PlaywrightExecutionOutput(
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
                failure_reason=f"Required JUnit XML evidence is missing (exit_code={exit_code})",
                cases=[],
                artifact_refs=refs,
            )

        try:
            summary = parse_junit_xml(
                junit_xml_bytes,
                max_bytes=self.manifest.limits.junit_max_bytes,
                extra_canaries=extra_canaries,
            )
        except JUnitValidationError as exc:
            return PlaywrightExecutionOutput(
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
                failure_reason=str(exc),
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
                failure_reason = f"{summary.failures_count} test failure(s) reported"
            elif summary.errors_count > 0:
                raw_outcome = "error"
                failure_reason = f"{summary.errors_count} test error(s) reported"
            elif summary.tests_total == 0:
                raw_outcome = "no_tests_collected"
                failure_reason = "No tests collected; cannot treat empty collection as passed"
            else:
                raw_outcome = "malformed_output"
                failure_reason = "Exit code 1 with zero failures and zero errors in JUnit XML"
        else:
            raw_outcome = "error"
            failure_reason = f"Playwright exited with code {exit_code}"

        if axe_violations and raw_outcome == "passed":
            # Manifest evidence_mapping: accessibility_violations -> Failed.
            rule_ids = ", ".join(v["rule_id"] for v in axe_violations[:5])
            raw_outcome = "accessibility_violations"
            failure_reason = (
                f"Accessibility violations ({len(axe_violations)} rule(s)): {rule_ids}"
            )
        elif axe_required and raw_outcome == "passed" and (axe_parse_failed or not axe_json_bytes):
            # Fail closed: an accessibility check with missing/malformed axe
            # evidence (oversize, truncated, never emitted) must not pass.
            raw_outcome = "malformed_output"
            failure_reason = "Required axe accessibility evidence is missing or malformed"

        return PlaywrightExecutionOutput(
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
            junit_valid=True,
            failure_reason=failure_reason,
            cases=[case.to_dict() for case in summary.cases],
            artifact_refs=refs,
            axe_violations=axe_violations,
            accessibility_violations=len(axe_violations),
        )
