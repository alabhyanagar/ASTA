"""G4 step 1: rich case snapshot in plan payload + richer case results."""

from __future__ import annotations

import json

from asta.adapters.pytest_adapter import parse_junit_xml
from asta.cases.models import CaseStep, TestCase, TestCaseBundle
from asta.cases.plan import (
    FAILURE_DETAIL_MAX_CHARS,
    OLD_PLAN_DETAIL_NOTE,
    WEAK_ASSERTIONS_REASON,
    case_plan_payload,
    summarize_case_results,
)
from asta.codegen.models import CodegenBundle, DeclinedCase, GeneratedTest
from asta.planner import PlanProvenance, compute_plan_content_hash
from asta.understand.models import Evidence


def _case(**overrides) -> TestCase:  # type: ignore[no-untyped-def]
    base = {
        "id": "TC-001", "use_case_id": "UC-002",
        "title": "Perform Calculation: positive values",
        "type": "api", "level": "integration", "technique": "equivalence",
        "preconditions": ["service is running"],
        "steps": [CaseStep(action="POST /calc", input="a=2, b=3")],
        "expected_result": "Correct result for positive inputs",
        "expected_source": "inferred", "status": "approved",
        "evidence": [Evidence(file="backend/app.py", line_start=3,
                              symbol="calculate")],
    }
    base.update(overrides)
    return TestCase(**base)  # type: ignore[arg-type]


def _generated(case: TestCase, **overrides) -> GeneratedTest:  # type: ignore[no-untyped-def]
    base = {
        "case_id": case.id, "case_signature": case.oracle_fingerprint(),
        "use_case_id": case.use_case_id, "title": case.title,
        "type": case.type,
        "target_file": "backend/tests/generated/test_asta_api.py",
        "test_name": f"test_{case.id.lower().replace('-', '_')}_case",
        "assertion_strength": "weak", "expected_source": "inferred",
        "concrete_inputs": {"method": "POST", "path": "/calc",
                            "body": {"operation": "add", "a": 2.0, "b": 3.0}},
        "status": "applied", "content_hash": "abc123",
    }
    base.update(overrides)
    return GeneratedTest(**base)  # type: ignore[arg-type]


def _bundles():  # type: ignore[no-untyped-def]
    weak = _case()
    manual = _case(id="TC-002", execution="manual", type="exploratory",
                   technique="checklist", title="Explore the UI")
    declined = _case(id="TC-003", title="Declined case")
    not_run = _case(id="TC-004", title="Bound but deselected")
    concrete = _case(
        id="TC-005", title="Confirmed oracle",
        expected_result="result == 5", expected_source="spec",
        expected_confirmed=True,
    )
    bundle = TestCaseBundle(
        cases=[weak, manual, declined, not_run, concrete])
    codegen = CodegenBundle(
        tests=[
            _generated(weak),
            _generated(not_run),
            _generated(concrete, assertion_strength="user_confirmed",
                       expected_source="spec"),
        ],
        declined=[DeclinedCase(case_id="TC-003",
                               reason="no concretizable inputs")],
    )
    return bundle, codegen


def _hash(payload) -> str:  # type: ignore[no-untyped-def]
    prov = PlanProvenance(
        generated_at="2026-12-31T00:00:00Z", scope_types=["api", "unit"],
        test_cases=payload,
    )
    return compute_plan_content_hash([], prov)


