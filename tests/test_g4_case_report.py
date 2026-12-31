"""G4 step 2: per-test-case report section (Markdown + JSON)."""

from __future__ import annotations

import copy
import json
from pathlib import Path

from jsonschema import Draft202012Validator

from asta.cases.models import TestCaseBundle
from asta.cases.plan import case_plan_payload, summarize_case_results
from asta.cases.storage import save_cases
from asta.codegen.models import CodegenBundle, DeclinedCase
from asta.reporting import REPORT_JSON_SCHEMA, ReportComposer
from tests.test_g4_case_snapshot_results import _case, _generated

CANARY = "ASTA_TEST_SECRET_CANARY_g4step2"


def _fixture():  # type: ignore[no-untyped-def]
    """7 approved cases covering every verdict, two use cases."""
    cases = [
        _case(),  # TC-001 passed, weak/inferred
        _case(id="TC-002", execution="manual", type="exploratory",
              technique="checklist", title="Explore the UI"),
        _case(id="TC-003", title="Declined case"),
        _case(id="TC-004", title="Bound but deselected"),
        _case(id="TC-005", title="Confirmed oracle",
              expected_result="result == 5", expected_source="spec",
              expected_confirmed=True),
        _case(id="TC-006", use_case_id="UC-001", title="Skipped case"),
        _case(id="TC-007", use_case_id="UC-001", title="Error case"),
    ]
    bundle = TestCaseBundle(cases=cases)
    by_id = {c.id: c for c in cases}
    codegen = CodegenBundle(
        tests=[
            _generated(by_id["TC-001"]),
            _generated(by_id["TC-004"]),
            _generated(by_id["TC-005"],
                       assertion_strength="user_confirmed",
                       expected_source="spec",
                       concrete_inputs={"method": "POST", "path": "/calc",
                                        "body": {"password": CANARY}}),
            _generated(by_id["TC-006"]),
            _generated(by_id["TC-007"]),
        ],
        declined=[DeclinedCase(case_id="TC-003",
                               reason="no concretizable inputs")],
    )
    payload = case_plan_payload(bundle, codegen)
    checks = [{
        "capability_id": "pytest_unit", "check_key": "pytest_unit",
        "check_id": "check_1", "test_type": "unit", "status": "Failed",
        "reason": "1 failed", "expectation_source": "existing_tests",
        "attempts": [{
            "attempt_id": "attempt_1", "attempt_number": 1,
            "status": "Failed", "exit_code": 1, "duration_seconds": 2.0,
            "artifacts": {},
            "adapter_output": {"cases": [
                {"name": "test_tc_001_case", "outcome": "passed",
                 "message": "", "details": "", "time_seconds": 0.25},
                {"name": "test_tc_005_case", "outcome": "failed",
                 "message": f"assert 4 == 5 token={CANARY}",
                 "details": f"Traceback\nassert 4 == 5 token={CANARY}",
                 "time_seconds": 1.5},
                {"name": "test_tc_006_case", "outcome": "skipped",
                 "message": "needs network", "details": "",
                 "time_seconds": 0.0},
                {"name": "test_tc_007_case", "outcome": "error",
                 "message": "fixture exploded", "details": "Traceback",
                 "time_seconds": 0.1},
            ]},
        }],
    }]
    summary = {
        "run_id": "run_g4_001", "project_id": "proj_g4",
        "project_name": "g4-fixture", "status": "completed",
        "verdict": "Failures found", "quality_disposition": "Rejected",
        "started_at": "2026-12-31T10:00:00Z",
        "completed_at": "2026-12-31T10:00:03Z",
        "plan_revision": 1, "content_hash": "a" * 64,
        "binding_id": "bind_g4", "scope_types": ["api", "unit"],
        "source_hash_before": "b" * 64, "source_hash_after": "b" * 64,
        "source_unchanged": True,
        "unmeasured": {"coverage": "not measured",
                       "mutation_score": "not measured"},
        "checks": checks,
        "case_results": summarize_case_results(payload, checks),
    }
    project = {
        "id": "proj_g4", "name": "g4-fixture",
        "source_path": "/fixtures/g4",
        "profile": {"detected_type": "python", "language": "python"},
        "scope": {"types": ["api", "unit"]},
    }
    return bundle, summary, project


