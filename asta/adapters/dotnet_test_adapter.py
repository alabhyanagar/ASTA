"""DotNet test adapter for .NET projects."""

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
    validate_manifest,
    validate_relative_selector,
)
from asta.audit import SecretRedactor
from asta.fs_utils import has_pruned_file

DOCTypes_OR_ENTITY_RE = re.compile(rb"<!\s*(DOCTYPE|ENTITY)\b", re.IGNORECASE)
MAX_CASE_TEXT_CHARS = 2000


class TRXValidationError(ValueError):
    """Raised when TRX XML is oversized, unsafe (DTD/XXE), or malformed."""


@dataclass(frozen=True)
class TRXCaseResult:
    """Structured result for a single test case parsed from TRX XML."""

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
class TRXSummary:
    """Validated summary parsed from TRX XML."""

    tests_total: int
    failures_count: int
    errors_count: int
    skipped_count: int
    passed_count: int
    tests_executed: int
    cases: tuple = ()


@dataclass(frozen=True)
class DotNetTestExecutionOutput:
    """Schema-validated raw evidence returned by DotNetTestAdapter."""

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
        raise TRXValidationError(
            f"Invalid integer for TRX attribute '{field_name}': {raw!r}"
        ) from exc
    if value < 0:
        raise TRXValidationError(f"Negative TRX count '{field_name}': {value}")
    return value


def _parse_non_negative_float(raw: str | None, field_name: str) -> float:
    if raw is None:
        return 0.0
    try:
        value = float(raw)
    except ValueError as exc:
        raise TRXValidationError(
            f"Invalid float for TRX attribute '{field_name}': {raw!r}"
        ) from exc
    if value < 0.0:
        raise TRXValidationError(f"Negative TRX duration '{field_name}': {value}")
    return value


def _redact_and_bound(text: str, extra_canaries: tuple = ()) -> str:
    """Redact secrets and bound text length."""
    redacted, _ = SecretRedactor.redact_text(text, extra_canaries=extra_canaries)
    if len(redacted) > MAX_CASE_TEXT_CHARS:
        return redacted[:MAX_CASE_TEXT_CHARS] + "...[TRUNCATED]"
    return redacted


def parse_trx_xml(
    xml_bytes: bytes,
    max_bytes: int = 5 * 1024 * 1024,
    extra_canaries: tuple = (),
) -> TRXSummary:
    """Safely parse and validate TRX XML bytes with XXE/DTD disabled and size limits."""
    if not isinstance(xml_bytes, (bytes, bytearray)) or not xml_bytes.strip():
        raise TRXValidationError("TRX XML output is empty or missing")
    if len(xml_bytes) > max_bytes:
        raise TRXValidationError(
            f"TRX XML exceeds size limit ({len(xml_bytes)} > {max_bytes} bytes)"
        )
    if DOCTypes_OR_ENTITY_RE.search(xml_bytes):
        raise TRXValidationError("TRX XML contains disallowed DOCTYPE or ENTITY declarations")

    try:
        xml_text = xml_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise TRXValidationError(f"TRX XML is not valid UTF-8: {exc}") from exc

    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise TRXValidationError(f"Malformed TRX XML: {exc}") from exc

    # TRX namespace
    ns = {"trx": "http://microsoft.com/schemas/VisualStudio/TeamTest/2010"}

    # Find UnitTestResult elements
    results = root.findall(".//trx:UnitTestResult", ns)
    if not results:
        # Try without namespace
        results = root.findall(".//UnitTestResult")

    total_count = 0
    failed_count = 0
    error_count = 0
    skipped_count = 0
    cases: list[TRXCaseResult] = []

    for result in results:
        total_count += 1
        test_id = result.get("testId", "")
        outcome = result.get("outcome", "").lower()
        duration_str = result.get("duration", "00:00:00")

        # Parse duration
        try:
            parts = duration_str.split(":")
            if len(parts) == 3:
                hours, minutes, seconds = parts
                elapsed = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
            else:
                elapsed = float(duration_str)
        except (ValueError, AttributeError):
            elapsed = 0.0

        # Get test details (never interpolate target-controlled ids into XPath)
        test_def = next(
            (
                el
                for el in root.iter()
                if el.tag.rsplit("}", 1)[-1] == "UnitTest" and el.get("id") == test_id
            ),
            None,
        )

        classname = ""
        name = ""
        if test_def is not None:
            name = test_def.get("name", "")
            execution = test_def.find("trx:Execution", ns) or test_def.find("Execution")
            if execution is not None:
                classname = execution.get("id", "")

        if outcome == "passed":
            pass
        elif outcome == "failed":
            failed_count += 1
        elif outcome == "error":
            error_count += 1
        elif outcome in ("timeout", "aborted", "disconnected"):
            # Classify timeout/aborted/disconnected as failures/errors
            failed_count += 1
        elif outcome in ("skipped", "notexecuted", "pending", "inprogress"):
            skipped_count += 1
        else:
            outcome = "error"
            error_count += 1

        # Get error info
        msg = ""
        details = ""
        if outcome in ("failed", "error", "timeout", "aborted", "disconnected"):
            output = result.find("trx:Output", ns)
            if output is None:
                output = result.find("Output")
            if output is not None:
                error_info = output.find("trx:ErrorInfo", ns)
                if error_info is None:
                    error_info = output.find("ErrorInfo")
                if error_info is not None:
                    raw_msg = error_info.findtext("trx:Message", default="", namespaces=ns)
                    if not raw_msg:
                        raw_msg = error_info.findtext("Message", default="") or ""
                    raw_trace = error_info.findtext("trx:StackTrace", default="", namespaces=ns)
                    if not raw_trace:
                        raw_trace = error_info.findtext("StackTrace", default="") or ""
                    msg = _redact_and_bound(raw_msg, extra_canaries)
                    details = _redact_and_bound(raw_trace, extra_canaries)

        cases.append(
            TRXCaseResult(
                classname=classname,
                name=name,
                outcome=outcome,
                time_seconds=elapsed,
                message=msg,
                details=details,
            )
        )

    passed_count = total_count - failed_count - error_count - skipped_count
    tests_executed = total_count - skipped_count

    return TRXSummary(
        tests_total=total_count,
        failures_count=failed_count,
        errors_count=error_count,
        skipped_count=skipped_count,
        passed_count=passed_count,
        tests_executed=tests_executed,
        cases=tuple(cases),
    )


