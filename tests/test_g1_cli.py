"""G1 step 6: understand/usecases CLI + shell registration."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from click.testing import CliRunner

from asta.cli import cli

REPO = Path(__file__).resolve().parents[1]
FIXTURE = REPO / "ASTA_Smoke_Fixtures" / "projects" / "passing_python"


def _workspace(tmp_path: Path, monkeypatch) -> Path:
    proj = tmp_path / "proj"
    shutil.copytree(FIXTURE, proj, ignore=shutil.ignore_patterns("__pycache__"))
    monkeypatch.chdir(tmp_path)
    return proj


def test_understand_and_usecases_flow(tmp_path: Path, monkeypatch) -> None:
    proj = _workspace(tmp_path, monkeypatch)
    runner = CliRunner()
    result = runner.invoke(
        cli, ["understand", str(proj), "--confirm-ownership", "--no-ai"]
    )
    assert result.exit_code == 0, result.output
    assert "Indexed" in result.output
    assert "UC-001" in result.output
    # Source untouched: no .asta inside the target project.
    assert not (proj / ".asta").exists()

    result = runner.invoke(cli, ["usecases", str(proj), "--show", "UC-001"])
    assert result.exit_code == 0, result.output
    assert "Evidence:" in result.output

    result = runner.invoke(cli, ["usecases", str(proj), "--approve-all", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["data"]["use_cases"]
    assert all(
        c["status"] == "approved" for c in payload["data"]["use_cases"]
    )

    result = runner.invoke(
        cli, ["usecases", str(proj), "--edit", "UC-001", "--title", "Renamed case"]
    )
    assert result.exit_code == 0, result.output
    result = runner.invoke(cli, ["usecases", str(proj), "--show", "UC-001"])
    assert "Renamed case" in result.output

    result = runner.invoke(cli, ["usecases", str(proj), "--reject", "UC-002"])
    assert result.exit_code == 0, result.output


def test_usecases_before_understand_errors_cleanly(tmp_path: Path, monkeypatch) -> None:
    proj = _workspace(tmp_path, monkeypatch)
    runner = CliRunner()
    runner.invoke(cli, ["project", "add", str(proj), "--confirm-ownership"])
    result = runner.invoke(cli, ["usecases", str(proj)])
    assert result.exit_code == 2
    assert "asta understand" in result.output
    assert "Traceback" not in result.output


def test_shell_slash_commands_registered() -> None:
    from asta.ui.shell import SLASH_COMMANDS

    names = {c[0] for c in SLASH_COMMANDS}
    assert "/understand" in names
    assert "/usecases" in names
