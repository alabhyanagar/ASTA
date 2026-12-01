"""Adapter manifest contract, strict validation, and registry (ASTA-060)."""

from __future__ import annotations

import posixpath
import re
from typing import Any, Literal

import jsonschema
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SHELL_META_RE = re.compile(r"[;&|`$><\r\n\x00]")
MARKER_TOKEN_RE = re.compile(r"^[A-Za-z0-9_ ()]+$")
ALLOWED_EXECUTABLES = frozenset({"python", "python3"})
ALLOWED_PYTEST_FLAGS = frozenset({"-q", "-v", "--tb=short", "--tb=line", "--tb=no", "-x"})


class ManifestValidationError(ValueError):
    """Raised when an adapter manifest or command invocation fails contract validation."""


class ApplicabilitySignalSpec(BaseModel):
    """Required or optional static inspection signal declared by an adapter."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1)
    category: str = Field(min_length=1)
    required: bool = True
    description: str = Field(min_length=1)


class CommandTemplateSpec(BaseModel):
    """Allowlisted command template; shell execution is permanently disallowed."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    executable: str = Field(min_length=1)
    base_args: list[str] = Field(min_length=1)
    allowed_flags: list[str] = Field(default_factory=list)
    allow_shell: Literal[False] = False

    @field_validator("executable")
    @classmethod
    def _validate_executable(cls, value: str) -> str:
        if value not in ALLOWED_EXECUTABLES:
            raise ValueError(
                f"Executable '{value}' is not in allowlist {sorted(ALLOWED_EXECUTABLES)}"
            )
        if SHELL_META_RE.search(value):
            raise ValueError("Executable contains disallowed shell metacharacters")
        return value

    @field_validator("base_args", "allowed_flags")
    @classmethod
    def _validate_arg_items(cls, items: list[str]) -> list[str]:
        for item in items:
            if not item or SHELL_META_RE.search(item):
                raise ValueError(f"Invalid command template token: {item!r}")
        return items


class AdapterLimits(BaseModel):
    """Resource ceilings declared by an adapter manifest."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    timeout_seconds: int = Field(default=300, ge=1, le=300)
    cpu_cores: float = Field(default=2.0, gt=0.0, le=4.0)
    memory_mb: int = Field(default=2048, ge=64, le=4096)
    disk_mb: int = Field(default=512, ge=16, le=10240)
    max_processes: int = Field(default=50, ge=1, le=256)
    output_mb: int = Field(default=5, ge=1, le=50)
    junit_max_bytes: int = Field(default=5 * 1024 * 1024, ge=1024, le=10 * 1024 * 1024)


class AdapterManifest(BaseModel):
    """Validated adapter contract manifest per ASTA-060."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    adapter_id: str = Field(min_length=1, pattern=r"^[a-z][a-z0-9_.-]*$")
    contract_version: str = Field(min_length=1)
    adapter_version: str = Field(min_length=1)
    capabilities: list[str] = Field(min_length=1)
    taxonomy_tags: dict[str, list[str]] = Field(min_length=1)
    applicability_signals: list[ApplicabilitySignalSpec] = Field(min_length=1)
    support_state: Literal["supported", "partial", "unsupported"]
    risk_class: Literal["Safe", "Needs approval", "Destructive", "Active security", "High traffic"]
    prerequisites: list[str] = Field(min_length=1)
    tool_name: str = Field(min_length=1)
    tool_version: str = Field(min_length=1)
    license: str = Field(min_length=1)
    supported_os: list[str] = Field(min_length=1)
    supported_runtime: str = Field(min_length=1)
    command_template: CommandTemplateSpec
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    evidence_mapping: dict[str, str] = Field(min_length=1)
    limits: AdapterLimits
    unsupported_conditions: list[str] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_json_schemas(self) -> AdapterManifest:
        for schema_name, schema in (
            ("input_schema", self.input_schema),
            ("output_schema", self.output_schema),
        ):
            try:
                jsonschema.Draft7Validator.check_schema(schema)
            except jsonschema.SchemaError as exc:
                raise ValueError(f"Invalid {schema_name}: {exc.message}") from exc
        return self


def validate_manifest(raw: AdapterManifest | dict[str, Any]) -> AdapterManifest:
    """Validate and return an immutable AdapterManifest."""
    try:
        if isinstance(raw, AdapterManifest):
            return AdapterManifest.model_validate(raw.model_dump())
        return AdapterManifest.model_validate(raw)
    except Exception as exc:
        raise ManifestValidationError(f"Adapter manifest validation failed: {exc}") from exc


