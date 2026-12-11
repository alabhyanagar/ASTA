"""ASTA-210: coverage measurement, quality gates, reporting honesty, diff deltas."""

from __future__ import annotations

import pytest

from asta.coverage import (
    CoverageReport,
    normalize_coverage_dict,
    parse_go_coverprofile,
    parse_jest_coverage_summary,
    parse_pytest_cov_json,
)
from asta.evaluator import (
    AttemptStatus,
    CheckEvaluation,
    DeterministicEvaluator,
    ExpectationSource,
)
from asta.persistence import PersistenceManager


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


PYTEST_COV_JSON = {
    "totals": {
        "covered_lines": 80,
        "num_statements": 100,
        "percent_covered": 80.0,
        "covered_branches": 18,
        "num_branches": 20,
        "percent_covered_branches": 90.0,
    },
    "files": {
        "pkg/a.py": {
            "executed_lines": [1, 2, 3, 4],
            "missing_lines": [5],
            "summary": {"covered_lines": 4, "num_statements": 5, "percent_covered": 80.0},
        },
        "pkg/b.py": {
            "executed_lines": [1],
            "missing_lines": [],
            "summary": {"covered_lines": 1, "num_statements": 1, "percent_covered": 100.0},
        },
    },
}

JEST_SUMMARY = {
    "total": {
        "lines": {"pct": 75.0, "covered": 75, "total": 100},
        "branches": {"pct": 60.0, "covered": 12, "total": 20},
    },
    "src/a.ts": {
        "lines": {"pct": 50.0, "covered": 5, "total": 10},
        "branches": {"pct": 0.0, "covered": 0, "total": 4},
    },
}

GO_PROFILE = """mode: set
example.com/proj/pkg/a.go:3.10,5.2 2 1
example.com/proj/pkg/a.go:7.2,9.2 1 0
example.com/proj/pkg/b.go:3.10,4.2 3 2
"""


class TestCoverageParsers:
    def test_parse_pytest_cov_json(self) -> None:
        report = parse_pytest_cov_json(PYTEST_COV_JSON)
        assert report.tool == "pytest-cov"
        assert report.line_rate == pytest.approx(0.80)
        assert report.branch_rate == pytest.approx(0.90)
        assert report.line_percent == pytest.approx(80.0)
        by_path = {f.path: f for f in report.per_file}
        assert by_path["pkg/a.py"].line_rate == pytest.approx(0.80)
        assert by_path["pkg/a.py"].covered_lines == 4
        assert by_path["pkg/a.py"].total_lines == 5

    def test_parse_pytest_cov_json_never_invents_branch(self) -> None:
        data = {"totals": {"percent_covered": 50.0}, "files": {}}
        report = parse_pytest_cov_json(data)
        assert report.line_rate == pytest.approx(0.50)
        assert report.branch_rate is None

    def test_parse_jest_summary(self) -> None:
        report = parse_jest_coverage_summary(JEST_SUMMARY)
        assert report.tool == "jest"
        assert report.line_rate == pytest.approx(0.75)
        assert report.branch_rate == pytest.approx(0.60)
        by_path = {f.path: f for f in report.per_file}
        assert by_path["src/a.ts"].covered_lines == 5
        assert by_path["src/a.ts"].branch_rate == pytest.approx(0.0)

    def test_parse_go_coverprofile(self) -> None:
        report = parse_go_coverprofile(GO_PROFILE)
        assert report.tool == "go cover"
        # 3 covered statements of 6 total weighted by stmt count
        assert report.line_rate == pytest.approx(5 / 6)
        assert report.branch_rate is None
        by_path = {f.path: f for f in report.per_file}
        assert by_path["example.com/proj/pkg/b.go"].line_rate == pytest.approx(1.0)

    def test_parsers_reject_garbage(self) -> None:
        with pytest.raises(ValueError):
            parse_pytest_cov_json({"nope": 1})
        with pytest.raises(ValueError):
            parse_go_coverprofile("not a profile\n")
        with pytest.raises(ValueError):
            parse_jest_coverage_summary({"total": {}})

    def test_normalize_rejects_out_of_range(self) -> None:
        assert normalize_coverage_dict({"line_rate": 1.5, "tool": "x"}) is None
        assert normalize_coverage_dict({"line_rate": 0.5}) is None  # no tool
        assert normalize_coverage_dict("not measured") is None
        ok = normalize_coverage_dict({"line_rate": 0.5, "tool": "pytest-cov"})
        assert ok is not None and ok["line_rate"] == 0.5