DOTNET_TEST_ADAPTER_MANIFEST = validate_manifest(
    {
        "adapter_id": "dotnet_test_adapter",
        "contract_version": "1.0.0",
        "adapter_version": "1.0.0",
        "capabilities": ("dotnet_unit", "dotnet_integration"),
        "taxonomy_tags": (
            ("test_levels", ("unit", "integration")),
            ("domains", ("backend", "library", "cli")),
            ("techniques", ("unit_test", "integration_test")),
            ("validation_intents", ("functional_correctness", "regression_prevention")),
        ),
        "applicability_signals": (
            {
                "name": "dotnet_manifest",
                "category": "manifest",
                "required": True,
                "description": ".NET project manifest (csproj, sln)",
            },
            {
                "name": "dotnet_test_files",
                "category": "test_file",
                "required": True,
                "description": "C#/F# test files (*Tests.cs, *Tests.fs)",
            },
        ),
        "support_state": "supported",
        "risk_class": "Safe",
        "prerequisites": ("docker-worker", "dotnet>=8.0.0"),
        "tool_name": "dotnet",
        "tool_version": ">=8.0.0",
        "license": "MIT",
        "supported_os": ("linux",),
        "supported_runtime": "dotnet>=8.0.0",
        "command_template": {
            "executable": "dotnet",
            "base_args": ["test"],
            "allowed_flags": [
                "--no-restore", "--no-build", "--configuration=",
                "--filter=", "--logger=", "--results-directory=",
                "--collect:", "--settings=", "--blame", "--blame-crash",
                "--blame-hang", "--blame-hang-timeout=", "--diag=",
                "--no-restore", "--no-build", "--interactive",
                "--filter=", "--list-tests", "--list-targets",
                "-p:BaseIntermediateOutputPath=",
                "-p:OutputPath=",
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
                "output_path": {"type": "string", "const": "/workspace/outputs/test_results.trx"},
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
                "adapter_id": {"type": "string", "const": "dotnet_test_adapter"},
                "adapter_version": {"type": "string"},
                "tool_name": {"type": "string", "const": "dotnet"},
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
            "malformed_or_missing_trx": "Error",
            "dotnet_internal_error": "Error",
            "timeout_default": "Error",
            "timeout_assertion": "Failed",
        },
        "limits": {
            "timeout_seconds": 300,
            "cpu_cores": 2.0,
            "memory_mb": 2048,
            "disk_mb": 512,
            "max_processes": 192,
            "output_mb": 10,
            "junit_max_bytes": 5 * 1024 * 1024,
        },
        "unsupported_conditions": (
            "No .NET project manifest found (csproj, sln)",
            "No test files found",
            ".NET SDK version < 8.0.0",
            "Non-overlapping selector unavailable",
        ),
    }
)


class DotNetTestAdapter(BaseAdapter):
    """Adapter for running .NET tests inside the isolated Docker worker."""

    def __init__(self, manifest: AdapterManifest = DOTNET_TEST_ADAPTER_MANIFEST) -> None:
        self._manifest = manifest

    @property
    def manifest(self) -> AdapterManifest:
        return self._manifest

    def is_applicable(self, signals: dict[str, Any]) -> bool:
        """Check if .NET test adapter is applicable given the project signals."""
        return (
            signals.get("dotnet_manifest", False)
            and signals.get("dotnet_test_files", False)
        )

    def detect(self, project_path: Path) -> bool:
        """Detect if this adapter is applicable to the project."""
        has_manifest = has_pruned_file(project_path, ("*.csproj", "*.sln"))
        has_tests = has_pruned_file(project_path, ("*Tests.cs", "*Tests.fs"))
        return has_manifest and has_tests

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
            "output_path": "/workspace/outputs/test_results.trx",
        }
        try:
            jsonschema.validate(instance=payload, schema=self.manifest.input_schema)
        except jsonschema.ValidationError as exc:
            raise ManifestValidationError(f"Invalid .NET test adapter input: {exc.message}") from exc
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
            *validated["flags"],
            "--logger=trx",
            "--results-directory=/workspace/outputs",
            "-p:BaseIntermediateOutputPath=/workspace/outputs/obj/",
            "-p:OutputPath=/workspace/outputs/bin/",
        ]
        for rel in validated["ignore_paths"]:
            argv.append(f"--filter=FullyQualifiedName!~{rel}")
        argv.extend(validated["selectors"])
        return validate_command_args(self.manifest, argv)

    def extract_tool_version(
        self,
        stdout: str,
        worker_meta_bytes: bytes | None = None,
    ) -> str:
        """Extract exact .NET version from worker metadata or output."""
        if worker_meta_bytes:
            try:
                meta = json.loads(worker_meta_bytes.decode("utf-8"))
                if not isinstance(meta, dict):
                    meta = {}
                ver = meta.get("dotnet_version")
                if isinstance(ver, str) and ver.strip():
                    return ver.strip()[:64]
            except (UnicodeDecodeError, json.JSONDecodeError):
                pass
        # Fallback: try to parse from stdout
        import re
        match = re.search(r"\.NET\s+(\d+\.\d+(\.\d+)?)", stdout)
        if match:
            return match.group(1)
        match = re.search(r"dotnet\s+version\s+(\d+\.\d+(\.\d+)?)", stdout)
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
        extra_canaries: tuple = (),
    ) -> DotNetTestExecutionOutput:
        """Validate execution evidence and map deterministically to DotNetTestExecutionOutput."""
        tool_version = self.extract_tool_version(stdout, worker_meta_bytes)
        refs = dict(artifact_refs or {})

        if cancelled:
            return DotNetTestExecutionOutput(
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
            return DotNetTestExecutionOutput(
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
            return DotNetTestExecutionOutput(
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
            return DotNetTestExecutionOutput(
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
                failure_reason=f"Required TRX XML evidence is missing (exit_code={exit_code})",
                cases=[],
                artifact_refs=refs,
            )

        try:
            summary = parse_trx_xml(
                junit_xml_bytes,
                max_bytes=self.manifest.limits.junit_max_bytes,
                extra_canaries=extra_canaries,
            )
        except TRXValidationError as exc:
            return DotNetTestExecutionOutput(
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
                failure_reason = "Exit code 0 conflicts with failure/error counts"
            elif summary.tests_executed == 0:
                raw_outcome = "all_skipped"
                failure_reason = "All collected tests were skipped; 0 assertions executed"
            else:
                raw_outcome = "passed"
        else:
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
                raw_outcome = "error"
                failure_reason = f"dotnet test exited with code {exit_code}"

        return DotNetTestExecutionOutput(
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
