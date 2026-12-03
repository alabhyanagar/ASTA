"""Deterministic, AI-free report generation for persisted ASTA runs."""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import sqlite3
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

from asta.audit import SecretRedactor
from asta.persistence import PersistenceManager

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
        "checks": {"type": "array", "items": {"$ref": "#/$defs/check"}},
        "findings": {"type": "array", "items": {"$ref": "#/$defs/finding"}},
        "evidence": {"type": "array", "items": {"$ref": "#/$defs/evidence"}},
        "integrity_issues": {"type": "array", "items": {"type": "string"}},
        "limitations": {"type": "array", "items": {"type": "string"}},
        "recommendations": {"type": "array", "items": {"type": "string"}},
        "scope_notice": {"type": "string", "minLength": 1},
    },
    "$defs": {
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
                "kind": {"enum": ["test_failure", "flaky_result", "execution_error"]},
                "severity": {"enum": ["critical", "high", "medium", "low", "info", "unknown"]},
                "status": {"enum": list(ATTEMPT_STATUSES)},
                "expected": {"type": ["string", "null"]},
                "actual": {"type": ["string", "null"]},
                "reproduction_command": {"type": ["string", "null"]},
                "expectation_source": {"type": "string"},
                "evidence": {"type": "array", "items": {"$ref": "#/$defs/evidence"}},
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
    if not run_id or not re.fullmatch(r"[A-Za-z0-9._-]+", run_id):
        raise ReportError("Run ID is empty or contains unsafe path characters")
    return run_id


def _redact(value: Any, extra_canaries: Iterable[str]) -> Any:
    canaries = tuple(secret for secret in extra_canaries if secret)
    if isinstance(value, str):
        return SecretRedactor.redact_text(value, extra_canaries=canaries)[0]
    if isinstance(value, list):
        return [_redact(item, canaries) for item in value]
    if isinstance(value, dict):
        return {str(key): _redact(item, canaries) for key, item in value.items()}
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
        records = self.discover_runs()
        if project_path is not None:
            requested = os.path.normcase(os.path.normpath(str(Path(project_path).resolve())))
            records = [
                item
                for item in records
                if os.path.normcase(os.path.normpath(str(item[1].get("source_path", ""))))
                == requested
            ]
        if run_id is not None:
            records = [item for item in records if str(item[0].get("run_id", "")) == run_id]
        if not records:
            return None
        records.sort(
            key=lambda item: str(
                item[0].get("completed_at")
                or item[0].get("completed")
                or item[0].get("started_at")
                or item[0].get("started")
                or ""
            )
        )
        summary, project, _ = records[-1]
        return summary, project

    def build_report(
        self,
        summary: dict[str, Any],
        project: dict[str, Any],
        *,
        extra_canaries: Iterable[str] = (),
        artifact_manager: Any = None,
    ) -> dict[str, Any]:
        run_id = _safe_run_id(summary.get("run_id"))
        raw_checks = summary.get("checks") or []
        checks: list[dict[str, Any]] = []
        evidence_by_id: dict[str, dict[str, Any]] = {}
        integrity_issues: list[str] = []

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
            for attempt in raw.get("attempts") or []:
                adapter_output = (
                    attempt.get("adapter_output") if isinstance(attempt, dict) else None
                )
                if (
                    expectation_source == "not recorded"
                    and isinstance(adapter_output, dict)
                    and adapter_output.get("expectation_source")
                ):
                    expectation_source = str(adapter_output["expectation_source"])
                elif (
                    expectation_source == "not recorded"
                    and isinstance(attempt, dict)
                    and attempt.get("expectation_source")
                ):
                    expectation_source = str(attempt["expectation_source"])
            checks.append(
                {
                    "check_id": str(check_id) if check_id is not None else None,
                    "check_key": check_key,
                    "capability_id": capability_id,
                    "test_type": check_type,
                    "target": raw.get("target"),
                    "tool_versions": {str(key): str(value) for key, value in tool_versions.items()},
                    "status": status,
                    "reason": str(raw.get("reason") or ""),
                    "expectation_source": expectation_source,
                    "attempts": attempts,
                }
            )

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
        for check in checks:
            status = check["status"]
            if status not in ("Failed", "Flaky", "Error"):
                continue
            kind = {"Failed": "test_failure", "Flaky": "flaky_result", "Error": "execution_error"}[
                status
            ]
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

        unmeasured = (
            summary.get("unmeasured") if isinstance(summary.get("unmeasured"), dict) else {}
        )
        unmeasured_metrics = {
            "coverage": "not measured",
            "mutation_score": "not measured",
        }
        for key in unmeasured_metrics:
            if str(unmeasured.get(key, "not measured")).casefold() != "not measured":
                # This version reports measurements only when a verified metric source is added.
                integrity_issues.append(
                    f"Stored {key} metric was not included because report v1.0.0 has no verified metric contract."
                )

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
            "checks": checks,
            "findings": findings,
            "evidence": sorted(evidence_by_id.values(), key=lambda item: item["artifact_id"]),
            "integrity_issues": integrity_issues,
            "limitations": limitations,
            "recommendations": recommendations,
            "scope_notice": SCOPE_NOTICE,
        }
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
        output_dir: str | Path | None = None,
        extra_canaries: Iterable[str] = (),
    ) -> list[GeneratedReport]:
        if report_format not in {"all", "markdown", "json"}:
            raise ValueError("report_format must be 'all', 'markdown', or 'json'")
        run_id = _safe_run_id(summary.get("run_id"))
        persistence = PersistenceManager(self.workspace_path)
        report = self.build_report(
            summary,
            project,
            extra_canaries=extra_canaries,
            artifact_manager=persistence.artifact_manager,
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

        if report_format in {"all", "json"}:
            content = (
                json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
            ).encode("utf-8")
            outputs.append(("report.json", "report_json", content))
        if report_format in {"all", "markdown"}:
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
            if domain is None or any(check["check_id"] == finding["check_id"] for check in checks)
        ]
        if not findings:
            lines.append("No failed, flaky, or execution-error findings were recorded.")
        else:
            for finding in findings:
                actual = md(finding["actual"] or "details not recorded")
                lines.append(
                    f"- **{md(finding['title'])}** (severity: {md(finding['severity'])}; {md(finding['kind'])}). {actual}"
                )
        lines.extend(
            [
                "",
                "## Measurements",
                "",
                "- Coverage: not measured",
                "- Mutation score: not measured",
                "",
            ]
        )
        lines.extend(["## Limitations", ""])
        lines.extend(f"- {md(item)}" for item in report["limitations"])
        if not report["limitations"]:
            lines.append("- No additional limitations were recorded.")
        lines.extend(["", "## Recommendations", ""])
        lines.extend(f"- {md(item)}" for item in report["recommendations"])
        return "\n".join(lines) + "\n"