class TestEvaluatorGates:
    def test_measured_coverage_removes_unmeasured(self) -> None:
        ev = DeterministicEvaluator()
        cov = CoverageReport(line_rate=0.9, branch_rate=None, per_file=(), tool="pytest-cov")
        result = ev.evaluate_run([_passed_check()], ["unit"], coverage=cov)
        assert "coverage" not in result.unmeasured
        assert result.unmeasured["mutation_score"] == "not measured"
        assert result.to_dict()["coverage"]["line_rate"] == pytest.approx(0.9)

    def test_unmeasured_stays_not_measured(self) -> None:
        ev = DeterministicEvaluator()
        result = ev.evaluate_run([_passed_check()], ["unit"])
        assert result.unmeasured["coverage"] == "not measured"
        assert "coverage" not in result.to_dict()

    def test_gate_breach_rejects_by_default(self) -> None:
        ev = DeterministicEvaluator()
        cov = CoverageReport(line_rate=0.5, branch_rate=None, per_file=(), tool="pytest-cov")
        result = ev.evaluate_run(
            [_passed_check()], ["unit"], coverage=cov,
            quality_gates={"coverage_threshold": 80.0},
        )
        assert result.quality_disposition.value == "Rejected"
        assert result.quality_gates is not None
        assert result.quality_gates["passed"] is False
        assert result.quality_gates["exit_code"] == 1

    def test_gate_breach_overridable(self) -> None:
        ev = DeterministicEvaluator()
        cov = CoverageReport(line_rate=0.5, branch_rate=None, per_file=(), tool="pytest-cov")
        result = ev.evaluate_run(
            [_passed_check()], ["unit"], coverage=cov,
            quality_gates={"coverage_threshold": 80.0, "fail_on_gate_breach": False},
        )
        assert result.quality_gates["passed"] is False
        assert result.quality_disposition.value != "Rejected"

    def test_gate_pass_keeps_accepted(self) -> None:
        ev = DeterministicEvaluator()
        cov = CoverageReport(line_rate=0.95, branch_rate=0.9, per_file=(), tool="pytest-cov")
        result = ev.evaluate_run(
            [_passed_check()], ["unit"], coverage=cov,
            quality_gates={"coverage_threshold": 80.0, "branch_coverage_threshold": 80.0},
        )
        assert result.quality_gates["passed"] is True
        assert result.quality_disposition.value == "Accepted"

    def test_evaluate_quality_gates_uses_run_coverage(self) -> None:
        ev = DeterministicEvaluator()
        cov = CoverageReport(line_rate=0.42, branch_rate=None, per_file=(), tool="go cover")
        run_eval = ev.evaluate_run([_passed_check()], ["unit"], coverage=cov)
        gates = ev.evaluate_quality_gates(run_eval, coverage_threshold=50.0)
        assert gates["passed"] is False
        detail = gates["details"][0]
        assert detail["actual"] == pytest.approx(42.0)


class TestCoverageMergeUnion:
    """Final-review I2: merged headline must be a union, not an average."""

    def test_union_not_average(self) -> None:
        from asta.coverage import PerFileCoverage, merge_coverage_reports

        r1 = CoverageReport(
            line_rate=0.5, branch_rate=0.4,
            per_file=(PerFileCoverage("a.py", 0.5, 0.4, 5, 10),), tool="pytest-cov",
        )
        r2 = CoverageReport(
            line_rate=0.8, branch_rate=0.9,
            per_file=(PerFileCoverage("a.py", 0.8, 0.9, 8, 10),), tool="pytest-cov",
        )
        merged = merge_coverage_reports([r1, r2])
        assert merged is not None
        assert merged.line_rate == pytest.approx(0.8)  # union max, not 0.65 average
        assert merged.branch_rate == pytest.approx(0.4)  # conservative min, not average

    def test_mutation_gate_not_measured_fails_closed(self) -> None:
        ev = DeterministicEvaluator()
        cov = CoverageReport(line_rate=0.95, branch_rate=None, per_file=(), tool="pytest-cov")
        result = ev.evaluate_run(
            [_passed_check()], ["unit"], coverage=cov,
            quality_gates={"mutation_threshold": 80.0},
        )
        assert result.quality_gates is not None
        assert result.quality_gates["passed"] is False  # never silently pass
        assert result.quality_disposition.value == "Rejected"


