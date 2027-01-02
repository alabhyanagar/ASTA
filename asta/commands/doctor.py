"""`asta doctor` CLI: environment checks with exact fix commands."""
from __future__ import annotations

import json

import click

from asta.commands.common import EXIT_FAILED, EXIT_SUCCESS
from asta.doctor import run_doctor
from asta.models import resolve_workspace_path


@click.command("doctor")
@click.option("--port", default=8000, type=click.IntRange(1, 65535),
              show_default=True, help="Port to check for `asta serve`.")
@click.option("--wheel", "check_wheel", is_flag=True, default=False,
              help="Also run the wheel build smoke (builds into a temp dir).")
@click.option("--json", "json_mode", is_flag=True, help="Output structured JSON.")
def sta_doctor(port: int = 8000, check_wheel: bool = False,
               json_mode: bool = False) -> None:
    """Check Python/Docker/images/ports/disk; print exact fix commands."""
    result = run_doctor(workspace=resolve_workspace_path(), port=port,
                        check_wheel=check_wheel)
    if json_mode:
        click.echo(json.dumps(result, indent=2))
    else:
        marks = {"ok": "OK  ", "warn": "WARN", "fail": "FAIL"}
        for check in result["checks"]:
            click.echo(f"[{marks[check['status']]}] {check['name']}: "
                       f"{check['detail']}")
            if check["fix"]:
                click.echo(f"       fix: {check['fix']}")
        click.echo(f"Doctor: {result['summary']}")
    raise SystemExit(EXIT_SUCCESS if result["ok"] else EXIT_FAILED)
