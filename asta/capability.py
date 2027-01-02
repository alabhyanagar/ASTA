#!/usr/bin/env python3
"""
ASTA M1 Capability Registry

Registers capabilities (adapters) and evaluates their applicability against project signals.
States: Applicable, Not applicable, Unsupported, Blocked, Awaiting authorization.
Project signals do not authorize execution.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from asta.mutation.models import MUTMUT_VERSION, STRYKER_VERSION
from asta.protocols.models import (
    GRPCIO_VERSION,
    KAFKA_PYTHON_VERSION,
    REDIS_VERSION,
    WEBSOCKETS_VERSION,
)

# ==============================================================================
# Capability State Enum
# ==============================================================================


class ApplicabilityState(StrEnum):
    """Applicability state of a capability for a given project."""

    APPLICABLE = "Applicable"
    NOT_APPLICABLE = "Not applicable"
    UNSUPPORTED = "Unsupported"
    BLOCKED = "Blocked"
    AWAITING_AUTHORIZATION = "Awaiting authorization"


@dataclass
class ApplicabilityResult:
    """Result of applicability evaluation for a capability."""

    capability_id: str
    state: str
    reason: str
    prerequisites: list[str] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)
    evaluated_at: str = field(
        default_factory=lambda: datetime.now(UTC).isoformat().replace("+00:00", "Z")
    )

    def to_dict(self) -> dict:
        return {
            "capability_id": self.capability_id,
            "state": self.state,
            "reason": self.reason,
            "prerequisites": self.prerequisites,
            "evidence": self.evidence,
            "evaluated_at": self.evaluated_at,
        }


# ==============================================================================
# Capability Definition
# ==============================================================================


@dataclass
class CapabilitySignal:
    """A signal required for a capability to be applicable."""

    name: str  # e.g., "python_manifest", "openapi_spec", "pytest_config"
    category: str  # e.g., "manifest", "framework", "tool", "config"
    required: bool = True  # If False, optional signal
    description: str = ""

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "category": self.category,
            "required": self.required,
            "description": self.description,
        }


@dataclass
class Capability:
    """A testing capability provided by an adapter."""

    capability_id: str  # e.g., "pytest_unit", "schemathesis_api"
    name: str  # Human-readable name
    description: str
    adapter_id: str  # e.g., "pytest_adapter", "schemathesis_adapter"
    test_types: list[str]  # e.g., ["unit"], ["api"]
    risk_level: str  # low, medium, high, critical
    signals: list[dict] = field(default_factory=list)  # Required/optional signals
    prerequisites: list[str] = field(default_factory=list)  # External prerequisites
    supported_os: list[str] = field(default_factory=lambda: ["linux", "windows", "macos"])
    supported_python: str = ">=3.12"
    version: str = "1.0.0"
    license: str = "MIT"
    tool_versions: dict[str, str] = field(default_factory=dict)  # e.g., {"pytest": "8.2.0"}
    evidence_mapping: dict[str, str] = field(default_factory=dict)  # How evidence maps to verdict
    limits: dict[str, Any] = field(default_factory=dict)  # Resource limits
    unsupported_conditions: list[str] = field(default_factory=list)  # Known unsupported cases

    def to_dict(self) -> dict:
        return {
            "capability_id": self.capability_id,
            "name": self.name,
            "description": self.description,
            "adapter_id": self.adapter_id,
            "test_types": self.test_types,
            "risk_level": self.risk_level,
            "signals": [s.to_dict() if hasattr(s, "to_dict") else s for s in self.signals],
            "prerequisites": self.prerequisites,
            "supported_os": self.supported_os,
            "supported_python": self.supported_python,
            "version": self.version,
            "license": self.license,
            "tool_versions": self.tool_versions,
            "evidence_mapping": self.evidence_mapping,
            "limits": self.limits,
            "unsupported_conditions": self.unsupported_conditions,
        }


# ==============================================================================
# Capability Registry
# ==============================================================================


class CapabilityRegistry:
    """Registry of all available capabilities with applicability evaluation."""

    def __init__(self):
        self.capabilities: dict[str, Capability] = {}
        self._register_builtin_capabilities()

    def _register_builtin_capabilities(self):
        """Register M1 built-in capabilities."""

        # ================================================================
        # Pytest Unit Testing Capability
        # ================================================================
        self.register(
            Capability(
                capability_id="pytest_unit",
                name="Python Unit Testing (pytest)",
                description="Execute existing pytest unit tests in isolated worker",
                adapter_id="pytest_adapter",
                test_types=["unit"],
                risk_level="low",
                signals=[
                    CapabilitySignal(
                        name="python_manifest",
                        category="manifest",
                        required=True,
                        description="Python project manifest (pyproject.toml, setup.py, requirements.txt)",
                    ),
                    CapabilitySignal(
                        name="pytest_config",
                        category="tool",
                        required=True,
                        description="pytest configuration (pytest.ini, pyproject.toml [tool.pytest])",
                    ),
                    CapabilitySignal(
                        name="test_files",
                        category="test_file",
                        required=True,
                        description="Test files detected (test_*.py, *_test.py)",
                    ),
                ],
                prerequisites=["pytest>=8.2.0", "Python 3.12+"],
                supported_os=["linux"],
                supported_python=">=3.12",
                version="1.0.0",
                license="MIT",
                tool_versions={"pytest": "8.2.0"},
                evidence_mapping={
                    "exit_code_0": "Passed",
                    "exit_code_1": "Failed",
                    "exit_code_5": "Skipped",
                    "exit_code_2": "Error",
                },
                limits={
                    "timeout_seconds": 300,
                    "memory_mb": 2048,
                    "cpu_cores": 2.0,
                    "process_limit": 50,
                    "output_mb": 5,
                },
                unsupported_conditions=[
                    "No Python project manifest found",
                    "No pytest configuration found",
                    "No test files found",
                    "Python version < 3.12",
                ],
            )
        )

        # ================================================================
        # Pytest Integration Testing Capability
        # ================================================================
        self.register(
            Capability(
                capability_id="pytest_integration",
                name="Python Integration Testing (pytest)",
                description="Execute existing pytest integration tests in isolated worker",
                adapter_id="pytest_adapter",
                test_types=["integration"],
                risk_level="medium",
                signals=[
                    CapabilitySignal(
                        name="python_manifest",
                        category="manifest",
                        required=True,
                        description="Python project manifest",
                    ),
                    CapabilitySignal(
                        name="pytest_config",
                        category="tool",
                        required=True,
                        description="pytest configuration",
                    ),
                    CapabilitySignal(
                        name="integration_test_files",
                        category="test_file",
                        required=True,
                        description="Integration test files (tests/integration/, test_integration.py)",
                    ),
                    CapabilitySignal(
                        name="service_dependencies",
                        category="config",
                        required=False,
                        description="Service dependencies (databases, message queues) in docker-compose",
                    ),
                ],
                prerequisites=["pytest>=8.2.0", "Python 3.12+", "Docker (for service deps)"],
                supported_os=["linux"],
                supported_python=">=3.12",
                version="1.0.0",
                license="MIT",
                tool_versions={"pytest": "8.2.0"},
                evidence_mapping={
                    "exit_code_0": "Passed",
                    "exit_code_1": "Failed",
                    "exit_code_5": "Skipped",
                    "exit_code_2": "Error",
                },
                limits={
                    "timeout_seconds": 300,
                    "memory_mb": 2048,
                    "cpu_cores": 2.0,
                    "process_limit": 50,
                    "output_mb": 5,
                },
                unsupported_conditions=[
                    "No integration test files found",
                    "Required service dependencies not available",
                    "Python version < 3.12",
                ],
            )
        )

        # ================================================================
        # Schemathesis API Testing Capability
        # ================================================================
        self.register(
            Capability(
                capability_id="schemathesis_api",
                name="API Contract Testing (Schemathesis)",
                description="Generate and execute API tests from OpenAPI specification",
                adapter_id="schemathesis_adapter",
                test_types=["api"],
                risk_level="medium",
                signals=[
                    CapabilitySignal(
                        name="openapi_spec",
                        category="api_spec",
                        required=True,
                        description="OpenAPI 3.0 specification file (openapi.json/yaml, swagger.json/yaml)",
                    ),
                    CapabilitySignal(
                        name="api_target_authorized",
                        category="authorization",
                        required=True,
                        description="API target explicitly authorized in scope manifest",
                    ),
                    CapabilitySignal(
                        name="network_access",
                        category="network",
                        required=True,
                        description="Network egress to target API permitted",
                    ),
                ],
                prerequisites=["schemathesis>=4.34.2", "httpx>=0.28.1", "Python 3.12+"],
                supported_os=["linux"],
                supported_python=">=3.12",
                version="1.0.0",
                license="MIT",
                tool_versions={"schemathesis": "4.34.2", "httpx": "0.28.1"},
                evidence_mapping={
                    "status_pass": "Passed",
                    "status_fail": "Failed",
                    "status_error": "Error",
                    "no_test_cases": "Inconclusive",
                },
                limits={
                    "timeout_seconds": 300,
                    "memory_mb": 2048,
                    "cpu_cores": 2.0,
                    "process_limit": 50,
                    "output_mb": 5,
                    "api_rate_limit": 60,  # requests/minute
                },
                unsupported_conditions=[
                    "OpenAPI version not 3.0.x",
                    "Schemathesis version incompatible",
                ],
            )
        )

        # ================================================================
        # HTTPX API Assertion Capability (fallback)
        # ================================================================
        self.register(
            Capability(
                capability_id="httpx_api_assert",
                name="API Assertion Testing (HTTPX)",
                description="Execute deterministic HTTP assertions against authorized API endpoints",
                adapter_id="httpx_adapter",
                test_types=["api"],
                risk_level="low",
                signals=[
                    CapabilitySignal(
                        name="api_target_authorized",
                        category="authorization",
                        required=True,
                        description="API target explicitly authorized",
                    ),
                    CapabilitySignal(
                        name="assertion_definitions",
                        category="config",
                        required=True,
                        description="Assertion definitions in asta.toml or separate config",
                    ),
                    CapabilitySignal(
                        name="network_access",
                        category="network",
                        required=True,
                        description="Network egress to target API permitted",
                    ),
                ],
                prerequisites=["httpx>=0.28.1", "Python 3.12+"],
                supported_os=["linux"],
                supported_python=">=3.12",
                version="1.0.0",
                license="MIT",
                tool_versions={"httpx": "0.28.1"},
                evidence_mapping={
                    "all_assertions_pass": "Passed",
                    "any_assertion_fail": "Failed",
                    "assertion_error": "Error",
                },
                limits={
                    "timeout_seconds": 300,
                    "memory_mb": 512,
                    "cpu_cores": 1.0,
                    "process_limit": 10,
                    "output_mb": 2,
                    "api_rate_limit": 60,
                },
                unsupported_conditions=["No authorized API target", "No assertion definitions"],
            )
        )

        # ================================================================
        # M2a: JavaScript / TypeScript Testing (Jest / Vitest)
        # ================================================================
        for cap_id, cap_name, cap_desc, test_type, file_sig, file_desc in (
            (
                "jest_unit",
                "JavaScript/TypeScript Unit Testing (Jest/Vitest)",
                "Execute Jest or Vitest unit tests in isolated Node worker",
                "unit",
                "js_test_files",
                "JS/TS test files detected (*.test.*, *.spec.*)",
            ),
            (
                "jest_integration",
                "JavaScript/TypeScript Integration Testing (Jest/Vitest)",
                "Execute Jest or Vitest integration tests in isolated Node worker",
                "integration",
                "js_integration_test_files",
                "JS/TS integration test files detected",
            ),
        ):
            self.register(
                Capability(
                    capability_id=cap_id,
                    name=cap_name,
                    description=cap_desc,
                    adapter_id="jest_adapter",
                    test_types=[test_type],
                    risk_level="low",
                    signals=[
                        CapabilitySignal(
                            name="js_manifest",
                            category="manifest",
                            required=True,
                            description="Node.js manifest (package.json)",
                        ),
                        CapabilitySignal(
                            name="jest_config",
                            category="tool",
                            required=True,
                            description="Jest or Vitest configuration file",
                        ),
                        CapabilitySignal(
                            name=file_sig,
                            category="test_file",
                            required=True,
                            description=file_desc,
                        ),
                    ],
                    prerequisites=["node>=18.0.0", "npm>=9.0.0"],
                    supported_os=["linux"],
                    supported_python=">=3.12",
                    version="1.1.0",
                    license="MIT",
                    tool_versions={"node": "20", "vitest": ">=1.0.0", "jest": ">=29.0.0"},
                    evidence_mapping={"exit_code_0": "Passed", "exit_code_1": "Failed"},
                    limits={
                        "timeout_seconds": 300,
                        "memory_mb": 2048,
                        "cpu_cores": 2.0,
                        "process_limit": 192,
                        "output_mb": 5,
                    },
                    unsupported_conditions=[
                        "No JS/TS project manifest found",
                        "No Jest/Vitest configuration found",
                        f"No {file_desc.lower()}",
                    ],
                )
            )

        # ================================================================
        # M2a: Go Testing (go test)
        # ================================================================
        self.register(
            Capability(
                capability_id="go_unit",
                name="Go Unit Testing (go test)",
                description="Execute Go unit tests in isolated Go worker",
                adapter_id="go_test_adapter",
                test_types=["unit"],
                risk_level="low",
                signals=[
                    CapabilitySignal(
                        name="go_manifest",
                        category="manifest",
                        required=True,
                        description="Go module manifest (go.mod)",
                    ),
                    CapabilitySignal(
                        name="go_test_files",
                        category="test_file",
                        required=True,
                        description="Go test files detected (*_test.go)",
                    ),
                ],
                prerequisites=["go>=1.21.0"],
                supported_os=["linux"],
                supported_python=">=3.12",
                version="1.1.0",
                license="MIT",
                tool_versions={"go": ">=1.21.0"},
                evidence_mapping={"exit_code_0": "Passed", "exit_code_1": "Failed"},
                limits={
                    "timeout_seconds": 300,
                    "memory_mb": 2048,
                    "cpu_cores": 2.0,
                    "process_limit": 192,
                    "output_mb": 5,
                },
                unsupported_conditions=["No go.mod found", "No Go test files found"],
            )
        )

        # ================================================================
        # M2a: Java Testing (JUnit via Maven/Gradle)
        # ================================================================
        self.register(
            Capability(
                capability_id="junit_unit",
                name="Java Unit Testing (JUnit)",
                description="Execute JUnit tests in isolated Java worker",
                adapter_id="junit_adapter",
                test_types=["unit"],
                risk_level="low",
                signals=[
                    CapabilitySignal(
                        name="java_manifest",
                        category="manifest",
                        required=True,
                        description="Maven or Gradle build file (pom.xml, build.gradle*)",
                    ),
                    CapabilitySignal(
                        name="java_test_files",
                        category="test_file",
                        required=True,
                        description="Java test files (*Test.java, *TestCase.java)",
                    ),
                ],
                prerequisites=["java>=17", "maven>=3.8 or gradle>=8.0"],
                supported_os=["linux"],
                supported_python=">=3.12",
                version="1.1.0",
                license="MIT",
                tool_versions={"junit": ">=5.10.0"},
                evidence_mapping={"exit_code_0": "Passed", "exit_code_1": "Failed"},
                limits={
                    "timeout_seconds": 600,
                    "memory_mb": 4096,
                    "cpu_cores": 2.0,
                    "process_limit": 192,
                    "output_mb": 10,
                },
                unsupported_conditions=["No Java project manifest found", "No Java test files found"],
            )
        )

        # ================================================================
        # M2a: .NET Testing (dotnet test)
        # ================================================================
        self.register(
            Capability(
                capability_id="dotnet_unit",
                name=".NET Unit Testing (dotnet test)",
                description="Execute .NET unit tests in isolated .NET worker",
                adapter_id="dotnet_test_adapter",
                test_types=["unit"],
                risk_level="low",
                signals=[
                    CapabilitySignal(
                        name="dotnet_manifest",
                        category="manifest",
                        required=True,
                        description=".NET project/solution file (*.csproj, *.sln)",
                    ),
                    CapabilitySignal(
                        name="dotnet_test_files",
                        category="test_file",
                        required=True,
                        description=".NET test files (*Tests.cs, *Test.cs)",
                    ),
                ],
                prerequisites=["dotnet>=8.0"],
                supported_os=["linux"],
                supported_python=">=3.12",
                version="1.1.0",
                license="MIT",
                tool_versions={"dotnet": ">=8.0"},
                evidence_mapping={"exit_code_0": "Passed", "exit_code_1": "Failed"},
                limits={
                    "timeout_seconds": 600,
                    "memory_mb": 4096,
                    "cpu_cores": 2.0,
                    "process_limit": 192,
                    "output_mb": 10,
                },
                unsupported_conditions=["No .NET project manifest found", "No .NET test files found"],
            )
        )

        # ================================================================
        # M2a: Playwright Browser UI & Accessibility Testing
        # ================================================================
        for cap_id, cap_name, cap_desc, test_type in (
            (
                "playwright_ui",
                "Browser UI Testing (Playwright)",
                "Execute Playwright browser tests against authorized/sidecar targets",
                "ui",
            ),
            (
                "playwright_accessibility",
                "Accessibility Testing (Playwright + axe-core)",
                "Execute Playwright accessibility checks against authorized/sidecar targets",
                "accessibility",
            ),
        ):
            self.register(
                Capability(
                    capability_id=cap_id,
                    name=cap_name,
                    description=cap_desc,
                    adapter_id="playwright_adapter",
                    test_types=[test_type],
                    risk_level="low",
                    signals=[
                        CapabilitySignal(
                            name="playwright_config",
                            category="tool",
                            required=True,
                            description="Playwright configuration (playwright.config.*)",
                        ),
                        CapabilitySignal(
                            name="ui_test_files",
                            category="test_file",
                            required=True,
                            description="Playwright spec files (*.spec.ts, *.spec.js)",
                        ),
                        CapabilitySignal(
                            name="ui_target_authorized",
                            category="authorization",
                            required=True,
                            description="UI target URL or sidecar explicitly authorized",
                        ),
                    ],
                    prerequisites=["node>=18.0.0", "playwright>=1.40.0"],
                    supported_os=["linux"],
                    supported_python=">=3.12",
                    version="1.1.0",
                    license="MIT",
                    tool_versions={"playwright": ">=1.40.0"},
                    evidence_mapping={"exit_code_0": "Passed", "exit_code_1": "Failed"},
                    limits={
                        "timeout_seconds": 600,
                        "memory_mb": 4096,
                        "cpu_cores": 2.0,
                        "process_limit": 256,
                        "output_mb": 50,
                    },
                    unsupported_conditions=[
                        "No Playwright configuration found",
                        "No Playwright test files found",
                    ],
                )
            )

        # ================================================================
        # M5b: Mutation testing (opt-in --techniques mutation)
        # ================================================================
        # Mutation measures test strength; it is never run by default.
        # The planner excludes these checks unless the user opts in, and
        # unsupported stacks keep an explicit reason instead of a silent skip.
        self.register(
            Capability(
                capability_id="mutmut_mutation",
                name="Python Mutation Testing (mutmut)",
                description=(
                    "Mutate Python source on a Docker-sandbox copy and run the "
                    "pytest suite against each mutant to measure test strength"
                ),
                adapter_id="mutmut_adapter",
                test_types=["unit", "integration"],
                risk_level="low",
                signals=[
                    CapabilitySignal(
                        name="python_manifest",
                        category="manifest",
                        required=True,
                        description="Python project manifest (pyproject.toml, setup.py, requirements.txt)",
                    ),
                    CapabilitySignal(
                        name="pytest_config",
                        category="tool",
                        required=True,
                        description="pytest configuration (pytest.ini, pyproject.toml [tool.pytest])",
                    ),
                    CapabilitySignal(
                        name="test_files",
                        category="test_file",
                        required=True,
                        description="Test files detected (test_*.py, *_test.py)",
                    ),
                ],
                prerequisites=[f"mutmut=={MUTMUT_VERSION} (sandbox image)", "Docker worker"],
                supported_os=["linux"],
                supported_python=">=3.12",
                version="1.0.0",
                license="MIT",
                tool_versions={"mutmut": MUTMUT_VERSION},
                evidence_mapping={
                    "mutation_measured": "Passed",
                    "mutation_not_measured": "Inconclusive",
                    "tool_error": "Error",
                },
                limits={
                    "timeout_seconds": 600,
                    "memory_mb": 4096,
                    "cpu_cores": 2.0,
                    "process_limit": 192,
                    "output_mb": 10,
                    "max_mutants": 200,
                },
                unsupported_conditions=[
                    "No Python project manifest found",
                    "No pytest configuration found",
                    "No test files found",
                ],
            )
        )
        self.register(
            Capability(
                capability_id="stryker_mutation",
                name="JavaScript/TypeScript Mutation Testing (StrykerJS)",
                description=(
                    "Mutate JS/TS source on a Docker-sandbox copy and run the "
                    "Jest/Vitest suite against each mutant to measure test strength"
                ),
                adapter_id="stryker_adapter",
                test_types=["unit", "integration"],
                risk_level="low",
                signals=[
                    CapabilitySignal(
                        name="js_manifest",
                        category="manifest",
                        required=True,
                        description="Node.js manifest (package.json)",
                    ),
                    CapabilitySignal(
                        name="jest_config",
                        category="tool",
                        required=True,
                        description="Jest or Vitest configuration file",
                    ),
                    CapabilitySignal(
                        name="js_test_files",
                        category="test_file",
                        required=True,
                        description="JS/TS test files detected (*.test.*, *.spec.*)",
                    ),
                ],
                prerequisites=[
                    f"@stryker-mutator/core@{STRYKER_VERSION} (sandbox image)",
                    "Docker worker",
                ],
                supported_os=["linux"],
                supported_python=">=3.12",
                version="1.0.0",
                license="MIT",
                tool_versions={"@stryker-mutator/core": STRYKER_VERSION},
                evidence_mapping={
                    "mutation_measured": "Passed",
                    "mutation_not_measured": "Inconclusive",
                    "tool_error": "Error",
                },
                limits={
                    "timeout_seconds": 600,
                    "memory_mb": 4096,
                    "cpu_cores": 2.0,
                    "process_limit": 192,
                    "output_mb": 10,
                    "max_mutants": 200,
                },
                unsupported_conditions=[
                    "No JS/TS project manifest found",
                    "No Jest/Vitest configuration found",
                    "No JavaScript/TypeScript test files found",
                ],
            )
        )

        # ================================================================
        # Security capabilities (ASTA-213) — offline worker, opt-in --types security
        # ================================================================
        def _sec_cap(cap_id: str, name: str, description: str, tool: str, signals: list) -> Capability:
            return Capability(
                capability_id=cap_id,
                name=name,
                description=description,
                adapter_id="security_adapter",
                test_types=["security"],
                risk_level="low",
                signals=signals,
                prerequisites=["docker-worker-asta-worker-security:1.1"],
                supported_os=["linux"],
                supported_python=">=3.12",
                version="1.1.0",
                license="MIT",
                tool_versions={tool: ">=0"},
                evidence_mapping={
                    "blocking_findings": "Failed",
                    "clean_scan": "Passed",
                    "malformed_or_missing_report": "Error",
                },
                limits={
                    "timeout_seconds": 600,
                    "memory_mb": 4096,
                    "cpu_cores": 2.0,
                    "process_limit": 50,
                    "output_mb": 10,
                },
                unsupported_conditions=["No source files found"],
            )

        def _source_signal() -> CapabilitySignal:
            return CapabilitySignal(
                name="source_files",
                category="language",
                required=True,
                description="Source files present in the project",
            )

        def _dep_signal(required: bool = True) -> CapabilitySignal:
            return CapabilitySignal(
                name="dependency_manifest",
                category="dependency",
                required=required,
                description="Dependency lockfile or manifest present",
            )

        self.register(_sec_cap("security_sast", "Semgrep SAST",
                               "Offline Semgrep static analysis in the security worker",
                               "semgrep", [_source_signal()]))
        self.register(_sec_cap("security_bandit", "Bandit Python SAST",
                               "Offline Bandit Python security lint in the security worker",
                               "bandit", [_source_signal()]))
        self.register(_sec_cap("security_secrets", "Secrets scanning (gitleaks)",
                               "Offline gitleaks secrets detection in the security worker",
                               "gitleaks", [_source_signal()]))
        self.register(_sec_cap("security_sca", "Dependency audit (pip-audit)",
                               "Offline pip-audit vulnerability audit in the security worker",
                               "pip-audit", [_dep_signal()]))
        self.register(_sec_cap("security_osv", "Dependency audit (OSV-Scanner)",
                               "Offline OSV-Scanner lockfile audit in the security worker",
                               "osv-scanner", [_dep_signal()]))

        # ================================================================
        # M5c: non-REST protocols + async verification (opt-in specs)
        # ================================================================
        # Opt-in via --protocol-check/--async-check spec files; planner
        # excludes these without approved specs, with the reason named.
        def _m5c_cap(cap_id, name, description, adapter_id, types, signal, tool_versions):
            return Capability(
                capability_id=cap_id,
                name=name,
                description=description,
                adapter_id=adapter_id,
                test_types=types,
                risk_level="medium",
                signals=[
                    CapabilitySignal(
                        name=signal, category="config", required=True,
                        description="User-approved hash-bound spec file checks",
                    ),
                    CapabilitySignal(
                        name="api_target_authorized", category="authorization",
                        required=True,
                        description="Authorized target URL or app sidecar",
                    ),
                ],
                prerequisites=["Docker worker (asta-worker:1.0, rebuilt for M5c)"],
                supported_os=["linux"],
                supported_python=">=3.12",
                version="1.0.0",
                license="MIT",
                tool_versions=tool_versions,
                evidence_mapping={
                    "all_assertions_pass": "Passed",
                    "any_assertion_fail": "Failed",
                    "transport_error": "Error",
                    "inferred_unconfirmed": "Inconclusive",
                    "unsupported_feature": "Unsupported",
                },
                limits={
                    "timeout_seconds": 900, "memory_mb": 512, "cpu_cores": 1.0,
                    "process_limit": 10, "output_mb": 5,
                },
                unsupported_conditions=[],
            )

        self.register(_m5c_cap(
            "graphql_api", "GraphQL API Testing",
            "Introspection snapshot/diff and query/mutation assertions "
            "against an approved target in the Docker sandbox",
            "protocol_adapter", ["api", "integration", "system"],
            "protocol_spec", {"httpx": "0.28.1"},
        ))
        self.register(_m5c_cap(
            "websocket_api", "WebSocket API Testing",
            "Bounded message exchange, reply/close-code and auth-rejection "
            "assertions in the Docker sandbox",
            "protocol_adapter", ["api", "integration", "system"],
            "protocol_spec", {"websockets": WEBSOCKETS_VERSION},
        ))
        self.register(_m5c_cap(
            "soap_api", "SOAP API Testing",
            "WSDL operation listing and bounded envelope calls with XML "
            "assertions and SOAP Fault handling in the Docker sandbox",
            "protocol_adapter", ["api", "integration", "system"],
            "protocol_spec", {"httpx": "0.28.1"},
        ))
        self.register(_m5c_cap(
            "grpc_api", "gRPC API Testing",
            "Server-reflection listing and unary call assertions in the "
            "Docker sandbox (not live-verified until user manual test)",
            "protocol_adapter", ["api", "integration", "system"],
            "protocol_spec", {"grpcio": GRPCIO_VERSION},
        ))
        self.register(_m5c_cap(
            "async_worker", "Async Worker Verification",
            "Trigger (HTTP/Redis/Kafka) then deterministic polling of an "
            "outcome (Redis/Kafka/HTTP/DLQ) within an approved timeout",
            "async_adapter", ["integration", "system"],
            "async_spec",
            {"redis": REDIS_VERSION, "kafka-python": KAFKA_PYTHON_VERSION},
        ))

        # M5d: DB/AuthZ/load/DAST/IaC (opt-in specs, sandbox-only)
        def _m5d_cap(cap_id,name,desc,types,risk="medium"):
            return Capability(
                capability_id=cap_id,name=name,description=desc,
                adapter_id="m5d_adapter",test_types=types,risk_level=risk,
                signals=[CapabilitySignal(name="m5d_spec",category="config",required=True,
                    description="User-approved hash-bound M5d spec file checks"),
                    CapabilitySignal(name="api_target_authorized",category="authorization",required=True,
                    description="Sandbox app sidecar target")],
                prerequisites=["Docker worker (asta-worker:1.0, rebuilt for M5d)"],
                supported_os=["linux"],supported_python=">=3.12",version="1.0.0",license="MIT",
                tool_versions={"httpx":"0.28.1"},
                evidence_mapping={"all_assertions_pass":"Passed","any_assertion_fail":"Failed",
                    "transport_error":"Error","inferred_unconfirmed":"Inconclusive",
                    "unsupported_feature":"Unsupported"},
                limits={"timeout_seconds":900,"memory_mb":1024,"cpu_cores":1.0,"process_limit":20,"output_mb":10},
                unsupported_conditions=[])
        self.register(_m5d_cap("db_migration","DB Migration & Integrity Testing",
            "Migration up/rollback/re-up, constraint probes, seed personas on disposable postgres sidecar",
            ["integration","system"]))
        self.register(_m5d_cap("authz_matrix","Multi-Role Authorization (IDOR/BOLA) Testing",
            "Persona x resource allow/deny matrix against app sidecar; cross-tenant success is a finding",
            ["api","integration","system","security"]))
        self.register(_m5d_cap("load_performance","Bounded Load Testing",
            "ASTA-native bounded load (<=50 users/<=200 RPS/<=120s) with percentile/threshold verdicts, sandbox only",
            ["performance","load","integration","system"],risk="high"))
        self.register(_m5d_cap("dast_passive","DAST Passive Checks",
            "Security headers/cookies/CORS/error-leakage passive checks on running sidecar app",
            ["security","api","integration","system"]))
        self.register(_m5d_cap("dast_zap","OWASP ZAP Active Scan",
            "Active scan, pinned ZAP image pre-pull, extra active_security gate, sandbox only (not live-verified)",
            ["security","api","integration","system"],risk="high"))
        self.register(_m5d_cap("iac_config","IaC / Container Config Checks",
            "Deterministic Dockerfile/Compose/K8s/Helm/Terraform rules to SARIF with explicit waivers",
            ["security","integration","system"]))

        # M6a: mobile (opt-in spec, emulator-only Android, iOS host gate)
        def _mobile_cap(cap_id, name, desc, adapter):
            return Capability(
                capability_id=cap_id, name=name, description=desc,
                adapter_id=adapter, test_types=["system", "ui", "integration"],
                risk_level="medium",
                signals=[CapabilitySignal(name="mobile_spec", category="config",
                    required=True,
                    description="User-approved hash-bound mobile spec file checks")],
                prerequisites=["Docker worker (asta-worker-android:1.0 for Android)"],
                supported_os=["linux"], supported_python=">=3.12", version="1.0.0",
                license="MIT", tool_versions={"maestro": "2.14.0"},
                evidence_mapping={"all_assertions_pass": "Passed",
                    "any_assertion_fail": "Failed",
                    "transport_or_environment_error": "Error",
                    "inferred_unconfirmed": "Inconclusive",
                    "unsupported_host_or_feature": "Unsupported"},
                limits={"timeout_seconds": 1500, "memory_mb": 4096,
                        "cpu_cores": 2.0, "process_limit": 50, "output_mb": 20},
                unsupported_conditions=[])
        self.register(_mobile_cap("android_mobile", "Android Mobile Testing",
            "Maestro user journeys on a headless Android emulator in the "
            "asta-worker-android image (never a host/personal device); "
            "screenshots + logcat evidence; not live-verified until user "
            "manual test", "mobile_adapter"))
        self.register(_mobile_cap("ios_mobile", "iOS Mobile Testing (host-gated)",
            "iOS journeys are unsupported without macOS + Xcode simulator; "
            "labelled unsupported with reason, never fake-passed",
            "mobile_ios_adapter"))

    def register(self, capability: Capability) -> None:
        """Register a capability in the registry."""
        self.capabilities[capability.capability_id] = capability

    def get(self, capability_id: str) -> Capability | None:
        """Get a capability by ID."""
        return self.capabilities.get(capability_id)

    def list_all(self) -> list[Capability]:
        """List all registered capabilities."""
        return list(self.capabilities.values())

    def list_by_test_type(self, test_type: str) -> list[Capability]:
        """List capabilities supporting a test type."""
        return [c for c in self.capabilities.values() if test_type in c.test_types]

    def list_by_adapter(self, adapter_id: str) -> list[Capability]:
        """List capabilities provided by an adapter."""
        return [c for c in self.capabilities.values() if c.adapter_id == adapter_id]


# ==============================================================================
# Applicability Evaluation
# ==============================================================================


class ApplicabilityEvaluator:
    """Evaluates capability applicability against project inspection results."""

    def __init__(self, registry: CapabilityRegistry):
        self.registry = registry

    def evaluate(
        self,
        capability_id: str,
        inspection_facts: list[dict],
        project_scope: dict,
        authorization_manifest: dict,
    ) -> ApplicabilityResult:
        """Evaluate a single capability's applicability."""
        capability = self.registry.get(capability_id)
        if not capability:
            return ApplicabilityResult(
                capability_id=capability_id,
                state="Unsupported",
                reason=f"Capability {capability_id} not registered",
            )

        # Convert facts to lookup dict
        facts_by_category = {}
        for fact in inspection_facts:
            cat = fact.get("category")
            if cat not in facts_by_category:
                facts_by_category[cat] = []
            facts_by_category[cat].append(fact)

        # Evaluate each required signal
        missing_required = []
        missing_optional = []
        satisfied = []
        evidence = []

        for signal in capability.signals:
            found = self._check_signal(
                signal, facts_by_category, project_scope, authorization_manifest
            )
            if found:
                satisfied.append(signal.name)
                # Collect evidence
                for fact in facts_by_category.get(signal.category, []):
                    if fact.get("name") == signal.name or signal.name in fact.get("name", ""):
                        evidence.extend(fact.get("evidence", []))
            else:
                if signal.required:
                    missing_required.append(signal.name)
                else:
                    missing_optional.append(signal.name)

        # Check unsupported conditions
        for condition in capability.unsupported_conditions:
            if self._check_unsupported_condition(condition, facts_by_category, project_scope):
                return ApplicabilityResult(
                    capability_id=capability.capability_id,
                    state="Unsupported",
                    reason=condition,
                    evidence=evidence,
                )

        # Check prerequisites (external)
        missing_prereqs = self._check_prerequisites(capability.prerequisites)
        if missing_prereqs:
            return ApplicabilityResult(
                capability_id=capability.capability_id,
                state="Blocked",
                reason=f"Missing prerequisites: {', '.join(missing_prereqs)}",
                prerequisites=missing_prereqs,
                evidence=evidence,
            )

        # Check risk authorization
        risk_auth_result = self._check_risk_authorization(capability, authorization_manifest)
        if risk_auth_result:
            return risk_auth_result

        # Determine final state
        if missing_required:
            return ApplicabilityResult(
                capability_id=capability.capability_id,
                state="Not applicable",
                reason=f"Missing required signals: {', '.join(missing_required)}",
                evidence=evidence,
            )

        if missing_optional:
            return ApplicabilityResult(
                capability_id=capability.capability_id,
                state="Applicable",
                reason=f"Applicable with optional signals missing: {', '.join(missing_optional)}",
                evidence=evidence,
            )

        # All required signals satisfied
        return ApplicabilityResult(
            capability_id=capability.capability_id,
            state="Applicable",
            reason="All required signals satisfied",
            evidence=evidence,
        )

    @staticmethod
    def _has_black_box_web_mode(facts_by_category: dict) -> bool:
        has_bb_url = any(
            f.get("name") == "black_box_url" for f in facts_by_category.get("intake", [])
        )
        has_ws_specs = any(
            f.get("name") == "workspace_specs"
            for f in facts_by_category.get("playwright_blackbox", [])
        )
        return has_bb_url or has_ws_specs

    def _check_signal(
        self,
        signal: CapabilitySignal,
        facts_by_category: dict,
        project_scope: dict,
        authorization_manifest: dict,
    ) -> bool:
        """Check if a signal is satisfied by inspection facts."""

        if signal.name == "python_manifest":
            manifests = facts_by_category.get("manifest", [])
            python_manifests = [
                "pyproject.toml",
                "setup.py",
                "setup.cfg",
                "requirements.txt",
                "Pipfile",
                "poetry.lock",
            ]
            return any(f.get("name") in python_manifests for f in manifests)

        elif signal.name == "source_files":
            return len(facts_by_category.get("language", [])) > 0

        elif signal.name == "dependency_manifest":
            if facts_by_category.get("dependency"):
                return True
            lockfiles = {
                "requirements.txt", "package-lock.json", "yarn.lock", "pnpm-lock.yaml",
                "go.mod", "go.sum", "pyproject.toml", "Pipfile.lock", "poetry.lock",
                "Cargo.lock", "pom.xml",
            }
            return any(
                f.get("name") in lockfiles for f in facts_by_category.get("manifest", [])
            )

        elif signal.name == "pytest_config":
            # Check for pytest config files
            for cat in ["manifest", "tool"]:
                for fact in facts_by_category.get(cat, []):
                    if "pytest" in fact.get("name", "").lower():
                        return True
            return False

        elif signal.name == "test_files":
            test_files = facts_by_category.get("test_file", [])
            return any("python" in f.get("name", "").lower() for f in test_files)

        elif signal.name == "integration_test_files":
            # Check for integration test files
            for fact in facts_by_category.get("test_file", []):
                name = fact.get("name", "").lower()
                if "integration" in name:
                    return True
            return False

        elif signal.name == "openapi_spec":
            api_specs = facts_by_category.get("api_spec", [])
            return len(api_specs) > 0

        elif signal.name == "api_target_authorized":
            # Check authorization manifest
            authorized_targets = authorization_manifest.get("allowed_targets", [])
            return len(authorized_targets) > 0

        elif signal.name == "network_access":
            return bool(authorization_manifest.get("allowed_targets"))

        elif signal.name == "pytest_config":
            for cat in ["manifest", "config", "tool"]:
                for fact in facts_by_category.get(cat, []):
                    if "pytest" in fact.get("name", "").lower():
                        return True
            return False

        elif signal.name == "service_dependencies":
            # Check for docker-compose with services
            deploy = facts_by_category.get("deployment", [])
            return any("docker" in f.get("name", "").lower() for f in deploy)

        elif signal.name in {"protocol_spec", "async_spec"}:
            key = "protocol" if signal.name == "protocol_spec" else "async_checks"
            payload = authorization_manifest.get(key) or {}
            return bool(payload.get("checks"))

        elif signal.name == "m5d_spec":
            payload = authorization_manifest.get("m5d") or {}
            return any(
                bool((payload.get(kind) or {}).get("checks"))
                or bool((payload.get(kind) or {}).get("enabled"))
                for kind in ("db", "authz", "load", "dast", "zap", "iac")
            )

        elif signal.name == "mobile_spec":
            payload = authorization_manifest.get("mobile") or {}
            return bool(payload.get("checks"))

        elif signal.name == "assertion_definitions":
            assertions = authorization_manifest.get("api_assertions", [])
            return isinstance(assertions, list) and len(assertions) > 0

        elif signal.name == "js_manifest":
            return any(f.get("name") == "package.json" for f in facts_by_category.get("manifest", []))

        elif signal.name == "jest_config":
            for cat in ("tool", "framework", "dependency", "manifest"):
                for fact in facts_by_category.get(cat, []):
                    name = str(fact.get("name", "")).lower()
                    if "jest.config" in name or "vitest.config" in name or name in {"jest", "vitest"}:
                        return True
            return False

        elif signal.name == "js_test_files":
            return any(
                str(f.get("name", "")).lower() == "javascript test files"
                for f in facts_by_category.get("test_file", [])
            )

        elif signal.name == "js_integration_test_files":
            return any(
                str(f.get("name", "")).lower() == "javascript integration test files"
                for f in facts_by_category.get("test_file", [])
            )

        elif signal.name == "go_manifest":
            return any(f.get("name") == "go.mod" for f in facts_by_category.get("manifest", []))

        elif signal.name == "go_test_files":
            return any(
                "go" in str(f.get("name", "")).lower()
                for f in facts_by_category.get("test_file", [])
            )

        elif signal.name == "java_manifest":
            return any(
                f.get("name") in {"pom.xml", "build.gradle", "build.gradle.kts"}
                for f in facts_by_category.get("manifest", [])
            )

        elif signal.name == "java_test_files":
            return any(
                "java" in str(f.get("name", "")).lower()
                and "javascript" not in str(f.get("name", "")).lower()
                for f in facts_by_category.get("test_file", [])
            )

        elif signal.name == "dotnet_manifest":
            return any(
                f.get("name") in {"*.csproj", "*.sln"}
                for f in facts_by_category.get("manifest", [])
            )

        elif signal.name == "dotnet_test_files":
            return any(
                "csharp" in str(f.get("name", "")).lower()
                for f in facts_by_category.get("test_file", [])
            )

        elif signal.name == "playwright_config":
            for cat in ("tool", "framework", "dependency", "manifest"):
                for fact in facts_by_category.get(cat, []):
                    name = str(fact.get("name", "")).lower()
                    if "playwright.config" in name or name == "playwright":
                        return True
            return self._has_black_box_web_mode(facts_by_category)

        elif signal.name == "ui_test_files":
            for fact in facts_by_category.get("test_file", []):
                if str(fact.get("name", "")).lower() == "javascript test files":
                    evidence_blob = " ".join(str(e).lower() for e in fact.get("evidence", []))
                    if ".spec." in evidence_blob or "e2e" in evidence_blob or "playwright" in evidence_blob:
                        return True
            return self._has_black_box_web_mode(facts_by_category)

        elif signal.name == "ui_target_authorized":
            api_exec = authorization_manifest.get("api_execution") or {}
            return bool(authorization_manifest.get("allowed_targets")) or bool(
                (api_exec.get("sidecar") or {}).get("enabled")
            )

        return False

    def _check_unsupported_condition(
        self, condition: str, facts_by_category: dict, project_scope: dict
    ) -> bool:
        """Check if an unsupported condition applies."""
        condition_lower = condition.lower()

        if "python version < 3.12" in condition_lower:
            # Check Python version
            for fact in facts_by_category.get("language", []):
                if fact.get("name") == "primary" and fact.get("value") == "python":
                    # Would need version check - simplified for now
                    return False

        if "no python project manifest" in condition_lower:
            manifests = facts_by_category.get("manifest", [])
            python_manifests = [
                "pyproject.toml",
                "setup.py",
                "setup.cfg",
                "requirements.txt",
                "Pipfile",
                "poetry.lock",
            ]
            return not any(f.get("name") in python_manifests for f in manifests)

        if "no pytest configuration" in condition_lower:
            for cat in ["manifest", "config", "tool"]:
                for fact in facts_by_category.get(cat, []):
                    if "pytest" in fact.get("name", "").lower():
                        return False
            return True

        if "no js/ts project manifest" in condition_lower:
            return not any(
                f.get("name") == "package.json" for f in facts_by_category.get("manifest", [])
            )

        if "no jest/vitest configuration" in condition_lower:
            for cat in ("tool", "framework", "dependency", "manifest"):
                for fact in facts_by_category.get(cat, []):
                    name = str(fact.get("name", "")).lower()
                    if "jest.config" in name or "vitest.config" in name or name in {"jest", "vitest"}:
                        return False
            return True

        if "no go.mod" in condition_lower:
            return not any(f.get("name") == "go.mod" for f in facts_by_category.get("manifest", []))

        if "no go test files" in condition_lower:
            return not any(
                "go" in str(f.get("name", "")).lower()
                for f in facts_by_category.get("test_file", [])
            )

        if "no java project manifest" in condition_lower:
            return not any(
                f.get("name") in {"pom.xml", "build.gradle", "build.gradle.kts"}
                for f in facts_by_category.get("manifest", [])
            )

        if "no java test files" in condition_lower:
            return not any(
                "java" in str(f.get("name", "")).lower()
                and "javascript" not in str(f.get("name", "")).lower()
                for f in facts_by_category.get("test_file", [])
            )

        if "no .net project manifest" in condition_lower:
            return not any(
                f.get("name") in {"*.csproj", "*.sln"}
                for f in facts_by_category.get("manifest", [])
            )

        if "no .net test files" in condition_lower:
            return not any(
                "csharp" in str(f.get("name", "")).lower()
                for f in facts_by_category.get("test_file", [])
            )

        if "no playwright configuration" in condition_lower:
            if self._has_black_box_web_mode(facts_by_category):
                return False
            for cat in ("tool", "framework", "dependency", "manifest"):
                for fact in facts_by_category.get(cat, []):
                    name = str(fact.get("name", "")).lower()
                    if "playwright.config" in name or name == "playwright":
                        return False
            return True

        if "no playwright test files" in condition_lower:
            if self._has_black_box_web_mode(facts_by_category):
                return False
            for fact in facts_by_category.get("test_file", []):
                if str(fact.get("name", "")).lower() == "javascript test files":
                    evidence_blob = " ".join(str(e).lower() for e in fact.get("evidence", []))
                    if ".spec." in evidence_blob or "e2e" in evidence_blob or "playwright" in evidence_blob:
                        return False
            return True

        if "no javascript/typescript test files" in condition_lower:
            return not any(
                str(f.get("name", "")).lower() == "javascript test files"
                for f in facts_by_category.get("test_file", [])
            )

        if "no test files" in condition_lower:
            test_files = facts_by_category.get("test_file", [])
            python_tests = [f for f in test_files if "python" in f.get("name", "").lower()]
            return len(python_tests) == 0

        if "no openapi specification" in condition_lower:
            api_specs = facts_by_category.get("api_spec", [])
            return len(api_specs) == 0

        if "openapi version not 3.0" in condition_lower:
            for fact in facts_by_category.get("api_spec", []):
                value = fact.get("value", "")
                if "3.0" not in value and "3.1" not in value:
                    return True
            return False

        if "api target not authorized" in condition_lower:
            return True  # Will be checked via authorization

        if "network egress denied" in condition_lower:
            return True  # Will be enforced at execution

        return False

    def _check_prerequisites(self, prerequisites: list[str]) -> list[str]:
        """Check external prerequisites."""
        missing = []
        for prereq in prerequisites:
            # Simplified check - in reality would check installed tools
            if "pytest" in prereq and "8.2" in prereq:
                # Would check pytest version
                pass
            elif "python" in prereq and "3.12" in prereq:
                # Would check Python version
                pass
            elif "docker" in prereq.lower():
                # Would check Docker availability
                pass
        return missing

    def _check_risk_authorization(
        self, capability: Capability, authorization_manifest: dict
    ) -> ApplicabilityResult | None:
        """Check if risk authorization is required and granted."""
        risk_level = capability.risk_level

        if risk_level in ["high", "critical"]:
            # Check if authorized in manifest
            authorized_risks = authorization_manifest.get("authorized_risks", [])
            if risk_level not in authorized_risks:
                return ApplicabilityResult(
                    capability_id=capability.capability_id,
                    state="Awaiting authorization",
                    reason=f"Risk level '{risk_level}' requires explicit authorization",
                    prerequisites=[f"Authorization for {risk_level} risk"],
                )

        return None

    def evaluate_all_capabilities(
        self, inspection_facts: list[dict], project_scope: dict, authorization_manifest: dict
    ) -> list[ApplicabilityResult]:
        """Evaluate all registered capabilities against project."""
        results = []
        for capability in self.registry.list_all():
            result = self.evaluate(
                capability.capability_id, inspection_facts, project_scope, authorization_manifest
            )
            results.append(result)
        return results


