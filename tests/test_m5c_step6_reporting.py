"""M5c step 6: reporting sections, summary lines, defects/retest wiring."""

from __future__ import annotations

from pathlib import Path

from asta.cases.plan import summarize_case_results
from asta.defects.service import sync_defects_from_report
from asta.protocols.reporting import (
    summarize_protocol_async,
    validate_protocol_async_summary,
)
from asta.reporting import ReportComposer

PROTOCOL_RESULT = {
    "id": "g1", "name": "gql hello", "kind": "graphql", "status": "passed",
    "expected_source": "spec", "expected_confirmed": False, "case_id": "TC-001",
    "duration_seconds": 0.1,
    "assertions": [{"name": "data.hello", "passed": True,
                    "expected": "world", "actual": "world", "message": ""}],
    "evidence": {"target": "/graphql", "status_code": 200},
    "first_error": None, "unsupported_reason": None,
    "schema_diff": ["removed field Query.old"],
}
ASYNC_RESULT = {
    "id": "a1", "name": "job done", "kind": "async", "status": "failed",
    "expected_source": "spec", "expected_confirmed": True, "case_id": "TC-002",
    "duration_seconds": 2.0,
    "assertions": [{"name": "outcome_within_timeout", "passed": False,
                    "expected": "outcome within 2s", "actual": "not observed",
                    "message": "async outcome not observed within 2s"}],
    "evidence": {"outcome_kind": "redis_key"},
    "first_error": None, "unsupported_reason": None,
    "polling": {"attempts": 5, "elapsed_seconds": 2.0, "timeout_seconds": 2,
                "poll_interval_ms": 500, "last_observed": None,
                "last_error": None},
}


def _check_details():
    return [
        {"capability_id": "graphql_api", "attempts": [
            {"attempt_number": 1, "adapter_output": {
                "protocol_results": [PROTOCOL_RESULT]}}]},
        {"capability_id": "async_worker", "attempts": [
            {"attempt_number": 1, "adapter_output": {
                "async_results": [ASYNC_RESULT]}}]},
    ]


def test_summary_lines_and_validation() -> None:
    summary = summarize_protocol_async(_check_details())
    assert summary is not None
    assert summary["summary_lines"][0] == "Protocols: graphql 1/1"
    assert summary["summary_lines"][1].startswith("Async: 0/1 outcomes verified")
    assert "max wait 2.0s" in summary["summary_lines"][1]
    assert validate_protocol_async_summary(summary) == summary
    assert validate_protocol_async_summary({"protocols": {"x": {"results": [
        {"id": "x", "kind": "graphql", "status": "bogus"}]}}}) is None
    assert summarize_protocol_async([]) is None


def _summary_dict() -> dict:
    return {
        "run_id": "run_m5c_001", "project_id": "proj_m5c",
        "project_name": "fixture", "status": "completed",
        "verdict": "Failures found", "quality_disposition": "Rejected",
        "started_at": "2027-01-01T10:00:00Z",
        "completed_at": "2027-01-01T10:00:03Z",
        "plan_revision": 1, "content_hash": "a" * 64,
        "binding_id": "bind_m5c", "scope_types": ["api", "integration"],
        "source_hash_before": "b" * 64, "source_hash_after": "b" * 64,
        "source_unchanged": True,
        "unmeasured": {"coverage": "not measured",
                       "mutation_score": "not measured"},
        "checks": [{
            "check_id": "c1", "check_key": "k1",
            "capability_id": "graphql_api", "test_type": "api",
            "status": "Passed", "reason": "ok",
            "attempts": [{"attempt_id": "att1", "attempt_number": 1,
                          "status": "Passed", "exit_code": 0,
                          "duration_seconds": 0.1, "artifacts": {}}],
        }],
        "protocol_async": summarize_protocol_async(_check_details()),
    }


def test_report_sections_md_html_json(tmp_path: Path) -> None:
    project = {"id": "proj_m5c", "name": "fixture",
               "source_path": str(tmp_path),
               "profile": {"detected_type": "python", "language": "python"}}
    composer = ReportComposer(tmp_path)
    report = composer.build_report(_summary_dict(), project)
    assert report["protocol_async"]["summary_lines"][0] == "Protocols: graphql 1/1"
    markdown = composer.render_markdown(report)
    assert "## Protocol & Async" in markdown
    assert "Protocols: graphql 1/1" in markdown
    assert "removed field Query.old" in markdown
    assert "Polling: 5 attempts" in markdown
    html = composer.render_html(report)
    assert "Protocol &amp; Async" in html
    assert "outcome_within_timeout" in html


def test_case_mapping_creates_defect(tmp_path: Path) -> None:
    payload = {
        "case_ids": ["TC-001", "TC-002"],
        "cases": [
            {"id": "TC-001", "title": "gql case", "type": "api",
             "technique": "protocol", "expected_source": "spec",
             "expected_confirmed": False},
            {"id": "TC-002", "title": "async case", "type": "integration",
             "technique": "async", "expected_source": "spec",
             "expected_confirmed": True},
        ],
        "generated": {}, "manual_case_ids": [], "declined": {},
    }
    results = summarize_case_results(payload, _check_details())
    assert results["results"]["TC-001"]["status"] == "passed"
    assert results["results"]["TC-002"]["status"] == "failed"
    assert results["counts"]["failed"] == 1

    report = {
        "run_id": "run_m5c_001",
        "plan": {"revision": 1, "content_hash": "a" * 64},
        "checks": [],
        "test_cases": {"cases": [
            {"case_id": "TC-002", "title": "async case",
             "verdict": "failed", "expected": "outcome within 2s",
             "actual": "not observed", "expected_confirmed": True,
             "check_id": "async_worker"},
        ]},
    }
    defects = sync_defects_from_report(tmp_path, "proj_m5c", report)
    assert len(defects) == 1
    assert defects[0].id == "DEF-001"
    assert defects[0].case_id == "TC-002"
    # Idempotent re-sync.
    defects = sync_defects_from_report(tmp_path, "proj_m5c", report)
    assert len(defects) == 1 and defects[0].id == "DEF-001"


def test_retest_selection_includes_async_case() -> None:
    from asta.cases.retest import select_retest_cases

    payload = {
        "case_ids": ["TC-002"],
        "cases": [{"id": "TC-002", "title": "async case",
                   "type": "integration", "technique": "async",
                   "expected_source": "spec", "expected_confirmed": True}],
        "generated": {}, "manual_case_ids": [], "declined": {},
    }
    results = summarize_case_results(payload, _check_details())
    selection = select_retest_cases(results)
    assert selection["selected"] == [
        {"case_id": "TC-002", "node_id": "async:a1", "before": "failed"}]