def test_payload_snapshot_completeness_and_hash_binding() -> None:
    bundle, codegen = _bundles()
    payload = case_plan_payload(bundle, codegen)
    snap = {c["id"]: c for c in payload["cases"]}
    tc1 = snap["TC-001"]
    assert tc1["preconditions"] == ["service is running"]
    assert tc1["steps"] == [{"action": "POST /calc", "input": "a=2, b=3"}]
    assert tc1["expected_result"] == "Correct result for positive inputs"
    assert tc1["expected_source"] == "inferred"
    assert tc1["expected_confirmed"] is False
    assert tc1["evidence"][0]["citation"] == "backend/app.py:3"
    assert tc1["evidence"][0]["symbol"] == "calculate"
    # Bound generated test: strength + concrete inputs snapshotted.
    assert tc1["assertion_strength"] == "weak"
    assert tc1["concrete_inputs"]["body"] == {
        "operation": "add", "a": 2.0, "b": 3.0}
    assert payload["generated"]["TC-001"]["concrete_inputs"] == (
        tc1["concrete_inputs"])
    # Unbound cases: no invented strength/inputs.
    assert snap["TC-002"]["assertion_strength"] is None
    assert snap["TC-002"]["concrete_inputs"] == {}
    assert snap["TC-003"]["assertion_strength"] is None
    assert snap["TC-005"]["assertion_strength"] == "user_confirmed"
    assert snap["TC-005"]["expected_confirmed"] is True

    # Snapshot is hash-bound: editing expected/steps changes plan hash.
    changed = json.loads(json.dumps(payload))
    changed["cases"][0]["expected_result"] = "something else"
    assert _hash(payload) != _hash(changed)
    changed = json.loads(json.dumps(payload))
    changed["cases"][0]["steps"][0]["input"] = "a=9, b=9"
    assert _hash(payload) != _hash(changed)
    # Snapshot is a copy: later bundle edits do not leak into payload.
    bundle.cases[0].expected_result = "edited after planning"
    bundle.cases[0].steps[0].input = "edited"
    assert payload["cases"][0]["expected_result"] != "edited after planning"
    assert payload["cases"][0]["steps"][0]["input"] == "a=2, b=3"


def _junit_cases(xml: str) -> list[dict]:  # type: ignore[type-arg]
    return [c.to_dict() for c in parse_junit_xml(xml.encode()).cases]


def test_summarize_enrichment_from_fixture_junit() -> None:
    bundle, codegen = _bundles()
    payload = case_plan_payload(bundle, codegen)
    secret = "ASTA_TEST_SECRET_CANARY_g4step1"
    long_details = "Traceback line\n" + ("x" * 5000)
    attempt1 = _junit_cases(
        '<testsuites><testsuite name="pytest" tests="2" failures="2" '
        'errors="0" skipped="0">'
        '<testcase classname="gen" name="test_tc_001_case" time="0.25">'
        '<failure message="assert 4 == 5">details one</failure></testcase>'
        '<testcase classname="gen" name="test_tc_005_case" time="1.5">'
        f'<failure message="assert result == 5, token={secret}">'
        f"{long_details}</failure></testcase>"
        "</testsuite></testsuites>"
    )
    attempt2 = _junit_cases(
        '<testsuites><testsuite name="pytest" tests="1" failures="0" '
        'errors="0" skipped="0">'
        '<testcase classname="gen" name="test_tc_001_case" time="0.5"/>'
        "</testsuite></testsuites>"
    )
    checks = [{
        "capability_id": "pytest_unit",
        "attempts": [
            {"attempt_number": 1,
             "adapter_output": {"cases": attempt1}},
            {"attempt_number": 2,
             "adapter_output": {"cases": attempt2}},
        ],
    }]
    summary = summarize_case_results(payload, checks)
    assert summary is not None
    results = summary["results"]

    # Latest attempt wins; attempt count + duration recorded; weak flag.
    tc1 = results["TC-001"]
    assert tc1["status"] == "passed"
    assert tc1["attempt"] == 2
    assert tc1["attempt_number"] == 2
    assert tc1["duration_seconds"] == 0.5
    assert tc1["actual"] == (
        "assertions passed (node "
        "backend/tests/generated/test_asta_api.py::test_tc_001_case)")
    assert tc1["failure_detail"] is None
    assert tc1["weak_assertions"] is True
    assert tc1["weak_reason"] == WEAK_ASSERTIONS_REASON
    assert tc1["assertion_strength"] == "weak"
    assert tc1["expected_source"] == "inferred"
    assert tc1["expected_confirmed"] is False

    # Failure: actual is the recorded first line, redacted; detail
    # bounded + redacted; confirmed oracle is not weak.
    tc5 = results["TC-005"]
    assert tc5["status"] == "failed"
    assert tc5["attempt"] == 1
    assert tc5["duration_seconds"] == 1.5
    assert secret not in (tc5["actual"] or "")
    assert secret not in tc5["message"]
    assert secret not in (tc5["failure_detail"] or "")
    assert len(tc5["failure_detail"] or "") <= (
        FAILURE_DETAIL_MAX_CHARS + len("...[TRUNCATED]"))
    assert tc5["weak_assertions"] is False
    assert tc5["expected_confirmed"] is True

    # Manual / declined / not_executed keep explicit reasons.
    assert results["TC-002"]["status"] == "manual"
    assert "manual checklist" in results["TC-002"]["reason"]
    assert results["TC-002"]["actual"] is None
    assert results["TC-003"]["status"] == "pending"
    assert results["TC-003"]["declined"] is True
    assert "codegen declined: no concretizable inputs" in (
        results["TC-003"]["reason"])
    assert results["TC-004"]["status"] == "not_executed"
    assert "not executed" in results["TC-004"]["reason"]
    assert summary["counts"] == {
        "passed": 1, "failed": 1, "error": 0, "skipped": 0,
        "manual": 1, "pending": 1, "not_executed": 1, "not_selected": 0,
    }

    # Snapshot + labelling data persisted with the results.
    assert summary["snapshot_rich"] is True
    assert summary["detail_source"] == "plan_snapshot"
    assert summary["detail_note"] is None
    assert summary["case_ids"] == [
        "TC-001", "TC-002", "TC-003", "TC-004", "TC-005"]
    assert summary["cases"][0]["expected_result"] == (
        "Correct result for positive inputs")
    assert summary["declined"] == {"TC-003": "no concretizable inputs"}


