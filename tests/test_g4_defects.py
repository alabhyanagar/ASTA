"""G4 step 4: defects model/storage/service + CLI + shell."""

from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path

import pytest
from click.testing import CliRunner

from asta.cli import cli
from asta.defects.service import (
    close_defect,
    export_defects_markdown,
    get_defect,
    list_defects,
    record_retest_result,
    set_defect_severity,
    suggest_severity,
    sync_defects_from_report,
)
from asta.reporting import ReportComposer
from tests.test_g4_case_report import CANARY, _fixture

REPO = Path(__file__).resolve().parents[1]
FIXTURE = REPO / "ASTA_Smoke_Fixtures" / "projects" / "passing_python"


def _report(tmp_path: Path, run_id: str = "run_g4_001") -> dict:
    _, summary, project = _fixture()
    summary = copy.deepcopy(summary)
    summary["run_id"] = run_id
    return ReportComposer(tmp_path).build_report(
        summary, project, extra_canaries=(CANARY,))


def test_sync_creates_defects_with_complete_fields(tmp_path: Path) -> None:
    report = _report(tmp_path)
    linked = sync_defects_from_report(tmp_path, "proj_g4", report)
    # Failed TC-005 + error TC-007 only; ids deterministic in row order
    # (rows grouped by use case: TC-007/UC-001 before TC-005/UC-002).
    assert [d.id for d in linked] == ["DEF-001", "DEF-002"]
    by_case = {d.case_id: d for d in linked}
    error_defect = by_case["TC-007"]
    failed_defect = by_case["TC-005"]
    assert error_defect.severity_suggestion == "critical"
    assert failed_defect.severity_suggestion == "high"  # user-confirmed
    assert failed_defect.severity_confirmed is None
    assert failed_defect.status == "open"
    assert failed_defect.use_case_id == "UC-002"
    assert failed_defect.expected == "result == 5"
    assert failed_defect.expected_confirmed is True
    assert failed_defect.actual.startswith("assert 4 == 5")
    assert failed_defect.steps and failed_defect.preconditions is not None
    assert failed_defect.environment.run_id == "run_g4_001"
    assert failed_defect.environment.plan_hash == "a" * 64
    assert failed_defect.environment.check_id == "pytest_unit"
    assert failed_defect.environment.adapter == "pytest_unit"
    assert failed_defect.environment.asta_version
    assert any(ref.startswith("node:") for ref in failed_defect.evidence_refs)
    assert failed_defect.history[0].verdict == "failed"
    assert CANARY not in json.dumps(
        [d.to_dict() for d in list_defects(tmp_path, "proj_g4")])
    # Stored under .asta/projects/<id>/defects/, not the target repo.
    assert (tmp_path / ".asta" / "projects" / "proj_g4" / "defects"
            / "defects.json").is_file()


def test_sync_idempotent_and_dedupes_across_runs(tmp_path: Path) -> None:
    report = _report(tmp_path)
    first = sync_defects_from_report(tmp_path, "proj_g4", report)
    again = sync_defects_from_report(tmp_path, "proj_g4", report)
    assert [d.id for d in again] == [d.id for d in first]
    assert all(len(d.history) == 1
               for d in list_defects(tmp_path, "proj_g4"))

    # Same failures in a later run: same defects, history appended.
    later = _report(tmp_path, run_id="run_g4_002")
    linked = sync_defects_from_report(tmp_path, "proj_g4", later)
    assert [d.id for d in linked] == ["DEF-001", "DEF-002"]
    defects = list_defects(tmp_path, "proj_g4")
    assert len(defects) == 2
    assert all(len(d.history) == 2 for d in defects)
    assert all(d.last_seen_run == "run_g4_002" for d in defects)
    assert all(d.first_seen_run == "run_g4_001" for d in defects)

    # A different failure mode for the same case is a new defect.
    changed = copy.deepcopy(later)
    changed["run_id"] = "run_g4_003"
    for row in changed["test_cases"]["cases"]:
        if row["case_id"] == "TC-005":
            row["actual"] = "KeyError: 'result'"
            row["message"] = "KeyError: 'result'"
    linked = sync_defects_from_report(tmp_path, "proj_g4", changed)
    assert len(list_defects(tmp_path, "proj_g4")) == 3
    assert "DEF-003" in [d.id for d in linked]


def test_severity_tiers() -> None:
    assert suggest_severity({"verdict": "error"}) == "critical"
    assert suggest_severity(
        {"verdict": "failed", "expected_confirmed": True}) == "high"
    assert suggest_severity(
        {"verdict": "failed", "assertion_strength": "concrete"}) == "high"
    assert suggest_severity(
        {"verdict": "failed", "weak_assertions": True,
         "expected_source": "inferred"}) == "medium"


def test_user_only_close_and_severity(tmp_path: Path) -> None:
    sync_defects_from_report(tmp_path, "proj_g4", _report(tmp_path))
    with pytest.raises(ValueError, match="Only the user"):
        close_defect(tmp_path, "proj_g4", "DEF-001", actor="ai")
    with pytest.raises(ValueError, match="Only the user"):
        set_defect_severity(
            tmp_path, "proj_g4", "DEF-001", "low", actor="sync")
    with pytest.raises(ValueError, match="Severity must be"):
        set_defect_severity(tmp_path, "proj_g4", "DEF-001", "blocker")

    defect = set_defect_severity(tmp_path, "proj_g4", "DEF-001", "low")
    assert defect.severity_confirmed == "low"
    assert defect.severity_suggestion == "critical"  # untouched
    assert defect.effective_severity == "low"

    defect = close_defect(tmp_path, "proj_g4", "DEF-001")
    assert defect.status == "closed"
    # Re-syncing the same run does not reopen; a new run recurrence does.
    sync_defects_from_report(tmp_path, "proj_g4", _report(tmp_path))
    assert get_defect(tmp_path, "proj_g4", "DEF-001").status == "closed"
    sync_defects_from_report(
        tmp_path, "proj_g4", _report(tmp_path, run_id="run_g4_009"))
    reopened = get_defect(tmp_path, "proj_g4", "DEF-001")
    assert reopened.status == "open"
    assert "recurred after user close" in reopened.history[-1].note


