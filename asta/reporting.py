"""Deterministic, AI-free report generation for persisted ASTA runs."""

from __future__ import annotations

import csv
import hashlib
import html
import json
import logging
import os
import re
import sqlite3
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

from asta.audit import SecretRedactor
from asta.persistence import PersistenceManager

logger = logging.getLogger(__name__)

REPORT_SCHEMA_VERSION = "1.0.0"
ATTEMPT_STATUSES = (
    "Passed",
    "Failed",
    "Flaky",
    "Skipped",
    "Blocked",
    "Inconclusive",
    "Unsupported",
    "Error",
)
RUN_VERDICTS = ("Failures found", "Unreliable results", "Passed in tested scope", "No result")
SCOPE_NOTICE = (
    "Results apply only to the checks and scope recorded in this report. They do not certify "
    "the software as bug-free, secure, or release-ready."
)

REPORT_JSON_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "$id": "https://asta.invalid/schemas/run-report-1.0.0.json",
    "title": "ASTA Run Report",
    "type": "object",
    "additionalProperties": False,
    "required": [
        "schema_version",
        "run_id",
        "run_status",
        "verdict",
        "quality_disposition",
        "timestamps",
        "project",
        "plan",
        "scope",
        "environment",
        "timings",
        "status_counts",
        "attempt_status_counts",
        "dispositions",
        "unmeasured_metrics",
        "checks",
        "findings",
        "evidence",
        "integrity_issues",
        "limitations",
        "recommendations",
        "scope_notice",
    ],
    "properties": {
        "schema_version": {"const": REPORT_SCHEMA_VERSION},
        "run_id": {"type": "string", "minLength": 1, "pattern": "^[A-Za-z0-9._-]+$"},
        "run_status": {"type": "string", "minLength": 1},
        "verdict": {"enum": list(RUN_VERDICTS)},
        "quality_disposition": {"enum": ["Accepted", "Needs review", "Rejected"]},
        "timestamps": {
            "type": "object",
            "additionalProperties": False,
            "required": ["started_at", "completed_at"],
            "properties": {
                "started_at": {"type": ["string", "null"]},
                "completed_at": {"type": ["string", "null"]},
            },
        },
        "project": {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "id",
                "name",
                "source_path",
                "detected_type",
                "language",
                "source_hash_before",
                "source_hash_after",
                "source_unchanged",
            ],
            "properties": {
                "id": {"type": ["string", "null"]},
                "name": {"type": "string"},
                "source_path": {"type": ["string", "null"]},
                "detected_type": {"type": "string"},
                "language": {"type": "string"},
                "source_hash_before": {"type": ["string", "null"]},
                "source_hash_after": {"type": ["string", "null"]},
                "source_unchanged": {"type": ["boolean", "null"]},
            },
        },
        "plan": {
            "type": "object",
            "additionalProperties": False,
            "required": ["revision", "content_hash", "approval_binding_id"],
            "properties": {
                "revision": {"type": ["integer", "null"], "minimum": 0},
                "content_hash": {"type": ["string", "null"]},
                "approval_binding_id": {"type": ["string", "null"]},
            },
        },
        "scope": {
            "type": "object",
            "additionalProperties": False,
            "required": ["types", "authorized_targets"],
            "properties": {
                "types": {"type": "array", "items": {"type": "string"}},
                "authorized_targets": {"type": "array", "items": {"type": "string"}},
            },
        },
        "environment": {
            "type": "object",
            "additionalProperties": False,
            "required": ["detected_profile", "tool_versions"],
            "properties": {
                "detected_profile": {"type": "object"},
                "tool_versions": {"type": "object", "additionalProperties": {"type": "string"}},
            },
        },
        "timings": {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "planning_seconds",
                "queue_seconds",
                "execution_seconds",
                "evaluation_seconds",
                "reporting_seconds",
            ],
            "properties": {
                name: {"type": ["number", "string"], "minimum": 0}
                for name in (
                    "planning_seconds",
                    "queue_seconds",
                    "execution_seconds",
                    "evaluation_seconds",
                    "reporting_seconds",
                )
            },
        },
        "status_counts": {
            "type": "object",
            "additionalProperties": False,
            "required": list(ATTEMPT_STATUSES),
            "properties": {
                status: {"type": "integer", "minimum": 0} for status in ATTEMPT_STATUSES
            },
        },
        "attempt_status_counts": {
            "type": "object",
            "additionalProperties": False,
            "required": list(ATTEMPT_STATUSES),
            "properties": {
                status: {"type": "integer", "minimum": 0} for status in ATTEMPT_STATUSES
            },
        },
        "dispositions": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["status", "known", "check_ids", "note"],
                "properties": {
                    "status": {
                        "enum": [
                            "Pending",
                            "Declined",
                            "Unsupported",
                            "Not applicable",
                            "Blocked",
                            "Awaiting authorization",
                        ]
                    },
                    "known": {"type": "boolean"},
                    "check_ids": {"type": "array", "items": {"type": "string"}},
                    "note": {"type": "string"},
                },
            },
        },
        "unmeasured_metrics": {"type": "object", "additionalProperties": {"const": "not measured"}},
        "coverage": {"$ref": "#/$defs/coverage"},
        "quality_gates": {"$ref": "#/$defs/quality_gates_result"},
        "ai_diagnosis": {"$ref": "#/$defs/ai_diagnosis"},
        "triage": {"$ref": "#/$defs/triage_summary"},
        "bug_cards": {"type": "array", "items": {"$ref": "#/$defs/bug_card"}},
        "checks": {"type": "array", "items": {"$ref": "#/$defs/check"}},
        "findings": {"type": "array", "items": {"$ref": "#/$defs/finding"}},
        "visual_diffs": {"type": "array", "items": {"$ref": "#/$defs/visual_diff"}},
        "evidence": {"type": "array", "items": {"$ref": "#/$defs/evidence"}},
        "integrity_issues": {"type": "array", "items": {"type": "string"}},
        "limitations": {"type": "array", "items": {"type": "string"}},
        "recommendations": {"type": "array", "items": {"type": "string"}},
        "scope_notice": {"type": "string", "minLength": 1},
    },
    "$defs": {
        "check_diagnosis": {
            "type": "object",
            "additionalProperties": False,
            "required": ["check_id", "check_key", "capability_id", "status", "diagnosis"],
            "properties": {
                "check_id": {"type": "string"},
                "check_key": {"type": "string"},
                "capability_id": {"type": "string"},
                "status": {"type": "string"},
                "diagnosis": {"type": "string"},
                "likely_root_causes": {"type": "array", "items": {"type": "string"}},
                "next_actions": {"type": "array", "items": {"type": "string"}},
                "cited_evidence_ids": {"type": "array", "items": {"type": "string"}},
            },
        },
        "ai_diagnosis": {
            "type": "object",
            "additionalProperties": False,
            "required": ["advisory_only", "executive_summary"],
            "properties": {
                "advisory_only": {"const": True},
                "model": {"type": "string"},
                "executive_summary": {"type": "string"},
                "likely_root_causes": {"type": "array", "items": {"type": "string"}},
                "next_actions": {"type": "array", "items": {"type": "string"}},
                "cited_evidence_ids": {"type": "array", "items": {"type": "string"}},
                "check_diagnoses": {
                    "type": "array",
                    "items": {"$ref": "#/$defs/check_diagnosis"},
                },
            },
        },
        "evidence_ref": {
            "type": "object",
            "additionalProperties": False,
            "required": ["artifact_id", "verified"],
            "properties": {
                "artifact_id": {"type": "string"},
                "content_hash": {"type": ["string", "null"]},
                "artifact_type": {"type": ["string", "null"]},
                "check_id": {"type": ["string", "null"]},
                "attempt_id": {"type": ["string", "null"]},
                "verified": {"type": "boolean"},
            },
        },
        "triage_ai_explanation": {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "inferred",
                "advisory_only",
                "confidence",
                "summary",
                "likely_root_cause",
                "cited_evidence_ids",
            ],
            "properties": {
                "inferred": {"const": True},
                "advisory_only": {"const": True},
                "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                "summary": {"type": "string"},
                "likely_root_cause": {"type": "string"},
                "recommended_fix_hint": {"type": "string"},
                "cited_evidence_ids": {"type": "array", "items": {"type": "string"}},
                "model": {"type": "string"},
            },
        },
        "root_cause_cluster": {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "cluster_id",
                "category",
                "title",
                "signature",
                "severity",
                "confidence",
                "is_shared_infrastructure",
                "check_ids",
                "check_keys",
                "domains",
                "finding_indices",
                "evidence_refs",
            ],
            "properties": {
                "cluster_id": {"type": "string"},
                "category": {"type": "string"},
                "title": {"type": "string"},
                "signature": {"type": "string"},
                "severity": {"enum": ["critical", "high", "medium", "low", "info", "unknown"]},
                "confidence": {"enum": ["high", "medium", "low"]},
                "is_shared_infrastructure": {"type": "boolean"},
                "check_ids": {"type": "array", "items": {"type": "string"}},
                "check_keys": {"type": "array", "items": {"type": "string"}},
                "domains": {"type": "array", "items": {"type": "string"}},
                "finding_indices": {"type": "array", "items": {"type": "integer"}},
                "evidence_refs": {"type": "array", "items": {"$ref": "#/$defs/evidence_ref"}},
                "primary_repro_command": {"type": ["string", "null"]},
                "ai_explanation": {
                    "anyOf": [{"$ref": "#/$defs/triage_ai_explanation"}, {"type": "null"}]
                },
            },
        },
        "bug_card": {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "bug_id",
                "cluster_id",
                "title",
                "category",
                "severity",
                "status",
                "affected_checks",
                "affected_domains",
                "reproduction_steps",
                "evidence_refs",
                "evidence_integrity_ok",
            ],
            "properties": {
                "bug_id": {"type": "string"},
                "cluster_id": {"type": "string"},
                "signature": {"type": ["string", "null"]},
                "title": {"type": "string"},
                "category": {"type": "string"},
                "severity": {"enum": ["critical", "high", "medium", "low", "info", "unknown"]},
                "status": {"type": "string"},
                "affected_checks": {"type": "array", "items": {"type": "string"}},
                "affected_domains": {"type": "array", "items": {"type": "string"}},
                "reproduction_steps": {"type": "array", "items": {"type": "string"}},
                "expected": {"type": ["string", "null"]},
                "actual": {"type": ["string", "null"]},
                "file_path": {"type": ["string", "null"]},
                "line": {"type": ["integer", "null"]},
                "rule_id": {"type": ["string", "null"]},
                "advisory_id": {"type": ["string", "null"]},
                "package_name": {"type": ["string", "null"]},
                "evidence_refs": {"type": "array", "items": {"$ref": "#/$defs/evidence_ref"}},
                "evidence_integrity_ok": {"type": "boolean"},
                "ai_explanation": {
                    "anyOf": [{"$ref": "#/$defs/triage_ai_explanation"}, {"type": "null"}]
                },
            },
        },
        "triage_summary": {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "schema_version",
                "run_id",
                "total_findings",
                "total_non_passing_checks",
                "cluster_count",
                "deduplicated_count",
                "clusters",
                "rejected_ai_explanations",
            ],
            "properties": {
                "schema_version": {"type": "string"},
                "run_id": {"type": "string"},
                "total_findings": {"type": "integer", "minimum": 0},
                "total_non_passing_checks": {"type": "integer", "minimum": 0},
                "cluster_count": {"type": "integer", "minimum": 0},
                "deduplicated_count": {"type": "integer", "minimum": 0},
                "clusters": {"type": "array", "items": {"$ref": "#/$defs/root_cause_cluster"}},
                "rejected_ai_explanations": {"type": "integer", "minimum": 0},
            },
        },
        "quality_gates_result": {
            "type": "object",
            "additionalProperties": False,
            "required": ["passed", "exit_code", "details"],
            "properties": {
                "passed": {"type": "boolean"},
                "exit_code": {"type": "integer"},
                "details": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["gate", "passed"],
                        "properties": {
                            "gate": {"type": "string"},
                            "threshold": {"type": ["number", "null"]},
                            "actual": {"type": ["number", "null"]},
                            "status": {"type": "string"},
                            "passed": {"type": "boolean"},
                            "skipped": {"type": "boolean"},
                            "warning": {"type": "string"},
                        },
                    },
                },
            },
        },
        "coverage": {
            "type": "object",
            "additionalProperties": False,
            "required": ["line_rate", "tool"],
            "properties": {
                "line_rate": {"type": "number", "minimum": 0, "maximum": 1},
                "branch_rate": {"type": ["number", "null"], "minimum": 0, "maximum": 1},
                "tool": {"type": "string", "minLength": 1},
                "artifact_id": {"type": "string"},
                "per_file": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["path", "line_rate"],
                        "properties": {
                            "path": {"type": "string"},
                            "line_rate": {"type": "number", "minimum": 0, "maximum": 1},
                            "branch_rate": {"type": ["number", "null"], "minimum": 0, "maximum": 1},
                            "covered_lines": {"type": ["integer", "null"], "minimum": 0},
                            "total_lines": {"type": ["integer", "null"], "minimum": 0},
                        },
                    },
                },
            },
        },
        "evidence": {
            "type": "object",
            "additionalProperties": False,
            "required": ["artifact_id", "artifact_type", "sha256", "integrity"],
            "properties": {
                "artifact_id": {"type": "string"},
                "artifact_type": {"type": "string"},
                "sha256": {"type": ["string", "null"]},
                "integrity": {"enum": ["verified", "missing", "corrupt"]},
            },
        },
        "attempt": {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "attempt_id",
                "attempt_number",
                "status",
                "exit_code",
                "duration_seconds",
                "evidence",
            ],
            "properties": {
                "attempt_id": {"type": ["string", "null"]},
                "attempt_number": {"type": ["integer", "null"], "minimum": 0},
                "status": {"enum": list(ATTEMPT_STATUSES)},
                "exit_code": {"type": ["integer", "null"]},
                "duration_seconds": {"type": ["number", "null"], "minimum": 0},
                "evidence": {"type": "array", "items": {"$ref": "#/$defs/evidence"}},
                "reason": {"type": ["string", "null"]},
                "junit_valid": {"type": ["boolean", "null"]},
            },
        },
        "check": {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "check_id",
                "check_key",
                "capability_id",
                "test_type",
                "target",
                "tool_versions",
                "status",
                "reason",
                "expectation_source",
                "attempts",
            ],
            "properties": {
                "check_id": {"type": ["string", "null"]},
                "check_key": {"type": "string"},
                "capability_id": {"type": "string"},
                "test_type": {"type": "string"},
                "domain": {"type": ["string", "null"]},
                "browser": {"type": ["string", "null"]},
                "viewport": {"type": ["string", "null"]},
                "theme": {"type": ["string", "null"]},
                "target": {"type": ["string", "null"]},
                "tool_versions": {"type": "object", "additionalProperties": {"type": "string"}},
                "status": {"enum": list(ATTEMPT_STATUSES)},
                "reason": {"type": "string"},
                "expectation_source": {"type": "string"},
                "attempts": {"type": "array", "items": {"$ref": "#/$defs/attempt"}},
            },
        },
        "finding": {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "check_id",
                "title",
                "kind",
                "severity",
                "status",
                "expected",
                "actual",
                "reproduction_command",
                "expectation_source",
                "evidence",
            ],
            "properties": {
                "check_id": {"type": ["string", "null"]},
                "title": {"type": "string"},
                "kind": {
                    "enum": [
                        "test_failure",
                        "flaky_result",
                        "execution_error",
                        "security_finding",
                        "a11y_violation",
                        "layout_defect",
                        "visual_regression",
                    ]
                },
                "severity": {"enum": ["critical", "high", "medium", "low", "info", "unknown"]},
                "status": {"enum": list(ATTEMPT_STATUSES)},
                "expected": {"type": ["string", "null"]},
                "actual": {"type": ["string", "null"]},
                "reproduction_command": {"type": ["string", "null"]},
                "expectation_source": {"type": "string"},
                "evidence": {"type": "array", "items": {"$ref": "#/$defs/evidence"}},
                "rule_id": {"type": "string"},
                "file_path": {"type": "string"},
                "line": {"type": ["integer", "null"], "minimum": 0},
                "advisory_id": {"type": "string"},
                "package_name": {"type": "string"},
            },
        },
        "visual_diff": {
            "type": "object",
            "additionalProperties": False,
            "required": ["snapshot_key", "browser", "viewport", "theme", "status"],
            "properties": {
                "snapshot_key": {"type": "string"},
                "browser": {"type": "string"},
                "viewport": {"type": "string"},
                "theme": {"type": "string"},
                "status": {"enum": ["passed", "failed", "no_baseline", "error"]},
                "baseline_sha256": {"type": ["string", "null"]},
                "actual_sha256": {"type": ["string", "null"]},
                "diff_sha256": {"type": ["string", "null"]},
                "width": {"type": "integer", "minimum": 0},
                "height": {"type": "integer", "minimum": 0},
                "baseline_width": {"type": ["integer", "null"], "minimum": 0},
                "baseline_height": {"type": ["integer", "null"], "minimum": 0},
                "total_pixels": {"type": "integer", "minimum": 0},
                "changed_pixels": {"type": "integer", "minimum": 0},
                "diff_ratio": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                "max_diff_ratio": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                "channel_tolerance": {"type": "integer", "minimum": 0, "maximum": 255},
                "dimension_mismatch": {"type": "boolean"},
                "dom_changes": {"type": "array", "items": {"type": "string"}},
                "reason": {"type": ["string", "null"]},
                "baseline_artifact_id": {"type": ["string", "null"]},
                "actual_artifact_id": {"type": ["string", "null"]},
                "diff_artifact_id": {"type": ["string", "null"]},
                "check_id": {"type": ["string", "null"]},
            },
        },
    },
}

