"""ASTA diff command: compare two runs to show regressions, fixes, and duration deltas."""

from __future__ import annotations

from pathlib import Path

import click

from asta.commands.common import (
    EXIT_BLOCKED_OR_INVALID,
    EXIT_SUCCESS,
    AstaCliError,
    finish_command,
    resolve_project_for_cli,
)
from asta.models import resolve_workspace_path
from asta.reporting import ReportComposer, ReportError


@click.command("diff", help="Compare two runs to show regressions, fixed tests, and duration deltas")
@click.argument("run_a", type=str, required=True)
@click.argument("run_b", type=str, required=True)
@click.option("--project", "project_path", type=str, default=None, help="Project path (optional)")
@click.option("--json", "json_mode", is_flag=True, help="Output structured JSON")
def sta_diff(run_a: str, run_b: str, project_path: str | None, json_mode: bool) -> None:
    """Compare two runs to show regressions, fixed tests, and duration deltas."""
    workspace_path = resolve_workspace_path()

    composer = ReportComposer(workspace_path)

    try:
        if project_path:
            project, _ = resolve_project_for_cli(
                project_path, workspace_path, json_mode=json_mode, command="diff"
            )
            run_a_data = _load_run(composer, run_a, project.source_path)
            run_b_data = _load_run(composer, run_b, project.source_path)
            project_name = project.name
        else:
            run_a_data, project_a = _load_run_with_project(composer, run_a)
            if not run_a_data:
                raise AstaCliError(
                    f"Run {run_a} not found. Specify --project or run 'asta status --list'.",
                    exit_code=EXIT_BLOCKED_OR_INVALID,
                    status="not_found",
                    error_code="run_not_found",
                    command="diff",
                )
            project_source = project_a.get("source_path")
            project_name = project_a.get("name", "unknown")
            run_b_data = _load_run(composer, run_b, project_source)
    except ReportError as exc:
        raise AstaCliError(
            str(exc),
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="ambiguous",
            error_code="ambiguous_run_reference",
            command="diff",
        ) from exc

    if not run_a_data:
        raise AstaCliError(
            f"Run {run_a} not found for project {project_name}",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="not_found",
            error_code="run_not_found",
            command="diff",
        )

    if not run_b_data:
        raise AstaCliError(
            f"Run {run_b} not found for project {project_name}",
            exit_code=EXIT_BLOCKED_OR_INVALID,
            status="not_found",
            error_code="run_not_found",
            command="diff",
        )

    # Compare runs
    diff_result = _diff_runs(run_a_data, run_b_data)

    if json_mode:
        finish_command(
            json_mode=json_mode,
            command="diff",
            status="completed",
            exit_code=EXIT_SUCCESS,
            data=diff_result,
        )
        return

    # Human-readable output
    label_a = (
        f"{run_a_data['run_name']} ({run_a_data.get('run_id', run_a)})"
        if run_a_data.get("run_name")
        else str(run_a_data.get("run_id", run_a))
    )
    label_b = (
        f"{run_b_data['run_name']} ({run_b_data.get('run_id', run_b)})"
        if run_b_data.get("run_name")
        else str(run_b_data.get("run_id", run_b))
    )
    click.echo(f"Run Comparison: {label_a} → {label_b}")
    click.echo(f"Project: {project_name}")
    click.echo()

    # Summary
    click.echo("=== Summary ===")
    click.echo(f"  Regressions (passed→failed): {len(diff_result['regressions'])}")
    click.echo(f"  Fixes (failed→passed): {len(diff_result['fixes'])}")
    click.echo(f"  New flaky: {len(diff_result['new_flaky'])}")
    click.echo(f"  Resolved flaky: {len(diff_result['resolved_flaky'])}")
    click.echo(f"  New tests: {len(diff_result['new_tests'])}")
    click.echo(f"  Removed tests: {len(diff_result['removed_tests'])}")
    click.echo(f"  Duration delta: {diff_result['total_duration_delta']:.2f}s")
    cov = diff_result.get("coverage_delta", {})
    if cov.get("delta") is not None:
        click.echo(
            f"  Coverage (line): {cov['run_a_line_rate'] * 100:.1f}% → "
            f"{cov['run_b_line_rate'] * 100:.1f}% ({cov['delta'] * 100:+.1f} pts)"
        )
    else:
        click.echo("  Coverage (line): not measured")
    click.echo()

    if diff_result['regressions']:
        click.echo("=== Regressions (Passed → Failed) ===")
        for item in diff_result['regressions']:
            click.echo(f"  ✗ {item['check_key']} ({item['test_type']})")
            click.echo(f"    Run A: {item['run_a_status']} ({item['run_a_duration']:.2f}s)")
            click.echo(f"    Run B: {item['run_b_status']} ({item['run_b_duration']:.2f}s)")
            if item.get('run_b_reason'):
                click.echo(f"    Reason: {item['run_b_reason']}")
        click.echo()

    if diff_result['fixes']:
        click.echo("=== Fixes (Failed → Passed) ===")
        for item in diff_result['fixes']:
            click.echo(f"  ✓ {item['check_key']} ({item['test_type']})")
            click.echo(f"    Run A: {item['run_a_status']} ({item['run_a_duration']:.2f}s)")
            click.echo(f"    Run B: {item['run_b_status']} ({item['run_b_duration']:.2f}s)")
        click.echo()

    if diff_result['duration_changes']:
        click.echo("=== Significant Duration Changes (>10%) ===")
        for item in diff_result['duration_changes']:
            direction = "↑" if item['delta'] > 0 else "↓"
            click.echo(f"  {direction} {item['check_key']}: {item['run_a_duration']:.2f}s → {item['run_b_duration']:.2f}s ({item['delta_pct']:+.1f}%)")
        click.echo()

    finish_command(
        json_mode=json_mode,
        command="diff",
        status="completed",
        exit_code=EXIT_SUCCESS,
        data=diff_result,
    )


