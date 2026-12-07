"""Unified Adapter SPI for ASTA adapters."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class RawEvidence(BaseModel):
    """Raw evidence from adapter execution."""

    model_config = ConfigDict(extra="forbid")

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


class Check(BaseModel):
    """Test check specification."""

    model_config = ConfigDict(extra="forbid")

    key: str
    title: str
    description: str
    capability_id: str
    test_type: str
    domain: str | None = None
    protocol: str | None = None
    technique: str | None = None
    validation_intent: str | None = None
    state: str
    reason: str
    prerequisites: list[str] = field(default_factory=list)
    risk_level: str
    target: str | None = None
    limits: dict[str, Any] = field(default_factory=dict)
    evidence: list[str] = field(default_factory=list)
    adapter_id: str
    tool_versions: dict[str, str] = field(default_factory=dict)
    execution_spec: dict[str, Any] = field(default_factory=dict)


class AdapterManifest(BaseModel):
    """Validated adapter contract manifest per ASTA M1."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    adapter_id: str = Field(min_length=1, pattern=r"^[a-z][a-z0-9_.-]*$")
    contract_version: str = Field(default="1.0.0")
    adapter_version: str = Field(min_length=1)
    capabilities: tuple[str, ...] = Field(default_factory=tuple)
    taxonomy_tags: tuple[tuple[str, tuple[str, ...]], ...] = Field(default_factory=tuple)
    applicability_signals: tuple[dict, ...] = Field(default_factory=tuple)
    support_state: str = "supported"
    risk_class: str = "Safe"
    prerequisites: tuple[str, ...] = Field(default_factory=tuple)
    tool_name: str = Field(min_length=1)
    tool_version: str = Field(min_length=1)
    license: str = Field(default="MIT")
    supported_os: tuple[str, ...] = Field(default_factory=tuple)
    supported_runtime: str = Field(min_length=1)
    command_template: dict[str, Any] = Field(default_factory=dict)
    input_schema: dict[str, Any] = Field(default_factory=dict)
    output_schema: dict[str, Any] = field(default_factory=dict)
    evidence_mapping: dict[str, str] = field(default_factory=dict)
    limits: dict[str, Any] = field(default_factory=dict)
    unsupported_conditions: tuple[str, ...] = field(default_factory=tuple)


class BaseAdapter(ABC):
    """Abstract base class for ASTA adapters with unified SPI."""

    @property
    @abstractmethod
    def manifest(self) -> AdapterManifest:
        """Return the adapter manifest."""
        ...

    @property
    def adapter_id(self) -> str:
        """Unique identifier for this adapter."""
        return self.manifest.adapter_id

    @property
    def supported_capabilities(self) -> tuple[str, ...]:
        """Tuple of capability IDs this adapter supports."""
        return self.manifest.capabilities

    @abstractmethod
    def is_applicable(self, signals: dict[str, Any]) -> bool:
        """Check if this adapter is applicable given the project signals."""
        ...

    def build_input(
        self,
        selectors: list[str],
        ignore_paths: list[str] | None = None,
        marker: str | None = None,
        flags: list[str] | None = None,
        test_level: str | None = None,
    ) -> dict[str, Any]:
        """Validate and normalize structured adapter inputs."""
        ...

    @abstractmethod
    def build_command(
        self,
        selectors: list[str],
        ignore_paths: list[str] | None = None,
        marker: str | None = None,
        flags: list[str] | None = None,
        test_level: str | None = None,
    ) -> list[str]:
        """Build an allowlisted argv command (never shell strings)."""
        ...

    def extract_tool_version(
        self,
        stdout: str,
        worker_meta_bytes: bytes | None = None,
    ) -> str:
        """Extract exact tool version from worker metadata or output."""
        return self.manifest.tool_version

    @abstractmethod
    def parse_output(
        self,
        *,
        exit_code: int,
        duration_seconds: float,
        stdout: str,
        stderr: str,
        junit_xml_bytes: bytes | None = None,
        timed_out: bool = False,
        killed: bool = False,
        cancelled: bool = False,
        worker_meta_bytes: bytes | None = None,
        artifact_refs: dict[str, Any] | None = None,
        extra_canaries: tuple = (),
    ) -> RawEvidence:
        """Parse adapter output into standardized RawEvidence."""
        ...

    @abstractmethod
    def detect(self, project_path: Path) -> bool:
        """Detect if this adapter is applicable to the project."""
        ...

    def prepare_env(
        self,
        lockfiles: list[Path],
        workspace: Path,
    ) -> None:
        """Prepare the execution environment (install dependencies, etc.)."""
        # Default implementation - override in subclasses
        pass

    def plan_checks(
        self, scope: dict[str, Any], config: dict[str, Any]
    ) -> list[Check]:
        """Plan checks based on scope and configuration."""
        # Default implementation - override in subclasses
        return []


# Import here to avoid circular dependency
from asta.adapters.manifest import (
    AdapterManifest as ManifestAdapterManifest,
)
from asta.adapters.manifest import (
    AdapterRegistry as ManifestAdapterRegistry,
)
from asta.adapters.manifest import (
    ManifestValidationError,
    validate_command_args,
    validate_manifest,
    validate_marker_expression,
    validate_relative_selector,
)

__all__ = [
    "RawEvidence",
    "Check",
    "AdapterManifest",
    "BaseAdapter",
    "ManifestAdapterManifest",
    "ManifestAdapterRegistry",
    "ManifestValidationError",
    "validate_manifest",
    "validate_command_args",
    "validate_marker_expression",
    "validate_relative_selector",
]
