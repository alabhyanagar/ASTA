"""ASTA M1b Adapter Contracts and Execution Adapters."""

from asta.adapters.httpx_adapter import HTTPX_ADAPTER_MANIFEST, CheckedResponse, HttpxAdapter
from asta.adapters.manifest import (
    PYTEST_ADAPTER_MANIFEST,
    AdapterLimits,
    AdapterManifest,
    AdapterRegistry,
    ApplicabilitySignalSpec,
    CommandTemplateSpec,
    ManifestValidationError,
    validate_command_args,
    validate_manifest,
    validate_marker_expression,
    validate_relative_selector,
)
from asta.adapters.pytest_adapter import (
    PytestAdapter,
    PytestCaseResult,
    PytestExecutionOutput,
    PytestJUnitSummary,
    parse_junit_xml,
)
from asta.adapters.schemathesis_adapter import SCHEMATHESIS_ADAPTER_MANIFEST, SchemathesisAdapter

__all__ = [
    "PYTEST_ADAPTER_MANIFEST",
    "HTTPX_ADAPTER_MANIFEST",
    "SCHEMATHESIS_ADAPTER_MANIFEST",
    "AdapterLimits",
    "AdapterManifest",
    "AdapterRegistry",
    "ApplicabilitySignalSpec",
    "CommandTemplateSpec",
    "ManifestValidationError",
    "PytestAdapter",
    "HttpxAdapter",
    "SchemathesisAdapter",
    "CheckedResponse",
    "PytestCaseResult",
    "PytestExecutionOutput",
    "PytestJUnitSummary",
    "parse_junit_xml",
    "validate_command_args",
    "validate_manifest",
    "validate_marker_expression",
    "validate_relative_selector",
]
