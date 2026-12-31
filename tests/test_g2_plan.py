"""G2 step 5: plan --from-cases, mapping, hash binding, back-compat."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from click.testing import CliRunner

from asta.cases.plan import case_plan_payload, map_cases_to_checks
from asta.cli import cli
from asta.planner import PlanProvenance, compute_plan_content_hash

REPO = Path(__file__).resolve().parents[1]
FIXTURE = REPO / "ASTA_Smoke_Fixtures" / "projects" / "passing_python"


def _setup(tmp_path: Path, monkeypatch) -> Path:  # type: ignore[no-untyped-def]
    proj = tmp_path / "proj"
    shutil.copytree(FIXTURE, proj, ignore=shutil.ignore_patterns("__pycache__"))
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    assert runner.invoke(
        cli, ["understand", str(proj), "--confirm-ownership", "--no-ai"]
    ).exit_code == 0
    assert runner.invoke(cli, ["usecases", str(proj), "--approve-all"]).exit_code == 0
    assert runner.invoke(cli, ["cases", str(proj), "--no-ai"]).exit_code == 0
    return proj


def test_plan_from_cases(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    proj = _setup(tmp_path, monkeypatch)
    runner = CliRunner()
    # Reject one case, approve the rest: rejected must not enter the plan.
    result = runner.invoke(cli, ["cases", str(proj), "--list", "--json"])
    cases = json.loads(result.output)["data"]["cases"]
    rejected = cases[0]["id"]
    assert runner.invoke(cli, ["cases", str(proj), "--reject", rejected]).exit_code == 0
    assert runner.invoke(cli, ["cases", str(proj), "--approve-all"]).exit_code == 0

    result = runner.invoke(
        cli, ["plan", str(proj), "--from-cases", "--name", "case-plan", "--no-ai"]
    )
    assert result.exit_code == 0, result.output
    assert "--- Test Cases (approved) ---" in result.output
    assert rejected not in result.output.split("--- Included Checks ---")[0]

    result = runner.invoke(
        cli, ["plan", str(proj), "--from-cases", "--name", "case-plan-2",
              "--no-ai", "--json"]
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)["data"]
    assert payload["test_cases"]["case_ids"]
    assert rejected in payload["test_cases"]["rejected_case_ids"]
    assert rejected not in payload["test_cases"]["case_ids"]


def test_plan_without_cases_still_works(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    proj = tmp_path / "proj"
    shutil.copytree(FIXTURE, proj, ignore=shutil.ignore_patterns("__pycache__"))
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    runner.invoke(cli, ["project", "add", str(proj), "--confirm-ownership"])
    result = runner.invoke(
        cli, ["plan", str(proj), "--types", "unit", "--name", "plain", "--no-ai"]
    )
    assert result.exit_code == 0, result.output
    result = runner.invoke(cli, ["plan", str(proj), "--from-cases", "--no-ai"])
    assert result.exit_code == 2 and "asta cases" in result.output


def test_hash_covers_case_payload() -> None:
    base = PlanProvenance(generated_at="2026-12-31T00:00:00Z", scope_types=["api"])
    with_cases = PlanProvenance(
        generated_at="2026-12-31T00:00:00Z", scope_types=["api"],
        test_cases={"case_ids": ["TC-001"]},
    )
    assert compute_plan_content_hash([], base) != compute_plan_content_hash(
        [], with_cases
    )


def test_mapping_manual_and_pending() -> None:
    from asta.cases.models import Selection, TestCase, TestCaseBundle

    bundle = TestCaseBundle(
        selection=Selection(types=["api", "exploratory"]),
        cases=[
            TestCase(id="TC-001", use_case_id="UC-001", title="API case",
                     type="api", level="system", technique="equivalence",
                     status="approved"),
            TestCase(id="TC-002", use_case_id="UC-001", title="Explore",
                     type="exploratory", level="system", technique="checklist",
                     execution="manual", status="approved"),
        ],
    )
    payload = case_plan_payload(bundle)
    assert payload["manual_case_ids"] == ["TC-002"]
    mapping = map_cases_to_checks(bundle, [])
    assert mapping["manual_case_ids"] == ["TC-002"]
    assert mapping["pending_case_ids"] == ["TC-001"]
