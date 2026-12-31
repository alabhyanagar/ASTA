"""Pytest execution adapter and deterministic output mapper (ASTA-061, ASTA-063)."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import jsonschema

from asta.adapters.base import BaseAdapter
from asta.adapters.manifest import (
    PYTEST_ADAPTER_MANIFEST,
    AdapterManifest,
    ManifestValidationError,
    validate_command_args,
    validate_draft_selector,
    validate_marker_expression,
    validate_relative_selector,
)
from asta.audit import SecretRedactor

DOCTYPE_OR_ENTITY_RE = re.compile(rb"<!\s*(DOCTYPE|ENTITY)\b", re.IGNORECASE)
PYTEST_HEADER_VERSION_RE = re.compile(r"\bpytest[- ]([0-9]+\.[0-9]+(?:\.[0-9]+)?)\b")
MAX_CASE_TEXT_CHARS = 2000


class JUnitValidationError(ValueError):
    """Raised when JUnit XML is oversized, unsafe (DTD/XXE), or malformed."""


@dataclass(frozen=True)
class PytestCaseResult:
    """Structured result for a single test case parsed from JUnit XML."""

    classname: str
    name: str
    outcome: str  # passed | failed | error | skipped
    time_seconds: float
    message: str = ""
    details: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class PytestJUnitSummary:
    """Validated summary parsed from JUnit XML."""

    tests_total: int
    failures_count: int
    errors_count: int
    skipped_count: int
    passed_count: int
    tests_executed: int
    cases: tuple[PytestCaseResult, ...] = ()


@dataclass(frozen=True)
class PytestExecutionOutput:
    """Schema-validated raw evidence returned by PytestAdapter (never assigns verdict)."""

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
        data = asdict(self)
        jsonschema.validate(instance=data, schema=PYTEST_ADAPTER_MANIFEST.output_schema)
        return data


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


def _redact_and_bound(text: str, extra_canaries: tuple[str, ...] = ()) -> str:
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
    extra_canaries: tuple[str, ...] = (),
) -> PytestJUnitSummary:
    """Safely parse and validate JUnit XML bytes with XXE/DTD disabled and size limits."""
    if not isinstance(xml_bytes, (bytes, bytearray)) or not xml_bytes.strip():
        raise JUnitValidationError("JUnit XML output is empty or missing")
    if len(xml_bytes) > max_bytes:
        raise JUnitValidationError(
            f"JUnit XML exceeds size limit ({len(xml_bytes)} > {max_bytes} bytes)"
        )
    if DOCTYPE_OR_ENTITY_RE.search(bytes(xml_bytes)):
        raise JUnitValidationError("JUnit XML contains disallowed DOCTYPE or ENTITY declarations")

    try:
        xml_text = bytes(xml_bytes).decode("utf-8")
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
    cases: list[PytestCaseResult] = []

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
                PytestCaseResult(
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
    return PytestJUnitSummary(
        tests_total=total_attr_sum,
        failures_count=failures_attr_sum,
        errors_count=errors_attr_sum,
        skipped_count=skipped_attr_sum,
        passed_count=passed_count,
        tests_executed=tests_executed,
        cases=tuple(cases),
    )


class PytestAdapter(BaseAdapter):
    """Adapter for running approved pytest checks inside the isolated Docker worker."""

    def __init__(self, manifest: AdapterManifest = PYTEST_ADAPTER_MANIFEST) -> None:
        self._manifest = manifest

    @property
    def manifest(self) -> AdapterManifest:
        return self._manifest

    def is_applicable(self, signals: dict[str, Any]) -> bool:
        """Check if pytest adapter is applicable given the project signals."""
        # Require Python project manifest and pytest configuration
        return (
            signals.get("python_manifest", False)
            and signals.get("pytest_config", False)
        )

    def detect(self, project_path: Path) -> bool:
        """Detect if this adapter is applicable to the project."""
        return (
            (project_path / "pyproject.toml").exists()
            or (project_path / "setup.py").exists()
            or (project_path / "requirements.txt").exists()
        ) and (
            (project_path / "pytest.ini").exists()
            or (project_path / "pyproject.toml").exists()
        )

    def build_input(
        self,
        selectors: list[str],
        ignore_paths: list[str] | None = None,
        marker: str | None = None,
        flags: list[str] | None = None,
        test_level: str | None = None,
        draft_selectors: list[str] | None = None,
    ) -> dict[str, Any]:
        """Validate and normalize structured adapter inputs."""
        if not selectors and not draft_selectors:
            raise ManifestValidationError("At least one pytest selector or draft selector is required")
        checked_selectors = [validate_relative_selector(sel) for sel in selectors]
        checked_draft_selectors = [validate_draft_selector(sel) for sel in (draft_selectors or [])]
        checked_ignores = [validate_relative_selector(p) for p in (ignore_paths or [])]
        checked_marker = validate_marker_expression(marker) if marker else None
        checked_flags = list(flags) if flags is not None else ["-q", "--tb=short"]

        payload: dict[str, Any] = {
            "selectors": checked_selectors,
            "draft_selectors": checked_draft_selectors,
            "ignore_paths": checked_ignores,
            "marker": checked_marker,
            "flags": checked_flags,
            "junit_xml_path": "/workspace/outputs/junit.xml",
            "test_level": test_level,
        }
        try:
            jsonschema.validate(instance=payload, schema=self.manifest.input_schema)
        except jsonschema.ValidationError as exc:
            raise ManifestValidationError(f"Invalid pytest adapter input: {exc.message}") from exc
        return payload

    def build_command(
        self,
        selectors: list[str],
        ignore_paths: list[str] | None = None,
        marker: str | None = None,
        flags: list[str] | None = None,
        test_level: str | None = None,
        coverage: bool = True,
        draft_selectors: list[str] | None = None,
    ) -> list[str]:
        """Build an allowlisted argv command (never shell strings)."""
        validated = self.build_input(
            selectors=selectors,
            ignore_paths=ignore_paths,
            marker=marker,
            flags=flags,
            test_level=test_level,
            draft_selectors=draft_selectors,
        )
        argv = [
            self.manifest.command_template.executable,
            *self.manifest.command_template.base_args,
            *validated["flags"],
            f"--junitxml={validated['junit_xml_path']}",
            "--basetemp=/workspace/outputs/pytest_tmp",
            "-o",
            "cache_dir=/workspace/outputs/.pytest_cache",
        ]
        if coverage:
            argv.extend(["--cov=.", "--cov-report=json:/workspace/outputs/coverage.json"])
        for rel in validated["ignore_paths"]:
            argv.append(f"--ignore={rel}")
        if validated["marker"]:
            argv.extend(["-m", validated["marker"]])
        if validated.get("test_level"):
            argv.extend(["-m", validated["test_level"]])
        argv.extend(validated["selectors"])
        argv.extend(validated.get("draft_selectors", []))
        return validate_command_args(self.manifest, argv, allow_draft_selectors=bool(validated.get("draft_selectors")))

    def extract_tool_version(
        self,
        stdout: str,
        worker_meta_bytes: bytes | None = None,
    ) -> str:
        """Extract exact pytest version from worker metadata or pytest output."""
        if worker_meta_bytes:
            try:
                meta = json.loads(worker_meta_bytes.decode("utf-8"))
                if not isinstance(meta, dict):
                    meta = {}
                ver = meta.get("pytest_version")
                if isinstance(ver, str) and ver.strip():
                    return ver.strip()[:64]
            except (UnicodeDecodeError, json.JSONDecodeError):
                pass
        match = PYTEST_HEADER_VERSION_RE.search(stdout or "")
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
        junit_xml_bytes: bytes | None,
        timed_out: bool = False,
        killed: bool = False,
        cancelled: bool = False,
        worker_meta_bytes: bytes | None = None,
        artifact_refs: dict[str, Any] | None = None,
        extra_canaries: tuple[str, ...] = (),
    ) -> PytestExecutionOutput:
        """Validate execution evidence and map deterministically to PytestExecutionOutput."""
        tool_version = self.extract_tool_version(stdout, worker_meta_bytes)
        refs = dict(artifact_refs or {})

        if cancelled:
            return PytestExecutionOutput(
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
            return PytestExecutionOutput(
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
            return PytestExecutionOutput(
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
            return PytestExecutionOutput(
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
                failure_reason=(f"Required JUnit XML evidence is missing (exit_code={exit_code})"
                                + _output_tail(stdout, stderr, extra_canaries)),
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
            return PytestExecutionOutput(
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
        if exit_code == 5:
            raw_outcome = "no_tests_collected"
            failure_reason = "No tests collected; cannot treat empty collection as passed"
        elif exit_code in (2, 3, 4):
            raw_outcome = "error"
            failure_reason = f"Pytest exited with collection/internal/usage error code {exit_code}"
        elif exit_code == 0:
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
                raw_outcome = "error"
                failure_reason = "Pytest exited with code 1 and recorded 0 tests in JUnit XML"
            else:
                raw_outcome = "malformed_output"
                failure_reason = "Exit code 1 with zero failures and zero errors in JUnit XML"
        else:
            raw_outcome = "error"
            failure_reason = f"Unexpected pytest exit code {exit_code}"

        return PytestExecutionOutput(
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
        )
