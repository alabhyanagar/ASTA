"""CLI contract tests for `asta publish` opt-in, dry-run, allowlist, and redacted PR summary."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from click.testing import CliRunner

from asta.cli import cli
from asta.commands.run import _generate_pr_summary
from asta.models import Project, project_add_command


def _seed_project_and_run(tmp_path: Path) -> tuple[Path, Project, str]:
    ws = tmp_path / "ws"
    proj_dir = tmp_path / "proj"
    proj_dir.mkdir(parents=True)
    (proj_dir / "asta.toml").write_text(
        """
schema_version = 1

[project]
name = "demo"
source = "."

[scope]
types = ["unit"]
risk_approval = "low"

[execution]
timeout_seconds = 60
max_workers = 1

[integrations]
allowed_repos = ["org/repo"]
allowed_issue_projects = ["org/repo"]
credential_ref = "env:MISSING_TOKEN_XYZ"
""",
        encoding="utf-8",
    )
    proj = project_add_command(str(proj_dir), scope_types=["unit"], confirm_ownership=True, workspace_path=ws)
    assert isinstance(proj, Project)
    run_id = "run_pub000000001"
    runs_dir = proj.get_runs_dir(ws)
    runs_dir.mkdir(parents=True, exist_ok=True)
    (runs_dir / f"{run_id}.json").write_text(
        json.dumps(
            {
                "run_id": run_id,
                "project_id": proj.id,
                "project_name": proj.name,
                "status": "failed",
                "overall_verdict": "Failures found",
                "quality_disposition": "Rejected",
                "scope_types": ["unit"],
                "plan_revision": 1,
                "content_hash": "abc",
                "started_at": "2026-12-23T00:00:00Z",
                "completed_at": "2026-12-23T00:00:05Z",
                "checks": [
                    {
                        "check_id": "chk_1",
                        "check_key": "Check(test_level=unit)",
                        "capability_id": "pytest_unit",
                        "test_type": "unit",
                        "status": "Failed",
                        "reason": "Assertion failed with Bearer secret_cli_tok_123",
                        "attempts": [],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return ws, proj, run_id


def test_publish_requires_opt_in_and_blocks_unallowlisted_target(tmp_path: Path, monkeypatch) -> None:
    ws, _proj, run_id = _seed_project_and_run(tmp_path)
    monkeypatch.chdir(ws)
    runner = CliRunner()

    # Neither --publish nor --dry-run -> blocked exit 2.
    r1 = runner.invoke(
        cli, ["publish", "pr", "--provider", "github", "--target", "org/repo", "--pr", "1", "--run-id", run_id, "--json"]
    )
    assert r1.exit_code == 2
    assert "publish_opt_in_required" in r1.output

    # Unallowlisted target with --publish -> blocked.
    r2 = runner.invoke(
        cli,
        ["publish", "pr", "--provider", "github", "--target", "evil/other", "--pr", "1", "--run-id", run_id, "--publish", "--json"],
    )
    assert r2.exit_code == 2
    assert "publish_policy_denied" in r2.output

    # Missing credential with --publish on allowlisted target -> blocked.
    r3 = runner.invoke(
        cli,
        ["publish", "issues", "--provider", "github", "--target", "org/repo", "--run-id", run_id, "--publish", "--json"],
    )
    assert r3.exit_code == 2
    assert "publish_policy_denied" in r3.output

    # Dry-run succeeds with zero outbound HTTP calls.
    r4 = runner.invoke(
        cli,
        ["publish", "pr", "--provider", "github", "--target", "org/repo", "--pr", "1", "--run-id", run_id, "--dry-run", "--annotations", "--status-gate", "--json"],
    )
    assert r4.exit_code == 0
    payload = json.loads(r4.output)
    assert payload["data"]["dry_run"] is True
    assert payload["data"]["results"][0]["action"] == "dry_run"


def test_generate_pr_summary_redacts_secrets(tmp_path: Path) -> None:
    fake = SimpleNamespace(
        run_id="run_redact00001",
        project_name="demo",
        verdict="Failures found",
        quality_disposition="Rejected",
        checks_total=1,
        passed_count=0,
        failed_count=1,
        flaky_count=0,
        skipped_count=0,
        blocked_count=0,
        unsupported_count=0,
        inconclusive_count=0,
        error_count=0,
        checks=[
            {
                "check_key": "api",
                "capability_id": "httpx",
                "status": "Failed",
                "reason": "Authorization: Bearer super_secret_987654",
            }
        ],
    )
    _generate_pr_summary(fake, tmp_path)
    out_dir = tmp_path / "reports" / "run_redact00001"
    j = (out_dir / "pr_summary.json").read_text(encoding="utf-8")
    m = (out_dir / "pr_summary.md").read_text(encoding="utf-8")
    assert "super_secret_987654" not in j
    assert "super_secret_987654" not in m
    assert "[REDACTED]" in j
    assert "[REDACTED]" in m


def test_run_publish_requires_ci_mode_before_execution(tmp_path: Path, monkeypatch) -> None:
    ws, _proj, _run_id = _seed_project_and_run(tmp_path)
    monkeypatch.chdir(ws)
    runner = CliRunner()
    res = runner.invoke(cli, ["run", "--publish", "--json"])
    assert res.exit_code != 0
    assert "ci-mode" in res.output.lower() or "ci_mode" in res.output.lower()


def test_generate_pr_summary_includes_error_only_checks(tmp_path: Path) -> None:
    fake = SimpleNamespace(
        run_id="run_error_only01",
        project_name="demo",
        verdict="No result",
        quality_disposition="Needs review",
        checks_total=1,
        passed_count=0,
        failed_count=0,
        flaky_count=0,
        skipped_count=0,
        blocked_count=0,
        unsupported_count=0,
        inconclusive_count=0,
        error_count=1,
        checks=[
            {
                "check_key": "api_err",
                "capability_id": "httpx",
                "status": "Error",
                "reason": "Container exited unexpectedly",
            }
        ],
    )
    _generate_pr_summary(fake, tmp_path)
    md = (tmp_path / "reports" / "run_error_only01" / "pr_summary.md").read_text(encoding="utf-8")
    assert "api_err" in md
    assert "Container exited unexpectedly" in md
