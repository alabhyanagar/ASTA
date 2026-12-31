"""G4 step 6: regression selection (plan --from-cases --regression)."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner
from jsonschema import Draft202012Validator

from asta.cases.models import TestCaseBundle
from asta.cases.plan import case_plan_payload, summarize_case_results
from asta.cases.regression import select_regression_cases
from asta.cases.storage import save_cases
from asta.cli import cli
from asta.codegen.models import CodegenBundle, GeneratedFile
from asta.codegen.storage import save_codegen
from asta.models import Project
from asta.planner import PlanProvenance, compute_plan_content_hash
from asta.reporting import REPORT_JSON_SCHEMA, ReportComposer
from asta.understand.graph import build_graph
from asta.understand.models import CodeIndex, IndexedFile, SymbolSignature
from asta.understand.storage import save_index
from tests.test_g4_case_snapshot_results import _case, _generated

GEN_FILE = "backend/tests/generated/test_asta_api.py"
GEN_CONTENT = (
    "def test_tc_001_case():\n    assert True\n\n"
    "def test_tc_002_case():\n    assert True\n\n"
    "def test_tc_004_case():\n    assert True\n"
)


def _cases() -> list:  # type: ignore[no-untyped-def]
    from asta.understand.models import Evidence

    return [
        _case(),  # TC-001 evidence backend/app.py calculate
        _case(id="TC-002", title="Other module",
              evidence=[Evidence(file="backend/other.py",
                                 symbol="helper")]),
        _case(id="TC-003", execution="manual", type="exploratory",
              technique="checklist", title="Manual other",
              evidence=[Evidence(file="docs/manual.md")]),
        _case(id="TC-004", title="Previously failed",
              evidence=[Evidence(file="backend/other.py",
                                 symbol="helper")]),
    ]


def _index() -> CodeIndex:
    return CodeIndex(files=[
        IndexedFile(
            path="backend/app.py", language="python",
            symbols=[SymbolSignature(
                name="calculate", kind="function",
                signature="def calculate()", line_start=3, line_end=4)],
        ),
        IndexedFile(
            path="backend/other.py", language="python",
            symbols=[SymbolSignature(
                name="helper", kind="function",
                signature="def helper()", line_start=1, line_end=2)],
            internal_imports=["backend/app.py"],
        ),
        IndexedFile(
            path="tests/test_app.py", language="python", is_test=True,
            test_names=["test_calc"], calls=["calculate"],
            internal_imports=["backend/app.py"],
        ),
    ])


def _payload(regression=None):  # type: ignore[no-untyped-def]
    cases = _cases()
    by_id = {c.id: c for c in cases}
    codegen = CodegenBundle(
        tests=[_generated(by_id[cid])
               for cid in ("TC-001", "TC-002", "TC-004")],
        files=[GeneratedFile(
            path=GEN_FILE, content=GEN_CONTENT,
            hash=hashlib.sha256(GEN_CONTENT.encode()).hexdigest(),
            case_ids=["TC-001", "TC-002", "TC-004"],
        )],
    )
    return case_plan_payload(
        TestCaseBundle(cases=cases), codegen, regression=regression)


def test_select_regression_reasons_and_not_selected() -> None:
    payload = _payload()
    selection = select_regression_cases(
        payload["cases"], payload["generated"],
        changed_since="HEAD~1", resolved_ref="abc123",
        changed_files=["backend/app.py"],
        impacted_files=["tests/test_app.py"],
        graph=build_graph(_index()),
        previously_failed={"TC-004": "run_g4_001"},
        open_defects={"TC-004": ["DEF-001"]},
    )
    assert selection["selected_case_ids"] == ["TC-001", "TC-002", "TC-004"]
    reasons = selection["reasons"]
    assert "changed: backend/app.py" in reasons["TC-001"]
    assert any("covers calculate" in r for r in reasons["TC-001"])
    # TC-002 evidence file imports the changed file (G1 graph).
    assert any("imports changed backend/app.py" in r
               for r in reasons["TC-002"])
    assert "previously failed: run_g4_001" in reasons["TC-004"]
    assert "open defect: DEF-001" in reasons["TC-004"]
    assert selection["not_selected"] == [{
        "case_id": "TC-003",
        "reason": (
            "no evidence impacted by changes since HEAD~1; "
            "not previously failed; no open defect"),
    }]
    assert selection["uncertain"] is False
    assert selection["graph_available"] is True


def test_select_regression_uncertain_fallback_full_set() -> None:
    payload = _payload()
    selection = select_regression_cases(
        payload["cases"], payload["generated"],
        changed_since="HEAD",
        changed_files=["fixtures/data.json"],
        uncertain_files=["fixtures/data.json"],
    )
    assert selection["uncertain"] is True
    assert selection["selected_case_ids"] == [
        "TC-001", "TC-002", "TC-003", "TC-004"]
    assert selection["not_selected"] == []
    assert "uncertain mapping fallback" in selection["fallback_reason"]
    assert "full approved set" in selection["fallback_reason"]
    for case_id in selection["selected_case_ids"]:
        assert any("uncertain mapping fallback" in r
                   for r in selection["reasons"][case_id])
    assert selection["graph_available"] is False


def test_regression_payload_hash_bound_and_report_rows(tmp_path: Path) -> None:
    base = _payload()
    selection = select_regression_cases(
        base["cases"], base["generated"], changed_since="HEAD",
        changed_files=["backend/app.py"],
        previously_failed={"TC-004": "run_g4_001"},
    )
    payload = _payload(regression=selection)
    assert payload["selected_case_ids"] == ["TC-001", "TC-004"]
    assert payload["not_selected_case_ids"] == ["TC-002", "TC-003"]
    assert "no evidence impacted" in payload["not_selected_reasons"]["TC-002"]

    def _hash(payload_dict) -> str:  # type: ignore[no-untyped-def]
        prov = PlanProvenance(
            generated_at="2026-12-31T00:00:00Z",
            scope_types=["api", "unit"], test_cases=payload_dict)
        return compute_plan_content_hash([], prov)

    assert _hash(payload) != _hash(base)
    changed = json.loads(json.dumps(payload))
    changed["regression"]["selected_case_ids"] = ["TC-001"]
    assert _hash(payload) != _hash(changed)

    checks = [{
        "capability_id": "pytest_unit",
        "attempts": [{"adapter_output": {"cases": [
            {"name": "test_tc_001_case", "outcome": "passed",
             "message": ""},
            {"name": "test_tc_004_case", "outcome": "passed",
             "message": ""},
        ]}}],
    }]
    case_results = summarize_case_results(payload, checks)
    assert case_results is not None
    results = case_results["results"]
    assert results["TC-001"]["status"] == "passed"
    assert results["TC-002"]["status"] == "not_selected"
    assert "no evidence impacted" in results["TC-002"]["reason"]
    # Manual case not selected: not_selected wins, reason stated.
    assert results["TC-003"]["status"] == "not_selected"
    assert case_results["counts"]["not_selected"] == 2
    assert case_results["regression"]["changed_since"] == "HEAD"

    summary = {
        "run_id": "run_reg_001", "project_id": "proj_reg",
        "project_name": "reg-fixture", "status": "completed",
        "verdict": "Passed in tested scope",
        "started_at": "2026-12-31T10:00:00Z",
        "completed_at": "2026-12-31T10:00:03Z",
        "plan_revision": 2, "content_hash": "c" * 64,
        "scope_types": ["api", "unit"], "checks": checks,
        "case_results": case_results,
        "unmeasured": {"coverage": "not measured",
                       "mutation_score": "not measured"},
    }
    project = {"id": "proj_reg", "name": "reg-fixture",
               "source_path": "/fixtures/reg",
               "profile": {"detected_type": "python"},
               "scope": {"types": ["api", "unit"]}}
    composer = ReportComposer(tmp_path)
    report = composer.build_report(summary, project)
    Draft202012Validator(REPORT_JSON_SCHEMA).validate(report)
    section = report["test_cases"]
    assert section["counts"]["not_selected"] == 2
    assert section["regression"]["selected_case_ids"] == [
        "TC-001", "TC-004"]
    rows = {r["case_id"]: r for r in section["cases"]}
    assert rows["TC-002"]["verdict"] == "not_selected"
    assert "no evidence impacted" in rows["TC-002"]["reason"]
    assert "changed: backend/app.py" in rows["TC-001"]["selection_reasons"]
    md = composer.render_markdown(report)
    assert "Regression selection" in md
    assert "not_selected=2" in md
    assert "Selected because: changed: backend/app.py" in md
    assert "not_selected" in composer.render_html(report)


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(cwd), *args], check=True,
        capture_output=True, text=True)


def _seeded_git_project(tmp_path: Path, monkeypatch):  # type: ignore[no-untyped-def]
    if shutil.which("git") is None:
        pytest.skip("git not available")
    proj = tmp_path / "proj"
    (proj / "backend").mkdir(parents=True)
    (proj / "tests").mkdir()
    (proj / "backend" / "__init__.py").write_text("", encoding="utf-8")
    (proj / "backend" / "app.py").write_text(
        "def calculate():\n    return 5\n", encoding="utf-8")
    (proj / "backend" / "other.py").write_text(
        "from backend.app import calculate\n\n\n"
        "def helper():\n    return calculate()\n", encoding="utf-8")
    (proj / "tests" / "test_app.py").write_text(
        "from backend.app import calculate\n\n\n"
        "def test_calc():\n    assert calculate() == 5\n",
        encoding="utf-8")
    gen_path = proj / Path(*GEN_FILE.split("/"))
    gen_path.parent.mkdir(parents=True, exist_ok=True)
    gen_path.write_text(GEN_CONTENT, encoding="utf-8")
    (proj / "pyproject.toml").write_text(
        '[project]\nname = "reg-fixture"\nversion = "0.1.0"\n',
        encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    result = runner.invoke(
        cli, ["project", "add", str(proj), "--confirm-ownership"])
    assert result.exit_code == 0, result.output
    project = Project.load(str(proj), tmp_path)
    assert project is not None
    cases = _cases()
    save_cases(tmp_path, project.id,
               TestCaseBundle(project_id=project.id, cases=cases))
    save_index(tmp_path, project.id, _index())
    by_id = {c.id: c for c in cases}
    save_codegen(tmp_path, project.id, CodegenBundle(
        project_id=project.id,
        tests=[_generated(by_id[cid])
               for cid in ("TC-001", "TC-002", "TC-004")],
        files=[GeneratedFile(
            path=GEN_FILE, content=GEN_CONTENT,
            hash=hashlib.sha256(GEN_CONTENT.encode()).hexdigest(),
            case_ids=["TC-001", "TC-002", "TC-004"],
        )],
        applied_branch="asta/generated-tests-test",
    ))
    # Latest run: TC-004 failed (previously-failed + open defect).
    payload = _payload()
    checks = [{
        "capability_id": "pytest_unit", "check_key": "pytest_unit",
        "status": "Failed", "reason": "1 failed",
        "attempts": [{"attempt_number": 1, "adapter_output": {"cases": [
            {"name": "test_tc_004_case", "outcome": "failed",
             "message": "assert 4 == 5"},
        ]}}],
    }]
    summary = {
        "run_id": "run_g4_001", "project_id": project.id,
        "project_name": project.name, "status": "completed",
        "verdict": "Failures found",
        "completed_at": "2026-12-31T10:00:03Z",
        "plan_revision": 1, "content_hash": "a" * 64,
        "scope_types": ["api", "unit"], "checks": checks,
        "case_results": summarize_case_results(payload, checks),
    }
    runs_dir = project.get_runs_dir(tmp_path)
    runs_dir.mkdir(parents=True, exist_ok=True)
    (runs_dir / "run_1.json").write_text(
        json.dumps(summary), encoding="utf-8")
    result = runner.invoke(cli, ["defects", str(proj)])
    assert result.exit_code == 0, result.output
    assert "DEF-001" in result.output

    _git(proj, "init", "-q")
    _git(proj, "config", "user.email", "test@example.invalid")
    _git(proj, "config", "user.name", "Test")
    _git(proj, "add", "-A")
    _git(proj, "commit", "-qm", "initial")
    return proj, project


def test_regression_plan_cli_changed_fixture(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    proj, project = _seeded_git_project(tmp_path, monkeypatch)
    runner = CliRunner()
    # Validation: explicit base ref required in v1.
    result = runner.invoke(
        cli, ["plan", str(proj), "--from-cases", "--regression", "--no-ai"])
    assert result.exit_code == 2, result.output
    assert "--changed-since" in result.output
    result = runner.invoke(
        cli, ["plan", str(proj), "--regression",
              "--changed-since", "HEAD", "--no-ai"])
    assert result.exit_code == 2, result.output
    assert "--from-cases" in result.output

    # Change only backend/app.py in the working tree.
    (proj / "backend" / "app.py").write_text(
        "def calculate():\n    return 6\n", encoding="utf-8")
    result = runner.invoke(
        cli, ["plan", str(proj), "--from-cases", "--regression",
              "--changed-since", "HEAD", "--name", "reg-plan",
              "--no-ai", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)["data"]
    regression = data["regression"]
    # TC-001 changed evidence; TC-002/TC-004 evidence imports the
    # changed file (graph), TC-004 also previously failed + open
    # defect; TC-003 manual docs evidence is not impacted.
    assert regression["selected_case_ids"] == ["TC-001", "TC-002", "TC-004"]
    assert [i["case_id"] for i in regression["not_selected"]] == ["TC-003"]
    assert "TC-001" in regression["selected_case_ids"]
    assert "TC-004" in regression["selected_case_ids"]
    assert "changed: backend/app.py" in regression["reasons"]["TC-001"]
    assert "previously failed: run_g4_001" in regression["reasons"]["TC-004"]
    assert "open defect: DEF-001" in regression["reasons"]["TC-004"]
    assert regression["changed_files"] == ["backend/app.py"]
    assert regression["uncertain"] is False
    payload = data["test_cases"]
    assert payload["selected_case_ids"] == regression["selected_case_ids"]
    assert set(payload["not_selected_case_ids"]) == {
        item["case_id"] for item in regression["not_selected"]}

    # Persisted plan: pytest_unit selectors are exact selected nodes
    # (+ impacted existing test file), never unselected nodes/dirs.
    plan = project.get_plan(tmp_path, "reg-plan")
    assert plan is not None
    unit = next(c for c in plan.checks if c.capability_id == "pytest_unit")
    selectors = unit.execution_spec["selectors"]
    assert f"{GEN_FILE}::test_tc_001_case" in selectors
    assert f"{GEN_FILE}::test_tc_004_case" in selectors
    for case_id in payload["not_selected_case_ids"]:
        node = f"{GEN_FILE}::test_{case_id.lower().replace('-', '_')}_case"
        assert node not in selectors
    assert "tests" not in selectors and "." not in selectors
    assert unit.execution_spec["regression"]["selected_case_ids"] == (
        regression["selected_case_ids"])

    # Human output states reasons + not_selected.
    result = runner.invoke(
        cli, ["plan", str(proj), "--from-cases", "--regression",
              "--changed-since", "HEAD", "--name", "reg-plan-2",
              "--no-ai"])
    assert result.exit_code == 0, result.output
    assert "Regression selection: changed since HEAD" in result.output
    assert "selected because: changed: backend/app.py" in result.output


def test_regression_plan_cli_uncertain_fallback(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    proj, project = _seeded_git_project(tmp_path, monkeypatch)
    # Unmappable data file change -> uncertain -> full approved set.
    (proj / "fixtures").mkdir()
    (proj / "fixtures" / "data.json").write_text(
        '{"a": 1}\n', encoding="utf-8")
    _git(proj, "add", "-A")
    # Diff HEAD vs working tree includes the new untracked? No: git
    # diff ignores untracked; stage then diff still shows vs HEAD.
    result = CliRunner().invoke(
        cli, ["plan", str(proj), "--from-cases", "--regression",
              "--changed-since", "HEAD", "--name", "reg-uncertain",
              "--no-ai", "--json"])
    assert result.exit_code == 0, result.output
    regression = json.loads(result.output)["data"]["regression"]
    assert regression["uncertain"] is True
    assert regression["selected_case_ids"] == [
        "TC-001", "TC-002", "TC-003", "TC-004"]
    assert regression["not_selected"] == []
    assert "uncertain mapping fallback" in regression["fallback_reason"]
    assert "fixtures/data.json" in regression["uncertain_files"]