# ==============================================================================
# Public API
# ==============================================================================


def evaluate_all_capabilities(
    inspection_facts: list[dict],
    project_scope: dict,
    authorization_manifest: dict,
    registry: CapabilityRegistry | None = None,
) -> list[ApplicabilityResult]:
    """Evaluate all registered capabilities against project."""
    registry = registry or CapabilityRegistry()
    evaluator = ApplicabilityEvaluator(registry)
    return evaluator.evaluate_all_capabilities(
        inspection_facts, project_scope, authorization_manifest
    )


def get_applicable_capabilities(
    inspection_facts: list[dict],
    project_scope: dict,
    authorization_manifest: dict,
    registry: CapabilityRegistry | None = None,
) -> list[str]:
    """Get list of applicable capability IDs."""
    registry = registry or CapabilityRegistry()
    evaluator = ApplicabilityEvaluator(registry)
    results = evaluator.evaluate_all_capabilities(
        inspection_facts, project_scope, authorization_manifest
    )
    return [r.capability_id for r in results if r.state == "Applicable"]


def get_capability_states(
    inspection_facts: list[dict],
    project_scope: dict,
    authorization_manifest: dict,
    registry: CapabilityRegistry | None = None,
) -> dict[str, ApplicabilityResult]:
    """Get full applicability state for all capabilities."""
    registry = registry or CapabilityRegistry()
    evaluator = ApplicabilityEvaluator(registry)
    results = evaluator.evaluate_all_capabilities(
        inspection_facts, project_scope, authorization_manifest
    )
    return {r.capability_id: r for r in results}


# ==============================================================================
# CLI Integration
# ==============================================================================

if __name__ == "__main__":
    import json
    import sys

    if len(sys.argv) > 1:
        # Load inspection facts from file
        facts_file = sys.argv[1]
        with open(facts_file) as f:
            facts = json.load(f)

        project_scope = json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}
        auth_manifest = json.loads(sys.argv[3]) if len(sys.argv) > 3 else {}

        results = evaluate_all_capabilities(
            inspection_facts=facts.get("facts", []),
            project_scope=project_scope,
            authorization_manifest=auth_manifest,
        )

        for r in results:
            print(f"{r['capability_id']}: {r['state']} - {r['reason']}")
    else:
        print(
            "Usage: python -m asta.capability <inspection_facts.json> [project_scope.json] [auth_manifest.json]"
        )
