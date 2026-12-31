"""M5b step 3: score plumbing, evaluator gate, reporting, survivor cases."""

from __future__ import annotations

from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from asta.cases.models import Selection, TestCase, TestCaseBundle
from asta.cases.storage import load_cases, save_cases
from asta.context_extractor import SymbolSignature
from asta.defects.storage import load_defects
from asta.evaluator import (
    AttemptStatus,
    CheckEvaluation,
    DeterministicEvaluator,
    ExpectationSource,
)
from asta.mutation.models import MutantRecord, MutationResult, aggregate_results
from asta.mutation.service import suggest_cases_for_survivors
from asta.reporting import REPORT_JSON_SCHEMA, ReportComposer
from asta.understand.models import (
    CodeIndex,
    Evidence,
    IndexedFile,
    UseCase,
    UseCaseBundle,
)
from asta.understand.storage import save_index, save_use_cases


def _mutant(status: str, idx: int, *, file: str = "src/calc.py") -> MutantRecord:
    return MutantRecord(
        id=f"calc.x_add__mutmut_{idx}",
        tool="mutmut",
        file=file,
        line=idx + 1,
        operator="arithmetic",
        original="return a + b",
        mutated="return a - b",
        diff="- return a + b\n+ return a - b",
        status=status,  # type: ignore[arg-type]
    )


def _result(*, killed: int = 3, survived: int = 1) -> MutationResult:
    mutants = [_mutant("killed", i + 1) for i in range(killed)]
    mutants += [_mutant("survived", killed + i + 1) for i in range(survived)]
    mutants += [
        _mutant("timeout", 90),
        _mutant("no_coverage", 91),
        _mutant("error", 92),
    ]
    result = MutationResult(
        run_id="run_mutation_1",
        project_id="proj_1",
        capability_id="mutmut_mutation",
        tool="mutmut",
        tool_version="3.10.0",
        mutants=mutants,
        verified_live=True,
        verification_label="sandbox copy run (mutmut pinned in worker image)",
    )
    if survived:
        result.suggested_case_ids = ["TC-002"]
        result.survivors[0].suggested_case_id = "TC-002"
    return result


def _passed_check() -> CheckEvaluation:
    return CheckEvaluation(
        check_id="chk1",
        check_key="unit",
        capability_id="pytest_unit",
        status=AttemptStatus.PASSED,
        attempt_statuses=(AttemptStatus.PASSED,),
        expectation_source=ExpectationSource.EXISTING_TEST,
        reason="ok",
        evidence_verified=True,
    )


def _evaluate(mutation, threshold: float):
    return DeterministicEvaluator().evaluate_run(
        [_passed_check()],
        ["unit"],
        quality_gates={"mutation_threshold": threshold},
        mutation=mutation,
    )


def test_gate_passes_when_measured_above_threshold() -> None:
    aggregate = aggregate_results([_result(killed=3, survived=1)])
    result = _evaluate(aggregate, 70.0)
    assert result.mutation is not None
    assert result.mutation["mutation_score"] == pytest.approx(0.75)
    assert "mutation_score" not in result.unmeasured
    assert result.quality_gates is not None
    assert result.quality_gates["passed"] is True
    detail = result.quality_gates["details"][-1]
    assert detail["gate"] == "mutation"
    assert detail["actual"] == pytest.approx(75.0)
    assert detail["status"] == "passed"


def test_gate_fails_only_when_measured_below_threshold() -> None:
    aggregate = aggregate_results([_result(killed=1, survived=3)])
    result = _evaluate(aggregate, 80.0)
    assert result.quality_disposition.value == "Rejected"
    assert result.quality_gates is not None
    assert result.quality_gates["passed"] is False
    assert result.quality_gates["exit_code"] == 1
    detail = result.quality_gates["details"][-1]
    assert detail["actual"] == pytest.approx(25.0)
    assert detail["status"] == "failed"


@pytest.mark.parametrize(
    "mutation",
    [None, {"mutation_score": 0.99}, {"results": [{"bogus": True}]}],
)
def test_gate_skipped_when_not_measured_or_bare_score(mutation) -> None:
    result = _evaluate(mutation, 80.0)
    assert result.mutation is None
    assert result.unmeasured["mutation_score"] == "not measured"
    assert result.quality_gates is not None
    assert result.quality_gates["passed"] is True
    assert result.quality_gates["exit_code"] == 0
    detail = result.quality_gates["details"][-1]
    assert detail["status"] == "not measured"
    assert detail["skipped"] is True