def _load_run_with_project(
    composer: ReportComposer, run_id: str
) -> tuple[dict | None, dict | None]:
    """Find a run by exact run_id, exact run_name, or run_id prefix across projects."""
    selected = composer.select_run(run_id=run_id)
    if selected is not None:
        return selected
    return None, None


def _load_run(
    composer: ReportComposer, run_id: str, project_source: str | Path | None
) -> dict | None:
    """Load run data from ReportComposer (supports exact run_id, run_name, or run_id prefix)."""
    selected = composer.select_run(run_id=run_id, project_path=project_source)
    if selected is not None:
        return selected[0]
    return None


def _diff_runs(run_a: dict, run_b: dict) -> dict:
    """Compare two run summaries and return diff."""
    # Build check maps by check_key
    checks_a = {c["check_key"]: c for c in run_a.get("checks", [])}
    checks_b = {c["check_key"]: c for c in run_b.get("checks", [])}

    all_keys = set(checks_a.keys()) | set(checks_b.keys())

    regressions = []
    fixes = []
    new_flaky = []
    resolved_flaky = []
    new_tests = []
    removed_tests = []
    duration_changes = []

    total_duration_a = sum(_get_check_duration(c) for c in run_a.get("checks", []))
    total_duration_b = sum(_get_check_duration(c) for c in run_b.get("checks", []))

    for key in all_keys:
        check_a = checks_a.get(key)
        check_b = checks_b.get(key)

        if check_a is None:
            new_tests.append({
                "check_key": key,
                "test_type": check_b.get("test_type", "unknown"),
                "status": check_b.get("status"),
            })
            continue
        if check_b is None:
            removed_tests.append({
                "check_key": key,
                "test_type": check_a.get("test_type", "unknown"),
                "status": check_a.get("status"),
            })
            continue

        status_a = check_a.get("status")
        status_b = check_b.get("status")

        # Duration comparison
        duration_a = _get_check_duration(check_a)
        duration_b = _get_check_duration(check_b)

        if duration_a > 0 and duration_b > 0:
            delta = duration_b - duration_a
            delta_pct = (delta / duration_a) * 100 if duration_a > 0 else 0
            if abs(delta_pct) >= 10:  # 10% threshold
                duration_changes.append({
                    "check_key": key,
                    "test_type": check_b.get("test_type", check_a.get("test_type")),
                    "run_a_duration": duration_a,
                    "run_b_duration": duration_b,
                    "delta": delta,
                    "delta_pct": delta_pct,
                })

        # Status transitions
        if status_a == "Passed" and status_b in ("Failed", "Error"):
            regressions.append({
                "check_key": key,
                "test_type": check_b.get("test_type", check_a.get("test_type")),
                "run_a_status": status_a,
                "run_b_status": status_b,
                "run_a_duration": duration_a,
                "run_b_duration": duration_b,
                "run_b_reason": check_b.get("reason"),
            })
        elif status_a in ("Failed", "Error") and status_b == "Passed":
            fixes.append({
                "check_key": key,
                "test_type": check_b.get("test_type", check_a.get("test_type")),
                "run_a_status": status_a,
                "run_b_status": status_b,
                "run_a_duration": duration_a,
                "run_b_duration": duration_b,
            })
        elif status_a != "Flaky" and status_b == "Flaky":
            new_flaky.append({
                "check_key": key,
                "test_type": check_b.get("test_type", check_a.get("test_type")),
                "run_a_status": status_a,
                "run_b_status": status_b,
            })
        elif status_a == "Flaky" and status_b != "Flaky":
            resolved_flaky.append({
                "check_key": key,
                "test_type": check_b.get("test_type", check_a.get("test_type")),
                "run_a_status": status_a,
                "run_b_status": status_b,
            })

    def _line_rate(run: dict) -> float | None:
        cov = run.get("coverage")
        if isinstance(cov, dict):
            rate = cov.get("line_rate")
            if isinstance(rate, (int, float)) and 0.0 <= float(rate) <= 1.0:
                return float(rate)
        return None

    def _branch_rate(run: dict) -> float | None:
        cov = run.get("coverage")
        if isinstance(cov, dict):
            rate = cov.get("branch_rate")
            if isinstance(rate, (int, float)) and 0.0 <= float(rate) <= 1.0:
                return float(rate)
        return None

    rate_a, rate_b = _line_rate(run_a), _line_rate(run_b)
    branch_a, branch_b = _branch_rate(run_a), _branch_rate(run_b)

    if rate_a is None or rate_b is None:
        coverage_delta: dict = {
            "run_a_line_rate": rate_a,
            "run_b_line_rate": rate_b,
            "delta": None,
            "status": "not measured",
        }
    else:
        coverage_delta = {
            "run_a_line_rate": rate_a,
            "run_b_line_rate": rate_b,
            "delta": rate_b - rate_a,
            "status": "measured",
        }
        if branch_a is not None and branch_b is not None:
            coverage_delta["branch_delta"] = branch_b - branch_a
            coverage_delta["run_a_branch_rate"] = branch_a
            coverage_delta["run_b_branch_rate"] = branch_b

    return {
        "run_a": run_a.get("run_id"),
        "run_a_name": run_a.get("run_name"),
        "run_b": run_b.get("run_id"),
        "run_b_name": run_b.get("run_name"),
        "coverage_delta": coverage_delta,
        "regressions": regressions,
        "fixes": fixes,
        "new_flaky": new_flaky,
        "resolved_flaky": resolved_flaky,
        "new_tests": new_tests,
        "removed_tests": removed_tests,
        "duration_changes": duration_changes,
        "total_duration_delta": total_duration_b - total_duration_a,
    }


def _get_check_duration(check: dict) -> float:
    """Extract duration from check's latest attempt."""
    attempts = check.get("attempts", [])
    if not attempts:
        return 0.0
    val = attempts[-1].get("duration_seconds")
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val)
    return 0.0