class TestQualityGateConfigSchema:
    def test_quality_gates_block_validates(self, tmp_path) -> None:
        from asta.schema import load_toml

        cfg = tmp_path / "asta.toml"
        cfg.write_text(
            'schema_version = 1\n'
            '[project]\nname = "x"\nsource = "."\n'
            '[scope]\ntypes = ["unit"]\nrisk_approval = "low"\n'
            '[execution]\ntimeout_seconds = 60\nmax_workers = 1\n'
            '[quality_gates]\ncoverage_threshold = 80.0\nfail_on_gate_breach = false\n',
            encoding="utf-8",
        )
        config, errors = load_toml(cfg)
        assert errors == []
        assert config["quality_gates"]["coverage_threshold"] == 80.0

    def test_quality_gates_out_of_range_rejected(self, tmp_path) -> None:
        from asta.schema import load_toml

        cfg = tmp_path / "asta.toml"
        cfg.write_text(
            'schema_version = 1\n'
            '[project]\nname = "x"\nsource = "."\n'
            '[scope]\ntypes = ["unit"]\nrisk_approval = "low"\n'
            '[execution]\ntimeout_seconds = 60\nmax_workers = 1\n'
            '[quality_gates]\ncoverage_threshold = 180.0\n',
            encoding="utf-8",
        )
        _, errors = load_toml(cfg)
        assert errors


class TestCoveragePersistence:
    def test_coverage_metrics_roundtrip(self, tmp_path) -> None:
        manager = PersistenceManager(tmp_path)
        cov = CoverageReport(
            line_rate=0.8, branch_rate=0.9,
            per_file=(), tool="pytest-cov",
        ).to_dict()
        row_id = manager.store_coverage_metrics("run-1", cov)
        assert row_id
        fetched = manager.get_coverage_metrics("run-1")
        assert fetched is not None
        assert fetched["line_rate"] == pytest.approx(0.8)
        assert fetched["branch_rate"] == pytest.approx(0.9)
        assert fetched["tool"] == "pytest-cov"
        assert manager.get_coverage_metrics("run-unknown") is None


def _summary_with_coverage(coverage: dict | None) -> tuple[dict, dict]:
    from tests.test_reporting_m1c import _summary

    summary = _summary()
    if coverage is not None:
        summary["coverage"] = coverage
    project = {"name": "demo", "source_path": "/tmp/demo"}
    return summary, project


class TestReportingCoverage:
    def test_measured_coverage_in_report(self, tmp_path) -> None:
        from asta.reporting import ReportComposer

        coverage = CoverageReport(
            line_rate=0.85, branch_rate=0.7, per_file=(), tool="pytest-cov"
        ).to_dict()
        summary, project = _summary_with_coverage(coverage)
        composer = ReportComposer(tmp_path)
        report = composer.build_report(summary, project)
        assert report["coverage"]["line_rate"] == pytest.approx(0.85)
        assert "coverage" not in report["unmeasured_metrics"]
        assert report["unmeasured_metrics"]["mutation_score"] == "not measured"
        markdown = composer.render_markdown(report)
        assert "85.0%" in markdown

    def test_unmeasured_coverage_honesty(self, tmp_path) -> None:
        from asta.reporting import ReportComposer

        summary, project = _summary_with_coverage(None)
        composer = ReportComposer(tmp_path)
        report = composer.build_report(summary, project)
        assert "coverage" not in report
        assert report["unmeasured_metrics"]["coverage"] == "not measured"
        markdown = composer.render_markdown(report)
        assert "Coverage: not measured" in markdown

    def test_invalid_stored_coverage_not_reported(self, tmp_path) -> None:
        from asta.reporting import ReportComposer

        summary, project = _summary_with_coverage({"line_rate": 7.5, "tool": "bogus"})
        composer = ReportComposer(tmp_path)
        report = composer.build_report(summary, project)
        assert "coverage" not in report
        assert report["unmeasured_metrics"]["coverage"] == "not measured"
        assert any("coverage" in issue.lower() for issue in report["integrity_issues"])


class TestDiffCoverage:
    def test_coverage_delta(self) -> None:
        from asta.commands.diff import _diff_runs

        run_a = {"run_id": "a", "checks": [], "coverage": {"line_rate": 0.80, "tool": "pytest-cov"}}
        run_b = {"run_id": "b", "checks": [], "coverage": {"line_rate": 0.85, "tool": "pytest-cov"}}
        result = _diff_runs(run_a, run_b)
        delta = result["coverage_delta"]
        assert delta["run_a_line_rate"] == pytest.approx(0.80)
        assert delta["run_b_line_rate"] == pytest.approx(0.85)
        assert delta["delta"] == pytest.approx(0.05)

    def test_coverage_delta_not_measured(self) -> None:
        from asta.commands.diff import _diff_runs

        result = _diff_runs({"run_id": "a", "checks": []}, {"run_id": "b", "checks": []})
        assert result["coverage_delta"]["delta"] is None
        assert result["coverage_delta"]["status"] == "not measured"