def test_retest_transitions(tmp_path: Path) -> None:
    sync_defects_from_report(tmp_path, "proj_g4", _report(tmp_path))
    defect = record_retest_result(
        tmp_path, "proj_g4", "DEF-002",
        run_id="run_retest_1", verdict="passed")
    assert defect.status == "retest_passed"
    # Idempotent per run+verdict.
    defect = record_retest_result(
        tmp_path, "proj_g4", "DEF-002",
        run_id="run_retest_1", verdict="passed")
    assert sum(1 for h in defect.history
               if h.run_id == "run_retest_1") == 1
    defect = record_retest_result(
        tmp_path, "proj_g4", "DEF-002",
        run_id="run_retest_2", verdict="failed")
    assert defect.status == "still_failing"
    # A later full-run pass never auto-closes (sync only sees failures).
    assert get_defect(tmp_path, "proj_g4", "DEF-002").status == (
        "still_failing")


def test_export_markdown(tmp_path: Path) -> None:
    sync_defects_from_report(tmp_path, "proj_g4", _report(tmp_path))
    defects = list_defects(tmp_path, "proj_g4")
    written = export_defects_markdown(defects, tmp_path / "out")
    assert [p.name for p in written] == [
        "DEF-001.md", "DEF-002.md", "index.md"]
    index = (tmp_path / "out" / "index.md").read_text(encoding="utf-8")
    assert "[DEF-001](DEF-001.md)" in index and "TC-007" in index
    body = (tmp_path / "out" / "DEF-002.md").read_text(encoding="utf-8")
    assert "# DEF-002" in body
    assert "## Steps to reproduce" in body
    assert "**Expected (spec, user-confirmed):** result == 5" in body
    assert "**Actual:** assert 4 == 5" in body
    assert "## Environment" in body and "run_g4_001" in body
    assert "## History" in body
    assert "suggested (deterministic" in body
    assert CANARY not in body


def test_report_rows_link_defect_ids(tmp_path: Path) -> None:
    sync_defects_from_report(tmp_path, "proj_g4", _report(tmp_path))
    _, summary, project = _fixture()
    composer = ReportComposer(tmp_path)
    report = composer.build_report(
        copy.deepcopy(summary), project, extra_canaries=(CANARY,))
    by_case = {r["case_id"]: r for r in report["test_cases"]["cases"]}
    assert by_case["TC-007"]["defect_id"] == "DEF-001"
    assert by_case["TC-005"]["defect_id"] == "DEF-002"
    assert by_case["TC-001"]["defect_id"] is None
    assert "defect DEF-002" in composer.render_markdown(report)
    assert "defect DEF-002" in composer.render_html(report)


def test_defects_cli_end_to_end(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    proj = tmp_path / "proj"
    shutil.copytree(FIXTURE, proj, ignore=shutil.ignore_patterns("__pycache__"))
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    result = runner.invoke(
        cli, ["project", "add", str(proj), "--confirm-ownership"])
    assert result.exit_code == 0, result.output
    project_file = next(
        (tmp_path / ".asta" / "projects").glob("*/project.json"))
    project_id = json.loads(
        project_file.read_text(encoding="utf-8"))["id"]
    _, summary, _project = _fixture()
    summary = copy.deepcopy(summary)
    summary["project_id"] = project_id
    runs_dir = project_file.parent / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    (runs_dir / "run_g4_001.json").write_text(
        json.dumps(summary), encoding="utf-8")

    result = runner.invoke(cli, ["defects", str(proj)])
    assert result.exit_code == 0, result.output
    assert "DEF-001" in result.output and "DEF-002" in result.output
    assert "Traceback" not in result.output

    result = runner.invoke(
        cli, ["defects", str(proj), "--show", "DEF-002"])
    assert result.exit_code == 0, result.output
    assert "Steps to reproduce" in result.output

    result = runner.invoke(
        cli, ["defects", str(proj), "--severity", "DEF-002", "low",
              "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["data"]["defect"]["severity_confirmed"] == "low"

    out_dir = tmp_path / "exported"
    result = runner.invoke(
        cli, ["defects", str(proj), "--export", "md",
              "--output-dir", str(out_dir)])
    assert result.exit_code == 0, result.output
    assert (out_dir / "DEF-001.md").is_file()
    assert (out_dir / "index.md").is_file()

    result = runner.invoke(cli, ["defects", str(proj), "--close", "DEF-001"])
    assert result.exit_code == 0 and "closed" in result.output
    result = runner.invoke(
        cli, ["defects", str(proj), "--status", "closed"])
    assert "DEF-001" in result.output and "DEF-002" not in result.output

    result = runner.invoke(cli, ["defects", str(proj), "--show", "DEF-999"])
    assert result.exit_code == 2 and "not found" in result.output


def test_shell_defects_registered() -> None:
    from asta.commands.common import KNOWN_TOP_LEVEL_COMMANDS
    from asta.ui.shell import SLASH_COMMANDS

    assert "/defects" in {cmd for cmd, _, _ in SLASH_COMMANDS}
    assert "defects" in KNOWN_TOP_LEVEL_COMMANDS