def test_zero_threshold_passes_measured_and_unmeasured() -> None:
    measured = _evaluate(aggregate_results([_result()]), 0.0)
    unmeasured = _evaluate(None, 0.0)
    for result in (measured, unmeasured):
        assert result.quality_gates is not None
        assert result.quality_gates["passed"] is True
        assert result.quality_gates["details"][-1]["status"] == "passed"
    assert measured.quality_gates["details"][-1]["actual"] == pytest.approx(75.0)
    assert unmeasured.quality_gates["details"][-1]["actual"] is None


def _seed_g1(tmp_path: Path) -> None:
    save_index(
        tmp_path,
        "proj_1",
        CodeIndex(
            project_id="proj_1",
            files=[
                IndexedFile(
                    path="src/calc.py",
                    language="python",
                    symbols=[
                        SymbolSignature(
                            name="add",
                            kind="function",
                            signature="def add(a, b)",
                            line_start=1,
                            line_end=10,
                        )
                    ],
                ),
                IndexedFile(
                    path="src/service.py",
                    language="python",
                    internal_imports=["src/calc.py"],
                    calls=["add"],
                ),
            ],
        ),
    )
    save_use_cases(
        tmp_path,
        "proj_1",
        UseCaseBundle(
            project_id="proj_1",
            use_cases=[
                UseCase(
                    id="UC-001",
                    title="Add numbers",
                    goal="Return the sum",
                    status="approved",
                    evidence=[Evidence(file="src/calc.py", symbol="add")],
                    project_id="proj_1",
                )
            ],
        ),
    )
    save_cases(
        tmp_path,
        "proj_1",
        TestCaseBundle(
            project_id="proj_1",
            selection=Selection(types=["unit"], techniques=["equivalence"]),
            cases=[
                TestCase(
                    id="TC-001",
                    use_case_id="UC-001",
                    title="Adds positives",
                    type="unit",
                    level="unit",
                    technique="equivalence",
                    expected_result="5",
                    expected_source="evidence",
                    evidence=[Evidence(file="src/calc.py", symbol="add")],
                    status="approved",
                    project_id="proj_1",
                )
            ],
        ),
    )


def test_survivor_maps_to_use_case_and_suggests_proposed_case(
    tmp_path: Path,
) -> None:
    _seed_g1(tmp_path)
    result = _result(killed=1, survived=1)
    result.suggested_case_ids = []
    result.survivors[0].suggested_case_id = None

    suggested = suggest_cases_for_survivors(tmp_path, "proj_1", [result])

    survivor = result.survivors[0]
    assert survivor.mapped_use_case_ids == ["UC-001"]
    assert survivor.mapped_case_ids == ["TC-001"]
    assert suggested == ["TC-002"]
    assert survivor.suggested_case_id == "TC-002"
    assert result.suggested_case_ids == ["TC-002"]

    bundle = load_cases(tmp_path, "proj_1")
    assert bundle is not None
    assert [case.id for case in bundle.cases] == ["TC-001", "TC-002"]
    assert bundle.cases[0].status == "approved"
    suggested_case = bundle.cases[1]
    assert suggested_case.status == "proposed"
    assert suggested_case.technique == "mutation"
    assert suggested_case.use_case_id == "UC-001"
    assert suggested_case.expected_source == "inferred"
    assert suggested_case.expected_confirmed is False
    assert "return a + b" in suggested_case.title
    assert "return a - b" in (suggested_case.evidence[0].note or "")
    assert load_defects(tmp_path, "proj_1") is None

    # Rerun dedupes and relinks the same proposed case.
    rerun = _result(killed=1, survived=1)
    rerun.suggested_case_ids = []
    rerun.survivors[0].suggested_case_id = None
    assert suggest_cases_for_survivors(tmp_path, "proj_1", [rerun]) == ["TC-002"]
    bundle = load_cases(tmp_path, "proj_1")
    assert bundle is not None and len(bundle.cases) == 2
    assert load_defects(tmp_path, "proj_1") is None


