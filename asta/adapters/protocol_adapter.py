"""Adapter manifests for M5c protocol/async fixed workers.

Execution is the fixed ``asta.worker.protocol_worker`` in the Docker sandbox;
it never executes user project code. Commands are allowlisted argv only.
"""

from __future__ import annotations

from typing import Any

from asta.adapters.manifest import validate_manifest
from asta.protocols.models import (
    GRPCIO_VERSION,
    KAFKA_PYTHON_VERSION,
    REDIS_VERSION,
    WEBSOCKETS_VERSION,
)

_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "adapter_id", "adapter_version", "tool_name", "tool_version",
        "exit_code", "duration_seconds", "raw_outcome", "tests_total",
        "tests_executed", "passed_count", "failed_count", "error_count",
        "skipped_count", "junit_valid", "cases", "artifact_refs",
    ],
    "properties": {
        "adapter_id": {"enum": ["protocol_adapter", "async_adapter"]},
        "adapter_version": {"type": "string"},
        "tool_name": {"type": "string"},
        "tool_version": {"type": "string"},
        "exit_code": {"type": "integer"},
        "duration_seconds": {"type": "number", "minimum": 0},
        "raw_outcome": {
            "enum": [
                "passed", "failed", "error", "inconclusive", "unsupported",
                "no_tests_collected", "malformed_output",
            ]
        },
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
        "protocol_results": {"type": "array"},
        "async_results": {"type": "array"},
    },
    "additionalProperties": False,
}


def _manifest(adapter_id: str, capabilities: tuple[str, ...], tool: str) -> Any:
    return validate_manifest(
        {
            "adapter_id": adapter_id,
            "contract_version": "1.0.0",
            "adapter_version": "1.0.0",
            "capabilities": capabilities,
            "taxonomy_tags": (
                ("test_levels", ("api", "integration", "system")),
                ("domains", ("api",)),
                ("techniques", ("protocol", "async")),
                ("validation_intents", ("contract_compliance", "functional_correctness")),
            ),
            "applicability_signals": (
                {
                    "name": "protocol_spec" if adapter_id == "protocol_adapter" else "async_spec",
                    "category": "config",
                    "required": True,
                    "description": "User-approved hash-bound spec file checks",
                },
                {
                    "name": "api_target_authorized",
                    "category": "authorization",
                    "required": True,
                    "description": "Explicitly authorized target or app sidecar",
                },
            ),
            "support_state": "supported",
            "risk_class": "Needs approval",
            "prerequisites": (
                "docker-worker",
                f"websockets=={WEBSOCKETS_VERSION}",
                f"redis=={REDIS_VERSION}",
                f"kafka-python=={KAFKA_PYTHON_VERSION}",
                f"grpcio=={GRPCIO_VERSION}",
                "Python 3.12+",
            ),
            "tool_name": tool,
            "tool_version": "1.0.0",
            "license": "MIT",
            "supported_os": ("linux",),
            "supported_runtime": "python>=3.12",
            "command_template": {
                "executable": "python",
                "base_args": ["-m", "asta.worker.protocol_worker"],
                "allowed_flags": [],
                "allow_shell": False,
            },
            "input_schema": {"type": "object"},
            "output_schema": _OUTPUT_SCHEMA,
            "evidence_mapping": {
                "all_assertions_pass": "Passed",
                "any_assertion_fail": "Failed",
                "transport_or_output_error": "Error",
                "inferred_unconfirmed": "Inconclusive",
                "unsupported_protocol_feature": "Unsupported",
            },
            "limits": {
                "timeout_seconds": 900,
                "cpu_cores": 1.0,
                "memory_mb": 512,
                "disk_mb": 128,
                "max_processes": 10,
                "output_mb": 5,
            },
            "unsupported_conditions": (
                "No approved protocol/async spec checks",
                "No authorized target or app sidecar",
            ),
        }
    )


PROTOCOL_ADAPTER_MANIFEST = _manifest(
    "protocol_adapter",
    ("graphql_api", "websocket_api", "soap_api", "grpc_api"),
    "asta-protocol-worker",
)
ASYNC_ADAPTER_MANIFEST = _manifest(
    "async_adapter", ("async_worker",), "asta-async-worker"
)
