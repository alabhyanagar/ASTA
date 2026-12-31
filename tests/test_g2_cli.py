"""G2 step 4: cases CLI + shell registration."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from click.testing import CliRunner

from asta.cli import cli

REPO = Path(__file__).resolve().parents[1]
FIXTURE = REPO / "ASTA_Smoke_Fixtures" / "projects" / "passing_python"


def _approved_workspace(tmp_path: Path, monkeypatch) -> Path:  # type: ignore[no-untyped-def]
    proj = tmp_path / "proj"
    shutil.copytree(FIXTURE, proj, ignore=shutil.ignore_patterns("__pycache__"))
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    assert runner.invoke(
        cli, ["understand", str(proj), "--confirm-ownership", "--no-ai"]
    ).exit_code == 0
    assert runner.invoke(cli, ["usecases", str(proj), "--approve-all"]).exit_code == 0
    return proj


def test_cases_flow(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    proj = _approved_workspace(tmp_path, monkeypatch)
    runner = CliRunner()
    result = runner.invoke(cli, ["cases", str(proj), "--no-ai"])
    assert result.exit_code == 0, result.output
    assert "TC-001" in result.output and "Selection:" in result.output
    assert not (proj / ".asta").exists()

    result = runner.invoke(cli, ["cases", str(proj), "--show", "TC-001"])
    assert result.exit_code == 0 and "Expected:" in result.output

    result = runner.invoke(
        cli, ["cases", str(proj), "--types", "unit,api",
              "--techniques", "boundary,equivalence", "--no-ai", "--json"]
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["data"]["cases"]

    result = runner.invoke(cli, ["cases", str(proj), "--approve-all", "--json"])
    payload = json.loads(result.output)
    assert all(c["status"] == "approved" for c in payload["data"]["cases"])

    result = runner.invoke(cli, ["cases", str(proj), "--export", "csv"])
    assert result.exit_code == 0 and "TC-" in result.output


def test_cases_invalid_selection_and_no_approved(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    proj = tmp_path / "proj"
    shutil.copytree(FIXTURE, proj, ignore=shutil.ignore_patterns("__pycache__"))
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    runner.invoke(cli, ["project", "add", str(proj), "--confirm-ownership"])
    result = runner.invoke(cli, ["cases", str(proj), "--no-ai"])
    assert result.exit_code == 2 and "asta understand" in result.output
    assert "Traceback" not in result.output

    runner.invoke(cli, ["understand", str(proj), "--no-ai"])
    runner.invoke(cli, ["usecases", str(proj), "--approve-all"])
    result = runner.invoke(
        cli, ["cases", str(proj), "--types", "accessibility",
              "--techniques", "boundary", "--no-ai"]
    )
    assert result.exit_code == 2
    assert "cannot design" in result.output


def test_shell_cases_registered() -> None:
    from asta.ui.shell import SLASH_COMMANDS

    assert "/cases" in {cmd for cmd, _, _ in SLASH_COMMANDS}
