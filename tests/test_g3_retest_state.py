"""G3 retest state bug: stale applied status dead-ended approve/apply.

User Windows sequence: applied branch deleted, checkout back on main
(generated files absent), codegen regenerated with changed content
(pytestmark header) — bundle still showed all tests [applied],
--approve-all approved nothing, --apply errored "No approved
generated tests", and plan bound selectors for files not present,
blocking the run. Fixes: file-hash-aware status preservation,
stale-applied re-approval, apply recreates a deleted branch, and
plan marks missing generated files not_present (no selector bound).
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

from click.testing import CliRunner

from asta.cases.models import TestCaseBundle
from asta.cases.plan import (
    case_plan_payload,
    map_cases_to_checks,
    summarize_case_results,
)
from asta.cli import cli
from asta.codegen.models import sha256_text
from asta.codegen.service import build_codegen_bundle
from asta.codegen.storage import load_codegen, save_codegen
from asta.models import Project
from tests.test_g3_cli import _seeded
from tests.test_g3_concretize import _case, _index


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, check=True,
    )
    return proc.stdout.strip()


def _applied_repo(tmp_path: Path, monkeypatch) -> tuple[Path, str]:  # type: ignore[no-untyped-def]
    proj = _seeded(tmp_path, monkeypatch)
    _git(proj, "init", "-b", "main")
    _git(proj, "config", "user.email", "test@example.com")
    _git(proj, "config", "user.name", "ASTA Test")
    _git(proj, "add", "-A")
    _git(proj, "commit", "-m", "baseline")
    runner = CliRunner()
    assert runner.invoke(cli, ["codegen", str(proj), "--no-ai"]).exit_code == 0
    assert runner.invoke(
        cli, ["codegen", str(proj), "--approve-all"]).exit_code == 0
    result = runner.invoke(cli, ["codegen", str(proj), "--apply", "--yes"])
    assert result.exit_code == 0, result.output
    branch = _git(proj, "branch", "--list", "asta/generated-tests-*")
    return proj, branch.replace("*", "").strip()


def _bundle(tmp_path: Path, proj: Path):  # type: ignore[no-untyped-def]
    project = Project.load(str(proj), tmp_path)
    bundle = load_codegen(tmp_path, project.id)  # type: ignore[union-attr]
    assert bundle is not None
    return project, bundle


def test_regenerate_changed_content_resets_applied_then_reapply(
    tmp_path, monkeypatch  # type: ignore[no-untyped-def]
) -> None:
    proj, branch = _applied_repo(tmp_path, monkeypatch)
    runner = CliRunner()
    _git(proj, "branch", "-D", branch)
    assert _git(proj, "branch", "--show-current") == "main"

    # Simulate the pre-pytestmark applied bundle: header-only change,
    # test blocks (and their hashes) identical.
    project, bundle = _bundle(tmp_path, proj)
    for gen_file in bundle.files:
        gen_file.content = "\n".join(
            line for line in gen_file.content.splitlines()
            if not line.startswith("pytestmark")
        ) + "\n"
        gen_file.hash = sha256_text(gen_file.content)
    save_codegen(tmp_path, project.id, bundle)

    result = runner.invoke(cli, ["codegen", str(proj), "--no-ai"])
    assert result.exit_code == 0, result.output
    assert "[proposed/" in result.output
    assert "[applied/" not in result.output

    result = runner.invoke(cli, ["codegen", str(proj), "--approve-all"])
    assert result.exit_code == 0, result.output
    assert "[approved/" in result.output

    result = runner.invoke(cli, ["codegen", str(proj), "--apply", "--yes"])
    assert result.exit_code == 0, result.output
    new_branch = _git(
        proj, "branch", "--list", "asta/generated-tests-*"
    ).replace("*", "").strip()
    assert new_branch
    shown = _git(
        proj, "show",
        f"{new_branch}:backend/tests/generated/"
        "test_asta_api_perform_calculation.py",
    )
    assert "pytestmark" in shown
    assert _git(proj, "branch", "--show-current") == "main"


def test_stale_applied_without_branch_record_recovers(
    tmp_path, monkeypatch  # type: ignore[no-untyped-def]
) -> None:
    """The exact dead-end state the user was left in must recover."""
    proj, branch = _applied_repo(tmp_path, monkeypatch)
    runner = CliRunner()
    _git(proj, "branch", "-D", branch)
    project, bundle = _bundle(tmp_path, proj)
    bundle.applied_branch = None
    bundle.applied_commit = None
    save_codegen(tmp_path, project.id, bundle)
    assert all(t.status == "applied" for t in bundle.tests)

    # Regenerate identical content: applied-without-record demotes.
    result = runner.invoke(cli, ["codegen", str(proj), "--no-ai"])
    assert result.exit_code == 0, result.output
    assert "[applied/" not in result.output
    assert runner.invoke(
        cli, ["codegen", str(proj), "--approve-all"]).exit_code == 0
    result = runner.invoke(cli, ["codegen", str(proj), "--apply", "--yes"])
    assert result.exit_code == 0, result.output
    assert _git(proj, "branch", "--list", "asta/generated-tests-*")


def test_apply_recreates_deleted_applied_branch(
    tmp_path, monkeypatch  # type: ignore[no-untyped-def]
) -> None:
    proj, branch = _applied_repo(tmp_path, monkeypatch)
    _git(proj, "branch", "-D", branch)
    result = CliRunner().invoke(
        cli, ["codegen", str(proj), "--apply", "--yes"])
    assert result.exit_code == 0, result.output
    assert "Already applied" not in result.output
    assert _git(proj, "branch", "--list", "asta/generated-tests-*")


def test_plan_missing_generated_files_not_bound(
    tmp_path, monkeypatch  # type: ignore[no-untyped-def]
) -> None:
    proj, branch = _applied_repo(tmp_path, monkeypatch)
    # On main: generated files absent (they live on the applied branch).
    assert not (proj / "backend").exists()
    result = CliRunner().invoke(cli, [
        "plan", str(proj), "--from-cases", "--name", "g3-missing",
        "--no-ai",
    ])
    assert result.exit_code == 0, result.output
    assert "not in the current checkout" in result.output
    assert branch in result.output
    for line in result.output.splitlines():
        if "Selectors:" in line:
            assert "tests/generated" not in line, line


def test_generated_mapping_not_present_unit(tmp_path: Path) -> None:
    cases = [_case()]
    case_bundle = TestCaseBundle(cases=cases)
    codegen = build_codegen_bundle(cases, _index())
    codegen.tests[0].status = "applied"  # type: ignore[assignment]
    codegen.applied_branch = "asta/generated-tests-20261231-deadbeef"

    payload = case_plan_payload(case_bundle, codegen, tmp_path)
    gen = payload["generated"]["TC-001"]
    assert gen["status"] == "not_present"
    assert gen["present"] is False
    assert gen["applied_branch"] == codegen.applied_branch

    check = SimpleNamespace(
        capability_id="pytest_unit", test_type="unit",
        adapter_id="pytest_adapter", state="included", reason="",
    )
    mapping = map_cases_to_checks(
        case_bundle, [check], [], codegen, tmp_path)
    assert mapping["pending_case_ids"] == ["TC-001"]
    assert mapping["mapping"]["TC-001"] == []
    assert "check out" in mapping["reasons"]["TC-001"]

    summary = summarize_case_results(payload, [])
    assert summary is not None
    assert summary["results"]["TC-001"]["status"] == "pending"
    assert "not in current checkout" in summary["results"]["TC-001"]["message"]

    # Present file binds as applied again.
    dest = tmp_path / Path(*codegen.tests[0].target_file.split("/"))
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(codegen.files[0].content)
    payload = case_plan_payload(case_bundle, codegen, tmp_path)
    assert payload["generated"]["TC-001"]["status"] == "applied"