Draft202012Validator.check_schema(REPORT_JSON_SCHEMA)


class ReportError(ValueError):
    """Raised when a run cannot be represented by the versioned report contract."""


@dataclass(frozen=True)
class GeneratedReport:
    path: Path
    artifact_id: str
    sha256: str
    artifact_type: str


def _canonical_status(value: Any) -> str:
    text = str(value or "").strip().casefold()
    for status in ATTEMPT_STATUSES:
        if status.casefold() == text:
            return status
    return "Error"


def _safe_run_id(value: Any) -> str:
    run_id = str(value or "").strip()
    if (
        not run_id
        or run_id in {".", ".."}
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", run_id)
    ):
        raise ReportError("Run ID is empty or contains unsafe path characters")
    return run_id


def _redact(value: Any, extra_canaries: Iterable[str]) -> Any:
    canaries = tuple(secret for secret in extra_canaries if secret)
    if isinstance(value, str):
        return SecretRedactor.redact_text(value, extra_canaries=canaries)[0]
    if isinstance(value, list):
        return [_redact(item, canaries) for item in value]
    if isinstance(value, tuple):
        return [_redact(item, canaries) for item in value]
    if isinstance(value, dict):
        return {
            str(key): (
                "[REDACTED]"
                if SecretRedactor.is_secret_key(key) and item not in (None, "")
                else _redact(item, canaries)
            )
            for key, item in value.items()
        }
    return value


def _domain_for_check(check: dict[str, Any]) -> str:
    explicit = check.get("test_type") or check.get("domain")
    if explicit:
        return str(explicit).strip().lower()
    key = str(check.get("check_key") or check.get("capability_id") or "").lower()
    for domain in ("unit", "integration", "api", "security", "performance", "frontend", "database"):
        if domain in key:
            return domain
    return "unknown"


def _single_provenance_value(value: Any) -> str | None:
    """Extract a single non-empty provenance string (browser/viewport/theme) if unambiguous."""
    if isinstance(value, str):
        text = value.strip()
        return text or None
    if isinstance(value, list) and len(value) > 1:
        parts = [_single_provenance_value(item) for item in value]
        joined = ", ".join(part for part in parts if part)
        return joined or None
    if isinstance(value, list) and len(value) == 1:
        item = value[0]
        if isinstance(item, str):
            text = item.strip()
            return text or None
        if isinstance(item, dict):
            name = item.get("name")
            if isinstance(name, str) and name.strip():
                return name.strip()
            w, h = item.get("width"), item.get("height")
            if (
                isinstance(w, int)
                and not isinstance(w, bool)
                and isinstance(h, int)
                and not isinstance(h, bool)
                and w > 0
                and h > 0
            ):
                return f"{w}x{h}"
    return None


def _normalize_visual_diff(
    raw_vd: dict[str, Any], *, check_id: str | None = None
) -> dict[str, Any]:
    """Normalize a raw visual diff dictionary to the strict REPORT_JSON_SCHEMA contract."""
    import math

    status_raw = str(raw_vd.get("status") or "error").strip().lower()
    status = status_raw if status_raw in ("passed", "failed", "no_baseline", "error") else "error"
    out: dict[str, Any] = {
        "snapshot_key": str(raw_vd.get("snapshot_key") or ""),
        "browser": str(raw_vd.get("browser") or ""),
        "viewport": str(raw_vd.get("viewport") or ""),
        "theme": str(raw_vd.get("theme") or ""),
        "status": status,
    }
    for str_opt in (
        "baseline_sha256",
        "actual_sha256",
        "diff_sha256",
        "reason",
        "baseline_artifact_id",
        "actual_artifact_id",
        "diff_artifact_id",
    ):
        if str_opt in raw_vd:
            val = raw_vd[str_opt]
            out[str_opt] = str(val) if val is not None else None
    for int_req in ("width", "height", "total_pixels", "changed_pixels"):
        if int_req in raw_vd:
            val = raw_vd[int_req]
            if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
                out[int_req] = val
    for int_opt in ("baseline_width", "baseline_height"):
        if int_opt in raw_vd:
            val = raw_vd[int_opt]
            if val is None or (isinstance(val, int) and not isinstance(val, bool) and val >= 0):
                out[int_opt] = val
    for ratio_key in ("diff_ratio", "max_diff_ratio"):
        if ratio_key in raw_vd:
            val = raw_vd[ratio_key]
            if (
                isinstance(val, (int, float))
                and not isinstance(val, bool)
                and math.isfinite(float(val))
            ):
                out[ratio_key] = max(0.0, min(1.0, float(val)))
    if "channel_tolerance" in raw_vd:
        val = raw_vd["channel_tolerance"]
        if isinstance(val, int) and not isinstance(val, bool) and 0 <= val <= 255:
            out["channel_tolerance"] = val
    if "dimension_mismatch" in raw_vd and isinstance(raw_vd["dimension_mismatch"], bool):
        out["dimension_mismatch"] = raw_vd["dimension_mismatch"]
    if "dom_changes" in raw_vd and isinstance(raw_vd["dom_changes"], list):
        out["dom_changes"] = [str(item) for item in raw_vd["dom_changes"]]
    effective_check_id = raw_vd.get("check_id") if raw_vd.get("check_id") is not None else check_id
    if effective_check_id is not None and str(effective_check_id).strip():
        out["check_id"] = str(effective_check_id).strip()
    return out


def _summary_count(summary: dict[str, Any], status: str, checks: list[dict[str, Any]]) -> int:
    field = {
        "Passed": "passed_count",
        "Failed": "failed_count",
        "Flaky": "flaky_count",
        "Skipped": "skipped_count",
        "Blocked": "blocked_count",
        "Inconclusive": "inconclusive_count",
        "Unsupported": "unsupported_count",
        "Error": "error_count",
    }[status]
    if isinstance(summary.get("status_counts"), dict) and status in summary["status_counts"]:
        try:
            return max(0, int(summary["status_counts"][status]))
        except (TypeError, ValueError):
            pass
    if field in summary:
        try:
            return max(0, int(summary[field]))
        except (TypeError, ValueError):
            pass
    return sum(_canonical_status(check.get("status")) == status for check in checks)


