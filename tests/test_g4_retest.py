"""G4 step 5: retest flow (scoped rerun + defect transitions)."""

from __future__ import annotations

import copy
import hashlib
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

from click.testing import CliRunner

from asta.cases.plan import summarize_case_results
from asta.cases.retest import select_retest_cases, stale_generated_cases
from asta.cli import cli
from asta.defects.service import get_defect, list_defects
from asta.models import Project
from asta.planner import Plan, PlanCheck, PlanProvenance
from tests.test_g4_case_report import _fixture

REPO = Path(__file__).resolve().parents[1]
FIXTURE = REPO / "ASTA_Smoke_Fixtures" / "projects" / "passing_python"
GEN_FILE = "backend/tests/generated/test_asta_api.py"
GEN_CONTENT = "def test_tc_005_case():\n    assert True\n"


def _seeded(tmp_path: Path, monkeypatch):  # type: ignore[no-untyped-def]
    """Project + source run (TC-005 failed, TC-007 error) + case plan."""
    proj = tmp_path / "proj"
    shutil.copytree(FIXTURE, proj, ignore=shutil.ignore_patterns("__pycache__"))
    gen_path = proj / Path(*GEN_FILE.split("/"))
    gen_path.parent.mkdir(parents=True, exist_ok=True)
    gen_path.write_text(GEN_CONTENT, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    result = runner.invoke(
        cli, ["project", "add", str(proj), "--confirm-ownership"])
    assert result.exit_code == 0, result.output
    project = Project.load(str(proj), tmp_path)
    assert project is not None

    bundle, summary, _project = _fixture()
    summary = copy.deepcopy(summary)
    summary["project_id"] = project.id
    runs_dir = project.get_runs_dir(tmp_path)
    runs_dir.mkdir(parents=True, exist_ok=True)
    (runs_dir / "run_1.json").write_text(
        json.dumps(summary), encoding="utf-8")

    from asta.cases.plan import case_plan_payload
    from asta.codegen.models import CodegenBundle, DeclinedCase
    from tests.test_g4_case_snapshot_results import _generated

    by_id = {c.id: c for c in bundle.cases}
    codegen = CodegenBundle(
        tests=[_generated(by_id[cid]) for cid in
               ("TC-001", "TC-004", "TC-005", "TC-006", "TC-007")],
        declined=[DeclinedCase(case_id="TC-003",
                               reason="no concretizable inputs")],
    )
    payload = case_plan_payload(bundle, codegen, proj)
    file_hash = hashlib.sha256(GEN_CONTENT.encode()).hexdigest()
    for gen in payload["generated"].values():
        gen["file_hash"] = file_hash
    provenance = PlanProvenance(
        generated_at="2026-12-31T10:00:00Z",
        scope_types=["api", "unit"], plan_revision=1,
        content_hash=summary["content_hash"], test_cases=payload,
    )
    plan = Plan(
        project_name=project.name, plan_revision=1,
        content_hash=summary["content_hash"],
        generated_at=provenance.generated_at,
        scope_types=["api", "unit"], risk_approval="high",
        checks=[PlanCheck(
            key="pytest_unit", title="Pytest unit", description="",
            capability_id="pytest_unit", test_type="unit",
            state="included", adapter_id="pytest_adapter",
            execution_spec={
                "selectors": [GEN_FILE],
                "command_argv": ["python", "-m", "pytest", GEN_FILE],
                "generated_case_nodes": [
                    g["node_id"] for g in payload["generated"].values()],
            },
        )],
        provenance=provenance, plan_name="g4-plan",
    )
    plan.save(tmp_path, project.id)
    project.selected_plan_revision = 1
    project.scope.types = ["api", "unit"]
    project.save(tmp_path)
    return proj, project, payload


class _FakeRunner:
    """Stands in for WorkerRunner.rerun_project (Docker execution)."""

    def __init__(self, outcomes: dict[str, str], payload=None):  # type: ignore[no-untyped-def]
        self.outcomes = outcomes
        self.payload = payload
        self.calls: list[dict] = []

    def rerun_project(self, **kwargs):  # type: ignore[no-untyped-def]
        self.calls.append(kwargs)
        payload_cases = kwargs["retest"]["case_ids"]
        if self.payload is not None:
            # Realistic full case_results, as attach_case_results builds.
            checks = [{
                "capability_id": "pytest_unit",
                "attempts": [{"adapter_output": {"cases": [
                    {"name": f"test_{cid.lower().replace('-', '_')}_case",
                     "outcome": self.outcomes.get(cid, "passed"),
                     "message": "assert 4 == 5"
                     if self.outcomes.get(cid) == "failed" else ""}
                    for cid in payload_cases
                ]}}],
            }]
            case_results = summarize_case_results(
                self.payload, checks,
                selected_case_ids=payload_cases,
                not_selected_reason="not selected for retest")
        else:
            case_results = {"results": {
                cid: {"status": self.outcomes.get(cid, "passed")}
                for cid in payload_cases}}
        return SimpleNamespace(
            run_id="run_retest_001", run_name=kwargs.get("run_name"),
            exit_code=0,
            case_results=case_results,
            to_dict=lambda: {
                "run_id": "run_retest_001",
                "project_id": kwargs["project"].id,
                "status": "completed", "verdict": "Passed in tested scope",
                "checks": [],
                "case_results": case_results,
            },
        )


def _install_fake(monkeypatch, outcomes, payload=None):  # type: ignore[no-untyped-def]
    fake = _FakeRunner(outcomes, payload)
    monkeypatch.setattr(
        "asta.commands.retest.WorkerRunner", lambda workspace: fake)
    return fake


def test_select_retest_cases_only_failed_error() -> None:
    _, summary, _ = _fixture()
    selection = select_retest_cases(summary["case_results"])
    assert [s["case_id"] for s in selection["selected"]] == [
        "TC-005", "TC-007"]
    assert all(s["node_id"].endswith("_case")
               for s in selection["selected"])
    not_run = {n["case_id"]: n for n in selection["not_run"]}
    assert not_run["TC-002"]["status"] == "manual"
    assert "manual checklist" in not_run["TC-002"]["reason"]
    assert not_run["TC-003"]["status"] == "pending"
    assert "codegen declined" in not_run["TC-003"]["reason"]
    assert not_run["TC-004"]["status"] == "not_executed"
    assert "TC-001" not in not_run  # passed: simply not retested

    single = select_retest_cases(
        summary["case_results"], only_case_id="TC-005")
    assert [s["case_id"] for s in single["selected"]] == ["TC-005"]
    assert any(
        n["case_id"] == "TC-007" and "single-defect" in n["reason"]
        for n in single["not_run"])


def test_retest_pass_transitions_defects(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    proj, project, payload = _seeded(tmp_path, monkeypatch)
    fake = _install_fake(monkeypatch, {"TC-005": "passed",
                                       "TC-007": "passed"}, payload)
    result = CliRunner().invoke(cli, ["retest", str(proj)])
    assert result.exit_code == 0, result.output
    # Only failed/error nodes executed, via rerun machinery.
    assert len(fake.calls) == 1
    assert fake.calls[0]["case_node_selectors"] == [
        f"{GEN_FILE}::test_tc_005_case",
        f"{GEN_FILE}::test_tc_007_case",
    ]
    assert fake.calls[0]["prior_run_id"] == "run_g4_001"
    assert fake.calls[0]["retest"]["case_ids"] == ["TC-005", "TC-007"]
    # Manual/pending listed, not run; before/after table shown.
    assert "Not run: TC-002 [manual]" in result.output
    assert "Not run: TC-003 [pending]" in result.output
    assert "TC-005 | failed | passed" in result.output
    assert "TC-007 | error | passed" in result.output
    defects = {d.case_id: d for d in list_defects(tmp_path, project.id)}
    assert defects["TC-005"].status == "retest_passed"
    assert defects["TC-007"].status == "retest_passed"
    history = defects["TC-005"].history
    assert [h.verdict for h in history] == ["failed", "passed"]
    assert history[-1].run_id == "run_retest_001"
    assert history[-1].note == "retest"


def test_retest_still_failing_exit_1(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    proj, project, payload = _seeded(tmp_path, monkeypatch)
    _install_fake(monkeypatch, {"TC-005": "failed", "TC-007": "passed"},
                  payload)
    result = CliRunner().invoke(cli, ["retest", str(proj), "--json"])
    assert result.exit_code == 1, result.output
    data = json.loads(result.output)["data"]
    assert data["source_run_id"] == "run_g4_001"
    rows = {r["case_id"]: r for r in data["selected"]}
    assert rows["TC-005"]["after"] == "failed"
    assert rows["TC-007"]["after"] == "passed"
    transitions = {t["case_id"]: t for t in data["transitions"]}
    assert transitions["TC-005"]["after"] == "still_failing"
    assert transitions["TC-007"]["after"] == "retest_passed"
    defect = get_defect(
        tmp_path, project.id, transitions["TC-005"]["defect_id"])
    assert defect.status == "still_failing"
    assert [h.verdict for h in defect.history] == ["failed", "failed"]


def test_retest_single_defect(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    proj, project, payload = _seeded(tmp_path, monkeypatch)
    # Create defects first (as `asta defects` would).
    result = CliRunner().invoke(cli, ["defects", str(proj)])
    assert result.exit_code == 0, result.output
    defect = next(
        d for d in list_defects(tmp_path, project.id)
        if d.case_id == "TC-005")
    fake = _install_fake(monkeypatch, {"TC-005": "passed"}, payload)
    result = CliRunner().invoke(
        cli, ["retest", str(proj), "--defect", defect.id])
    assert result.exit_code == 0, result.output
    assert fake.calls[0]["case_node_selectors"] == [
        f"{GEN_FILE}::test_tc_005_case"]
    assert get_defect(tmp_path, project.id, defect.id).status == (
        "retest_passed")
    other = next(
        d for d in list_defects(tmp_path, project.id)
        if d.case_id == "TC-007")
    assert other.status == "open"  # untouched by single-defect retest

    result = CliRunner().invoke(
        cli, ["retest", str(proj), "--defect", "DEF-999"])
    assert result.exit_code == 2 and "not found" in result.output


def test_retest_stale_generated_code_refuses(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    proj, project, _payload = _seeded(tmp_path, monkeypatch)
    # Generated test edited on disk after approval: stale, never run.
    gen_path = proj / Path(*GEN_FILE.split("/"))
    gen_path.write_text(GEN_CONTENT + "# edited\n", encoding="utf-8")
    fake = _install_fake(monkeypatch, {})
    result = CliRunner().invoke(cli, ["retest", str(proj)])
    assert result.exit_code == 2, result.output
    assert fake.calls == []
    assert "Stale generated code" in result.output
    assert "re-plan" in result.output.lower()
    assert "asta plan" in result.output and "--from-cases" in result.output
    # Defects unchanged (still open, no retest history).
    defects = list_defects(tmp_path, project.id)
    assert defects and all(d.status == "open" for d in defects)
    assert all(len(d.history) == 1 for d in defects)


def test_stale_generated_cases_unit(tmp_path: Path) -> None:
    gen_path = tmp_path / Path(*GEN_FILE.split("/"))
    gen_path.parent.mkdir(parents=True)
    gen_path.write_text(GEN_CONTENT, encoding="utf-8")
    file_hash = hashlib.sha256(GEN_CONTENT.encode()).hexdigest()
    source = {"TC-005": {"node_id": f"{GEN_FILE}::test_tc_005_case",
                         "file": GEN_FILE, "file_hash": file_hash}}
    current = {"TC-005": {"node_id": f"{GEN_FILE}::test_tc_005_case",
                          "file": GEN_FILE, "file_hash": file_hash,
                          "status": "applied"}}
    assert stale_generated_cases(
        project_path=tmp_path, source_generated=source,
        current_generated=current, case_ids=["TC-005"]) == []
    changed = copy.deepcopy(current)
    changed["TC-005"]["file_hash"] = "0" * 64
    stale = stale_generated_cases(
        project_path=tmp_path, source_generated=source,
        current_generated=changed, case_ids=["TC-005"])
    assert stale and "hash changed" in stale[0]["reasons"][0]
    stale = stale_generated_cases(
        project_path=tmp_path, source_generated=source,
        current_generated={}, case_ids=["TC-005"])
    assert stale and "no generated test bound" in stale[0]["reasons"][0]


def test_retest_nothing_to_retest(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    proj, project, payload = _seeded(tmp_path, monkeypatch)
    # Replace source run with an all-passed/manual/pending run.
    checks = [{
        "capability_id": "pytest_unit",
        "attempts": [{"adapter_output": {"cases": [
            {"name": f"test_tc_00{i}_case", "outcome": "passed",
             "message": ""}
            for i in (1, 4, 5, 6, 7)
        ]}}],
    }]
    summary = {
        "run_id": "run_g4_002", "project_id": project.id,
        "project_name": project.name, "status": "completed",
        "verdict": "Passed in tested scope",
        "completed_at": "2026-12-31T11:00:00Z",
        "plan_revision": 1, "content_hash": "a" * 64,
        "checks": checks,
        "case_results": summarize_case_results(payload, checks),
    }
    (project.get_runs_dir(tmp_path) / "run_2.json").write_text(
        json.dumps(summary), encoding="utf-8")
    fake = _install_fake(monkeypatch, {})
    result = CliRunner().invoke(
        cli, ["retest", str(proj), "--run-id", "run_g4_002"])
    assert result.exit_code == 0, result.output
    assert "Nothing to retest" in result.output
    assert "Not run: TC-002 [manual]" in result.output
    assert fake.calls == []


def test_narrow_to_case_nodes_subset_only() -> None:
    from asta.worker.preflight import PreflightError
    from asta.worker.runner import WorkerRunner

    payload = {"generated": {
        "TC-005": {"node_id": f"{GEN_FILE}::test_tc_005_case",
                   "status": "applied"},
        "TC-007": {"node_id": f"{GEN_FILE}::test_tc_007_case",
                   "status": "applied"},
    }}
    plan = SimpleNamespace(
        provenance=SimpleNamespace(test_cases=payload))
    check = PlanCheck(
        key="pytest_unit", title="t", description="",
        capability_id="pytest_unit", test_type="unit", state="included",
        adapter_id="pytest_adapter",
        execution_spec={"selectors": [GEN_FILE],
                        "command_argv": ["python", "-m", "pytest",
                                         "--cov=.", GEN_FILE]},
    )
    narrowed = WorkerRunner._narrow_to_case_nodes(
        plan, [check], [f"{GEN_FILE}::test_tc_005_case"],
        {"source_run_id": "run_g4_001"})
    assert len(narrowed) == 1
    spec = narrowed[0].execution_spec
    assert spec["selectors"] == [f"{GEN_FILE}::test_tc_005_case"]
    assert spec["command_argv"][-1] == f"{GEN_FILE}::test_tc_005_case"
    assert "--cov=." in spec["command_argv"]
    assert check.execution_spec["selectors"] == [GEN_FILE]  # untouched

    try:
        WorkerRunner._narrow_to_case_nodes(
            plan, [check], ["tests/test_other.py::test_x"], None)
    except PreflightError as exc:
        assert "not generated nodes bound" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("unapproved selector must be refused")


def test_shell_retest_registered() -> None:
    from asta.commands.common import KNOWN_TOP_LEVEL_COMMANDS
    from asta.ui.shell import SLASH_COMMANDS

    assert "/retest" in {cmd for cmd, _, _ in SLASH_COMMANDS}
    assert "retest" in KNOWN_TOP_LEVEL_COMMANDS
