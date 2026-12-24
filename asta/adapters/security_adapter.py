"""Security scanners adapter (ASTA-213): SAST, secrets, dependency vulns.

Runs one fixed-argv scanner per check inside the dedicated offline security
worker (``asta-worker-security:1.1``). Findings are normalized to a single
shape, secret-bearing snippets are redacted before they can be stored, and
the deterministic outcome derives from finding severities — never from the
scanner's own exit-code conventions (each tool differs).

Severity policy: pip-audit JSON carries no CVSS severities and OSV entries
usually carry only ``database_specific.severity`` when present, so known
dependency vulnerabilities normalize to ``high`` (``critical`` when OSV
reports it). This is a declared policy, not a measurement: with
``fail_on_severity = "critical"`` only OSV-critical findings block.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from asta.adapters.base import BaseAdapter
from asta.adapters.manifest import (
    AdapterManifest,
    ManifestValidationError,
    validate_manifest,
)
from asta.audit import SecretRedactor
from asta.fs_utils import has_pruned_file

SECURITY_TOOLS = frozenset({"semgrep", "bandit", "gitleaks", "pip-audit", "osv-scanner"})

TOOL_CAPABILITY: dict[str, str] = {
    "semgrep": "security_sast",
    "bandit": "security_bandit",
    "gitleaks": "security_secrets",
    "pip-audit": "security_sca",
    "osv-scanner": "security_osv",
}

TOOL_OUTPUT_PATHS: dict[str, str] = {
    "semgrep": "/workspace/outputs/scan_semgrep.json",
    "bandit": "/workspace/outputs/scan_bandit.json",
    "gitleaks": "/workspace/outputs/scan_gitleaks.json",
    "pip-audit": "/workspace/outputs/scan_pip_audit.json",
    "osv-scanner": "/workspace/outputs/scan_osv.json",
}

_SEVERITY_RANK = {"info": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}


def _redact_snippet(text: Any, extra_canaries: tuple) -> str | None:
    if not isinstance(text, str) or not text.strip():
        return None
    redacted, _ = SecretRedactor.redact_text(text.strip(), extra_canaries=extra_canaries)
    return redacted[:500]


def _safe_line(value: Any) -> int | None:
    """Normalize a scanner line number: ints >= 1 only, everything else None."""
    if isinstance(value, bool):
        return None
    try:
        line = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return line if line >= 1 else None


def _strip_source_prefix(path: Any) -> str:
    """SARIF/report paths must be repo-relative, never container-absolute."""
    text = str(path or "")
    prefix = "/workspace/source/"
    if text.startswith(prefix):
        return text[len(prefix) :]
    return text


def _semgrep_snippet(lines: Any) -> Any:
    # semgrep 1.x emits extra.lines as a plain string in JSON output;
    # older shapes use an object carrying a snippet key.
    if isinstance(lines, str):
        return lines
    if isinstance(lines, dict):
        return lines.get("snippet")
    return None


def parse_semgrep_report(data: Any, *, extra_canaries: tuple = ()) -> list[dict[str, Any]]:
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        raise ValueError("semgrep report missing 'results' array")
    severity_map = {"ERROR": "high", "WARNING": "medium", "INFO": "info", "CRITICAL": "critical"}
    findings: list[dict[str, Any]] = []
    for item in data["results"]:
        if not isinstance(item, dict):
            continue
        extra = item.get("extra") if isinstance(item.get("extra"), dict) else {}
        start = item.get("start") if isinstance(item.get("start"), dict) else {}
        rule_id = str(item.get("check_id") or "semgrep.unknown")
        if rule_id.startswith("opt."):
            # Local --config files namespace ids as opt.<config-dir>.<rule-id>;
            # strip both segments back to the authored rule id.
            parts = rule_id.split(".", 2)
            if len(parts) == 3:
                rule_id = parts[2]
        findings.append(
            {
                "tool": "semgrep",
                "rule_id": rule_id,
                "severity": severity_map.get(str(extra.get("severity", "")).upper(), "high"),
                "title": str(extra.get("message") or rule_id),
                "file_path": _strip_source_prefix(item.get("path")),
                "line": _safe_line(start.get("line")),
                "snippet": _redact_snippet(_semgrep_snippet(extra.get("lines")), extra_canaries),
            }
        )
    return findings


def parse_bandit_report(data: Any, *, extra_canaries: tuple = ()) -> list[dict[str, Any]]:
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        raise ValueError("bandit report missing 'results' array")
    findings: list[dict[str, Any]] = []
    for item in data["results"]:
        if not isinstance(item, dict):
            continue
        rule_id = str(item.get("test_id") or "bandit.unknown")
        findings.append(
            {
                "tool": "bandit",
                "rule_id": rule_id,
                "severity": str(item.get("issue_severity") or "high").lower() if str(item.get("issue_severity") or "").lower() in {"critical","high","medium","low","info"} else "high",
                "title": str(item.get("issue_text") or rule_id),
                "file_path": _strip_source_prefix(item.get("filename")),
                "line": _safe_line(item.get("line_number")),
                "snippet": _redact_snippet(item.get("code"), extra_canaries),
            }
        )
    return findings


def parse_gitleaks_report(data: Any, *, extra_canaries: tuple = ()) -> list[dict[str, Any]]:
    # Gitleaks findings carry the secret itself; it is never copied into a
    # normalized finding (the scanner also runs with --redact=100).
    if data is None:
        return []  # Go nil-slice marshaling on a clean scan
    if not isinstance(data, list):
        raise ValueError("gitleaks report must be a JSON array")
    findings: list[dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        rule_id = str(item.get("RuleID") or "gitleaks.unknown")
        findings.append(
            {
                "tool": "gitleaks",
                "rule_id": rule_id,
                "severity": "high",
                "title": str(item.get("Description") or rule_id),
                "file_path": _strip_source_prefix(item.get("File")),
                "line": _safe_line(item.get("StartLine")),
            }
        )
    return findings


def parse_pip_audit_report(data: Any, *, extra_canaries: tuple = ()) -> list[dict[str, Any]]:
    if not isinstance(data, dict) or not isinstance(data.get("dependencies"), list):
        raise ValueError("pip-audit report missing 'dependencies' array")
    findings: list[dict[str, Any]] = []
    for dep in data["dependencies"]:
        if not isinstance(dep, dict):
            continue
        vulns = dep.get("vulns") or []
        if not isinstance(vulns, list):
            raise ValueError("pip-audit report 'vulns' must be an array")
        for vuln in vulns:
            if not isinstance(vuln, dict):
                continue
            advisory = str(vuln.get("id") or "pip-audit.unknown")
            findings.append(
                {
                    "tool": "pip-audit",
                    "rule_id": advisory,
                    "severity": "high",
                    "title": str(vuln.get("description") or advisory),
                    "file_path": "",
                    "line": None,
                    "advisory_id": advisory,
                    "package_name": str(dep.get("name") or ""),
                    "package_version": str(dep.get("version") or ""),
                }
            )
    return findings


def parse_osv_report(data: Any, *, extra_canaries: tuple = ()) -> list[dict[str, Any]]:
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        raise ValueError("osv-scanner report missing 'results' array")
    severity_map = {
        "CRITICAL": "critical",
        "HIGH": "high",
        "MODERATE": "medium",
        "MEDIUM": "medium",
        "LOW": "low",
    }
    findings: list[dict[str, Any]] = []
    for result in data["results"]:
        if not isinstance(result, dict):
            continue
        packages = result.get("packages") or []
        if not isinstance(packages, list):
            raise ValueError("osv-scanner report 'packages' must be an array")
        for pkg_entry in packages:
            if not isinstance(pkg_entry, dict):
                continue
            package = pkg_entry.get("package") if isinstance(pkg_entry.get("package"), dict) else {}
            source = pkg_entry.get("source") if isinstance(pkg_entry.get("source"), dict) else {}
            vulnerabilities = pkg_entry.get("vulnerabilities") or []
            if not isinstance(vulnerabilities, list):
                raise ValueError("osv-scanner report 'vulnerabilities' must be an array")
            for vuln in vulnerabilities:
                if not isinstance(vuln, dict):
                    continue
                advisory = str(vuln.get("id") or "osv.unknown")
                specific = (
                    vuln.get("database_specific")
                    if isinstance(vuln.get("database_specific"), dict)
                    else {}
                )
                severity = severity_map.get(
                    str(specific.get("severity") or "").upper(), "high"
                )
                findings.append(
                    {
                        "tool": "osv-scanner",
                        "rule_id": advisory,
                        "severity": severity,
                        "title": str(vuln.get("summary") or advisory),
                        "file_path": _strip_source_prefix(source.get("path")),
                        "line": None,
                        "advisory_id": advisory,
                        "package_name": str(package.get("name") or ""),
                        "package_version": str(package.get("version") or ""),
                    }
                )
    return findings


PARSERS = {
    "semgrep": parse_semgrep_report,
    "bandit": parse_bandit_report,
    "gitleaks": parse_gitleaks_report,
    "pip-audit": parse_pip_audit_report,
    "osv-scanner": parse_osv_report,
}


@dataclass(frozen=True)
class SecurityExecutionOutput:
    """Schema-validated raw evidence returned by SecurityAdapter."""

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
    tool: str = ""
    findings: list[dict[str, Any]] = field(default_factory=list)
    blocking_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


SECURITY_ADAPTER_MANIFEST = validate_manifest(
    {
        "adapter_id": "security_adapter",
        "contract_version": "1.0.0",
        "adapter_version": "1.0.0",
        "capabilities": (
            "security_sast",
            "security_bandit",
            "security_secrets",
            "security_sca",
            "security_osv",
        ),
        "taxonomy_tags": (
            ("test_levels", ("security",)),
            ("domains", ("backend", "frontend")),
            ("techniques", ("static_analysis", "secrets_detection", "dependency_audit")),
            ("validation_intents", ("security_posture",)),
        ),
        "applicability_signals": (
            {
                "name": "source_files",
                "category": "language",
                "required": True,
                "description": "Source files present in the project",
            },
            {
                "name": "dependency_manifest",
                "category": "dependency",
                "required": False,
                "description": "Dependency lockfile or manifest present (SCA tools)",
            },
        ),
        "support_state": "supported",
        "risk_class": "Safe",
        "prerequisites": ("docker-worker-asta-worker-security:1.1",),
        "tool_name": "security",
        "tool_version": "1.1.0",
        "license": "MIT",
        "supported_os": ("linux",),
        "supported_runtime": "security-worker>=1.1",
        "command_template": {
            "executable": "semgrep",
            "base_args": ["scan"],
            "allowed_flags": ["--json", "--metrics=off", "--config=", "--output="],
            "allow_shell": False,
        },
        "input_schema": {
            "type": "object",
            "required": ["tool"],
            "properties": {
                "tool": {"type": "string", "enum": sorted(SECURITY_TOOLS)},
                "fail_on_severity": {"type": "string", "default": "high"},
            },
            "additionalProperties": False,
        },
        "output_schema": {
            "type": "object",
            "required": [
                "adapter_id", "adapter_version", "tool_name", "tool_version",
                "exit_code", "duration_seconds", "raw_outcome", "tests_total",
                "tests_executed", "passed_count", "failed_count", "error_count",
                "skipped_count", "junit_valid", "cases", "artifact_refs",
                "tool", "findings", "blocking_count",
            ],
            "properties": {
                "adapter_id": {"type": "string", "const": "security_adapter"},
                "adapter_version": {"type": "string"},
                "tool_name": {"type": "string", "const": "security"},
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
                "tool": {"type": "string"},
                "findings": {"type": "array", "items": {"type": "object"}},
                "blocking_count": {"type": "integer", "minimum": 0},
            },
            "additionalProperties": False,
        },
        "evidence_mapping": {
            "blocking_findings": "Failed",
            "non_blocking_findings": "Passed",
            "clean_scan": "Passed",
            "malformed_or_missing_report": "Error",
        },
        "limits": {
            "timeout_seconds": 600,
            "cpu_cores": 2.0,
            # osv-scanner unmarshals whole ecosystem DBs (npm/PyPI zips are
            # hundreds of MB unpacked); 2048MB OOM-kills real scans.
            "memory_mb": 4096,
            "disk_mb": 2048,
            "max_processes": 50,
            "output_mb": 10,
            "junit_max_bytes": 10 * 1024 * 1024,
        },
        "unsupported_conditions": (
            "No source files found",
            "Security worker image asta-worker-security:1.1 unavailable",
        ),
    }
)


class SecurityAdapter(BaseAdapter):
    """Offline security scanners (semgrep, bandit, gitleaks, pip-audit, osv-scanner)."""

    def __init__(self, manifest: AdapterManifest = SECURITY_ADAPTER_MANIFEST) -> None:
        self._manifest = manifest

    @property
    def manifest(self) -> AdapterManifest:
        return self._manifest

    @staticmethod
    def output_path_for(tool: str) -> str:
        if tool not in SECURITY_TOOLS:
            raise ValueError(f"Unknown security tool: {tool!r}")
        return TOOL_OUTPUT_PATHS[tool]

    def is_applicable(self, signals: dict[str, Any]) -> bool:
        return bool(signals.get("source_files") or signals.get("dependency_manifest"))

    def detect(self, project_path: Path) -> bool:
        return project_path.is_dir() and has_pruned_file(project_path, ("*.*",))

    def build_input(
        self,
        selectors: list[str] | None = None,
        ignore_paths: list[str] | None = None,
        marker: str | None = None,
        flags: list[str] | None = None,
        tool: str = "semgrep",
        fail_on_severity: str = "high",
    ) -> dict[str, Any]:
        """Validate structured security adapter input against the manifest schema."""
        if tool not in SECURITY_TOOLS:
            raise ManifestValidationError(f"Unknown security tool: {tool!r}")
        return {"tool": tool, "fail_on_severity": fail_on_severity}

    def build_command(
        self,
        tool: str,
        *,
        requirement_path: str = "/workspace/source/requirements.txt",
    ) -> list[str]:
        """Build one fixed, allowlisted scanner argv (never shell strings)."""
        if tool not in SECURITY_TOOLS:
            raise ValueError(f"Unknown security tool: {tool!r}")
        output = self.output_path_for(tool)
        # Normalize requirement_path to absolute path within /workspace/source
        if not requirement_path.startswith("/"):
            requirement_path = f"/workspace/source/{requirement_path}"
        if tool == "semgrep":
            argv = [
                "semgrep", "scan",
                "--json",
                "--metrics=off",
                "--config=/opt/asta-security/rules.yml",
                f"--output={output}",
                "/workspace/source",
            ]
        elif tool == "bandit":
            argv = [
                "bandit", "-r", "/workspace/source",
                "-f", "json", "-o", output, "-q",
            ]
        elif tool == "gitleaks":
            argv = [
                "gitleaks", "detect",
                "--source=/workspace/source",
                "--no-git",
                "--report-format=json",
                f"--report-path={output}",
                "--no-banner",
                "--redact=100",
            ]
        elif tool == "pip-audit":
            argv = [
                "pip-audit",
                "--format=json",
                f"--output={output}",
                "--cache-dir=/workspace/env_cache/vuln_db/pip-audit",
                "--disable-pip",
                "--no-deps",
                f"--requirement={requirement_path}",
            ]
        else:  # osv-scanner (1.9.2: `scan` subcommand, HOME-based DB cache)
            argv = [
                "osv-scanner",
                "scan",
                "--format=json",
                f"--output={output}",
                "--experimental-offline",
                "--experimental-offline-vulnerabilities",
                "--recursive",
                "/workspace/source",
            ]
        for token in argv:
            if any(meta in token for meta in ";|&`$><\n\r"):
                raise ManifestValidationError(f"Disallowed token in security argv: {token!r}")
        return argv

    def _base_output(self, tool: str, **kwargs: Any) -> SecurityExecutionOutput:
        defaults: dict[str, Any] = {
            "adapter_id": self.manifest.adapter_id,
            "adapter_version": self.manifest.adapter_version,
            "tool_name": "security",
            "tool_version": self.manifest.tool_version,
            "tests_total": 0,
            "tests_executed": 0,
            "passed_count": 0,
            "failed_count": 0,
            "error_count": 0,
            "skipped_count": 0,
            "junit_valid": False,
            "failure_reason": None,
            "cases": [],
            "artifact_refs": {},
            "tool": tool,
            "findings": [],
            "blocking_count": 0,
        }
        defaults.update(kwargs)
        return SecurityExecutionOutput(**defaults)

    def parse_output(
        self,
        *,
        tool: str,
        exit_code: int,
        duration_seconds: float,
        stdout: str,
        stderr: str,
        scan_json_bytes: bytes | None,
        timed_out: bool = False,
        killed: bool = False,
        cancelled: bool = False,
        worker_meta_bytes: bytes | None = None,
        artifact_refs: dict[str, Any] | None = None,
        extra_canaries: tuple = (),
        fail_on_severity: str = "high",
    ) -> SecurityExecutionOutput:
        """Normalize one scanner report; outcome derives from severities."""
        if tool not in SECURITY_TOOLS:
            raise ValueError(f"Unknown security tool: {tool!r}")
        refs = dict(artifact_refs or {})
        duration = max(0.0, float(duration_seconds))
        if cancelled or timed_out or killed:
            outcome = (
                "cancelled" if cancelled else "timed_out" if timed_out else "resource_killed"
            )
            return self._base_output(
                tool,
                exit_code=exit_code,
                duration_seconds=duration,
                raw_outcome=outcome,
                artifact_refs=refs,
            )
        if scan_json_bytes is None:
            return self._base_output(
                tool,
                exit_code=exit_code,
                duration_seconds=duration,
                raw_outcome="malformed_output",
                failure_reason=f"Required scan report is missing (exit_code={exit_code})",
                artifact_refs=refs,
            )
        try:
            payload = json.loads(scan_json_bytes.decode("utf-8"))
            findings = PARSERS[tool](payload, extra_canaries=extra_canaries)
        except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            return self._base_output(
                tool,
                exit_code=exit_code,
                duration_seconds=duration,
                raw_outcome="malformed_output",
                failure_reason=f"Scan report could not be parsed: {exc}",
                artifact_refs=refs,
            )
        threshold = _SEVERITY_RANK.get(str(fail_on_severity).lower(), 3)
        blocking_ids = {
            id(f)
            for f in findings
            if _SEVERITY_RANK.get(str(f.get("severity", "info")), 0) >= threshold
        }
        for finding in findings:
            finding["blocking"] = id(finding) in blocking_ids
        blocking = [f for f in findings if f.get("blocking")]
        # Fatal scanner exits never pass, even with a clean-looking report:
        # exit >= 2 is a tool failure for every scanner here, and exit 1
        # with zero findings contradicts gitleaks/semgrep/pip-audit/osv
        # exit-code semantics (bandit exit 1 means findings were emitted).
        fatal = exit_code not in (0, 1) or (exit_code == 1 and not findings)
        if fatal:
            return self._base_output(
                tool,
                exit_code=exit_code,
                duration_seconds=duration,
                raw_outcome="malformed_output",
                tests_total=len(findings),
                tests_executed=1,
                junit_valid=False,
                failure_reason=(
                    f"{tool} failed to run cleanly (exit_code={exit_code}); "
                    "report evidence is not trusted"
                ),
                cases=findings,
                artifact_refs=refs,
                findings=findings,
                blocking_count=len(blocking),
            )
        if blocking:
            raw_outcome = "failed"
            failure_reason = (
                f"{tool} reported {len(blocking)} blocking finding(s) "
                f"at or above {fail_on_severity} severity"
            )
            failed_count = len(blocking)
            passed_count = 0
        else:
            raw_outcome = "passed"
            failure_reason = None
            failed_count = 0
            passed_count = 1
        return self._base_output(
            tool,
            exit_code=exit_code,
            duration_seconds=duration,
            raw_outcome=raw_outcome,
            tests_total=len(findings),
            tests_executed=1,
            passed_count=passed_count,
            failed_count=failed_count,
            junit_valid=True,
            failure_reason=failure_reason,
            cases=findings,
            artifact_refs=refs,
            findings=findings,
            blocking_count=len(blocking),
        )
