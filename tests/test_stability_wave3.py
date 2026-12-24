"""Wave 3 stability regressions (v2.3.1): UX/consistency pass."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from click.testing import CliRunner
from rich.console import Console

from asta.cli import cli
from asta.ui.shell import AstaInteractiveShell


def _shell(tmp_path: Path) -> tuple[AstaInteractiveShell, io.StringIO]:
    out = io.StringIO()
    shell = AstaInteractiveShell(
        workspace_path=tmp_path / "ws",
        console=Console(file=out, force_terminal=False, width=120),
        read_line=lambda prompt: "",
    )
    return shell, out


def test_shell_bad_syntax_error_printed_exactly_once(tmp_path: Path) -> None:
    """User-reported bug: wrong slash-command syntax showed the error twice."""
    shell, out = _shell(tmp_path)
    code = shell._invoke_cli(["plan", "--no-such-option"])
    text = out.getvalue()
    assert code == 2
    assert text.count("No such option") == 1, text


def test_shell_unknown_command_error_printed_exactly_once(tmp_path: Path) -> None:
    shell, out = _shell(tmp_path)
    code = shell._invoke_cli(["frobnicate"])
    text = out.getvalue()
    assert code == 2
    assert text.count("No such command") == 1, text


def test_shell_missing_project_error_printed_exactly_once(tmp_path: Path) -> None:
    shell, out = _shell(tmp_path)
    code = shell._invoke_cli(["status", "no-such-project-xyz"])
    text = out.getvalue()
    assert code != 0
    # Whatever the single error line is, it must not be duplicated.
    lines = [ln for ln in text.splitlines() if ln.strip()]
    assert len(lines) == len(set(lines)), text


def test_cli_bad_syntax_single_error_and_exit_code() -> None:
    result = CliRunner().invoke(cli, ["plan", "--no-such-option"])
    assert result.exit_code == 2
    assert result.output.count("No such option") == 1, result.output
    assert "Traceback" not in result.output


def test_cli_unknown_command_single_error() -> None:
    result = CliRunner().invoke(cli, ["frobnicate"])
    assert result.exit_code == 2
    assert result.output.count("No such command") == 1, result.output


@pytest.mark.parametrize(
    "argv",
    [
        ["project", "add"],
        ["project", "show", "no-such-project-xyz"],
        ["baseline", "approve", "--run-id", "nope"],
        ["report", "--run-id", "nope", "--format", "bogus"],
        ["diff", "nope-a", "nope-b"],
    ],
)
def test_cli_bad_inputs_no_traceback(argv: list[str], tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(cli, argv)
    assert result.exit_code != 0, (argv, result.output)
    assert "Traceback" not in result.output, (argv, result.output)


def test_secret_redaction_by_key_name() -> None:
    from asta.audit import SecretRedactor

    redacted, paths = SecretRedactor.redact(
        {"password": "hunter2", "nested": {"api_key": "short"}, "name": "ok"}
    )
    assert redacted["password"] == "[REDACTED]"
    assert redacted["nested"]["api_key"] == "[REDACTED]"
    assert redacted["name"] == "ok"
    assert paths


def test_project_id_traversal_rejected(tmp_path: Path) -> None:
    from asta.models import Project

    proj = object.__new__(Project)
    proj.id = "../../../escape"
    with pytest.raises(ValueError, match="Unsafe project ID"):
        proj.save(tmp_path / "ws")
    assert not (tmp_path / "escape").exists()


def test_junit_counts_must_match_cases() -> None:
    from asta.adapters.pytest_adapter import JUnitValidationError, parse_junit_xml

    xml = (
        b'<testsuite tests="1" failures="0" errors="0" skipped="0">'
        b'<testcase classname="c" name="t"><failure message="x"/></testcase></testsuite>'
    )
    with pytest.raises(JUnitValidationError, match="disagree"):
        parse_junit_xml(xml)


def test_init_refuses_overwrite_and_version(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "asta.toml").write_text("# mine\n", encoding="utf-8")
    result = CliRunner().invoke(cli, ["init", str(tmp_path), "--json"])
    assert result.exit_code == 2
    assert (tmp_path / "asta.toml").read_text(encoding="utf-8") == "# mine\n"
    version = CliRunner().invoke(cli, ["--version"])
    assert version.exit_code == 0
    assert "version" in version.output


def test_write_private_file_no_symlink_follow(tmp_path: Path) -> None:
    from asta.worker.auth_session import write_private_file

    victim = tmp_path / "victim.txt"
    victim.write_text("keep", encoding="utf-8")
    link = tmp_path / "secret.json"
    try:
        link.symlink_to(victim)
    except OSError:
        pytest.skip("symlinks unavailable")
    write_private_file(link, "secret")
    assert victim.read_text(encoding="utf-8") == "keep"
    assert link.read_text(encoding="utf-8") == "secret"
    assert not link.is_symlink()


def test_source_hash_fifo_does_not_hang(tmp_path: Path) -> None:
    import os

    from asta.worker.runner import compute_source_tree_hash

    (tmp_path / "a.py").write_text("x=1\n", encoding="utf-8")
    if not hasattr(os, "mkfifo"):
        pytest.skip("no mkfifo")
    os.mkfifo(tmp_path / "pipe")
    assert len(compute_source_tree_hash(tmp_path)) == 64
