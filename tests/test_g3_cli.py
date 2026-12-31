"""G3 step 4: codegen CLI + shell, review/diff, hash-bound approval."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from click.testing import CliRunner

from asta.cases.models import CaseStep, TestCaseBundle
from asta.cases.storage import load_cases, save_cases
from asta.cli import cli
from asta.codegen.storage import load_codegen, save_codegen
from asta.models import Project
from asta.understand.storage import save_index
from tests.test_g3_concretize import _case, _index

REPO = Path(__file__).resolve().parents[1]
FIXTURE = REPO / "ASTA_Smoke_Fixtures" / "projects" / "passing_python"


def _seeded(tmp_path: Path, monkeypatch) -> Path:  # type: ignore[no-untyped-def]
    proj = tmp_path / "proj"
    shutil.copytree(FIXTURE, proj, ignore=shutil.ignore_patterns("__pycache__"))
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    result = runner.invoke(
        cli, ["project", "add", str(proj), "--confirm-ownership"])
    assert result.exit_code == 0, result.output
    project = Project.load(str(proj), tmp_path)
    assert project is not None
    cases = [
        _case(),
        _case(
            id="TC-003", title="Perform Calculation: division by zero",
            technique="error_guessing",
            steps=[CaseStep(action="Divide by zero",
                            input="operation=divide, b=0")],
            expected_result="Clear error, no crash"),
        _case(id="TC-004", type="ui", title="Perform Calculation: ui"),
    ]
    save_cases(tmp_path, project.id,
               TestCaseBundle(project_id=project.id, cases=cases))
    save_index(tmp_path, project.id, _index())
    return proj


def test_codegen_generate_list_show_diff_export(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    proj = _seeded(tmp_path, monkeypatch)
    runner = CliRunner()
    result = runner.invoke(cli, ["codegen", str(proj), "--no-ai"])
    assert result.exit_code == 0, result.output
    assert "Generated tests: 2" in result.output
    assert "TC-001" in result.output and "weak" in result.output
    assert "TC-004 [declined]" in result.output
    assert "Content hash:" in result.output
    assert not (proj / ".asta").exists()  # generation never touches target
    assert not (proj / "backend").exists()

    result = runner.invoke(cli, ["codegen", str(proj), "--show", "TC-001"])
    assert result.exit_code == 0, result.output
    assert "Concrete inputs:" in result.output and "'add'" in result.output
    assert "Assertion plan:" in result.output
    assert "def test_tc_001_positive_values" in result.output

    result = runner.invoke(cli, ["codegen", str(proj), "--show", "TC-004"])
    assert result.exit_code == 0 and "declined" in result.output

    result = runner.invoke(cli, ["codegen", str(proj), "--diff"])
    assert result.exit_code == 0, result.output
    assert "proposed (not yet approved)" in result.output
    assert "--- /dev/null" in result.output
    assert "+++ b/backend/tests/generated/" in result.output
    assert "+def test_tc_001_positive_values" in result.output

    result = runner.invoke(cli, ["codegen", str(proj), "--export", "patch"])
    assert result.exit_code == 0, result.output
    assert result.output.startswith("--- /dev/null")
    assert "Diff (" not in result.output

    result = runner.invoke(cli, ["codegen", str(proj), "--list", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)["data"]
    assert payload["count"] == 2 and payload["content_hash"]
    assert payload["weak_count"] == 2


def test_review_never_regenerates(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    proj = _seeded(tmp_path, monkeypatch)
    runner = CliRunner()
    assert runner.invoke(cli, ["codegen", str(proj), "--no-ai"]).exit_code == 0

    def _boom(*args, **kwargs):  # type: ignore[no-untyped-def]
        raise AssertionError("review must not regenerate / call AI")

    monkeypatch.setattr("asta.commands.codegen.generate_codegen_bundle", _boom)
    for args in (["--list"], ["--show", "TC-001"], ["--diff"],
                 ["--approve", "TC-001"], ["--export", "patch"],
                 ["--reject", "TC-003"]):
        result = runner.invoke(cli, ["codegen", str(proj), *args])
        assert result.exit_code == 0, (args, result.output)


def test_approve_subset_diff_and_hash_binding(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    proj = _seeded(tmp_path, monkeypatch)
    runner = CliRunner()
    assert runner.invoke(cli, ["codegen", str(proj), "--no-ai"]).exit_code == 0
    result = runner.invoke(cli, ["codegen", str(proj), "--approve", "TC-001"])
    assert result.exit_code == 0, result.output
    assert "Approved content hash:" in result.output

    # Diff is now exactly the approved apply set: TC-003 excluded.
    result = runner.invoke(cli, ["codegen", str(proj), "--diff"])
    assert "approved set" in result.output
    assert "test_tc_001_positive_values" in result.output
    assert "division_by_zero" not in result.output
    assert "Cases: TC-001" in result.output

    project = Project.load(str(proj), tmp_path)
    bundle = load_codegen(tmp_path, project.id)  # type: ignore[union-attr]
    assert bundle is not None
    assert bundle.approved_hash == bundle.content_hash()

    # Tampering with stored code voids the hash-bound approval visibly.
    bundle.files[0].content += "\n# tampered\n"
    from asta.codegen.models import sha256_text

    bundle.files[0].hash = sha256_text(bundle.files[0].content)
    save_codegen(tmp_path, project.id, bundle)  # type: ignore[union-attr]
    result = runner.invoke(cli, ["codegen", str(proj), "--list"])
    assert "code changed since approval" in result.output

    # Re-approving binds to the new hash.
    result = runner.invoke(cli, ["codegen", str(proj), "--approve-all"])
    assert result.exit_code == 0, result.output
    bundle = load_codegen(tmp_path, project.id)  # type: ignore[union-attr]
    assert bundle is not None and bundle.approved_hash == bundle.content_hash()
    assert all(t.status == "approved" for t in bundle.tests)


def test_stale_marking_on_case_edit(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    proj = _seeded(tmp_path, monkeypatch)
    runner = CliRunner()
    assert runner.invoke(cli, ["codegen", str(proj), "--no-ai"]).exit_code == 0
    assert runner.invoke(
        cli, ["codegen", str(proj), "--approve-all"]).exit_code == 0

    project = Project.load(str(proj), tmp_path)
    case_bundle = load_cases(tmp_path, project.id)  # type: ignore[union-attr]
    assert case_bundle is not None
    case_bundle.cases[0].expected_result = "result == 5 for a=2, b=3"
    save_cases(tmp_path, project.id, case_bundle)  # type: ignore[union-attr]

    result = runner.invoke(cli, ["codegen", str(proj), "--list"])
    assert result.exit_code == 0, result.output
    assert "TC-001 [stale" in result.output
    result = runner.invoke(cli, ["codegen", str(proj), "--approve", "TC-001"])
    assert result.exit_code == 2 and "stale" in result.output
    # Stale test is excluded from the diff/apply set.
    result = runner.invoke(cli, ["codegen", str(proj), "--diff"])
    assert "test_tc_001_positive_values" not in result.output


def test_codegen_errors_and_shell(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    proj = _seeded(tmp_path, monkeypatch)
    runner = CliRunner()
    result = runner.invoke(cli, ["codegen", str(proj), "--list"])
    assert result.exit_code == 2 and "asta codegen" in result.output
    result = runner.invoke(
        cli, ["codegen", str(proj), "--list", "--diff"])
    assert result.exit_code == 2

    from asta.ui.shell import _VALUE_OPTIONS, SLASH_COMMANDS

    assert "/codegen" in {cmd for cmd, _, _ in SLASH_COMMANDS}
    assert "--show" in _VALUE_OPTIONS["codegen"]
