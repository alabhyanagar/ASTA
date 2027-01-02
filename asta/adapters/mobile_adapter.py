"""Adapter manifests for M6a mobile fixed workers.

Android runs the fixed ``asta.worker.mobile_worker`` in the dedicated
``asta-worker-android:1.0`` emulator image; iOS runs the same worker in
the base image where it returns the host-gate unsupported verdict.
Commands are allowlisted argv only, shell permanently disallowed.
"""
from __future__ import annotations

from typing import Any

from asta.adapters.manifest import validate_manifest
from asta.mobile.models import (
    ANDROID_CPU_CORES,
    ANDROID_DISK_MB,
    ANDROID_IMAGE,
    ANDROID_MAX_PROCESSES,
    ANDROID_MEMORY_MB,
    MAESTRO_VERSION,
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
        "adapter_id": {"enum": ["mobile_adapter", "mobile_ios_adapter"]},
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
        "mobile_results": {"type": "array"},
    },
    "additionalProperties": False,
}


def _manifest(adapter_id: str, capability: str, tool: str) -> Any:
    android = adapter_id == "mobile_adapter"
    return validate_manifest({
        "adapter_id": adapter_id,
        "contract_version": "1.0.0",
        "adapter_version": "1.0.0",
        "capabilities": (capability,),
        "taxonomy_tags": (
            ("test_levels", ("system", "ui", "integration")),
            ("domains", ("mobile",)),
            ("techniques", ("mobile_test",)),
            ("validation_intents", ("functional_correctness",)),
        ),
        "applicability_signals": (
            {"name": "mobile_spec", "category": "config", "required": True,
             "description": "User-approved hash-bound mobile spec file checks"},
        ),
        "support_state": "supported" if android else "unsupported",
        "risk_class": "Needs approval",
        "prerequisites": (
            ("docker-worker", ANDROID_IMAGE, f"maestro=={MAESTRO_VERSION}",
             "Python 3.12+") if android else
            ("macOS + Xcode simulator (host gate)", "Python 3.12+")),
        "tool_name": tool,
        "tool_version": "1.0.0",
        "license": "MIT",
        "supported_os": ("linux",),
        "supported_runtime": "python>=3.12",
        "command_template": {
            "executable": "python",
            "base_args": ["-m", "asta.worker.mobile_worker"],
            "allowed_flags": [], "allow_shell": False,
        },
        "input_schema": {"type": "object"},
        "output_schema": _OUTPUT_SCHEMA,
        "evidence_mapping": {
            "all_assertions_pass": "Passed", "any_assertion_fail": "Failed",
            "transport_or_environment_error": "Error",
            "inferred_unconfirmed": "Inconclusive",
            "unsupported_host_or_feature": "Unsupported",
        },
        "limits": {"timeout_seconds": 1500,
                   "cpu_cores": ANDROID_CPU_CORES if android else 2.0,
                   "memory_mb": ANDROID_MEMORY_MB if android else 512,
                   "disk_mb": ANDROID_DISK_MB if android else 128,
                   "max_processes": (
                       ANDROID_MAX_PROCESSES if android else 50),
                   "output_mb": 20},
        "unsupported_conditions": (
            ("No approved mobile spec checks",
             "AAB artifacts (bundletool deferred; use APK)",
             "Host/personal device targets (emulator only)")
            if android else
            ("iOS requires macOS + Xcode simulator; live execution deferred",)),
    })


MOBILE_ADAPTER_MANIFEST = _manifest(
    "mobile_adapter", "android_mobile", "asta-mobile-worker")
IOS_ADAPTER_MANIFEST = _manifest(
    "mobile_ios_adapter", "ios_mobile", "asta-mobile-ios-worker")
