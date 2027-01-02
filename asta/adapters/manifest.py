"""Adapter manifest definitions and validation."""

from __future__ import annotations

import posixpath
import re
from typing import Any, Literal

import jsonschema
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SHELL_META_RE = re.compile(r"[;&|`$><\r\n\x00]")
MARKER_TOKEN_RE = re.compile(r"^[A-Za-z0-9_ ()]+$")
ALLOWED_EXECUTABLES = frozenset({
    "python",
    "python3",
    "mvn",
    "gradle",
    "npx",
    "go",
    "dotnet",
    "semgrep",
    "bandit",
    "gitleaks",
    "pip-audit",
    "osv-scanner",
})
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

    timeout_seconds: int = Field(default=300, ge=1, le=3600)
    cpu_cores: float = Field(default=2.0, gt=0.0, le=8.0)
    memory_mb: int = Field(default=2048, ge=64, le=8192)
    disk_mb: int = Field(default=1024, ge=16, le=20480)
    max_processes: int = Field(default=50, ge=1, le=1024)
    output_mb: int = Field(default=5, ge=1, le=50)
    junit_max_bytes: int = Field(default=5 * 1024 * 1024, ge=1024, le=50 * 1024 * 1024)


class AdapterManifest(BaseModel):
    """Validated adapter contract manifest per ASTA."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    adapter_id: str = Field(min_length=1, pattern=r"^[a-z][a-z0-9_.-]*$")
    contract_version: str = Field(default="1.0.0")
    adapter_version: str = Field(min_length=1)
    capabilities: tuple[str, ...] = Field(default_factory=tuple)
    taxonomy_tags: tuple[tuple[str, tuple[str, ...]], ...] = Field(default_factory=tuple)
    applicability_signals: tuple[dict, ...] = Field(default_factory=tuple)
    support_state: Literal["supported", "partial", "unsupported"] = "supported"
    risk_class: Literal["Safe", "Needs approval", "Destructive", "Active security", "High traffic"] = "Safe"
    prerequisites: tuple[str, ...] = Field(default_factory=tuple)
    tool_name: str = Field(min_length=1)
    tool_version: str = Field(min_length=1)
    license: str = Field(default="MIT")
    supported_os: tuple[str, ...] = Field(default_factory=tuple)
    supported_runtime: str = Field(min_length=1)
    command_template: CommandTemplateSpec = Field(default_factory=CommandTemplateSpec)
    input_schema: dict[str, Any] = Field(default_factory=dict)
    output_schema: dict[str, Any] = Field(default_factory=dict)
    evidence_mapping: dict[str, str] = Field(default_factory=dict)
    limits: AdapterLimits = Field(default_factory=AdapterLimits)
    unsupported_conditions: tuple[str, ...] = Field(default_factory=tuple)

    @model_validator(mode="after")
    def _validate_json_schemas(self) -> AdapterManifest:
        for schema_name, schema in (
            ("input_schema", self.input_schema),
            ("output_schema", self.output_schema),
        ):
            try:
                from jsonschema import Draft7Validator
                Draft7Validator.check_schema(schema)
            except jsonschema.SchemaError as exc:
                raise ValueError(f"Invalid {schema_name}: {exc.message}") from exc
        return self

    def __hash__(self) -> int:
        return hash((
            self.adapter_id,
            self.contract_version,
            self.adapter_version,
            self.capabilities,
            self.taxonomy_tags,
            self.applicability_signals,
            self.support_state,
            self.risk_class,
            self.prerequisites,
            self.tool_name,
            self.tool_version,
            self.limits,
            self.unsupported_conditions,
        ))


def validate_manifest(raw: dict) -> AdapterManifest:
    """Validate and return an immutable adapter manifest."""
    try:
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

    if path_part.strip() == "./..." and "::" not in raw:
        return "./..."
    normalized = posixpath.normpath(path_part.replace("\\", "/"))
    if normalized in ("..", "") or normalized.startswith("../") or normalized.startswith("/"):
        raise ManifestValidationError(f"Path traversal disallowed in selector: {raw!r}")
    return normalized if "::" not in raw else f"{normalized}::{node_part}"


def validate_draft_selector(selector: str) -> str:
    """Validate a draft test selector so it stays strictly inside /workspace/drafts."""
    if not isinstance(selector, str) or not selector.strip():
        raise ManifestValidationError("Draft selector must be a non-empty string")
    raw = selector.strip()
    if SHELL_META_RE.search(raw):
        raise ManifestValidationError(f"Draft selector contains disallowed characters: {raw!r}")
    if raw.startswith("-") or "\\" in raw:
        raise ManifestValidationError(f"Draft selector must stay inside /workspace/drafts: {raw!r}")
    if ":" in raw and raw[1:2] == ":":
        raise ManifestValidationError(f"Drive-qualified paths are disallowed in draft selector: {raw!r}")
    if "::" in raw:
        path_part, node_part = raw.split("::", 1)
        if not node_part or ".." in node_part or SHELL_META_RE.search(node_part):
            raise ManifestValidationError(f"Invalid draft node selector: {raw!r}")
    else:
        path_part = raw

    normalized = posixpath.normpath(path_part.replace("\\", "/"))
    if ".." in normalized.split("/"):
        raise ManifestValidationError(f"Path traversal disallowed in draft selector: {raw!r}")
    if normalized != "/workspace/drafts" and not normalized.startswith("/workspace/drafts/"):
        raise ManifestValidationError(f"Draft selector must be inside /workspace/drafts: {raw!r}")
    return normalized if "::" not in raw else f"{normalized}::{node_part}"


def validate_marker_expression(marker: str) -> str:
    """Validate a pytest -m marker expression."""
    if not isinstance(marker, str) or not marker.strip():
        raise ManifestValidationError("Marker expression cannot be empty")
    cleaned = marker.strip()
    if SHELL_META_RE.search(cleaned) or not re.match(r"^[A-Za-z0-9_ ()]+$", cleaned):
        raise ManifestValidationError(f"Invalid pytest marker expression: {marker!r}")
    return cleaned


def validate_command_args(
    manifest: Any,
    argv: list[str],
    *,
    allow_draft_selectors: bool = False,
) -> list[str]:
    """Validate that an argv list strictly conforms to the manifest command template."""
    if not isinstance(argv, list) or not argv:
        raise ManifestValidationError("Command argv must be a non-empty list")
    for token in argv:
        if not isinstance(token, str) or not token or SHELL_META_RE.search(token):
            raise ManifestValidationError(f"Disallowed command token: {token!r}")

    tmpl = manifest.command_template if hasattr(manifest, "command_template") else manifest.get("command_template", {})
    executable = tmpl.executable if hasattr(tmpl, "executable") else tmpl.get("executable", "")
    base_args = tmpl.base_args if hasattr(tmpl, "base_args") else tmpl.get("base_args", [])
    tmpl_allowed = tmpl.allowed_flags if hasattr(tmpl, "allowed_flags") else tmpl.get("allowed_flags", [])

    expected_prefix = [executable, *base_args]
    valid_prefixes = [expected_prefix]
    if getattr(manifest, "adapter_id", None) == "jest_adapter":
        valid_prefixes.append(["npx", "vitest", "run"])
    elif getattr(manifest, "adapter_id", None) == "junit_adapter":
        valid_prefixes.append(["gradle", "test"])

    matched_prefix = next((p for p in valid_prefixes if argv[: len(p)] == p), None)
    if matched_prefix is None:
        raise ManifestValidationError(
            f"Command must start with allowlisted template {expected_prefix}, got {argv[:len(expected_prefix)]}"
        )

    exact_flags = {flag for flag in tmpl_allowed if not flag.endswith(("=", ":"))}
    prefix_flags = tuple(flag for flag in tmpl_allowed if flag.endswith(("=", ":")))
    output_path_prefixes = (
        "--outputFile=",
        "--output=",
        "--output-file=",
        "--results-directory=",
        "--coverageDirectory=",
        "--trace-dir=",
        "-coverprofile=",
        "-DreportsDirectory=",
        "-Dproject.build.directory=",
        "--project-cache-dir=",
        "-p:BaseIntermediateOutputPath=",
        "-p:OutputPath=",
    )
    idx = len(matched_prefix)
    while idx < len(argv):
        arg = argv[idx]
        if arg in exact_flags:
            idx += 1
            continue
        if arg in (
            "--junitxml=/workspace/outputs/junit.xml",
            "--basetemp=/workspace/outputs/pytest_tmp",
            "--cov=.",
            "--cov-report=json:/workspace/outputs/coverage.json",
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
                raise ValueError("'-m' flag requires a marker expression")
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
                raise ValueError(f"Invalid --maxfail value: {arg!r}")
            idx += 1
            continue
        if arg in {"--headed", "--ui", "--passWithNoTests", "--forceExit"}:
            raise ManifestValidationError(
                f"Flag {arg!r} is not allowed in approved execution (hangs or masks results)"
            )
        _bounded = {
            "--workers=": (1, 16),
            "--maxWorkers=": (1, 16),
            "--retries=": (0, 5),
            "--max-failures=": (1, 1000),
            "--count=": (1, 100),
            "-count=": (1, 100),
            "--parallel=": (1, 16),
            "-parallel=": (1, 16),
            "-p=": (1, 16),
        }
        for _prefix, (_lo, _hi) in _bounded.items():
            if arg.startswith(_prefix):
                _val = arg[len(_prefix) :]
                if not _val.isdigit() or not (_lo <= int(_val) <= _hi):
                    raise ManifestValidationError(
                        f"Flag value out of bounds [{_lo},{_hi}]: {arg!r}"
                    )
        if arg.startswith(("--timeout=", "--global-timeout=", "-timeout=")):
            _val = arg.split("=", 1)[1].rstrip("smh")
            if not _val.isdigit() or int(_val) < 1:
                raise ManifestValidationError(f"Invalid timeout flag value: {arg!r}")
        if arg.startswith(("--reporter=", "--reporters=", "--settings=", "--config=")):
            _val = arg.split("=", 1)[1]
            if _val.startswith(("/", "\\")) or ".." in _val.split("/"):
                raise ManifestValidationError(
                    f"Config/reporter path must stay inside the project: {arg!r}"
                )
        if any(arg.startswith(prefix) for prefix in prefix_flags):
            if any(arg.startswith(out_prefix) for out_prefix in output_path_prefixes):
                _, val = arg.split("=", 1)
                norm_val = posixpath.normpath(val.replace("\\", "/"))
                if norm_val != "/workspace/outputs" and not norm_val.startswith(
                    "/workspace/outputs/"
                ):
                    raise ManifestValidationError(
                        f"Output flag path must stay inside /workspace/outputs: {arg!r}"
                    )
            idx += 1
            continue
        if arg.startswith("-"):
            raise ManifestValidationError(f"Disallowed flag in command argv: {arg!r}")
        if allow_draft_selectors and arg.replace("\\", "/").startswith("/workspace/drafts"):
            validate_draft_selector(arg)
            idx += 1
            continue
        # Assume it's a relative selector
        validate_relative_selector(arg)
        idx += 1

    return list(argv)


# =============================================================================
# Adapter Manifests (Lazy-loaded to avoid circular imports)
# =============================================================================

# These are defined in their respective adapter modules
# Import them here so they're available when importing from asta.adapters.manifest
def __getattr__(name: str):
    """Lazy-load adapter manifests on first access."""
    if name == "HTTPX_ADAPTER_MANIFEST":
        from asta.adapters.httpx_adapter import HTTPX_ADAPTER_MANIFEST
        return HTTPX_ADAPTER_MANIFEST
    elif name == "SCHEMATHESIS_ADAPTER_MANIFEST":
        from asta.adapters.schemathesis_adapter import SCHEMATHESIS_ADAPTER_MANIFEST
        return SCHEMATHESIS_ADAPTER_MANIFEST
    elif name == "JUNIT_ADAPTER_MANIFEST":
        from asta.adapters.junit_adapter import JUNIT_ADAPTER_MANIFEST
        return JUNIT_ADAPTER_MANIFEST
    elif name == "JEST_ADAPTER_MANIFEST":
        from asta.adapters.jest_adapter import JEST_ADAPTER_MANIFEST
        return JEST_ADAPTER_MANIFEST
    elif name == "PLAYWRIGHT_ADAPTER_MANIFEST":
        from asta.adapters.playwright_adapter import PLAYWRIGHT_ADAPTER_MANIFEST
        return PLAYWRIGHT_ADAPTER_MANIFEST
    elif name == "GOTEST_ADAPTER_MANIFEST":
        from asta.adapters.go_test_adapter import GOTEST_ADAPTER_MANIFEST
        return GOTEST_ADAPTER_MANIFEST
    elif name == "DOTNET_TEST_ADAPTER_MANIFEST":
        from asta.adapters.dotnet_test_adapter import DOTNET_TEST_ADAPTER_MANIFEST
        return DOTNET_TEST_ADAPTER_MANIFEST
    elif name == "MUTMUT_ADAPTER_MANIFEST":
        from asta.adapters.mutmut_adapter import MUTMUT_ADAPTER_MANIFEST
        return MUTMUT_ADAPTER_MANIFEST
    elif name == "STRYKER_ADAPTER_MANIFEST":
        from asta.adapters.stryker_adapter import STRYKER_ADAPTER_MANIFEST
        return STRYKER_ADAPTER_MANIFEST
    elif name == "SECURITY_ADAPTER_MANIFEST":
        from asta.adapters.security_adapter import SECURITY_ADAPTER_MANIFEST
        return SECURITY_ADAPTER_MANIFEST
    elif name == "PROTOCOL_ADAPTER_MANIFEST":
        from asta.adapters.protocol_adapter import PROTOCOL_ADAPTER_MANIFEST
        return PROTOCOL_ADAPTER_MANIFEST
    elif name == "ASYNC_ADAPTER_MANIFEST":
        from asta.adapters.protocol_adapter import ASYNC_ADAPTER_MANIFEST
        return ASYNC_ADAPTER_MANIFEST
    elif name == "M5D_ADAPTER_MANIFEST":
        from asta.adapters.m5d_adapter import M5D_ADAPTER_MANIFEST
        return M5D_ADAPTER_MANIFEST
    elif name == "MOBILE_ADAPTER_MANIFEST":
        from asta.adapters.mobile_adapter import MOBILE_ADAPTER_MANIFEST
        return MOBILE_ADAPTER_MANIFEST
    elif name == "IOS_ADAPTER_MANIFEST":
        from asta.adapters.mobile_adapter import IOS_ADAPTER_MANIFEST
        return IOS_ADAPTER_MANIFEST
    raise AttributeError(f"module 'asta.adapters.manifest' has no attribute '{name}'")


class AdapterRegistry:
    """Registry of validated ASTA execution adapters."""

    def __init__(self, register_builtins: bool = True) -> None:
        self._adapters: dict[str, AdapterManifest] = {}
        if register_builtins:
            from asta.adapters.dotnet_test_adapter import DOTNET_TEST_ADAPTER_MANIFEST
            from asta.adapters.go_test_adapter import GOTEST_ADAPTER_MANIFEST
            from asta.adapters.httpx_adapter import HTTPX_ADAPTER_MANIFEST
            from asta.adapters.jest_adapter import JEST_ADAPTER_MANIFEST
            from asta.adapters.junit_adapter import JUNIT_ADAPTER_MANIFEST
            from asta.adapters.m5d_adapter import M5D_ADAPTER_MANIFEST
            from asta.adapters.mobile_adapter import IOS_ADAPTER_MANIFEST, MOBILE_ADAPTER_MANIFEST
            from asta.adapters.mutmut_adapter import MUTMUT_ADAPTER_MANIFEST
            from asta.adapters.playwright_adapter import PLAYWRIGHT_ADAPTER_MANIFEST
            from asta.adapters.protocol_adapter import (
                ASYNC_ADAPTER_MANIFEST,
                PROTOCOL_ADAPTER_MANIFEST,
            )
            from asta.adapters.pytest_adapter import PYTEST_ADAPTER_MANIFEST
            from asta.adapters.schemathesis_adapter import SCHEMATHESIS_ADAPTER_MANIFEST
            from asta.adapters.security_adapter import SECURITY_ADAPTER_MANIFEST
            from asta.adapters.stryker_adapter import STRYKER_ADAPTER_MANIFEST

            self.register(PYTEST_ADAPTER_MANIFEST)
            self.register(HTTPX_ADAPTER_MANIFEST)
            self.register(SCHEMATHESIS_ADAPTER_MANIFEST)
            self.register(JUNIT_ADAPTER_MANIFEST)
            self.register(JEST_ADAPTER_MANIFEST)
            self.register(PLAYWRIGHT_ADAPTER_MANIFEST)
            self.register(GOTEST_ADAPTER_MANIFEST)
            self.register(DOTNET_TEST_ADAPTER_MANIFEST)
            self.register(SECURITY_ADAPTER_MANIFEST)
            self.register(MUTMUT_ADAPTER_MANIFEST)
            self.register(STRYKER_ADAPTER_MANIFEST)
            self.register(PROTOCOL_ADAPTER_MANIFEST)
            self.register(ASYNC_ADAPTER_MANIFEST)
            self.register(M5D_ADAPTER_MANIFEST)
            self.register(MOBILE_ADAPTER_MANIFEST)
            self.register(IOS_ADAPTER_MANIFEST)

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


# =============================================================================
# PYTEST Adapter Manifest
# =============================================================================

PYTEST_ADAPTER_INPUT_SCHEMA: dict[str, Any] = {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "type": "object",
    "required": ["selectors", "flags", "junit_xml_path"],
    "properties": {
        "selectors": {
            "type": "array",
            "minItems": 0,
            "items": {"type": "string", "minLength": 1},
        },
        "draft_selectors": {
            "type": "array",
            "minItems": 0,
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
        "test_level": {"type": ["string", "null"], "enum": ["unit", "integration", "regression", "system", "api", "ui", "accessibility", None]},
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
        "failure_reason",
        "cases",
        "artifact_refs",
    ],
    "properties": {
        "adapter_id": {"type": "string", "const": "pytest_adapter"},
        "adapter_version": {"type": "string"},
        "tool_name": {"type": "string", "const": "pytest"},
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
}

PYTEST_ADAPTER_MANIFEST = AdapterManifest(
    adapter_id="pytest_adapter",
    contract_version="1.0.0",
    adapter_version="1.0.0",
    capabilities=("pytest_unit", "pytest_integration", "pytest_regression", "pytest_system"),
    taxonomy_tags=(
        ("test_levels", ("unit", "integration", "regression", "system")),
        ("domains", ("backend", "library")),
        ("techniques", ("unit_test", "integration_test", "regression_test", "system_test")),
        ("validation_intents", ("functional_correctness", "regression_prevention")),
    ),
    applicability_signals=(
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
            "description": "pytest configuration (pytest.ini, pyproject.toml [tool.pytest])",
        },
        {
            "name": "test_files",
            "category": "test_file",
            "required": True,
            "description": "Python test files matching pytest naming conventions",
        },
    ),
    support_state="supported",
    risk_class="Safe",
    prerequisites=("docker-worker", "pytest>=8.2.0", "python>=3.12"),
    tool_name="pytest",
    tool_version=">=8.2.0",
    license="MIT",
    supported_os=("linux",),
    supported_runtime="python>=3.12",
    command_template=CommandTemplateSpec(
        executable="python",
        base_args=["-m", "pytest"],
        allowed_flags=sorted(ALLOWED_PYTEST_FLAGS),
        allow_shell=False,
    ),
    input_schema={
        "$schema": "http://json-schema.org/draft-07/schema#",
        "type": "object",
        "required": ["flags", "junit_xml_path"],
        "properties": {
            "selectors": {
                "type": "array",
                "minItems": 0,
                "items": {"type": "string", "minLength": 1},
            },
            "draft_selectors": {
                "type": "array",
                "minItems": 0,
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
            "test_level": {"type": ["string", "null"], "enum": ["unit", "integration", "regression", "system", "api", "ui", "accessibility", None]},
        },
        "additionalProperties": False,
    },
    output_schema={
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
            "failure_reason",
            "cases",
            "artifact_refs",
        ],
        "properties": {
            "adapter_id": {"type": "string", "const": "pytest_adapter"},
            "adapter_version": {"type": "string"},
            "tool_name": {"type": "string", "const": "pytest"},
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
    evidence_mapping={
        "passed_with_tests": "Passed",
        "failed_with_assertions": "Failed",
        "no_tests_collected": "Skipped",
        "all_tests_skipped": "Skipped",
        "malformed_or_missing_junit": "Error",
        "pytest_internal_error": "Error",
        "timeout_default": "Error",
        "timeout_assertion": "Failed",
    },
    limits=AdapterLimits(
        timeout_seconds=300,
        cpu_cores=2.0,
        memory_mb=2048,
        disk_mb=512,
        max_processes=50,
        output_mb=5,
        junit_max_bytes=5 * 1024 * 1024,
    ),
    unsupported_conditions=(
        "No Python project manifest found",
        "No pytest configuration found",
        "No test files found",
        "Python version < 3.12",
        "Non-overlapping selector unavailable",
    ),
)


# =============================================================================
# Exports
# =============================================================================

__all__ = [
    "ManifestValidationError",
    "ApplicabilitySignalSpec",
    "CommandTemplateSpec",
    "AdapterLimits",
    "AdapterManifest",
    "validate_manifest",
    "validate_relative_selector",
    "validate_marker_expression",
    "validate_command_args",
    "AdapterRegistry",
    "PYTEST_ADAPTER_MANIFEST",
    "PYTEST_ADAPTER_INPUT_SCHEMA",
    "PYTEST_ADAPTER_OUTPUT_SCHEMA",
]