def validate_relative_selector(selector: str) -> str:
    """Validate a pytest target path selector so it stays inside /workspace/source."""
    if not isinstance(selector, str) or not selector.strip():
        raise ManifestValidationError("Pytest selector must be a non-empty string")
    raw = selector.strip()
    if SHELL_META_RE.search(raw):
        raise ManifestValidationError(f"Selector contains disallowed characters: {raw!r}")
    if raw.startswith("-") or raw.startswith("/") or raw.startswith("\\"):
        raise ManifestValidationError(f"Selector must be a relative path inside source: {raw!r}")
    if ":" in raw and raw[1:2] == ":":
        raise ManifestValidationError(f"Drive-qualified paths are disallowed in selector: {raw!r}")
    if "::" in raw:
        path_part, node_part = raw.split("::", 1)
        if not node_part or ".." in node_part or SHELL_META_RE.search(node_part):
            raise ManifestValidationError(f"Invalid pytest node selector: {raw!r}")
    else:
        path_part = raw

    normalized = posixpath.normpath(path_part.replace("\\", "/"))
    if normalized in ("..", "") or normalized.startswith("../") or normalized.startswith("/"):
        raise ManifestValidationError(f"Path traversal disallowed in selector: {raw!r}")
    return normalized if "::" not in raw else f"{normalized}::{node_part}"


def validate_marker_expression(marker: str) -> str:
    """Validate a pytest -m marker expression."""
    if not isinstance(marker, str) or not marker.strip():
        raise ManifestValidationError("Marker expression cannot be empty")
    cleaned = marker.strip()
    if SHELL_META_RE.search(cleaned) or not MARKER_TOKEN_RE.match(cleaned):
        raise ManifestValidationError(f"Invalid pytest marker expression: {marker!r}")
    return cleaned


def validate_command_args(manifest: AdapterManifest, argv: list[str]) -> list[str]:
    """Validate that an argv list strictly conforms to the manifest command template."""
    if not isinstance(argv, list) or not argv:
        raise ManifestValidationError("Command argv must be a non-empty list")
    for token in argv:
        if not isinstance(token, str) or not token or SHELL_META_RE.search(token):
            raise ManifestValidationError(f"Disallowed command token: {token!r}")

    expected_prefix = [manifest.command_template.executable, *manifest.command_template.base_args]
    if argv[: len(expected_prefix)] != expected_prefix:
        raise ManifestValidationError(
            f"Command must start with allowlisted template {expected_prefix}, got {argv[:len(expected_prefix)]}"
        )

    allowed_flags = set(manifest.command_template.allowed_flags)
    idx = len(expected_prefix)
    while idx < len(argv):
        arg = argv[idx]
        if arg in allowed_flags:
            idx += 1
            continue
        if arg in (
            "--junitxml=/workspace/outputs/junit.xml",
            "--basetemp=/workspace/outputs/pytest_tmp",
        ):
            idx += 1
            continue
        if arg == "-o":
            if (
                idx + 1 >= len(argv)
                or argv[idx + 1] != "cache_dir=/workspace/outputs/.pytest_cache"
            ):
                raise ManifestValidationError(
                    "Only '-o cache_dir=/workspace/outputs/.pytest_cache' is allowed"
                )
            idx += 2
            continue
        if arg == "-m":
            if idx + 1 >= len(argv):
                raise ManifestValidationError("'-m' flag requires a marker expression")
            validate_marker_expression(argv[idx + 1])
            idx += 2
            continue
        if arg.startswith("--ignore="):
            rel = arg[len("--ignore=") :]
            validate_relative_selector(rel)
            idx += 1
            continue
        if arg.startswith("--maxfail="):
            val = arg[len("--maxfail=") :]
            if not val.isdigit() or int(val) < 1:
                raise ManifestValidationError(f"Invalid --maxfail value: {arg!r}")
            idx += 1
            continue
        if arg.startswith("-"):
            raise ManifestValidationError(f"Disallowed flag in command argv: {arg!r}")
        validate_relative_selector(arg)
        idx += 1

    return list(argv)


PYTEST_ADAPTER_INPUT_SCHEMA: dict[str, Any] = {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "type": "object",
    "required": ["selectors", "flags", "junit_xml_path"],
    "properties": {
        "selectors": {
            "type": "array",
            "minItems": 1,
            "items": {"type": "string", "minLength": 1},
        },
        "ignore_paths": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
        },
        "marker": {"type": ["string", "null"]},
        "flags": {
            "type": "array",
            "items": {"type": "string", "enum": sorted(ALLOWED_PYTEST_FLAGS)},
        },
        "junit_xml_path": {"type": "string", "const": "/workspace/outputs/junit.xml"},
    },
    "additionalProperties": False,
}