class ReportComposer:
    """Compose Markdown and schema-validated JSON only from stored run data."""

    def __init__(self, workspace_path: Path):
        self.workspace_path = Path(workspace_path).resolve()

    def discover_runs(self) -> list[tuple[dict[str, Any], dict[str, Any], Path]]:
        projects_dir = self.workspace_path / ".asta" / "projects"
        records: list[tuple[dict[str, Any], dict[str, Any], Path]] = []
        if not projects_dir.is_dir():
            return records

        projects_by_id: dict[str, dict[str, Any]] = {}
        seen_run_ids: set[str] = set()
        for project_dir in sorted(projects_dir.iterdir()):
            project_file = project_dir / "project.json"
            if not project_file.is_file():
                continue
            try:
                project = json.loads(project_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            pid = str(project.get("id") or project_dir.name)
            projects_by_id[pid] = project
            runs_dir = project_dir / "runs"
            if not runs_dir.is_dir():
                continue
            for run_file in sorted(runs_dir.glob("run_*.json")):
                try:
                    summary = json.loads(run_file.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                summary.setdefault("project_id", project.get("id"))
                summary.setdefault("project_name", project.get("name", "unknown"))
                if summary.get("run_id"):
                    seen_run_ids.add(str(summary["run_id"]))
                records.append((summary, project, run_file))

        db_path = self.workspace_path / ".asta" / "asta.db"
        if db_path.is_file() and projects_by_id:
            records.extend(self._discover_sqlite_runs(db_path, projects_by_id, seen_run_ids))
        return records

    def _discover_sqlite_runs(
        self,
        db_path: Path,
        projects_by_id: dict[str, dict[str, Any]],
        seen_run_ids: set[str],
    ) -> list[tuple[dict[str, Any], dict[str, Any], Path]]:
        """Reconstruct persisted run records from SQLite when run_<id>.json is unavailable."""
        recovered: list[tuple[dict[str, Any], dict[str, Any], Path]] = []
        with sqlite3.connect(db_path) as conn:
            conn.row_factory = sqlite3.Row
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            if "run_state_machine" not in tables:
                return recovered
            for run_row in conn.execute(
                "SELECT * FROM run_state_machine ORDER BY created_at"
            ).fetchall():
                run_id = str(run_row["run_id"])
                project_id = str(run_row["project_id"])
                if run_id in seen_run_ids or project_id not in projects_by_id:
                    continue
                project = projects_by_id[project_id]
                plan_meta: dict[str, dict[str, Any]] = {}
                excluded_caps: list[str] = []
                plan_rev = run_row["plan_revision"]
                plan_file = (
                    self.workspace_path
                    / ".asta"
                    / "projects"
                    / project_id
                    / "runs"
                    / f"plan_{plan_rev}.json"
                )
                if plan_file.is_file():
                    try:
                        plan_data = json.loads(plan_file.read_text(encoding="utf-8"))
                        for pc in plan_data.get("checks") or []:
                            cap = str(pc.get("capability_id") or "")
                            if cap:
                                plan_meta[cap] = pc
                                if pc.get("state") == "excluded":
                                    excluded_caps.append(cap)
                    except (OSError, json.JSONDecodeError):
                        pass

                checks: list[dict[str, Any]] = []
                if "check_state_machine" in tables:
                    for chk in conn.execute(
                        "SELECT * FROM check_state_machine WHERE run_id = ? ORDER BY rowid",
                        (run_id,),
                    ).fetchall():
                        check_id = str(chk["check_id"])
                        cap_id = str(chk["capability_id"] or "")
                        att_rows = (
                            conn.execute(
                                "SELECT * FROM attempt_state_machine WHERE check_id = ? ORDER BY attempt_number",
                                (check_id,),
                            ).fetchall()
                            if "attempt_state_machine" in tables
                            else []
                        )
                        attempts: list[dict[str, Any]] = []
                        att_states: list[str] = []
                        for att in att_rows:
                            attempt_id = str(att["attempt_id"])
                            att_state = str(att["state"] or "error")
                            att_states.append(att_state)
                            artifacts_dict: dict[str, Any] = {}
                            if "artifacts" in tables:
                                for art in conn.execute(
                                    "SELECT id, artifact_type, content_hash, size_bytes FROM artifacts WHERE attempt_id = ?",
                                    (attempt_id,),
                                ).fetchall():
                                    artifacts_dict[str(art["artifact_type"])] = {
                                        "artifact_id": str(art["id"]),
                                        "artifact_type": str(art["artifact_type"]),
                                        "content_hash": str(art["content_hash"]),
                                        "size_bytes": int(art["size_bytes"] or 0),
                                    }
                            attempts.append(
                                {
                                    "attempt_id": attempt_id,
                                    "attempt_number": att["attempt_number"],
                                    "status": _canonical_status(att_state),
                                    "exit_code": att["exit_code"],
                                    "duration_seconds": att["duration_seconds"] or 0,
                                    "artifacts": artifacts_dict,
                                }
                            )
                        raw_chk_state = str(chk["state"] or "").lower()
                        if (
                            len(att_states) >= 2
                            and "failed" in att_states[:-1]
                            and att_states[-1] == "passed"
                        ):
                            chk_status = "Flaky"
                        elif raw_chk_state == "completed":
                            chk_status = (
                                _canonical_status(att_states[-1]) if att_states else "Passed"
                            )
                        elif raw_chk_state == "skipped":
                            chk_status = "Skipped"
                        elif raw_chk_state == "blocked":
                            chk_status = "Blocked"
                        elif raw_chk_state == "unsupported":
                            chk_status = "Unsupported"
                        elif raw_chk_state in ("pending", "queued", "running"):
                            chk_status = "Inconclusive"
                        elif raw_chk_state == "cancelled":
                            chk_status = "Skipped"
                        else:
                            chk_status = (
                                _canonical_status(att_states[-1]) if att_states else "Failed"
                            )

                        pm = plan_meta.get(cap_id, {})
                        spec = pm.get("execution_spec") or {}
                        checks.append(
                            {
                                "check_id": check_id,
                                "check_key": str(chk["check_key"] or cap_id or check_id),
                                "capability_id": cap_id or str(chk["check_key"] or check_id),
                                "test_type": pm.get("test_type"),
                                "domain": pm.get("domain"),
                                "target": spec.get("target") or pm.get("target"),
                                "tool_versions": spec.get("tool_versions")
                                or pm.get("tool_versions")
                                or {},
                                "expectation_source": spec.get(
                                    "expectation_source", "not recorded"
                                ),
                                "status": chk_status,
                                "reason": chk["error_message"]
                                or f"Recovered from SQLite check state '{raw_chk_state}'",
                                "attempts": attempts,
                            }
                        )

                failed_cnt = sum(1 for c in checks if c["status"] == "Failed")
                flaky_cnt = sum(1 for c in checks if c["status"] == "Flaky")
                error_cnt = sum(1 for c in checks if c["status"] == "Error")
                passed_cnt = sum(1 for c in checks if c["status"] == "Passed")
                if failed_cnt > 0:
                    verdict = "Failures found"
                elif flaky_cnt > 0 or error_cnt > 0:
                    verdict = "Unreliable results"
                elif passed_cnt > 0:
                    verdict = "Passed in tested scope"
                else:
                    verdict = "No result"

                partial_reason = (
                    run_row["partial_reason"] if "partial_reason" in run_row.keys() else None
                )
                run_name_val = (
                    run_row["run_name"] if "run_name" in run_row.keys() else None
                )
                run_status = str(run_row["state"])
                disposition = (
                    "Rejected"
                    if failed_cnt > 0
                    else (
                        "Needs review" if run_status == "partial" or not passed_cnt else "Accepted"
                    )
                )
                try:
                    scope_types = json.loads(run_row["scope_types_json"] or "[]")
                except json.JSONDecodeError:
                    scope_types = []
                recovered.append(
                    (
                        {
                            "run_id": run_id,
                            "run_name": run_name_val,
                            "project_id": project_id,
                            "project_name": project.get("name", "unknown"),
                            "plan_revision": plan_rev,
                            "content_hash": run_row["content_hash"],
                            "binding_id": None,
                            "status": run_status,
                            "verdict": verdict,
                            "quality_disposition": disposition,
                            "started_at": run_row["started_at"] or run_row["created_at"],
                            "completed_at": run_row["completed_at"],
                            "scope_types": scope_types,
                            "excluded_checks": excluded_caps,
                            "partial_reason": partial_reason,
                            "unmeasured": {
                                "coverage": "not measured",
                                "mutation_score": "not measured",
                            },
                            "checks": checks,
                        },
                        project,
                        db_path,
                    )
                )
        return recovered

    def select_run(
        self, run_id: str | None = None, project_path: str | Path | None = None
    ) -> tuple[dict[str, Any], dict[str, Any]] | None:
        """Select latest run or resolve a single run by exact run_id, run_name, or run_id prefix."""
        records = self.discover_runs()
        if project_path is not None:
            requested = os.path.normcase(os.path.normpath(str(Path(project_path).resolve())))
            records = [
                item
                for item in records
                if os.path.normcase(os.path.normpath(str(item[1].get("source_path", ""))))
                == requested
            ]

        def _sort_key(item: tuple[dict[str, Any], dict[str, Any], Path]) -> str:
            return str(
                item[0].get("completed_at")
                or item[0].get("completed")
                or item[0].get("started_at")
                or item[0].get("started")
                or ""
            )

        if not records:
            return None

        if run_id is not None:
            token = str(run_id).strip()
            if not token:
                return None

            exact_id = [item for item in records if str(item[0].get("run_id", "")) == token]
            if exact_id:
                exact_id.sort(key=_sort_key)
                return exact_id[-1][0], exact_id[-1][1]

            exact_name = [
                item for item in records if str(item[0].get("run_name") or "").strip() == token
            ]
            if not exact_name:
                lowered = token.lower()
                exact_name = [
                    item
                    for item in records
                    if str(item[0].get("run_name") or "").strip().lower() == lowered
                ]
            if len(exact_name) == 1:
                return exact_name[0][0], exact_name[0][1]
            if len(exact_name) > 1:
                proj_names = sorted({str(p.get("name") or p.get("id") or "unknown") for _, p, _ in exact_name})
                raise ReportError(
                    f"Run name '{token}' matched multiple runs across projects ({', '.join(proj_names)}). "
                    "Pass --project or use the exact run_id."
                )

            prefix_matches = [
                item for item in records if str(item[0].get("run_id", "")).startswith(token)
            ]
            if len(prefix_matches) == 1:
                return prefix_matches[0][0], prefix_matches[0][1]
            if len(prefix_matches) > 1:
                ids = ", ".join(str(s.get("run_id", "")) for s, _, _ in prefix_matches[:5])
                raise ReportError(
                    f"Run selector '{token}' matched multiple runs ({ids}). "
                    "Use a longer prefix, exact run_id, or run_name."
                )
            return None

        records.sort(key=_sort_key)
        summary, project, _ = records[-1]
        return summary, project

    @staticmethod
    def _normalize_ai_diagnosis(raw: Any) -> dict[str, Any] | None:
        if not isinstance(raw, dict):
            return None
        summary_text = str(raw.get("executive_summary") or "").strip()
        if not summary_text:
            return None

        def _str_list(val: Any, limit: int = 12) -> list[str]:
            if not isinstance(val, list):
                return []
            return [str(x).strip()[:500] for x in val if str(x).strip()][:limit]

        normalized_checks: list[dict[str, Any]] = []
        for item in (raw.get("check_diagnoses") or [])[:25]:
            if not isinstance(item, dict):
                continue
            diag_text = str(item.get("diagnosis") or "").strip()
            if not diag_text:
                continue
            normalized_checks.append(
                {
                    "check_id": str(item.get("check_id") or "")[:128],
                    "check_key": str(item.get("check_key") or "")[:128],
                    "capability_id": str(item.get("capability_id") or "")[:128],
                    "status": str(item.get("status") or "")[:64],
                    "diagnosis": diag_text[:1000],
                    "likely_root_causes": _str_list(item.get("likely_root_causes")),
                    "next_actions": _str_list(item.get("next_actions")),
                    "cited_evidence_ids": _str_list(item.get("cited_evidence_ids"), limit=20),
                }
            )

        return {
            "advisory_only": True,
            "model": str(raw.get("model") or "")[:128],
            "executive_summary": summary_text[:2000],
            "likely_root_causes": _str_list(raw.get("likely_root_causes")),
            "next_actions": _str_list(raw.get("next_actions")),
            "cited_evidence_ids": _str_list(raw.get("cited_evidence_ids"), limit=30),
            "check_diagnoses": normalized_checks,
        }

    def build_report(
        self,
        summary: dict[str, Any],
        project: dict[str, Any],
        *,
        extra_canaries: Iterable[str] = (),
        artifact_manager: Any = None,
        ai_diagnosis: dict[str, Any] | None = None,
        ai_triage: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        run_id = _safe_run_id(summary.get("run_id"))
        raw_checks = summary.get("checks") or []
        checks: list[dict[str, Any]] = []
        evidence_by_id: dict[str, dict[str, Any]] = {}
        integrity_issues: list[str] = []
        raw_check_findings: list[tuple[str | None, str, list[Any]]] = []
        visual_diffs: list[dict[str, Any]] = []
        seen_visual_diff_keys: set[tuple[Any, ...]] = set()

        def _append_visual_diff(raw_vd: Any, *, check_id: str | None) -> None:
            if not isinstance(raw_vd, dict):
                return
            norm = _normalize_visual_diff(raw_vd, check_id=check_id)
            dedup_key = (
                norm.get("snapshot_key"),
                norm.get("browser"),
                norm.get("viewport"),
                norm.get("theme"),
                norm.get("status"),
                norm.get("baseline_artifact_id"),
                norm.get("actual_artifact_id"),
                norm.get("diff_artifact_id"),
            )
            if dedup_key in seen_visual_diff_keys:
                return
            seen_visual_diff_keys.add(dedup_key)
            visual_diffs.append(norm)

        for raw in raw_checks:
            if not isinstance(raw, dict):
                integrity_issues.append("A malformed check record was omitted from the report.")
                continue
            check_type = _domain_for_check(raw)
            attempts: list[dict[str, Any]] = []
            for raw_attempt in raw.get("attempts") or []:
                if not isinstance(raw_attempt, dict):
                    integrity_issues.append(
                        f"Malformed attempt record in check {raw.get('check_id', 'unknown')}."
                    )
                    continue
                attempt_evidence: list[dict[str, Any]] = []
                refs = raw_attempt.get("artifacts") or {}
                if isinstance(refs, dict):
                    for kind, ref in sorted(refs.items()):
                        if not isinstance(ref, dict) or not ref.get("artifact_id"):
                            continue
                        artifact_id = str(ref["artifact_id"])
                        expected_hash = ref.get("content_hash")
                        state = "missing"
                        if artifact_manager is not None:
                            try:
                                content = artifact_manager.get_artifact(artifact_id)
                                if content is not None:
                                    digest = hashlib.sha256(content).hexdigest()
                                    state = (
                                        "verified"
                                        if not expected_hash or digest == expected_hash
                                        else "corrupt"
                                    )
                            except (OSError, ValueError):
                                state = "corrupt"
                        if state != "verified":
                            integrity_issues.append(
                                f"Artifact {artifact_id} is {state}; its contents are not trusted."
                            )
                        evidence = {
                            "artifact_id": artifact_id,
                            "artifact_type": str(ref.get("artifact_type") or kind),
                            "sha256": str(expected_hash) if expected_hash else None,
                            "integrity": state,
                        }
                        evidence_by_id[artifact_id] = evidence
                        attempt_evidence.append(evidence)
                status = _canonical_status(raw_attempt.get("status", raw_attempt.get("state")))
                attempts.append(
                    {
                        "attempt_id": raw_attempt.get("attempt_id"),
                        "attempt_number": raw_attempt.get("attempt_number"),
                        "status": status,
                        "exit_code": raw_attempt.get("exit_code"),
                        "duration_seconds": raw_attempt.get("duration_seconds"),
                        "evidence": attempt_evidence,
                        "reason": str(raw_attempt.get("reason") or raw_attempt.get("failure_reason") or ""),
                        "junit_valid": raw_attempt.get("junit_valid"),
                    }
                )
            check_id = raw.get("check_id")
            check_key = str(raw.get("check_key") or raw.get("capability_id") or "unknown")
            capability_id = str(raw.get("capability_id") or check_key)
            status = _canonical_status(raw.get("status"))
            expectation_source = str(raw.get("expectation_source") or "not recorded")
            tool_versions = (
                raw.get("tool_versions") if isinstance(raw.get("tool_versions"), dict) else {}
            )
            # Extract domain from raw check (may be at top level or in execution_spec)
            domain = str(
                raw.get("domain")
                or raw.get("test_type")
                or (raw.get("execution_spec") or {}).get("domain")
                or check_type
            ).lower()
            chk_browser = _single_provenance_value(raw.get("browser"))
            chk_viewport = _single_provenance_value(
                raw.get("viewport") if raw.get("viewport") is not None else raw.get("viewports")
            )
            chk_theme = _single_provenance_value(
                raw.get("theme") if raw.get("theme") is not None else raw.get("themes")
            )
            str_check_id = str(check_id) if check_id is not None else None
            if isinstance(raw.get("visual_diffs"), list):
                for raw_vd in raw["visual_diffs"]:
                    _append_visual_diff(raw_vd, check_id=str_check_id)
            for attempt in raw.get("attempts") or []:
                if not isinstance(attempt, dict):
                    continue
                if chk_browser is None:
                    chk_browser = _single_provenance_value(attempt.get("browser"))
                if chk_viewport is None:
                    chk_viewport = _single_provenance_value(
                        attempt.get("viewport")
                        if attempt.get("viewport") is not None
                        else attempt.get("viewports")
                    )
                if chk_theme is None:
                    chk_theme = _single_provenance_value(
                        attempt.get("theme")
                        if attempt.get("theme") is not None
                        else attempt.get("themes")
                    )
                if isinstance(attempt.get("visual_diffs"), list):
                    for raw_vd in attempt["visual_diffs"]:
                        _append_visual_diff(raw_vd, check_id=str_check_id)
                adapter_output = attempt.get("adapter_output")
                if (
                    expectation_source == "not recorded"
                    and isinstance(adapter_output, dict)
                    and adapter_output.get("expectation_source")
                ):
                    expectation_source = str(adapter_output["expectation_source"])
                elif (
                    expectation_source == "not recorded"
                    and attempt.get("expectation_source")
                ):
                    expectation_source = str(attempt["expectation_source"])
            check_entry: dict[str, Any] = {
                "check_id": str_check_id,
                "check_key": check_key,
                "capability_id": capability_id,
                "test_type": check_type,
                "domain": domain,
                "target": raw.get("target"),
                "tool_versions": {str(key): str(value) for key, value in tool_versions.items()},
                "status": status,
                "reason": str(raw.get("reason") or ""),
                "expectation_source": expectation_source,
                "attempts": attempts,
            }
            if chk_browser is not None:
                check_entry["browser"] = chk_browser
            if chk_viewport is not None:
                check_entry["viewport"] = chk_viewport
            if chk_theme is not None:
                check_entry["theme"] = chk_theme
            checks.append(check_entry)
            if isinstance(raw.get("findings"), list):
                raw_check_findings.append(
                    (
                        str(check_id) if check_id is not None else None,
                        expectation_source,
                        raw["findings"],
                    )
                )

        if isinstance(summary.get("visual_diffs"), list):
            for raw_vd in summary["visual_diffs"]:
                _append_visual_diff(raw_vd, check_id=None)

        profile = project.get("profile") if isinstance(project.get("profile"), dict) else {}
        types = (
            summary.get("scope_types")
            or summary.get("types")
            or (project.get("scope") or {}).get("types", [])
        )
        targets = summary.get("authorized_targets") or summary.get("targets") or []
        if not targets:
            targets = sorted({check["target"] for check in checks if check["target"]})
        counts = {status: _summary_count(summary, status, checks) for status in ATTEMPT_STATUSES}
        attempt_counts = {
            status: sum(
                attempt["status"] == status for check in checks for attempt in check["attempts"]
            )
            for status in ATTEMPT_STATUSES
        }
        summary_excluded = [
            str(item).strip()
            for item in (summary.get("excluded_checks") or [])
            if str(item).strip()
        ]
        dispositions = []
        for disposition in (
            "Pending",
            "Declined",
            "Unsupported",
            "Not applicable",
            "Blocked",
            "Awaiting authorization",
        ):
            ids = [
                check["check_id"]
                for check in checks
                if check["status"] == disposition and check["check_id"]
            ]
            if disposition == "Declined" and summary_excluded:
                for cap_id in summary_excluded:
                    if cap_id not in ids:
                        ids.append(cap_id)
            mapped_status = disposition if disposition in ATTEMPT_STATUSES else None
            observed_count = counts.get(mapped_status, 0) if mapped_status else 0
            known = bool(ids) or observed_count > 0
            if disposition == "Declined" and summary_excluded:
                note = "Excluded by user during approval (not executed)."
            else:
                note = (
                    "Disposition recorded in run checks."
                    if known
                    else "Not represented in this run snapshot."
                )
            dispositions.append(
                {"status": disposition, "known": known, "check_ids": ids, "note": note}
            )

        findings = []
        checks_with_nested_findings = {
            chk_id for chk_id, _exp, nlist in raw_check_findings if chk_id and nlist
        }
        for check in checks:
            status = check["status"]
            if status not in ("Failed", "Flaky", "Error"):
                continue
            if check["check_id"] in checks_with_nested_findings:
                continue
            reason_l = str(check.get("reason") or "").lower()
            if "visual regression" in reason_l or "missing visual baseline" in reason_l:
                kind = "visual_regression"
            elif "layout defect" in reason_l:
                kind = "layout_defect"
            else:
                kind = {
                    "Failed": "test_failure",
                    "Flaky": "flaky_result",
                    "Error": "execution_error",
                }[status]
            findings.append(
                {
                    "check_id": check["check_id"],
                    "title": f"{check['check_key']} reported {status}",
                    "kind": kind,
                    "severity": "unknown",
                    "status": status,
                    "expected": None,
                    "actual": check["reason"] or None,
                    "reproduction_command": None,
                    "expectation_source": check["expectation_source"],
                    "evidence": [
                        evidence
                        for attempt in check["attempts"]
                        for evidence in attempt["evidence"]
                    ],
                }
            )

        # Security scanner findings (ASTA-213) merge into the findings list;
        # SARIF rendering consumes rule_id/file_path/line from the same objects.
        _sev_map = {"serious": "high", "moderate": "medium", "minor": "low"}
        for sec in summary.get("security_findings") or []:
            if not isinstance(sec, dict) or not sec.get("rule_id"):
                continue
            severity = _sev_map.get(
                str(sec.get("severity") or "unknown").lower(),
                str(sec.get("severity") or "unknown").lower(),
            )
            if severity not in ("critical", "high", "medium", "low", "info", "unknown"):
                severity = "unknown"
            tool = str(sec.get("tool") or "security")
            sec_line = sec.get("line")
            if isinstance(sec_line, bool) or not isinstance(sec_line, int) or sec_line < 1:
                sec_line = None
            # Status follows the adapter's blocking verdict (bound
            # fail_on_severity), falling back to severity for legacy summaries.
            if isinstance(sec.get("blocking"), bool):
                finding_status = "Failed" if sec["blocking"] else "Passed"
            else:
                finding_status = "Failed" if severity in ("critical", "high") else "Passed"
            finding_obj: dict[str, Any] = {
                "check_id": None,
                "title": f"{tool}: {sec['rule_id']}",
                "kind": "security_finding",
                "severity": severity,
                "status": finding_status,
                "expected": None,
                "actual": str(sec.get("title") or sec.get("snippet") or sec["rule_id"]),
                "reproduction_command": "asta test --types security",
                "expectation_source": "defined_universal_check",
                "evidence": [],
                "rule_id": str(sec["rule_id"]),
                "file_path": str(sec.get("file_path") or ""),
                "line": sec_line,
            }
            if sec.get("advisory_id"):
                finding_obj["advisory_id"] = str(sec["advisory_id"])
            if sec.get("package_name"):
                finding_obj["package_name"] = str(sec["package_name"])
            findings.append(finding_obj)

        # Ingest nested check-level findings (deduping against top-level findings).
        seen_finding_keys: set[tuple[Any, ...]] = {
            (
                f.get("kind"),
                f.get("rule_id"),
                f.get("file_path"),
                f.get("line"),
                f.get("title"),
                f.get("actual"),
            )
            for f in findings
        }
        for chk_id, chk_exp_source, nested_list in raw_check_findings:
            for nf in nested_list:
                if not isinstance(nf, dict):
                    continue
                nf_title = str(nf.get("title") or nf.get("rule_id") or "Nested check finding")
                nf_actual = str(nf.get("actual") or nf.get("detail") or nf_title)
                nf_kind = str(nf.get("kind") or "test_failure")
                if nf_kind not in {
                    "test_failure",
                    "flaky_result",
                    "execution_error",
                    "security_finding",
                    "a11y_violation",
                    "layout_defect",
                    "visual_regression",
                }:
                    nf_kind = "test_failure"
                nf_sev = _sev_map.get(
                    str(nf.get("severity") or "unknown").lower(),
                    str(nf.get("severity") or "unknown").lower(),
                )
                if nf_sev not in ("critical", "high", "medium", "low", "info", "unknown"):
                    nf_sev = "unknown"
                nf_line = nf.get("line")
                if isinstance(nf_line, bool) or not isinstance(nf_line, int) or nf_line < 1:
                    nf_line = None
                nf_status = _canonical_status(nf.get("status") or "Failed")
                nf_rule = str(nf["rule_id"]) if nf.get("rule_id") else None
                nf_file = str(nf.get("file_path") or "")
                dedup_key = (nf_kind, nf_rule, nf_file, nf_line, nf_title, nf_actual)
                if dedup_key in seen_finding_keys:
                    continue
                seen_finding_keys.add(dedup_key)
                nested_obj: dict[str, Any] = {
                    "check_id": chk_id,
                    "title": nf_title,
                    "kind": nf_kind,
                    "severity": nf_sev,
                    "status": nf_status,
                    "expected": str(nf["expected"]) if nf.get("expected") is not None else None,
                    "actual": nf_actual,
                    "reproduction_command": (
                        str(nf["reproduction_command"]) if nf.get("reproduction_command") else None
                    ),
                    "expectation_source": str(nf.get("expectation_source") or chk_exp_source),
                    "evidence": [],
                }
                if nf_rule:
                    nested_obj["rule_id"] = nf_rule
                if nf_file:
                    nested_obj["file_path"] = nf_file
                if nf_line is not None:
                    nested_obj["line"] = nf_line
                if nf.get("advisory_id"):
                    nested_obj["advisory_id"] = str(nf["advisory_id"])
                if nf.get("package_name"):
                    nested_obj["package_name"] = str(nf["package_name"])
                findings.append(nested_obj)

        unmeasured = (
            summary.get("unmeasured") if isinstance(summary.get("unmeasured"), dict) else {}
        )
        unmeasured_metrics = {
            "coverage": "not measured",
            "mutation_score": "not measured",
        }
        # Measured coverage (ADR-038): only a validated coverage object is
        # reported as a measurement; anything else stays "not measured".
        from asta.coverage import normalize_coverage_dict

        measured_coverage = normalize_coverage_dict(summary.get("coverage"))
        if measured_coverage is not None:
            unmeasured_metrics.pop("coverage")
        elif summary.get("coverage") is not None:
            integrity_issues.append(
                "Stored coverage metric was not included because it failed validation; coverage reported as not measured."
            )
        if str(unmeasured.get("mutation_score", "not measured")).casefold() != "not measured":
            integrity_issues.append(
                "Stored mutation_score metric was not included because report v1.0.0 has no verified metric contract."
            )
        # Bound quality-gate outcome (ASTA-210): sanitized passthrough so an
        # advisory breach (fail_on_gate_breach=false) is visible in reports.
        measured_quality_gates: dict[str, Any] | None = None
        raw_gates = summary.get("quality_gates")
        if isinstance(raw_gates, dict) and isinstance(raw_gates.get("passed"), bool):
            gate_details: list[dict[str, Any]] = []
            for detail in raw_gates.get("details") or []:
                if not isinstance(detail, dict) or not isinstance(detail.get("gate"), str):
                    continue
                if not isinstance(detail.get("passed"), bool):
                    continue
                clean_detail: dict[str, Any] = {
                    "gate": detail["gate"],
                    "passed": detail["passed"],
                }
                for num_key in ("threshold", "actual"):
                    val = detail.get(num_key)
                    clean_detail[num_key] = (
                        float(val)
                        if isinstance(val, (int, float)) and not isinstance(val, bool)
                        else None
                    )
                if isinstance(detail.get("status"), str):
                    clean_detail["status"] = detail["status"]
                if isinstance(detail.get("skipped"), bool):
                    clean_detail["skipped"] = detail["skipped"]
                if isinstance(detail.get("warning"), str):
                    clean_detail["warning"] = detail["warning"]
                gate_details.append(clean_detail)
            exit_code_val = raw_gates.get("exit_code")
            measured_quality_gates = {
                "passed": raw_gates["passed"],
                "exit_code": int(exit_code_val) if isinstance(exit_code_val, int) else 0,
                "details": gate_details,
            }

        limitations = []
        if summary_excluded:
            limitations.append(
                "Excluded checks (not executed): " + ", ".join(summary_excluded) + "."
            )
        if summary.get("quality_reason"):
            limitations.append(str(summary["quality_reason"]))
        if str(summary.get("status") or "").strip().lower() == "partial":
            partial_msg = (
                summary.get("partial_reason")
                or "Post-run reporting or persistence failed after check execution completed."
            )
            limitations.append(f"Run ended in Partial state: {partial_msg}")
        if not checks:
            limitations.append("No check-level results were recorded in the run snapshot.")
        if not targets:
            limitations.append("Authorized target details were not recorded in the run snapshot.")
        if any(item["integrity"] != "verified" for item in evidence_by_id.values()):
            limitations.append("One or more evidence artifacts could not be integrity-verified.")
        if any(check["expectation_source"] == "not recorded" for check in checks):
            limitations.append("Expectation provenance was not recorded for every check.")
        if findings and any(
            item["expected"] is None or item["actual"] is None for item in findings
        ):
            limitations.append(
                "Expected versus actual behavior and reproduction commands were not fully recorded for every finding."
            )
        limitations.extend(integrity_issues)
        recommendations = []
        if any(check["status"] == "Failed" for check in checks):
            recommendations.append(
                "Review failed check evidence and confirm the expected behavior against an authoritative requirement or existing test."
            )
        if any(check["status"] == "Blocked" for check in checks):
            recommendations.append(
                "Resolve the recorded prerequisites or authorization and create a newly approved run."
            )
        if integrity_issues:
            recommendations.append(
                "Resolve evidence integrity issues before relying on the affected results."
            )
        if not recommendations:
            recommendations.append(
                "Review the tested scope and limitations before using this report for a release decision."
            )

        execution_seconds = sum(
            float(attempt["duration_seconds"])
            for check in checks
            for attempt in check["attempts"]
            if isinstance(attempt["duration_seconds"], (int, float))
            and attempt["duration_seconds"] >= 0
        )
        tool_versions = {
            name: version for check in checks for name, version in check["tool_versions"].items()
        }
        normalized_ai_diagnosis = self._normalize_ai_diagnosis(ai_diagnosis)
        report = {
            "schema_version": REPORT_SCHEMA_VERSION,
            "run_id": run_id,
            "run_status": str(summary.get("status") or "unknown"),
            "verdict": (
                summary.get("verdict") if summary.get("verdict") in RUN_VERDICTS else "No result"
            ),
            "quality_disposition": (
                summary.get("quality_disposition")
                if summary.get("quality_disposition") in ("Accepted", "Needs review", "Rejected")
                else "Needs review"
            ),
            "timestamps": {
                "started_at": summary.get("started_at") or summary.get("started"),
                "completed_at": summary.get("completed_at") or summary.get("completed"),
            },
            "project": {
                "id": summary.get("project_id") or project.get("id"),
                "name": str(summary.get("project_name") or project.get("name") or "unknown"),
                "source_path": project.get("source_path"),
                "detected_type": str(profile.get("detected_type") or "unknown"),
                "language": str(profile.get("language") or "unknown"),
                "source_hash_before": summary.get("source_hash_before"),
                "source_hash_after": summary.get("source_hash_after"),
                "source_unchanged": summary.get("source_unchanged"),
            },
            "plan": {
                "revision": summary.get("plan_revision"),
                "content_hash": summary.get("content_hash"),
                "approval_binding_id": summary.get("binding_id"),
            },
            "scope": {"types": list(types), "authorized_targets": list(targets)},
            "environment": {
                "detected_profile": profile,
                "tool_versions": tool_versions,
            },
            "timings": {
                "planning_seconds": "not measured",
                "queue_seconds": "not measured",
                "execution_seconds": round(execution_seconds, 3),
                "evaluation_seconds": "not measured",
                "reporting_seconds": "not measured",
            },
            "status_counts": counts,
            "attempt_status_counts": attempt_counts,
            "dispositions": dispositions,
            "unmeasured_metrics": unmeasured_metrics,
            **({"coverage": measured_coverage} if measured_coverage is not None else {}),
            **(
                {"quality_gates": measured_quality_gates}
                if measured_quality_gates is not None
                else {}
            ),
            **(
                {"ai_diagnosis": normalized_ai_diagnosis}
                if normalized_ai_diagnosis is not None
                else {}
            ),
            "checks": checks,
            "findings": findings,
            **({"visual_diffs": visual_diffs} if visual_diffs else {}),
            "evidence": sorted(evidence_by_id.values(), key=lambda item: item["artifact_id"]),
            "integrity_issues": integrity_issues,
            "limitations": limitations,
            "recommendations": recommendations,
            "scope_notice": SCOPE_NOTICE,
        }
        # Redact BEFORE triage clustering so raw secrets never leak into signatures or bug cards.
        report = _redact(report, extra_canaries)
        from asta.triage import TriageReport, build_triage_report

        det_triage = build_triage_report(report)
        triage_obj = det_triage
        if isinstance(ai_triage, dict):
            try:
                parsed_ai_triage = TriageReport.model_validate(ai_triage)
                allowed_by_cid = {
                    c.cluster_id: (
                        {ref.artifact_id for ref in c.evidence_refs if ref.verified}
                        | {cid for cid in c.check_ids if cid}
                    )
                    for c in det_triage.clusters
                }
                accepted_exp: dict[str, Any] = {}
                for ai_cluster in parsed_ai_triage.clusters:
                    exp = ai_cluster.ai_explanation
                    allowed_ids = allowed_by_cid.get(ai_cluster.cluster_id)
                    if exp is None or allowed_ids is None:
                        continue
                    cited = [
                        eid.strip()
                        for eid in exp.cited_evidence_ids
                        if isinstance(eid, str) and eid.strip()
                    ]
                    if not cited or any(eid not in allowed_ids for eid in cited):
                        continue
                    accepted_exp[ai_cluster.cluster_id] = exp.model_copy(
                        update={
                            "inferred": True,
                            "advisory_only": True,
                            "cited_evidence_ids": list(dict.fromkeys(cited)),
                        }
                    )
                if accepted_exp:
                    triage_obj = det_triage.model_copy(
                        update={
                            "clusters": [
                                c.model_copy(update={"ai_explanation": accepted_exp[c.cluster_id]})
                                if c.cluster_id in accepted_exp
                                else c
                                for c in det_triage.clusters
                            ],
                            "bug_cards": [
                                card.model_copy(update={"ai_explanation": accepted_exp[card.cluster_id]})
                                if card.cluster_id in accepted_exp
                                else card
                                for card in det_triage.bug_cards
                            ],
                        }
                    )
            except Exception as exc:
                logger.warning("Ignoring invalid ai_triage payload: %s", exc)
                report["integrity_issues"].append(
                    f"Invalid AI triage payload ignored; using deterministic triage ({type(exc).__name__})."
                )

        if triage_obj.clusters:
            triage_dump = triage_obj.model_dump()
            bug_cards_dump = triage_dump.pop("bug_cards", [])
            report["triage"] = triage_dump
            report["bug_cards"] = bug_cards_dump

        # Re-redact after merging AI explanations so echoed secrets never escape.
        report = _redact(report, extra_canaries)
        errors = sorted(
            Draft202012Validator(REPORT_JSON_SCHEMA, format_checker=FormatChecker()).iter_errors(
                report
            ),
            key=lambda e: list(e.absolute_path),
        )
        if errors:
            details = "; ".join(
                f"{'/'.join(map(str, error.absolute_path)) or '<root>'}: {error.message}"
                for error in errors
            )
            raise ReportError(f"Generated report failed schema validation: {details}")
        return report

    def generate(
        self,
        summary: dict[str, Any],
        project: dict[str, Any],
        *,
        report_format: str = "all",
        report_formats: Sequence[str] | None = None,
        output_dir: str | Path | None = None,
        extra_canaries: Iterable[str] = (),
        ai_diagnosis: dict[str, Any] | None = None,
        ai_triage: dict[str, Any] | None = None,
        replay: bool = False,
        prebuilt_report: dict[str, Any] | None = None,
    ) -> list[GeneratedReport]:
        allowed_fmts = {
            "all",
            "markdown",
            "json",
            "html",
            "junit",
            "sarif",
            "csv",
            "pdf",
            "bug_cards",
        }
        raw_list = list(report_formats) if report_formats is not None else [report_format]
        normalized_list = [
            "bug_cards" if fmt.strip().lower() == "bug-cards" else fmt.strip().lower()
            for fmt in raw_list
        ]
        if not normalized_list or any(fmt not in allowed_fmts for fmt in normalized_list):
            raise ValueError(
                "report_format must be 'all', 'markdown', 'json', 'html', 'junit', 'sarif', 'csv', 'pdf', or 'bug-cards'"
            )
        selected_formats = set(normalized_list)
        include_all = "all" in selected_formats
        run_id = _safe_run_id(summary.get("run_id"))
        persistence = PersistenceManager(self.workspace_path)
        report = (
            prebuilt_report
            if prebuilt_report is not None and replay
            else self.build_report(
                summary,
                project,
                extra_canaries=extra_canaries,
                artifact_manager=persistence.artifact_manager,
                ai_diagnosis=None if replay else ai_diagnosis,
                ai_triage=None if replay else ai_triage,
            )
        )
        base = (
            Path(output_dir).expanduser().resolve()
            if output_dir
            else self.workspace_path / "reports"
        )
        run_dir = base / run_id
        if run_dir.exists() and run_dir.is_symlink():
            raise ReportError("Refusing to write reports through a run-directory symlink")
        run_dir.mkdir(parents=True, exist_ok=True)
        outputs: list[tuple[str, str, bytes]] = []

        if include_all or "json" in selected_formats:
            content = (
                json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
            ).encode("utf-8")
            outputs.append(("report.json", "report_json", content))
        if include_all or "markdown" in selected_formats:
            domains = sorted(
                set(report["scope"]["types"]) or {check["test_type"] for check in report["checks"]}
            )
            domains = [domain for domain in domains if domain and domain != "unknown"]
            for domain in domains:
                slug = re.sub(r"[^a-z0-9_-]+", "_", domain.casefold()).strip("_") or "unknown"
                outputs.append(
                    (
                        f"report_{slug}.md",
                        f"report_markdown_{slug}",
                        self.render_markdown(report, domain=domain).encode("utf-8"),
                    )
                )
            outputs.append(
                (
                    "report_consolidated.md",
                    "report_markdown_consolidated",
                    self.render_markdown(report).encode("utf-8"),
                )
            )
        if include_all or "html" in selected_formats:
            media_manifest = self._export_html_media(
                report, persistence.artifact_manager, run_dir
            )
            outputs.append((
                "report.html",
                "report_html",
                self.render_html(report, media_manifest=media_manifest).encode("utf-8"),
            ))
        if include_all or "junit" in selected_formats:
            outputs.append((
                "junit.xml",
                "report_junit",
                self.render_junit_xml(report).encode("utf-8"),
            ))
        if include_all or "sarif" in selected_formats:
            outputs.append((
                "report.sarif",
                "report_sarif",
                self.render_sarif(report).encode("utf-8"),
            ))
        if include_all or "csv" in selected_formats:
            outputs.append((
                "report.csv",
                "report_csv",
                self.render_csv(report).encode("utf-8"),
            ))
        if "bug_cards" in selected_formats:
            from asta.triage import (
                BugCard,
                TriageReport,
                render_bug_card_markdown,
                render_bug_cards_index_markdown,
            )

            triage_data = report.get("triage") or {
                "schema_version": "1.0",
                "run_id": run_id,
                "total_findings": len(report.get("findings") or []),
                "total_non_passing_checks": 0,
                "cluster_count": 0,
                "deduplicated_count": 0,
                "clusters": [],
                "rejected_ai_explanations": 0,
            }
            cards_data = list(report.get("bug_cards") or [])
            bundle = {
                "schema_version": "1.0",
                "run_id": run_id,
                "triage": triage_data,
                "bug_cards": cards_data,
            }
            outputs.append(
                (
                    "bug_cards.json",
                    "report_bug_cards_json",
                    (json.dumps(bundle, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode(
                        "utf-8"
                    ),
                )
            )
            triage_model = TriageReport.model_validate({**triage_data, "bug_cards": cards_data})
            outputs.append(
                (
                    "bug_cards.md",
                    "report_bug_cards_index_md",
                    render_bug_cards_index_markdown(triage_model).encode("utf-8"),
                )
            )
            for card_dict in cards_data:
                card_model = BugCard.model_validate(card_dict)
                safe_bug_id = re.sub(r"[^a-zA-Z0-9_-]+", "_", card_model.bug_id)
                outputs.append(
                    (
                        f"bug_card_{safe_bug_id}.md",
                        "report_bug_card_md",
                        render_bug_card_markdown(card_model).encode("utf-8"),
                    )
                )

        if include_all or "pdf" in selected_formats:
            pdf_b64 = self.render_pdf(report)
            try:
                import base64
                pdf_bytes = base64.b64decode(pdf_b64)
                outputs.append((
                    "report.pdf",
                    "report_pdf",
                    pdf_bytes,
                ))
            except Exception:
                # Fallback: generate a minimal valid PDF with Helvetica font & exact byte offsets.
                pdf_stream = (
                    b"BT /F1 12 Tf 72 720 Td "
                    b"(ASTA Report - PDF generation requires reportlab package) Tj ET"
                )
                objs = [
                    b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
                    b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
                    (
                        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                        b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>\nendobj\n"
                    ),
                    (
                        f"4 0 obj\n<< /Length {len(pdf_stream)} >>\nstream\n".encode("ascii")
                        + pdf_stream
                        + b"\nendstream\nendobj\n"
                    ),
                    b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
                ]
                buf = bytearray(b"%PDF-1.4\n")
                offsets = [0]
                for obj in objs:
                    offsets.append(len(buf))
                    buf.extend(obj)
                xref_offset = len(buf)
                buf.extend(f"xref\n0 {len(objs) + 1}\n".encode("ascii"))
                buf.extend(b"0000000000 65535 f \n")
                for off in offsets[1:]:
                    buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
                buf.extend(
                    (
                        f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\n"
                        f"startxref\n{xref_offset}\n%%EOF\n"
                    ).encode("ascii")
                )
                outputs.append(("report.pdf", "report_pdf", bytes(buf)))

        generated: list[GeneratedReport] = []
        for filename, artifact_type, content in outputs:
            target = run_dir / filename
            temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
            try:
                temporary.write_bytes(content)
                os.replace(temporary, target)
            finally:
                if temporary.exists():
                    temporary.unlink()
            stored = persistence.artifact_manager.store_run_artifact(
                run_id, artifact_type, content, redaction_state="checked_clean"
            )
            generated.append(
                GeneratedReport(
                    path=target,
                    artifact_id=stored["artifact_id"],
                    sha256=stored["content_hash"],
                    artifact_type=artifact_type,
                )
            )
        return generated

    @staticmethod
    def render_markdown(report: dict[str, Any], domain: str | None = None) -> str:
        def md(value: Any) -> str:
            return html.escape(str(value), quote=False).replace("|", "\\|").replace("\n", " ")

        checks = report["checks"]
        if domain is not None:
            checks = [
                check for check in checks if check["test_type"].casefold() == domain.casefold()
            ]
        counts = {
            status: sum(check["status"] == status for check in checks)
            for status in ATTEMPT_STATUSES
        }
        heading = (
            f"ASTA {md(domain).title()} Test Report" if domain else "ASTA Consolidated Test Report"
        )
        lines = [
            f"# {heading}",
            "",
            f"- **Run ID:** `{md(report['run_id'])}`",
            f"- **Project:** {md(report['project']['name'])}",
            f"- **Run status:** {md(report['run_status'])}",
            f"- **Overall verdict:** **{md(report['verdict'])}**",
            f"- **Quality disposition:** {md(report['quality_disposition'])}",
            f"- **Report schema:** {md(report['schema_version'])}",
            f"- **Tested scope:** {md(', '.join(report['scope']['types']) or 'not recorded')}",
            f"- **Authorized targets:** {md(', '.join(report['scope']['authorized_targets']) or 'not recorded')}",
            "",
            f"> {md(report['scope_notice'])}",
            "",
            "## Provenance",
            "",
            f"- Source: {md(report['project']['source_path'] or 'not recorded')}",
            f"- Source hash before: {md(report['project']['source_hash_before'] or 'not recorded')}",
            f"- Source hash after: {md(report['project']['source_hash_after'] or 'not recorded')}",
            f"- Plan revision/hash: {md(report['plan']['revision'] or 'not recorded')} / {md(report['plan']['content_hash'] or 'not recorded')}",
            f"- Approval binding: {md(report['plan']['approval_binding_id'] or 'not recorded')}",
            "",
            "## Final check status counts (used for the run verdict)",
            "",
            "| Status | Count |",
            "|---|---:|",
        ]
        lines.extend(f"| {status} | {counts[status]} |" for status in ATTEMPT_STATUSES)
        attempt_counts = {
            status: sum(
                attempt["status"] == status for check in checks for attempt in check["attempts"]
            )
            for status in ATTEMPT_STATUSES
        }
        lines.extend(
            ["", "## Recorded attempt counts", "", "| Attempt status | Count |", "|---|---:|"]
        )
        lines.extend(f"| {status} | {attempt_counts[status]} |" for status in ATTEMPT_STATUSES)
        lines.extend(["", "## Non-executed dispositions", ""])
        for item in report["dispositions"]:
            if domain is not None:
                mapped = [
                    check["check_id"] for check in checks if check["status"] == item["status"]
                ]
                known = bool(mapped)
            else:
                mapped, known = item["check_ids"], item["known"]
            state = (
                ", ".join(mapped)
                if mapped
                else ("none recorded" if known else "not represented in run snapshot")
            )
            lines.append(f"- **{item['status']}:** {state}")
        lines.extend(["", "## Checks", ""])
        if not checks:
            lines.append("No checks were recorded for this domain.")
        else:
            for check in checks:
                reason = md(check["reason"]) or "not recorded"
                lines.append(f"- **{md(check['check_key'])}** — {md(check['status'])}: {reason}")
                for attempt in check["attempts"]:
                    for evidence in attempt["evidence"]:
                        lines.append(
                            f"  - Evidence `{evidence['artifact_id']}` SHA-256 `{evidence['sha256'] or 'not recorded'}` "
                            f"({evidence['integrity']})."
                        )
        lines.extend(["", "## Findings", ""])
        findings = [
            finding
            for finding in report["findings"]
            if domain is None
            or (domain == "security" and finding.get("kind") == "security_finding")
            or any(check["check_id"] == finding["check_id"] for check in checks)
        ]
        if not findings:
            lines.append("No failed, flaky, or execution-error findings were recorded.")
        else:
            for finding in findings:
                actual = md(finding["actual"] or "details not recorded")
                lines.append(
                    f"- **{md(finding['title'])}** (severity: {md(finding['severity'])}; {md(finding['kind'])}). {actual}"
                )
        coverage_obj = report.get("coverage")
        if isinstance(coverage_obj, dict):
            coverage_line = (
                f"- Coverage: {float(coverage_obj['line_rate']) * 100:.1f}% line "
                f"(measured by {coverage_obj.get('tool', 'unknown tool')})"
            )
            if coverage_obj.get("branch_rate") is not None:
                coverage_line += f", {float(coverage_obj['branch_rate']) * 100:.1f}% branch"
        else:
            coverage_line = "- Coverage: not measured"
        lines.extend(
            [
                "",
                "## Measurements",
                "",
                coverage_line,
                "- Mutation score: not measured",
                "",
            ]
        )
        gates_obj = report.get("quality_gates")
        if isinstance(gates_obj, dict):
            if gates_obj.get("passed"):
                lines.append("- Quality gates: passed")
            else:
                breached = [
                    str(d.get("gate"))
                    for d in gates_obj.get("details", [])
                    if isinstance(d, dict) and d.get("passed") is False
                ]
                lines.append(
                    "- Quality gates: FAILED"
                    + (f" ({', '.join(breached)} below threshold)" if breached else "")
                )
            for detail in gates_obj.get("details", []):
                if isinstance(detail, dict) and detail.get("warning"):
                    lines.append(
                        f"- Quality gate warning ({md(str(detail.get('gate', 'gate')))}): "
                        f"{md(str(detail['warning']))}"
                    )
            lines.append("")
        lines.extend(["## Limitations", ""])
        lines.extend(f"- {md(item)}" for item in report["limitations"])
        if not report["limitations"]:
            lines.append("- No additional limitations were recorded.")
        lines.extend(["", "## Recommendations", ""])
        lines.extend(f"- {md(item)}" for item in report["recommendations"])
        ai_diag = report.get("ai_diagnosis")
        if domain is None and isinstance(ai_diag, dict):
            lines.extend(["", "## AI Failure Diagnosis (Inferred — Non-Authoritative)", ""])
            model_label = md(ai_diag.get("model") or "configured-model")
            lines.append(
                f"> Advisory only (`advisory_only=true`, model: `{model_label}`). "
                "Deterministic verdicts above remain authoritative."
            )
            lines.append("")
            lines.append(f"**Summary:** {md(ai_diag.get('executive_summary', ''))}")
            causes = ai_diag.get("likely_root_causes") or []
            if causes:
                lines.extend(["", "**Likely Root Causes:**"])
                lines.extend(f"- {md(c)}" for c in causes)
            actions = ai_diag.get("next_actions") or []
            if actions:
                lines.extend(["", "**Next Actions:**"])
                lines.extend(f"- {md(a)}" for a in actions)
            cited = ai_diag.get("cited_evidence_ids") or []
            if cited:
                lines.extend(["", f"**Cited Evidence IDs:** {', '.join(f'`{md(e)}`' for e in cited)}"])
            per_checks = ai_diag.get("check_diagnoses") or []
            if per_checks:
                lines.extend(["", "**Check Notes:**"])
                for chk in per_checks:
                    if isinstance(chk, dict):
                        lines.append(
                            f"- `{md(chk.get('check_key', ''))}` ({md(chk.get('status', ''))}): "
                            f"{md(chk.get('diagnosis', ''))}"
                        )
        triage_info = report.get("triage")
        bug_cards = report.get("bug_cards") or []
        if domain is None and isinstance(triage_info, dict) and triage_info.get("clusters"):
            lines.extend(["", "## Root-Cause Triage & Bug Cards", ""])
            lines.append(
                f"- **Clusters:** {triage_info.get('cluster_count', 0)} | "
                f"**Total Findings:** {triage_info.get('total_findings', 0)} | "
                f"**Deduplicated Symptoms:** {triage_info.get('deduplicated_count', 0)}"
            )
            lines.extend(
                [
                    "",
                    "| Bug ID | Severity | Category | Title | Checks | Evidence |",
                    "| :--- | :--- | :--- | :--- | ---: | ---: |",
                ]
            )
            for card in bug_cards:
                if not isinstance(card, dict):
                    continue
                lines.append(
                    f"| `{md(card.get('bug_id', ''))}` | {md(card.get('severity', 'unknown'))} | "
                    f"`{md(card.get('category', ''))}` | {md(card.get('title', '')).replace('|', '/')} | "
                    f"{len(card.get('affected_checks') or [])} | {len(card.get('evidence_refs') or [])} |"
                )
            for card in bug_cards:
                exp = card.get("ai_explanation") if isinstance(card, dict) else None
                if isinstance(exp, dict):
                    lines.extend(
                        [
                            "",
                            f"**AI Explanation for `{md(card.get('bug_id', ''))}` "
                            f"(Inferred — Non-Authoritative, confidence={float(exp.get('confidence', 0.0)):.2f}):** "
                            f"{md(exp.get('summary', ''))}",
                            f"- Cited Evidence: {', '.join(f'`{md(e)}`' for e in (exp.get('cited_evidence_ids') or []))}",
                        ]
                    )
        return "\n".join(lines) + "\n"

    @staticmethod
    def _export_html_media(
        report: dict[str, Any],
        artifact_manager: Any,
        run_dir: Path,
    ) -> dict[str, dict[str, Any]]:
        """Export verified, redacted Playwright media beside report.html for offline playback."""
        from asta.trace_viewer import TraceParseError, parse_trace_zip_bytes

        ext_map = {
            "screenshot": "png",
            "video": "webm",
            "trace": "zip",
            "visual_baseline": "png",
            "visual_diff": "png",
        }
        art_id_re = re.compile(r"^art_[a-f0-9]+$")
        manifest: dict[str, dict[str, Any]] = {}
        media_dir = run_dir / "media"

        for check in report.get("checks") or []:
            for attempt in check.get("attempts") or []:
                for ev in attempt.get("evidence") or []:
                    if not isinstance(ev, dict):
                        continue
                    art_id = str(ev.get("artifact_id") or "")
                    art_type = str(ev.get("artifact_type") or "")
                    if art_type not in ext_map or not art_id_re.fullmatch(art_id):
                        continue
                    if ev.get("integrity") != "verified":
                        continue
                    if art_id in manifest:
                        continue
                    meta = artifact_manager.get_artifact_metadata(art_id, include_file_path=False)
                    if (
                        meta is None
                        or meta.get("redaction_state") != "checked_clean"
                        or str(meta.get("run_id") or "") != str(report.get("run_id") or "")
                    ):
                        continue
                    try:
                        content = artifact_manager.get_artifact(art_id)
                    except (OSError, ValueError):
                        continue
                    if content is None:
                        continue
                    if media_dir.is_symlink():
                        raise ReportError("Refusing to write media artifacts through a symlinked media directory.")
                    media_dir.mkdir(parents=True, exist_ok=True)
                    filename = f"{art_id}.{ext_map[art_type]}"
                    target = (media_dir / filename).resolve()
                    if not target.is_relative_to(media_dir.resolve()):
                        continue
                    tmp = target.with_name(f".{filename}.{uuid.uuid4().hex}.tmp")
                    try:
                        tmp.write_bytes(content)
                        os.replace(tmp, target)
                    finally:
                        if tmp.exists():
                            tmp.unlink()
                    entry: dict[str, Any] = {
                        "artifact_id": art_id,
                        "artifact_type": art_type,
                        "rel_path": f"media/{filename}",
                        "size_bytes": len(content),
                    }
                    if art_type == "trace":
                        try:
                            summary = parse_trace_zip_bytes(content, artifact_id=art_id)
                            entry["trace_summary"] = summary.model_dump()
                        except TraceParseError as exc:
                            entry["trace_warning"] = str(exc)
                    manifest[art_id] = entry
        return manifest

    @staticmethod
    def render_html(
        report: dict[str, Any],
        *,
        media_manifest: dict[str, dict[str, Any]] | None = None,
    ) -> str:
        """Render a self-contained interactive HTML report with search/filter and media/trace viewer."""
        checks = report["checks"]
        counts = {
            status: sum(check["status"] == status for check in checks)
            for status in ATTEMPT_STATUSES
        }

        def _safe_inline_json(obj: Any) -> str:
            return (
                json.dumps(obj, sort_keys=True)
                .replace("&", "\\u0026")
                .replace("<", "\\u003c")
                .replace(">", "\\u003e")
                .replace("\u2028", "\\u2028")
                .replace("\u2029", "\\u2029")
            )

        safe_checks_json = _safe_inline_json(checks)
        safe_media_json = _safe_inline_json(media_manifest or {})
        safe_visual_diffs_json = _safe_inline_json(report.get("visual_diffs") or [])
        _cov = report.get("coverage") if isinstance(report, dict) else None
        if isinstance(_cov, dict):
            coverage_card = (
                f'<div class="stat-card"><h3>Coverage</h3>'
                f'<div class="count">{float(_cov["line_rate"]) * 100:.1f}%</div>'
                f'<div>line ({html.escape(str(_cov.get("tool", "measured")))}'
                + (
                    f', {float(_cov["branch_rate"]) * 100:.1f}% branch)'
                    if _cov.get("branch_rate") is not None
                    else ")"
                )
                + "</div></div>"
            )
            coverage_section = ""
        else:
            coverage_card = ""
            coverage_section = '<p>Coverage: not measured</p>'

        ai_diag = report.get("ai_diagnosis")
        ai_diagnosis_panel = ""
        if isinstance(ai_diag, dict):
            causes_html = "".join(
                f"<li>{html.escape(str(c))}</li>"
                for c in (ai_diag.get("likely_root_causes") or [])
            )
            actions_html = "".join(
                f"<li>{html.escape(str(a))}</li>"
                for a in (ai_diag.get("next_actions") or [])
            )
            cited_html = ", ".join(
                f"<code>{html.escape(str(ev))}</code>"
                for ev in (ai_diag.get("cited_evidence_ids") or [])
            )
            model_esc = html.escape(str(ai_diag.get("model") or "configured-model"))
            summary_esc = html.escape(str(ai_diag.get("executive_summary") or ""))
            ai_diagnosis_panel = (
                '<section class="ai-diagnosis-card" aria-label="AI Failure Diagnosis">'
                '<div class="ai-diagnosis-header">'
                '<h2>AI Failure Diagnosis (Inferred &mdash; Non-Authoritative)</h2>'
                f'<span class="ai-badge">Advisory Only &bull; {model_esc}</span>'
                "</div>"
                f"<p>{summary_esc}</p>"
                + (f"<h4>Likely Root Causes</h4><ul>{causes_html}</ul>" if causes_html else "")
                + (f"<h4>Suggested Next Actions</h4><ul>{actions_html}</ul>" if actions_html else "")
                + (f"<p><strong>Cited Evidence:</strong> {cited_html}</p>" if cited_html else "")
                + "</section>"
            )

        triage_info = report.get("triage")
        bug_cards = report.get("bug_cards") or []
        triage_panel = ""
        if isinstance(triage_info, dict) and triage_info.get("clusters"):
            cards_html_parts: list[str] = []
            for card in bug_cards:
                if not isinstance(card, dict):
                    continue
                ev_str = ", ".join(
                    f"<code>{html.escape(str(r.get('artifact_id', '')))}</code>"
                    for r in (card.get("evidence_refs") or [])
                    if isinstance(r, dict)
                )
                ai_note = ""
                exp = card.get("ai_explanation")
                if isinstance(exp, dict):
                    cited_ids = ", ".join(
                        f"<code>{html.escape(str(e))}</code>"
                        for e in (exp.get("cited_evidence_ids") or [])
                    )
                    ai_note = (
                        f'<p><strong>AI Explanation (Inferred &mdash; Non-Authoritative, '
                        f'confidence={float(exp.get("confidence", 0.0)):.2f}):</strong> '
                        f'{html.escape(str(exp.get("summary") or ""))} '
                        f'(Cited: {cited_ids})</p>'
                    )
                cards_html_parts.append(
                    f'<div class="bug-card"><h4>[{html.escape(str(card.get("severity", "unknown")).upper())}] '
                    f'{html.escape(str(card.get("title", "")))} '
                    f'<code>{html.escape(str(card.get("bug_id", "")))}</code></h4>'
                    f'<p><strong>Category:</strong> <code>{html.escape(str(card.get("category", "")))}</code> | '
                    f'<strong>Checks:</strong> {len(card.get("affected_checks") or [])} | '
                    f'<strong>Evidence:</strong> {ev_str or "none"}</p>'
                    f'{ai_note}</div>'
                )
            triage_panel = (
                '<section class="triage-panel" aria-label="Root-Cause Triage and Bug Cards">'
                f'<h2>Root-Cause Triage &amp; Bug Cards ({int(triage_info.get("cluster_count", 0))} clusters, '
                f'{int(triage_info.get("deduplicated_count", 0))} deduplicated)</h2>'
                + "".join(cards_html_parts)
                + "</section>"
            )

        return f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>ASTA Test Report - {html.escape(report['run_id'])}</title>
    <style>
        * {{ box-sizing: border-box; }}
        body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; margin: 0; padding: 20px; background: #f5f5f5; }}
        .container {{ max-width: 1200px; margin: 0 auto; background: white; border-radius: 8px; box-shadow: 0 2px 10px rgba(0,0,0,0.1); overflow: hidden; }}
        .ai-diagnosis-card {{ background: #fff9ec; border: 1px solid #f0c36d; border-left: 4px solid #d97706; border-radius: 6px; padding: 16px 20px; margin-bottom: 18px; }}
        .ai-diagnosis-header {{ display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px; margin-bottom: 8px; }}
        .ai-diagnosis-header h2 {{ margin: 0; font-size: 1.05rem; color: #92400e; }}
        .ai-badge {{ background: #fef3c7; color: #92400e; border: 1px solid #f59e0b; border-radius: 999px; padding: 2px 10px; font-size: 0.78rem; font-weight: 600; }}
        .ai-diagnosis-card ul {{ margin: 6px 0 10px 20px; }}
        header {{ background: linear-gradient(135deg, #667eea 0%, #764ba2 100%); color: white; padding: 30px; }}
        header h1 {{ margin: 0; font-size: 2rem; }}
        header .meta {{ opacity: 0.9; margin-top: 10px; font-size: 0.9rem; }}
        .summary {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 15px; padding: 20px; background: #f8f9fa; }}
        .stat-card {{ background: white; padding: 20px; border-radius: 8px; box-shadow: 0 1px 3px rgba(0,0,0,0.1); text-align: center; }}
        .stat-card h3 {{ margin: 0 0 10px; font-size: 0.85rem; color: #666; text-transform: uppercase; letter-spacing: 0.5px; }}
        .stat-card .count {{ font-size: 2.5rem; font-weight: 700; }}
        .stat-passed .count {{ color: #28a745; }}
        .stat-failed .count {{ color: #dc3545; }}
        .stat-flaky .count {{ color: #ffc107; }}
        .stat-skipped .count {{ color: #6c757d; }}
        .stat-blocked .count {{ color: #17a2b8; }}
        .stat-inconclusive .count {{ color: #6f42c1; }}
        .stat-unsupported .count {{ color: #fd7e14; }}
        .stat-error .count {{ color: #dc3545; }}
        main {{ padding: 20px; }}
        .toolbar {{ display: flex; gap: 10px; margin-bottom: 20px; flex-wrap: wrap; align-items: center; }}
        .toolbar input {{ flex: 1; min-width: 200px; padding: 10px 15px; border: 1px solid #ddd; border-radius: 4px; font-size: 1rem; }}
        .toolbar select {{ padding: 10px 15px; border: 1px solid #ddd; border-radius: 4px; font-size: 1rem; }}
        table {{ width: 100%; border-collapse: collapse; }}
        th, td {{ padding: 12px 15px; text-align: left; border-bottom: 1px solid #eee; }}
        th {{ background: #f8f9fa; font-weight: 600; position: sticky; top: 0; }}
        tr:hover {{ background: #f8f9fa; }}
        .status {{ display: inline-block; padding: 4px 12px; border-radius: 20px; font-size: 0.8rem; font-weight: 500; text-transform: capitalize; }}
        .status-passed {{ background: #d4edda; color: #155724; }}
        .status-failed {{ background: #f8d7da; color: #721c24; }}
        .status-flaky {{ background: #fff3cd; color: #856404; }}
        .status-skipped {{ background: #e2e3e5; color: #383d41; }}
        .status-blocked {{ background: #d1ecf1; color: #0c5460; }}
        .status-inconclusive {{ background: #e2d9f3; color: #383838; }}
        .status-unsupported {{ background: #ffe0b2; color: #e65100; }}
        .status-error {{ background: #f8d7da; color: #721c24; }}
        .details-btn {{ background: none; border: 1px solid #667eea; color: #667eea; padding: 4px 12px; border-radius: 4px; cursor: pointer; font-size: 0.8rem; }}
        .details-btn:hover {{ background: #667eea; color: white; }}
        .modal {{ display: none; position: fixed; top: 0; left: 0; width: 100%; height: 100%; background: rgba(0,0,0,0.5); z-index: 1000; justify-content: center; align-items: center; }}
        .modal.open {{ display: flex; }}
        .modal-content {{ background: white; border-radius: 8px; max-width: 800px; width: 90%; max-height: 80vh; overflow-y: auto; }}
        .modal-header {{ padding: 20px; border-bottom: 1px solid #eee; display: flex; justify-content: space-between; align-items: center; }}
        .modal-body {{ padding: 20px; }}
        .evidence-item {{ background: #f8f9fa; padding: 10px; margin: 10px 0; border-radius: 4px; font-family: monospace; font-size: 0.85rem; }}
        .media-card {{ margin: 12px 0; padding: 10px; border: 1px solid #ddd; border-radius: 6px; background: #fff; }}
        .media-card img, .media-card video {{ max-width: 100%; max-height: 420px; border-radius: 4px; display: block; }}
        .media-card figcaption {{ margin-top: 6px; font-size: 0.8rem; color: #555; }}
        .trace-panel {{ margin: 12px 0; padding: 12px; border: 1px solid #cbd5e1; border-radius: 6px; background: #f8fafc; }}
        .trace-filter {{ width: 100%; padding: 6px 10px; margin: 8px 0; border: 1px solid #cbd5e1; border-radius: 4px; }}
        .trace-table {{ width: 100%; border-collapse: collapse; font-size: 0.82rem; }}
        .trace-table th, .trace-table td {{ padding: 6px 8px; border-bottom: 1px solid #e2e8f0; text-align: left; vertical-align: top; word-break: break-word; }}
        .trace-error {{ color: #991b1b; font-weight: 600; }}
        .prov-badge {{ display: inline-block; margin-left: 6px; padding: 2px 8px; border-radius: 999px; font-size: 0.72rem; font-weight: 600; background: #e0f2fe; color: #075985; border: 1px solid #bae6fd; }}
        .visual-diffs-panel {{ margin: 18px 0; }}
        .visual-diffs-panel h2 {{ margin: 0 0 12px; font-size: 1.2rem; }}
        .vd-card {{ border: 1px solid #cbd5e1; border-radius: 8px; padding: 14px; margin-bottom: 14px; background: #f8fafc; }}
        .vd-header {{ display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 8px; margin-bottom: 8px; }}
        .vd-meta {{ font-size: 0.85rem; color: #334155; margin-bottom: 10px; display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }}
        .vd-status-passed {{ background: #d4edda; color: #155724; }}
        .vd-status-failed {{ background: #f8d7da; color: #721c24; }}
        .vd-status-no_baseline {{ background: #fff3cd; color: #856404; }}
        .vd-status-error {{ background: #f8d7da; color: #721c24; }}
        .vd-tabs {{ display: flex; gap: 6px; border-bottom: 1px solid #cbd5e1; margin-bottom: 10px; }}
        .vd-tab-btn {{ background: none; border: none; border-bottom: 2px solid transparent; padding: 6px 12px; cursor: pointer; font-weight: 600; color: #475569; }}
        .vd-tab-btn[aria-selected="true"] {{ color: #3730a3; border-bottom-color: #3730a3; }}
        .vd-pane img {{ max-width: 100%; max-height: 460px; border: 1px solid #cbd5e1; border-radius: 4px; display: block; }}
        .vd-missing {{ padding: 12px; background: #f1f5f9; border: 1px dashed #94a3b8; border-radius: 4px; color: #334155; font-size: 0.85rem; }}
        .vd-dom-changes {{ margin: 8px 0 0 18px; font-size: 0.82rem; color: #334155; }}
        .close-btn {{ background: none; border: none; font-size: 1.5rem; cursor: pointer; color: #666; }}
        button:focus-visible, input:focus-visible, select:focus-visible, a:focus-visible {{ outline: 2px solid #4f46e5; outline-offset: 2px; }}
    </style>
</head>
<body>
    <div class="container">
        <header>
            <h1>ASTA Test Report</h1>
            <div class="meta">
                Run ID: {html.escape(report['run_id'])} | Project: {html.escape(report['project']['name'])} |
                Verdict: <strong>{html.escape(report['verdict'])}</strong> | Quality: <strong>{html.escape(report['quality_disposition'])}</strong>
            </div>
        </header>
        <div class="summary">
            <div class="stat-card stat-passed"><h3>Passed</h3><div class="count">{counts.get('Passed', 0)}</div></div>
            <div class="stat-card stat-failed"><h3>Failed</h3><div class="count">{counts.get('Failed', 0)}</div></div>
            <div class="stat-card stat-flaky"><h3>Flaky</h3><div class="count">{counts.get('Flaky', 0)}</div></div>
            <div class="stat-card stat-skipped"><h3>Skipped</h3><div class="count">{counts.get('Skipped', 0)}</div></div>
            <div class="stat-card stat-blocked"><h3>Blocked</h3><div class="count">{counts.get('Blocked', 0)}</div></div>
            <div class="stat-card stat-inconclusive"><h3>Inconclusive</h3><div class="count">{counts.get('Inconclusive', 0)}</div></div>
            <div class="stat-card stat-unsupported"><h3>Unsupported</h3><div class="count">{counts.get('Unsupported', 0)}</div></div>
            <div class="stat-card stat-error"><h3>Error</h3><div class="count">{counts.get('Error', 0)}</div></div>
            {coverage_card}
        </div>
        <main>
            {coverage_section}
            {triage_panel}
            {ai_diagnosis_panel}
            <section id="visual-diffs-section" class="visual-diffs-panel" aria-label="Visual Diff Comparisons" hidden></section>
            <div class="toolbar">
                <input type="text" id="search" placeholder="Search checks...">
                <select id="status-filter">
                    <option value="">All Statuses</option>
                    <option value="Passed">Passed</option>
                    <option value="Failed">Failed</option>
                    <option value="Flaky">Flaky</option>
                    <option value="Skipped">Skipped</option>
                    <option value="Blocked">Blocked</option>
                    <option value="Inconclusive">Inconclusive</option>
                    <option value="Unsupported">Unsupported</option>
                    <option value="Error">Error</option>
                </select>
            </div>
            <table id="checks-table">
                <thead>
                    <tr>
                        <th>Check</th>
                        <th>Type</th>
                        <th>Domain</th>
                        <th>Status</th>
                        <th>Reason</th>
                        <th>Actions</th>
                    </tr>
                </thead>
                <tbody id="checks-body">
                </tbody>
            </table>
        </main>
    </div>
    <div class="modal" id="detail-modal" role="dialog" aria-modal="true" aria-labelledby="modal-title">
        <div class="modal-content">
            <div class="modal-header">
                <h2 id="modal-title">Check Details</h2>
                <button class="close-btn" id="modal-close-btn" aria-label="Close details dialog">&times;</button>
            </div>
            <div class="modal-body" id="modal-body"></div>
        </div>
    </div>
    <script>
        const checksData = {safe_checks_json};
        const mediaManifest = {safe_media_json};
        const visualDiffsData = {safe_visual_diffs_json};
        let lastFocusedEl = null;
        const tbody = document.getElementById('checks-body');
        const searchInput = document.getElementById('search');
        const statusFilter = document.getElementById('status-filter');
        const visualDiffsSection = document.getElementById('visual-diffs-section');

        function renderProvBadges(item) {{
            const parts = [];
            if (item.browser) parts.push(`<span class="prov-badge">${{escapeHtml(item.browser)}}</span>`);
            if (item.viewport) parts.push(`<span class="prov-badge">${{escapeHtml(item.viewport)}}</span>`);
            if (item.theme) parts.push(`<span class="prov-badge">${{escapeHtml(item.theme)}}</span>`);
            return parts.join('');
        }}

        function renderTable() {{
            const search = searchInput.value.toLowerCase();
            const status = statusFilter.value;
            tbody.innerHTML = '';
            checksData.forEach(check => {{
                if (search && !check.check_key.toLowerCase().includes(search) &&
                    !check.test_type.toLowerCase().includes(search) &&
                    !(check.domain || '').toLowerCase().includes(search) &&
                    !(check.browser || '').toLowerCase().includes(search) &&
                    !(check.viewport || '').toLowerCase().includes(search) &&
                    !(check.theme || '').toLowerCase().includes(search)) {{
                    return;
                }}
                if (status && check.status !== status) return;

                const tr = document.createElement('tr');
                tr.innerHTML = `
                    <td><strong>${{escapeHtml(check.check_key)}}</strong>${{renderProvBadges(check)}}</td>
                    <td>${{escapeHtml(check.test_type)}}</td>
                    <td>${{escapeHtml(check.domain || 'N/A')}}</td>
                    <td><span class="status status-${{escapeHtml(String(check.status || '').toLowerCase())}}">${{escapeHtml(check.status)}}</span></td>
                    <td>${{escapeHtml(check.reason || 'Not recorded')}}</td>
                    <td><button class="details-btn" data-check-id="${{escapeHtml(check.check_id)}}">Details</button></td>
                `;
                tbody.appendChild(tr);
            }});
        }}

        function renderVisualDiffs() {{
            if (!visualDiffsSection || !Array.isArray(visualDiffsData) || visualDiffsData.length === 0) {{
                return;
            }}
            visualDiffsSection.hidden = false;
            const parts = [`<h2>Visual Diff Comparisons (${{visualDiffsData.length}})</h2>`];
            visualDiffsData.forEach((vd, idx) => {{
                const isVisualImage = (m) => Boolean(m && ['screenshot', 'visual_baseline', 'visual_diff'].includes(m.artifact_type));
                const rawBaseMeta = vd.baseline_artifact_id && Object.prototype.hasOwnProperty.call(mediaManifest, vd.baseline_artifact_id) ? mediaManifest[vd.baseline_artifact_id] : null;
                const rawActualMeta = vd.actual_artifact_id && Object.prototype.hasOwnProperty.call(mediaManifest, vd.actual_artifact_id) ? mediaManifest[vd.actual_artifact_id] : null;
                const rawDiffMeta = vd.diff_artifact_id && Object.prototype.hasOwnProperty.call(mediaManifest, vd.diff_artifact_id) ? mediaManifest[vd.diff_artifact_id] : null;
                const baseMeta = isVisualImage(rawBaseMeta) ? rawBaseMeta : null;
                const actualMeta = isVisualImage(rawActualMeta) ? rawActualMeta : null;
                const diffMeta = isVisualImage(rawDiffMeta) ? rawDiffMeta : null;
                const defaultTab = diffMeta ? 'diff' : (actualMeta ? 'actual' : 'baseline');
                const statusKey = ['passed', 'failed', 'no_baseline', 'error'].includes(vd.status) ? vd.status : 'error';
                const ratioPct = typeof vd.diff_ratio === 'number' ? `${{(vd.diff_ratio * 100).toFixed(2)}}%` : 'N/A';
                const dimText = vd.dimension_mismatch ? 'Dimension mismatch' : (vd.width && vd.height ? `${{escapeHtml(vd.width)}}x${{escapeHtml(vd.height)}}` : '');
                const domList = Array.isArray(vd.dom_changes) && vd.dom_changes.length > 0
                    ? `<ul class="vd-dom-changes">${{vd.dom_changes.map(ch => `<li>${{escapeHtml(ch)}}</li>`).join('')}}</ul>`
                    : '';
                const panes = [
                    {{ key: 'baseline', label: 'Baseline', meta: baseMeta, artId: vd.baseline_artifact_id }},
                    {{ key: 'actual', label: 'Actual', meta: actualMeta, artId: vd.actual_artifact_id }},
                    {{ key: 'diff', label: 'Diff', meta: diffMeta, artId: vd.diff_artifact_id }},
                ];
                const tabsHtml = panes.map(p => {{
                    const tabId = `vd-${{idx}}-tab-${{p.key}}`;
                    const paneId = `vd-${{idx}}-pane-${{p.key}}`;
                    const selected = p.key === defaultTab ? 'true' : 'false';
                    return `<button type="button" role="tab" id="${{tabId}}" aria-controls="${{paneId}}" aria-selected="${{selected}}" class="vd-tab-btn" data-vd-index="${{idx}}" data-vd-tab="${{p.key}}">${{p.label}}</button>`;
                }}).join('');
                const panesHtml = panes.map(p => {{
                    const tabId = `vd-${{idx}}-tab-${{p.key}}`;
                    const paneId = `vd-${{idx}}-pane-${{p.key}}`;
                    const hiddenAttr = p.key === defaultTab ? '' : ' hidden';
                    const body = p.meta
                        ? `<figure class="media-card"><img loading="lazy" src="${{escapeHtml(p.meta.rel_path)}}" alt="${{p.label}} image for ${{escapeHtml(vd.snapshot_key)}}"><figcaption>${{p.label}}: ${{escapeHtml(p.artId)}}</figcaption></figure>`
                        : `<div class="vd-missing">${{p.label}} image not available (not captured or excluded by integrity/redaction policy).</div>`;
                    return `<div role="tabpanel" id="${{paneId}}" aria-labelledby="${{tabId}}" class="vd-pane" data-vd-pane="${{p.key}}"${{hiddenAttr}}>${{body}}</div>`;
                }}).join('');
                parts.push(`
                    <article class="vd-card" data-vd-card="${{idx}}">
                        <div class="vd-header">
                            <div><strong>${{escapeHtml(vd.snapshot_key)}}</strong>${{renderProvBadges(vd)}}</div>
                            <span class="status vd-status-${{statusKey}}">${{escapeHtml(vd.status)}}</span>
                        </div>
                        <div class="vd-meta">
                            <span><strong>Diff ratio:</strong> ${{escapeHtml(ratioPct)}}</span>
                            ${{dimText ? `<span><strong>Dimensions:</strong> ${{dimText}}</span>` : ''}}
                            ${{vd.reason ? `<span>${{escapeHtml(vd.reason)}}</span>` : ''}}
                        </div>
                        <div class="vd-tabs" role="tablist" aria-label="Visual comparison views for ${{escapeHtml(vd.snapshot_key)}}">${{tabsHtml}}</div>
                        ${{panesHtml}}
                        ${{domList}}
                    </article>
                `);
            }});
            visualDiffsSection.innerHTML = parts.join('');
        }}

        if (visualDiffsSection) {{
            visualDiffsSection.addEventListener('click', (e) => {{
                const btn = e.target.closest('.vd-tab-btn');
                if (!btn) return;
                const card = btn.closest('.vd-card');
                if (!card) return;
                const targetTab = btn.dataset.vdTab;
                card.querySelectorAll('.vd-tab-btn').forEach(b => {{
                    b.setAttribute('aria-selected', b.dataset.vdTab === targetTab ? 'true' : 'false');
                }});
                card.querySelectorAll('.vd-pane').forEach(p => {{
                    p.hidden = p.dataset.vdPane !== targetTab;
                }});
            }});
        }}

        tbody.addEventListener('click', (e) => {{
            const btn = e.target.closest('.details-btn');
            if (btn && btn.dataset.checkId) {{
                showDetails(btn.dataset.checkId);
            }}
        }});

        function escapeHtml(text) {{
            return String(text == null ? '' : text)
                .replace(/&/g, '&amp;')
                .replace(/</g, '&lt;')
                .replace(/>/g, '&gt;')
                .replace(/"/g, '&quot;')
                .replace(/'/g, '&#39;');
        }}

        function renderMediaItem(ev) {{
            const m = ev.artifact_id && Object.prototype.hasOwnProperty.call(mediaManifest, ev.artifact_id)
                ? mediaManifest[ev.artifact_id]
                : null;
            if (!m) return '';
            const safeSrc = escapeHtml(m.rel_path);
            const safeId = escapeHtml(ev.artifact_id);
            if (m.artifact_type === 'screenshot') {{
                return `<figure class="media-card"><img loading="lazy" src="${{safeSrc}}" alt="Screenshot ${{safeId}}"><figcaption>Screenshot: ${{safeId}}</figcaption></figure>`;
            }}
            if (m.artifact_type === 'visual_baseline') {{
                return `<figure class="media-card"><img loading="lazy" src="${{safeSrc}}" alt="Visual baseline ${{safeId}}"><figcaption>Visual baseline: ${{safeId}}</figcaption></figure>`;
            }}
            if (m.artifact_type === 'visual_diff') {{
                return `<figure class="media-card"><img loading="lazy" src="${{safeSrc}}" alt="Visual diff ${{safeId}}"><figcaption>Visual diff: ${{safeId}}</figcaption></figure>`;
            }}
            if (m.artifact_type === 'video') {{
                return `<figure class="media-card"><video controls preload="metadata" src="${{safeSrc}}"></video><figcaption>Video: ${{safeId}}</figcaption></figure>`;
            }}
            if (m.artifact_type === 'trace') {{
                let out = `<div class="trace-panel"><strong>Playwright Trace:</strong> <code>${{safeId}}</code> &mdash; <a download href="${{safeSrc}}">Download trace.zip</a>`;
                if (m.trace_warning) {{
                    out += `<p class="trace-error">Trace parse warning: ${{escapeHtml(m.trace_warning)}}</p>`;
                }} else if (m.trace_summary) {{
                    const ts = m.trace_summary;
                    out += `<p>Events: ${{escapeHtml(ts.event_count)}} (Duration: ${{escapeHtml(ts.total_duration_ms)}} ms${{ts.truncated ? ', truncated' : ''}})</p>`;
                    out += `<input type="text" class="trace-filter" placeholder="Filter trace actions..." aria-label="Filter trace actions">`;
                    out += `<table class="trace-table"><thead><tr><th>Action</th><th>Target / URL</th><th>Duration (ms)</th><th>Error</th></tr></thead><tbody>`;
                    (ts.events || []).forEach(e => {{
                        const target = e.url || e.selector || '';
                        out += `<tr class="trace-row"><td>${{escapeHtml(e.action)}}</td><td>${{escapeHtml(target)}}</td><td>${{escapeHtml(e.duration_ms == null ? '' : e.duration_ms)}}</td><td class="trace-error">${{escapeHtml(e.error || '')}}</td></tr>`;
                    }});
                    out += `</tbody></table>`;
                    if ((ts.console_errors || []).length) {{
                        out += `<details><summary>Console Errors (${{ts.console_errors.length}})</summary><ul>${{ts.console_errors.map(msg => `<li>${{escapeHtml(msg)}}</li>`).join('')}}</ul></details>`;
                    }}
                    if ((ts.network_errors || []).length) {{
                        out += `<details><summary>Network Errors (${{ts.network_errors.length}})</summary><ul>${{ts.network_errors.map(ne => `<li>${{escapeHtml(ne.method)}} ${{escapeHtml(ne.status)}} ${{escapeHtml(ne.url)}}</li>`).join('')}}</ul></details>`;
                    }}
                }}
                out += `</div>`;
                return out;
            }}
            return '';
        }}

        function showDetails(checkId) {{
            const check = checksData.find(c => c.check_id === checkId);
            if (!check) return;
            lastFocusedEl = document.activeElement;
            document.getElementById('modal-title').textContent = check.check_key;
            let html = `<p><strong>Type:</strong> ${{escapeHtml(check.test_type)}}</p>`;
            html += `<p><strong>Domain:</strong> ${{escapeHtml(check.domain || 'N/A')}}</p>`;
            if (check.browser || check.viewport || check.theme) {{
                html += `<p><strong>Environment:</strong>${{renderProvBadges(check)}}</p>`;
            }}
            html += `<p><strong>Status:</strong> <span class="status status-${{escapeHtml(String(check.status || '').toLowerCase())}}">${{escapeHtml(check.status)}}</span></p>`;
            html += `<p><strong>Reason:</strong> ${{escapeHtml(check.reason || 'Not recorded')}}</p>`;
            html += `<p><strong>Attempts:</strong></p>`;
            check.attempts.forEach((attempt, i) => {{
                html += `<div class="evidence-item"><strong>Attempt ${{i+1}}:</strong> ${{escapeHtml(attempt.status)}} (exit: ${{escapeHtml(attempt.exit_code)}}, duration: ${{escapeHtml(attempt.duration_seconds)}}s)</div>`;
                attempt.evidence.forEach(ev => {{
                    html += `<div class="evidence-item">Artifact: ${{escapeHtml(ev.artifact_id)}}, SHA256: ${{escapeHtml(ev.sha256 || 'N/A')}}, Integrity: ${{escapeHtml(ev.integrity)}}</div>`;
                    html += renderMediaItem(ev);
                }});
            }});
            const modalBody = document.getElementById('modal-body');
            modalBody.innerHTML = html;
            modalBody.querySelectorAll('.trace-filter').forEach(input => {{
                input.addEventListener('input', () => {{
                    const q = input.value.toLowerCase();
                    const panel = input.closest('.trace-panel');
                    if (!panel) return;
                    panel.querySelectorAll('.trace-row').forEach(row => {{
                        row.style.display = row.textContent.toLowerCase().includes(q) ? '' : 'none';
                    }});
                }});
            }});
            document.getElementById('detail-modal').classList.add('open');
            const closeBtn = document.getElementById('modal-close-btn');
            if (closeBtn) closeBtn.focus();
        }}

        function closeModal() {{
            document.getElementById('detail-modal').classList.remove('open');
            if (lastFocusedEl && typeof lastFocusedEl.focus === 'function') {{
                lastFocusedEl.focus();
                lastFocusedEl = null;
            }}
        }}

        searchInput.addEventListener('input', renderTable);
        statusFilter.addEventListener('change', renderTable);
        const modalCloseBtn = document.getElementById('modal-close-btn');
        if (modalCloseBtn) modalCloseBtn.addEventListener('click', closeModal);

        // Close modal on outside click
        document.getElementById('detail-modal').addEventListener('click', (e) => {{
            if (e.target === e.currentTarget) closeModal();
        }});

        // ESC key to close modal
        document.addEventListener('keydown', (e) => {{
            if (e.key === 'Escape') closeModal();
        }});

        renderVisualDiffs();
        renderTable();
    </script>
</body>
</html>"""

    @staticmethod
    def render_junit_xml(report: dict[str, Any]) -> str:
        """Render consolidated JUnit XML for CI/CD integration."""
        ts_completed = html.escape(str(report["timestamps"].get("completed_at") or ""))
        lines = [
            '<?xml version="1.0" encoding="UTF-8"?>',
            f'<testsuites name="ASTA-{html.escape(report["run_id"])}" timestamp="{ts_completed}">',
        ]
        for check in report["checks"]:
            if not check["attempts"]:
                continue
            attempt = check["attempts"][-1]  # Use last attempt
            status = attempt["status"]
            reason = attempt.get("reason") or check.get("reason") or ""
            dur = float(attempt.get("duration_seconds") or 0.0)
            lines.append(
                f'  <testsuite name="{html.escape(check["check_key"])}" tests="1" '
                f'failures="{1 if status == "Failed" else 0}" errors="{1 if status == "Error" else 0}" '
                f'skipped="{1 if status == "Skipped" else 0}" time="{dur:.3f}">'
            )
            lines.append(
                f'    <testcase name="{html.escape(check["check_key"])}" classname="{html.escape(check["test_type"])}" '
                f'time="{dur:.3f}">'
            )
            if status == "Failed":
                lines.append('      <failure message="Test failed">')
                lines.append(f'        <![CDATA[{reason.replace("]]>", "]]]]><![CDATA[>")}]]>')
                lines.append('      </failure>')
            elif status == "Error":
                lines.append('      <error message="Execution error">')
                lines.append(f'        <![CDATA[{reason.replace("]]>", "]]]]><![CDATA[>")}]]>')
                lines.append('      </error>')
            elif status == "Skipped":
                lines.append(f'      <skipped message="Skipped: {html.escape(reason or "No reason")}"/>')
            lines.append('    </testcase>')
            lines.append('  </testsuite>')
        lines.append('</testsuites>')
        return "\n".join(lines)

    @staticmethod
    def render_sarif(report: dict[str, Any]) -> str:
        """Render SARIF format for GitHub Code Scanning / GitLab Security."""
        sarif = {
            "version": "2.1.0",
            "$schema": "https://raw.githubusercontent.com/oasis-tcs/sarif-spec/master/Schemata/sarif-schema-2.1.0.json",
            "runs": [{
                "tool": {
                    "driver": {
                        "name": "ASTA",
                        "version": "1.0.0",
                        "informationUri": "https://github.com/asta/asta",
                    }
                },
                "results": [],
                "invocations": [{
                    "executionSuccessful": True,
                    "startTimeUtc": report["timestamps"].get("started_at"),
                    "endTimeUtc": report["timestamps"].get("completed_at"),
                }]
            }]
        }
        def _sarif_level(severity: str) -> str:
            return {
                "critical": "error",
                "high": "error",
                "error": "error",
                "medium": "warning",
                "warning": "warning",
                "low": "note",
                "info": "note",
                "note": "note",
            }.get(str(severity).lower(), "warning")

        triage_by_finding: dict[int, tuple[str, str]] = {}
        triage_obj = report.get("triage")
        if isinstance(triage_obj, dict):
            bug_by_cluster = {
                str(c.get("cluster_id")): str(c.get("bug_id"))
                for c in (report.get("bug_cards") or [])
                if isinstance(c, dict) and c.get("cluster_id") and c.get("bug_id")
            }
            for cluster in triage_obj.get("clusters") or []:
                if not isinstance(cluster, dict):
                    continue
                cid = str(cluster.get("cluster_id") or "")
                bid = bug_by_cluster.get(cid, "")
                for fi in cluster.get("finding_indices") or []:
                    if isinstance(fi, int):
                        triage_by_finding[fi] = (cid, bid)

        rule_map = {}
        for f_idx, finding in enumerate(report.get("findings", [])):
            rule_id = finding.get("rule_id") or finding["title"][:50]
            level = _sarif_level(finding.get("severity", "unknown"))
            if rule_id not in rule_map:
                rule_map[rule_id] = {
                    "id": rule_id,
                    "name": finding["title"],
                    "shortDescription": {"text": finding["title"]},
                    "fullDescription": {"text": finding.get("actual") or finding["title"]},
                    "defaultConfiguration": {"level": level},
                }
                sarif["runs"][0]["tool"]["driver"].setdefault("rules", []).append(rule_map[rule_id])

            # Test findings bind to their check; security findings carry no
            # check_id and must still emit a result (ASTA-213 acceptance).
            check = next(
                (c for c in report["checks"] if finding.get("check_id") and c["check_id"] == finding["check_id"]),
                None,
            )
            if finding.get("check_id") and check is None:
                continue
            uri = finding.get("file_path") or (check["check_key"] if check else "unknown")
            physical: dict[str, Any] = {"artifactLocation": {"uri": uri}}
            line = finding.get("line")
            if isinstance(line, int) and line >= 1:
                physical["region"] = {"startLine": line}
            result_item: dict[str, Any] = {
                "ruleId": rule_id,
                "level": level,
                "message": {"text": finding.get("actual") or finding["title"]},
                "locations": [{"physicalLocation": physical}],
            }
            if f_idx in triage_by_finding:
                c_id, b_id = triage_by_finding[f_idx]
                result_item["properties"] = {"astaClusterId": c_id, "astaBugId": b_id}
            sarif["runs"][0]["results"].append(result_item)

        return json.dumps(sarif, indent=2)

    @staticmethod
    def render_csv(report: dict[str, Any]) -> str:
        """Render CSV traceability matrix for QA sign-off."""

        output = StringIO()
        writer = csv.writer(output)
        writer.writerow([
            "Run ID", "Project", "Check Key", "Check ID", "Test Type", "Domain",
            "Status", "Reason", "Exit Code", "Duration (s)", "Attempts Count",
            "Evidence Count", "JUnit Valid", "Tool Versions", "Severity", "Finding"
        ])

        def _csv_safe(val: Any) -> Any:
            if isinstance(val, str) and val and val[0] in ("=", "+", "-", "@", "\t", "\r"):
                return f"'{val}"
            return val

        for check in report["checks"]:
            finding = next((f for f in report["findings"] if f["check_id"] == check["check_id"]), None)
            attempts = check.get("attempts", [])
            last_attempt = attempts[-1] if attempts else {}
            evidence_count = sum(len(a.get("evidence", [])) for a in attempts)
            tool_versions = ", ".join(f"{k}={v}" for k, v in check.get("tool_versions", {}).items())
            domain = check.get("domain") or check.get("test_type") or ""
            junit_valid = last_attempt.get("junit_valid", "")

            writer.writerow([
                _csv_safe(report["run_id"]),
                _csv_safe(report["project"]["name"]),
                _csv_safe(check["check_key"]),
                _csv_safe(check["check_id"]),
                _csv_safe(check["test_type"]),
                _csv_safe(domain),
                _csv_safe(check["status"]),
                _csv_safe(check["reason"] or ""),
                last_attempt.get("exit_code", ""),
                last_attempt.get("duration_seconds", ""),
                len(attempts),
                evidence_count,
                junit_valid,
                _csv_safe(tool_versions),
                _csv_safe(finding["severity"] if finding else ""),
                _csv_safe(finding["title"] if finding else ""),
            ])

        return output.getvalue()

    @staticmethod
    def render_pdf(report: dict[str, Any]) -> str:
        """Render PDF executive summary (returns base64 encoded PDF using reportlab if available)."""
        try:
            import base64
            from io import BytesIO

            from reportlab.lib import colors
            from reportlab.lib.pagesizes import letter
            from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
            from reportlab.lib.units import inch
            from reportlab.platypus import (
                Paragraph,
                SimpleDocTemplate,
                Spacer,
                Table,
                TableStyle,
            )

            buffer = BytesIO()
            doc = SimpleDocTemplate(buffer, pagesize=letter, topMargin=0.75*inch, bottomMargin=0.75*inch)
            styles = getSampleStyleSheet()

            # Custom styles
            title_style = ParagraphStyle('CustomTitle', parent=styles['Title'], fontSize=24, spaceAfter=6, textColor=colors.HexColor('#667eea'))
            heading_style = ParagraphStyle('CustomHeading', parent=styles['Heading1'], fontSize=16, spaceBefore=12, spaceAfter=6, textColor=colors.HexColor('#333'))
            body_style = ParagraphStyle('CustomBody', parent=styles['Normal'], fontSize=10, spaceAfter=4)

            story = []

            # Title page
            story.append(Paragraph("ASTA Test Report", title_style))
            story.append(Spacer(1, 12))
            story.append(Paragraph(f"Run ID: {html.escape(str(report['run_id']))}", body_style))
            story.append(Paragraph(f"Project: {html.escape(str(report['project']['name']))}", body_style))
            story.append(Paragraph(f"Run Status: {html.escape(str(report['run_status']))}", body_style))
            story.append(Paragraph(f"Overall Verdict: <b>{html.escape(str(report['verdict']))}</b>", body_style))
            story.append(Paragraph(f"Quality Disposition: <b>{html.escape(str(report['quality_disposition']))}</b>", body_style))
            story.append(Spacer(1, 24))

            # Summary table
            counts = {status: sum(check["status"] == status for check in report["checks"]) for status in ATTEMPT_STATUSES}
            summary_data = [["Status", "Count"]]
            for status in ATTEMPT_STATUSES:
                summary_data.append([status, str(counts.get(status, 0))])
            summary_table = Table(summary_data, colWidths=[3*inch, 1.5*inch])
            summary_table.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#667eea')),
                ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
                ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
                ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
                ('FONTSIZE', (0, 0), (-1, -1), 10),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
                ('GRID', (0, 0), (-1, -1), 1, colors.grey),
                ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f5f5f5')]),
            ]))
            story.append(Paragraph("Execution Summary", heading_style))
            story.append(summary_table)
            story.append(Spacer(1, 24))

            # Checks table
            story.append(Paragraph("Check Details", heading_style))
            checks_data = [["Check", "Type", "Domain", "Status", "Reason"]]
            for check in report["checks"]:
                reason = check["reason"][:80] + "..." if len(check["reason"]) > 80 else check["reason"]
                checks_data.append([
                    check["check_key"],
                    check["test_type"],
                    check["domain"] or "N/A",
                    check["status"],
                    reason or "Not recorded",
                ])
            checks_table = Table(checks_data, colWidths=[2*inch, 1*inch, 1*inch, 1*inch, 3*inch])
            checks_table.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#667eea')),
                ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
                ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
                ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
                ('FONTSIZE', (0, 0), (-1, -1), 8),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
                ('GRID', (0, 0), (-1, -1), 1, colors.grey),
                ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f5f5f5')]),
            ]))
            story.append(checks_table)

            doc.build(story)
            pdf_bytes = buffer.getvalue()
            return base64.b64encode(pdf_bytes).decode('utf-8')
        except ImportError:
            # Fallback: return a note that reportlab is not available
            return "PDF generation requires 'reportlab' package. Install with: pip install reportlab"