def test_unmapped_survivor_is_not_dropped(tmp_path: Path) -> None:
    result = MutationResult(
        tool="mutmut",
        mutants=[_mutant("killed", 1), _mutant("survived", 2)],
    )
    suggested = suggest_cases_for_survivors(tmp_path, "proj_1", [result])
    assert suggested == ["TC-001"]
    bundle = load_cases(tmp_path, "proj_1")
    assert bundle is not None
    case = bundle.cases[0]
    assert case.use_case_id == "UC-UNMAPPED"
    assert case.status == "proposed"
    assert case.confidence == "low"
    assert "No approved use case mapped" in case.preconditions[0]
    assert load_defects(tmp_path, "proj_1") is None


def _summary(mutation=None) -> dict:
    summary = {
        "run_id": "run_mutation_1",
        "project_id": "proj_1",
        "project_name": "calc",
        "status": "completed",
        "verdict": "Passed in tested scope",
        "quality_disposition": "Accepted",
        "started_at": "2026-12-31T10:00:00Z",
        "completed_at": "2026-12-31T10:01:00Z",
        "plan_revision": 1,
        "content_hash": "a" * 64,
        "binding_id": "bind_1",
        "scope_types": ["unit"],
        "source_hash_before": "b" * 64,
        "source_hash_after": "b" * 64,
        "source_unchanged": True,
        "unmeasured": {
            "coverage": "not measured",
            "mutation_score": "not measured",
        },
        "checks": [
            {
                "check_id": "check_mutation",
                "check_key": "mutmut_mutation",
                "capability_id": "mutmut_mutation",
                "test_type": "unit",
                "status": "Passed",
                "reason": "Mutation score 75.0%",
                "attempts": [
                    {
                        "attempt_id": "attempt_1",
                        "attempt_number": 1,
                        "status": "Passed",
                        "exit_code": 0,
                        "duration_seconds": 1.0,
                        "artifacts": {},
                    }
                ],
            }
        ],
    }
    if mutation is not None:
        summary["mutation"] = mutation
    return summary


def _project() -> dict:
    return {
        "id": "proj_1",
        "name": "calc",
        "source_path": "/fixtures/calc",
        "profile": {
            "detected_type": "python",
            "language": "python",
            "frameworks": ["pytest"],
        },
        "scope": {"types": ["unit"]},
    }


def test_reporting_json_markdown_html_mutation_section(tmp_path: Path) -> None:
    aggregate = aggregate_results([_result()])
    report = ReportComposer(tmp_path).build_report(_summary(aggregate), _project())
    Draft202012Validator(REPORT_JSON_SCHEMA).validate(report)
    assert report["mutation"]["mutation_score"] == pytest.approx(0.75)
    assert report["mutation"]["counts"]["timeout"] == 1
    assert "mutation_score" not in report["unmeasured_metrics"]
    assert report["mutation"]["suggested_case_ids"] == ["TC-002"]

    markdown = ReportComposer.render_markdown(report)
    assert "Mutation score: 75.0%" in markdown
    assert "## Mutation" in markdown
    assert "| src/calc.py | 3 | 1 | 1 | 1 | 1 | 75.0% |" in markdown
    assert "calc.x_add__mutmut_4" in markdown
    assert "return a - b" in markdown
    assert "TC-002" in markdown

    html_report = ReportComposer.render_html(report)
    assert "Mutation score" in html_report
    assert "75.0%" in html_report
    assert "src/calc.py" in html_report
    assert "calc.x_add__mutmut_4" in html_report
    assert "TC-002" in html_report


@pytest.mark.parametrize(
    "mutation",
    [None, {"mutation_score": 0.99}, {"results": []}],
)
def test_reporting_absent_or_invalid_mutation_not_measured(
    tmp_path: Path, mutation
) -> None:
    report = ReportComposer(tmp_path).build_report(
        _summary(mutation), _project()
    )
    Draft202012Validator(REPORT_JSON_SCHEMA).validate(report)
    assert "mutation" not in report
    assert report["unmeasured_metrics"]["mutation_score"] == "not measured"
    assert "Mutation score: not measured" in ReportComposer.render_markdown(report)
    assert "Mutation score: not measured" in ReportComposer.render_html(report)
    if mutation is not None:
        assert any(
            "mutation" in issue.lower() for issue in report["integrity_issues"]
        )