def test_test_cases_section_every_case_once(tmp_path: Path) -> None:
    _, summary, project = _fixture()
    report = ReportComposer(tmp_path).build_report(
        summary, project, extra_canaries=(CANARY,))
    Draft202012Validator(REPORT_JSON_SCHEMA).validate(report)

    section = report["test_cases"]
    assert set(section) == {
        "counts", "detail_source", "detail_note", "groups", "cases",
        "rejected_case_ids",
    }
    assert section["counts"] == {
        "passed": 1, "failed": 1, "error": 1, "skipped": 1, "manual": 1,
        "pending": 1, "not_executed": 1, "not_selected": 0, "total": 7,
    }
    assert section["detail_source"] == "plan_snapshot"
    assert section["detail_note"] is None
    rows = section["cases"]
    ids = [r["case_id"] for r in rows]
    assert len(ids) == len(set(ids)) == 7
    # Grouped by use case, sorted by case id within the group.
    assert section["groups"] == [
        {"use_case_id": "UC-001", "case_ids": ["TC-006", "TC-007"]},
        {"use_case_id": "UC-002",
         "case_ids": ["TC-001", "TC-002", "TC-003", "TC-004", "TC-005"]},
    ]
    by_id = {r["case_id"]: r for r in rows}
    verdicts = {cid: r["verdict"] for cid, r in by_id.items()}
    assert verdicts == {
        "TC-001": "passed", "TC-002": "manual", "TC-003": "pending",
        "TC-004": "not_executed", "TC-005": "failed",
        "TC-006": "skipped", "TC-007": "error",
    }
    # Weak/inferred vs user-confirmed flags.
    assert by_id["TC-001"]["weak_assertions"] is True
    assert "weak assertions" in by_id["TC-001"]["weak_reason"]
    assert by_id["TC-001"]["expected_source"] == "inferred"
    assert by_id["TC-005"]["weak_assertions"] is False
    assert by_id["TC-005"]["expected_confirmed"] is True
    # Expected vs actual, duration, evidence, defect link placeholder.
    assert by_id["TC-005"]["expected_result"] == "result == 5"
    assert by_id["TC-005"]["actual"].startswith("assert 4 == 5")
    assert by_id["TC-005"]["duration_seconds"] == 1.5
    assert by_id["TC-001"]["actual"].startswith("assertions passed (node ")
    assert by_id["TC-001"]["evidence"][0]["citation"] == "backend/app.py:3"
    assert all(r["defect_id"] is None for r in rows)
    # Reasons for manual/pending/not_executed/skipped; declined flag.
    assert "manual checklist" in by_id["TC-002"]["reason"]
    assert by_id["TC-003"]["declined"] is True
    assert "codegen declined" in by_id["TC-003"]["reason"]
    assert "not executed" in by_id["TC-004"]["reason"]
    assert by_id["TC-006"]["reason"] == "needs network"
    # Redaction: canary nowhere in the JSON report.
    assert CANARY not in json.dumps(report)
    assert by_id["TC-005"]["concrete_inputs"]["body"]["password"] == (
        "[REDACTED]")
    # Limitation names the not-run cases.
    assert any("manual, " in item and "not selected" in item
               for item in report["limitations"])


def test_markdown_table_and_detail_blocks(tmp_path: Path) -> None:
    _, summary, project = _fixture()
    composer = ReportComposer(tmp_path)
    report = composer.build_report(summary, project,
                                   extra_canaries=(CANARY,))
    md = composer.render_markdown(report)
    assert "## Test Cases" in md
    assert "passed=1" in md and "total=7" in md
    table_rows = [line for line in md.splitlines()
                  if line.startswith("| `TC-")]
    assert len(table_rows) == 7
    assert len({line.split("`")[1] for line in table_rows}) == 7
    assert "weak assertions" in md
    assert "expected user-confirmed" in md
    assert "codegen declined" in md
    # Passed compact; others expanded with expected vs actual + reason.
    assert "**`TC-001` passed**" in md
    for case_id in ("TC-002", "TC-003", "TC-004", "TC-005", "TC-006",
                    "TC-007"):
        assert f"#### `{case_id}`" in md
    assert "**Expected (spec, user-confirmed):** result == 5" in md
    assert "**Actual:** assert 4 == 5" in md
    assert "codegen declined: no concretizable inputs" in md
    assert "manual checklist (never automated)" in md
    assert "generated test not executed in this run" in md
    assert "```text" in md  # failure detail fence
    assert CANARY not in md


def test_deterministic_rerender(tmp_path: Path) -> None:
    _, summary, project = _fixture()
    composer = ReportComposer(tmp_path)
    first = composer.build_report(copy.deepcopy(summary), project)
    second = composer.build_report(copy.deepcopy(summary), project)
    assert json.dumps(first, sort_keys=True) == json.dumps(
        second, sort_keys=True)
    assert composer.render_markdown(first).encode() == (
        composer.render_markdown(second).encode())
    assert composer.render_markdown(first) == composer.render_markdown(first)


def test_no_case_results_no_section(tmp_path: Path) -> None:
    _, summary, project = _fixture()
    summary = {k: v for k, v in summary.items() if k != "case_results"}
    composer = ReportComposer(tmp_path)
    report = composer.build_report(summary, project)
    assert "test_cases" not in report
    assert "## Test Cases" not in composer.render_markdown(report)


def test_old_run_fallback_labelling(tmp_path: Path) -> None:
    bundle, summary, project = _fixture()
    # Pre-G4 stored results: thin entries, no snapshot.
    summary["case_results"] = {
        "results": {
            "TC-001": {"status": "passed",
                       "node_id": "backend/tests/generated/"
                                  "test_asta_api.py::test_tc_001_case",
                       "check_id": "pytest_unit", "message": ""},
            "TC-002": {"status": "manual", "node_id": None},
        },
        "counts": {"passed": 1, "manual": 1},
        "node_to_case": {},
    }
    composer = ReportComposer(tmp_path)
    # No live bundle yet: detail unavailable, labelled, not invented.
    report = composer.build_report(copy.deepcopy(summary), project)
    section = report["test_cases"]
    assert section["detail_source"] == "unavailable"
    assert "predates G4 snapshot" in section["detail_note"]
    row = section["cases"][0]
    assert row["expected_result"] is None
    assert row["actual"].startswith("assertions passed (node ")
    assert row["attempt"] is None

    # With a live bundle: detail filled + old-plan label everywhere.
    save_cases(tmp_path, "proj_g4", bundle)
    report = composer.build_report(copy.deepcopy(summary), project)
    section = report["test_cases"]
    assert section["detail_source"] == "current_bundle_fallback"
    assert section["detail_note"] == (
        "case detail from current bundle (plan predates G4 snapshot)")
    row = {r["case_id"]: r for r in section["cases"]}["TC-001"]
    assert row["detail_source"] == "current_bundle_fallback"
    assert row["expected_result"] == "Correct result for positive inputs"
    assert row["weak_assertions"] is True
    md = composer.render_markdown(report)
    assert "plan predates G4 snapshot" in md
    assert any("plan predates G4 snapshot" in item
               for item in report["limitations"])