def test_summarize_message_bound_and_bad_duration() -> None:
    bundle, codegen = _bundles()
    payload = case_plan_payload(bundle, codegen)
    long_message = "assert " + ("y" * 800)
    checks = [{
        "capability_id": "pytest_unit",
        "attempts": [{"adapter_output": {"cases": [{
            "name": "test_tc_001_case", "outcome": "failed",
            "message": long_message, "details": "line1\nline2",
            "time_seconds": -3,
        }]}}],
    }]
    summary = summarize_case_results(payload, checks)
    assert summary is not None
    entry = summary["results"]["TC-001"]
    # Stored bound raised above the old 500 chars.
    assert len(entry["message"]) > 500
    assert entry["actual"].startswith("assert yyy")
    assert len(entry["actual"]) <= 500 + len("...[TRUNCATED]")
    # Invalid duration is unrecorded, never estimated.
    assert entry["duration_seconds"] is None
    assert entry["attempt_number"] is None


def test_old_plan_fallback_labelling() -> None:
    # Pre-G4 thin payload: no steps/expected in the snapshot.
    payload = {
        "case_ids": ["TC-001", "TC-002"],
        "cases": [
            {"id": "TC-001", "use_case_id": "UC-1", "title": "Old",
             "type": "api", "level": "integration",
             "technique": "equivalence", "execution": "automated",
             "signature": "sig1"},
            {"id": "TC-002", "use_case_id": "UC-1", "title": "Old manual",
             "type": "exploratory", "level": "system",
             "technique": "checklist", "execution": "manual",
             "signature": "sig2"},
        ],
        "manual_case_ids": ["TC-002"],
        "generated": {},
        "declined": {},
    }
    summary = summarize_case_results(payload, [])
    assert summary is not None
    assert summary["snapshot_rich"] is False
    assert summary["detail_source"] == "current_bundle_fallback"
    assert summary["detail_note"] == OLD_PLAN_DETAIL_NOTE
    assert summary["results"]["TC-001"]["status"] == "pending"
    assert summary["results"]["TC-001"]["reason"] == (
        "no generated test bound in this plan")
    assert summary["results"]["TC-002"]["status"] == "manual"
