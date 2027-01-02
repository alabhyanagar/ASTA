"""Adapter manifest for M5d fixed worker (DB/AuthZ/load/DAST/IaC)."""
from __future__ import annotations

from typing import Any

from asta.adapters.manifest import validate_manifest
from asta.m5d.models import KIND_CAPABILITY, PSYCOPG_VERSION

_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "adapter_id", "adapter_version", "tool_name", "tool_version",
        "exit_code", "duration_seconds", "raw_outcome", "tests_total",
        "tests_executed", "passed_count", "failed_count", "error_count",
        "skipped_count", "junit_valid", "cases", "artifact_refs",
    ],
    "properties": {
        "adapter_id": {"enum": ["m5d_adapter"]},
        "adapter_version": {"type": "string"},
        "tool_name": {"type": "string"},
        "tool_version": {"type": "string"},
        "exit_code": {"type": "integer"},
        "duration_seconds": {"type": "number", "minimum": 0},
        "raw_outcome": {"enum": [
            "passed", "failed", "error", "inconclusive", "unsupported",
            "no_tests_collected", "malformed_output"]},
        "tests_total": {"type": "integer", "minimum": 0},
        "tests_executed": {"type": "integer", "minimum": 0},
        "passed_count": {"type": "integer", "minimum": 0},
        "failed_count": {"type": "integer", "minimum": 0},
        "error_count": {"type": "integer", "minimum": 0},
        "skipped_count": {"type": "integer", "minimum": 0},
        "junit_valid": {"type": "boolean"},
        "failure_reason": {"type": "string"},
        "cases": {"type": "array"},
        "artifact_refs": {"type": "object"},
        "m5d_results": {"type": "array"},
        "sarif": {"type": "object"},
    },
    "additionalProperties": False,
}

M5D_ADAPTER_MANIFEST = validate_manifest({
    "adapter_id": "m5d_adapter",
    "contract_version": "1.0.0",
    "adapter_version": "1.0.0",
    "capabilities": tuple(KIND_CAPABILITY.values()),
    "taxonomy_tags": (
        ("test_levels", ("api", "integration", "system", "security", "performance", "load")),
        ("domains", ("api", "database", "infrastructure")),
        ("techniques", ("db_migration", "authz", "load", "dast", "iac")),
        ("validation_intents", ("security", "functional_correctness")),
    ),
    "applicability_signals": (
        {"name": "m5d_spec", "category": "config", "required": True,
         "description": "User-approved hash-bound M5d spec file checks"},
        {"name": "api_target_authorized", "category": "authorization",
         "required": True, "description": "Sandbox app sidecar target"},
    ),
    "support_state": "supported",
    "risk_class": "Needs approval",
    "prerequisites": ("docker-worker", f"psycopg=={PSYCOPG_VERSION}", "Python 3.12+"),
    "tool_name": "asta-m5d-worker",
    "tool_version": "1.0.0",
    "license": "MIT",
    "supported_os": ("linux",),
    "supported_runtime": "python>=3.12",
    "command_template": {
        "executable": "python",
        "base_args": ["-m", "asta.worker.m5d_worker"],
        "allowed_flags": [], "allow_shell": False,
    },
    "input_schema": {"type": "object"},
    "output_schema": _OUTPUT_SCHEMA,
    "evidence_mapping": {
        "all_assertions_pass": "Passed", "any_assertion_fail": "Failed",
        "transport_or_output_error": "Error",
        "inferred_unconfirmed": "Inconclusive",
        "unsupported_feature": "Unsupported",
    },
    "limits": {"timeout_seconds": 900, "cpu_cores": 1.0, "memory_mb": 1024,
               "disk_mb": 256, "max_processes": 20, "output_mb": 10},
    "unsupported_conditions": (
        "No approved M5d spec checks", "No sandbox sidecar target",
        "MySQL/MariaDB DB checks (postgres v1 only)",
    ),
})
