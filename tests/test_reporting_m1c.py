"""Unit and persistence tests for deterministic M1c report generation."""

from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from asta.persistence import PersistenceManager
from asta.reporting import ATTEMPT_STATUSES, REPORT_JSON_SCHEMA, ReportComposer, ReportError


def _project() -> dict:
    return {
        "id": "proj_report_test",
        "name": "report-fixture",
        "source_path": "C:/fixtures/report-fixture",
        "profile": {"detected_type": "python", "language": "python", "frameworks": ["pytest"]},
        "scope": {"types": ["unit", "integration"]},
    }


def _summary() -> dict:
    statuses = list(ATTEMPT_STATUSES)
    checks = []
    for index, status in enumerate(statuses):
        domain = "unit" if index < 4 else "integration"
        checks.append({
            "check_id": f"check_{index}",
            "check_key": f"pytest_{domain}_{index}",
            "capability_id": f"pytest_{domain}",
            "test_type": domain,
            "status": status,
            "reason": f"recorded {status.lower()} result",
            "attempts": [{
                "attempt_id": f"attempt_{index}",
                "attempt_number": 1,
                "status": status,
                "exit_code": 0 if status == "Passed" else 1,
                "duration_seconds": 0.25,
                "artifacts": {},
            }],
        })
    return {
        "run_id": "run_report_test_001",
        "project_id": "proj_report_test",
        "project_name": "report-fixture",
        "status": "completed",
        "verdict": "Failures found",
        "quality_disposition": "Rejected",
        "started_at": "2026-11-30T10:00:00Z",
        "completed_at": "2026-11-30T10:00:03Z",
        "plan_revision": 3,
        "content_hash": "a" * 64,
        "binding_id": "bind_report_test",
        "scope_types": ["unit", "integration"],
        "source_hash_before": "b" * 64,
        "source_hash_after": "b" * 64,
        "source_unchanged": True,
        "unmeasured": {"coverage": "not measured", "mutation_score": "not measured"},
        "checks": checks,
    }


def test_report_json_matches_versioned_schema_and_has_all_statuses(tmp_path: Path) -> None:
    report = ReportComposer(tmp_path).build_report(_summary(), _project())

    Draft202012Validator(REPORT_JSON_SCHEMA).validate(report)
    assert report["schema_version"] == "1.0.0"
    assert report["status_counts"] == dict.fromkeys(ATTEMPT_STATUSES, 1)
    assert report["attempt_status_counts"] == dict.fromkeys(ATTEMPT_STATUSES, 1)
    assert report["unmeasured_metrics"] == {"coverage": "not measured", "mutation_score": "not measured"}
    assert "only to the checks and scope" in report["scope_notice"]
    assert {item["status"] for item in report["dispositions"]} == {
        "Pending", "Declined", "Unsupported", "Not applicable", "Blocked", "Awaiting authorization"
    }


def test_generate_writes_per_domain_and_consolidated_reports_as_run_artifacts(tmp_path: Path) -> None:
    composer = ReportComposer(tmp_path)
    generated = composer.generate(_summary(), _project())
    paths = {item.path.name for item in generated}

    # With report_format="all" (default), expect all formats
    expected = {
        "report.json",
        "report_unit.md",
        "report_integration.md",
        "report_consolidated.md",
        "report.html",
        "junit.xml",
        "report.sarif",
        "report.csv",
        "report.pdf",
    }
    assert paths == expected
    pm = PersistenceManager(tmp_path)
    for item in generated:
        content = item.path.read_bytes()
        assert hashlib.sha256(content).hexdigest() == item.sha256
        assert pm.artifact_manager.verify_artifact_integrity(item.artifact_id)
        assert pm.artifact_manager.get_artifact(item.artifact_id) == content
    consolidated = (tmp_path / "reports" / "run_report_test_001" / "report_consolidated.md").read_text(encoding="utf-8")
    for status in ATTEMPT_STATUSES:
        assert f"| {status} |" in consolidated
    assert "Not applicable" in consolidated
    assert "not measured" in consolidated
    assert "do not certify" in consolidated


def test_replay_recomposes_identical_report_bytes_and_artifact_ids(tmp_path: Path) -> None:
    composer = ReportComposer(tmp_path)
    first = composer.generate(_summary(), _project())
    first_result = {item.path.name: (item.path.read_bytes(), item.artifact_id, item.sha256) for item in first}
    second = composer.generate(_summary(), _project())
    second_result = {item.path.name: (item.path.read_bytes(), item.artifact_id, item.sha256) for item in second}

    assert second_result == first_result


def test_report_redacts_registered_canary_from_json_and_markdown(tmp_path: Path) -> None:
    summary = _summary()
    secret = "ASTA_TEST_SECRET_CANARY_private_value"
    summary["checks"][0]["reason"] = f"<script>server echoed {secret}</script>"

    generated = ReportComposer(tmp_path).generate(summary, _project(), extra_canaries=[secret])
    for item in generated:
        assert secret.encode() not in item.path.read_bytes()
    json_report = json.loads((tmp_path / "reports" / "run_report_test_001" / "report.json").read_text(encoding="utf-8"))
    assert "[REDACTED]" in json.dumps(json_report)
    markdown = (tmp_path / "reports" / "run_report_test_001" / "report_unit.md").read_text(encoding="utf-8")
    assert "[REDACTED]" in markdown
    assert "&lt;script&gt;" in markdown


def test_report_flags_missing_and_corrupt_evidence_without_trusting_it(tmp_path: Path) -> None:
    pm = PersistenceManager(tmp_path)
    missing_summary = _summary()
    missing_summary["checks"][0]["attempts"][0]["artifacts"] = {
        "stdout": {"artifact_id": "art_missing", "artifact_type": "stdout", "content_hash": "0" * 64}
    }
    missing = ReportComposer(tmp_path).build_report(missing_summary, _project(), artifact_manager=pm.artifact_manager)
    assert missing["evidence"][0]["integrity"] == "missing"
    assert any("art_missing is missing" in issue for issue in missing["integrity_issues"])

    stored = pm.artifact_manager.store_artifact("attempt_test", "stdout", b"original")
    Path(stored["file_path"]).write_bytes(b"tampered")
    corrupt_summary = _summary()
    corrupt_summary["checks"][0]["attempts"][0]["artifacts"] = {"stdout": stored}
    corrupt = ReportComposer(tmp_path).build_report(corrupt_summary, _project(), artifact_manager=pm.artifact_manager)
    assert corrupt["evidence"][0]["integrity"] == "corrupt"
    assert any("is corrupt" in issue for issue in corrupt["integrity_issues"])


def test_run_id_path_traversal_is_rejected(tmp_path: Path) -> None:
    summary = _summary()
    summary["run_id"] = "../outside"
    with pytest.raises(ReportError, match="unsafe path"):
        ReportComposer(tmp_path).generate(summary, _project())


def test_report_and_adapters_have_no_ai_imports() -> None:
    repo_root = Path(__file__).parents[1]
    files = [repo_root / "asta" / "reporting.py", *sorted((repo_root / "asta" / "adapters").glob("*.py"))]
    forbidden = ("openai", "anthropic", "ollama", "llm", "langchain", "google.generativeai")
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        imported = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.extend(alias.name.lower() for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.append(node.module.lower())
        assert not any(any(name in module for name in forbidden) for module in imported), path