PYTEST_ADAPTER_OUTPUT_SCHEMA: dict[str, Any] = {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "type": "object",
    "required": [
        "adapter_id",
        "adapter_version",
        "tool_name",
        "tool_version",
        "exit_code",
        "duration_seconds",
        "raw_outcome",
        "tests_total",
        "tests_executed",
        "passed_count",
        "failed_count",
        "error_count",
        "skipped_count",
        "junit_valid",
        "cases",
        "artifact_refs",
    ],
    "properties": {
        "adapter_id": {"type": "string", "const": "pytest_adapter"},
        "adapter_version": {"type": "string", "minLength": 1},
        "tool_name": {"type": "string", "const": "pytest"},
        "tool_version": {"type": "string", "minLength": 1},
        "exit_code": {"type": "integer"},
        "duration_seconds": {"type": "number", "minimum": 0},
        "raw_outcome": {
            "type": "string",
            "enum": [
                "passed",
                "failed",
                "error",
                "no_tests_collected",
                "all_skipped",
                "timed_out",
                "resource_killed",
                "cancelled",
                "malformed_output",
            ],
        },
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
}

PYTEST_ADAPTER_MANIFEST = validate_manifest(
    {
        "adapter_id": "pytest_adapter",
        "contract_version": "1.0.0",
        "adapter_version": "1.0.0",
        "capabilities": ["pytest_unit", "pytest_integration"],
        "taxonomy_tags": {
            "test_levels": ["unit", "integration"],
            "domains": ["backend", "library"],
            "techniques": ["unit_test", "integration_test"],
            "validation_intents": ["functional_correctness", "regression_prevention"],
        },
        "applicability_signals": [
            {
                "name": "python_manifest",
                "category": "manifest",
                "required": True,
                "description": "Python project manifest (pyproject.toml, setup.py, requirements.txt)",
            },
            {
                "name": "pytest_config",
                "category": "tool",
                "required": True,
                "description": "pytest configuration or dependency signal",
            },
            {
                "name": "test_files",
                "category": "test_file",
                "required": True,
                "description": "Python test files matching pytest naming conventions",
            },
        ],
        "support_state": "supported",
        "risk_class": "Safe",
        "prerequisites": ["docker-worker", "pytest>=8.2.0", "python>=3.12"],
        "tool_name": "pytest",
        "tool_version": ">=8.2.0",
        "license": "MIT",
        "supported_os": ["linux"],
        "supported_runtime": "python>=3.12",
        "command_template": {
            "executable": "python",
            "base_args": ["-m", "pytest"],
            "allowed_flags": sorted(ALLOWED_PYTEST_FLAGS),
            "allow_shell": False,
        },
        "input_schema": PYTEST_ADAPTER_INPUT_SCHEMA,
        "output_schema": PYTEST_ADAPTER_OUTPUT_SCHEMA,
        "evidence_mapping": {
            "passed_with_tests": "Passed",
            "failed_with_assertions": "Failed",
            "no_tests_collected": "Skipped",
            "all_tests_skipped": "Skipped",
            "malformed_or_missing_junit": "Error",
            "pytest_internal_error": "Error",
            "timeout_default": "Error",
            "timeout_assertion": "Failed",
        },
        "limits": {
            "timeout_seconds": 300,
            "cpu_cores": 2.0,
            "memory_mb": 2048,
            "disk_mb": 512,
            "max_processes": 50,
            "output_mb": 5,
            "junit_max_bytes": 5 * 1024 * 1024,
        },
        "unsupported_conditions": [
            "No Python project manifest found",
            "No pytest configuration found",
            "No test files found",
            "Python version < 3.12",
            "Non-overlapping selector unavailable",
        ],
    }
)


class AdapterRegistry:
    """Registry of validated ASTA execution adapters."""

    def __init__(self, register_builtins: bool = True) -> None:
        self._adapters: dict[str, AdapterManifest] = {}
        if register_builtins:
            self.register(PYTEST_ADAPTER_MANIFEST)
            from asta.adapters.httpx_adapter import HTTPX_ADAPTER_MANIFEST
            from asta.adapters.schemathesis_adapter import SCHEMATHESIS_ADAPTER_MANIFEST

            self.register(SCHEMATHESIS_ADAPTER_MANIFEST)
            self.register(HTTPX_ADAPTER_MANIFEST)

    def register(self, manifest: AdapterManifest | dict[str, Any]) -> AdapterManifest:
        validated = validate_manifest(manifest)
        self._adapters[validated.adapter_id] = validated
        return validated

    def get(self, adapter_id: str) -> AdapterManifest | None:
        return self._adapters.get(adapter_id)

    def list_all(self) -> list[AdapterManifest]:
        return list(self._adapters.values())

    def get_by_capability(self, capability_id: str) -> AdapterManifest | None:
        for manifest in self._adapters.values():
            if capability_id in manifest.capabilities:
                return manifest
        return None
