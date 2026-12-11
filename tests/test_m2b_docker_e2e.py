"""Live Docker E2E verification for M2b (skipped if Docker or images absent).

Proves, against real containers:
- measured pytest coverage lands in the run summary and report (ASTA-210), and
- the offline security worker finds blocking semgrep/pip-audit findings and
  leaves coverage honestly "not measured" on a security-only run (ASTA-213).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from asta.cli import cli
from asta.worker.docker_sandbox import DockerSandbox

PASSING_FIXTURE = (
    Path(__file__).resolve().parent.parent
    / "ASTA_Smoke_Fixtures"
    / "projects"
    / "passing_python"
)


def _require_docker_and_images(tmp_path: Path, *images: str) -> None:
    for image in images:
        probe = DockerSandbox(
            image=image, pull_policy="never", artifact_dir=tmp_path / "probe-scratch"
        )
        try:
            if not probe.is_available:
                pytest.skip(f"Docker daemon unreachable or image '{image}' not built locally")
        finally:
            probe.cleanup()


def _latest_run_json(ws: Path) -> dict:
    runs = sorted(ws.rglob("run_*.json"), key=lambda p: (p.stat().st_mtime, p.name))
    assert runs, "no run summary persisted"
    return json.loads(runs[-1].read_text(encoding="utf-8"))


def test_coverage_measured_docker_e2e(tmp_path: Path, monkeypatch) -> None:
    _require_docker_and_images(tmp_path, "asta-worker:1.0")
    if not PASSING_FIXTURE.exists():
        pytest.skip("passing_python smoke fixture not found")

    import shutil

    fixture_copy = tmp_path / "passing_python"
    shutil.copytree(PASSING_FIXTURE, fixture_copy)

    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.chdir(ws)
    runner = CliRunner()

    result = runner.invoke(
        cli,
        ["test", str(fixture_copy), "--confirm-ownership", "--types", "unit", "--json"],
    )
    assert result.exit_code == 0, result.output
    run = _latest_run_json(ws)
    assert run["coverage"] is not None
    assert run["coverage"]["tool"] == "pytest-cov"
    assert 0.0 < run["coverage"]["line_rate"] <= 1.0
    assert "coverage" not in run["unmeasured"]

    report_files = sorted(ws.rglob("report.json"), key=lambda p: (p.stat().st_mtime, str(p)))
    assert report_files, "expected generated report.json"
    report = json.loads(report_files[-1].read_text(encoding="utf-8"))
    assert report["coverage"]["line_rate"] == pytest.approx(run["coverage"]["line_rate"])
    assert "coverage" not in report["unmeasured_metrics"]


def test_security_worker_docker_e2e(tmp_path: Path, monkeypatch) -> None:
    _require_docker_and_images(tmp_path, "asta-worker:1.0", "asta-worker-security:1.1")

    proj = tmp_path / "proj"
    (proj / "src").mkdir(parents=True)
    (proj / "src" / "bad.py").write_text(
        "def run(expr):\n    return eval(expr)\n\npassword = 'hunter2'\n", encoding="utf-8"
    )
    # Fake AWS-style key for gitleaks (non-example shape; gitleaks allowlists
    # the published AWS documentation example key); never a real secret.
    (proj / "src" / "keys.py").write_text(
        'aws_key = "AKIAZZZZ1234ABCD5678"\n', encoding="utf-8"
    )
    (proj / "package-lock.json").write_text(
        json.dumps(
            {
                "name": "demo",
                "lockfileVersion": 3,
                "packages": {
                    "": {"name": "demo"},
                    "node_modules/lodash": {"version": "4.17.4"},
                },
            }
        ),
        encoding="utf-8",
    )
    (proj / "requirements.txt").write_text("requests==2.19.0\n", encoding="utf-8")
    (proj / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    (proj / "tests").mkdir()
    (proj / "tests" / "test_bad.py").write_text(
        "def test_bad():\n    assert True\n", encoding="utf-8"
    )

    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.chdir(ws)
    runner = CliRunner()

    result = runner.invoke(
        cli,
        ["test", str(proj), "--confirm-ownership", "--types", "security", "--json"],
    )
    # sta_test reports the run outcome in JSON; failures are expected here.
    assert result.exit_code in (0, 1), result.output
    run = _latest_run_json(ws)

    by_cap = {c["capability_id"]: c for c in run["checks"]}
    assert by_cap["security_sast"]["status"] == "Failed"
    assert by_cap["security_sca"]["status"] == "Failed"
    # Final-review C1: every shipped scanner must actually run in the image.
    assert by_cap["security_secrets"]["status"] == "Failed"
    assert by_cap["security_osv"]["status"] == "Failed"

    findings = run.get("security_findings") or []
    rule_ids = {f.get("rule_id") for f in findings}
    advisory_ids = {f.get("advisory_id") for f in findings}
    tools = {f.get("tool") for f in findings}
    assert "asta.python.eval-call" in rule_ids
    assert "PYSEC-2018-28" in advisory_ids
    assert "gitleaks" in tools
    assert "bandit" in tools
    assert "GHSA-35jh-r3h4-6jhm" in advisory_ids or "lodash" in {
        f.get("package_name") for f in findings
    }
    # The planted secrets must never appear in persisted findings/reports.
    assert "AKIAZZZZ1234ABCD5678" not in json.dumps(findings)
    assert "hunter2" not in json.dumps(findings)

    # Security-only run honestly has no coverage measurement.
    assert run.get("coverage") is None
    assert run["unmeasured"].get("coverage") == "not measured"

    # Scan report stored as attempt evidence.
    sast_attempt = by_cap["security_sast"]["attempts"][0]
    assert "scan_report" in sast_attempt["artifacts"]

    reports = sorted(ws.rglob("report.json"), key=lambda p: (p.stat().st_mtime, str(p)))
    assert reports
    report = json.loads(reports[-1].read_text(encoding="utf-8"))
    kinds = {f["kind"] for f in report["findings"]}
    assert "security_finding" in kinds


def test_quality_gate_breach_exits_1_docker_e2e(tmp_path: Path, monkeypatch) -> None:
    """Gate breach must reach the CLI exit code (test-reviewer #2)."""
    _require_docker_and_images(tmp_path, "asta-worker:1.0")
    if not PASSING_FIXTURE.exists():
        pytest.skip("passing_python smoke fixture not found")

    import shutil

    proj = tmp_path / "passing_python"
    shutil.copytree(PASSING_FIXTURE, proj)
    (proj / "asta.toml").write_text(
        'schema_version = 1\n'
        f'[project]\nname = "passing_python"\nsource = "{proj.as_posix()}"\n'
        '[scope]\ntypes = ["unit"]\nrisk_approval = "low"\n'
        '[execution]\ntimeout_seconds = 300\nmax_workers = 1\n'
        '[quality_gates]\ncoverage_threshold = 99.9\n',
        encoding="utf-8",
    )

    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.chdir(ws)
    runner = CliRunner()
    assert runner.invoke(
        cli, ["project", "add", str(proj), "--types", "unit"], input="y\n"
    ).exit_code == 0
    assert runner.invoke(cli, ["inspect", str(proj)]).exit_code == 0
    assert runner.invoke(cli, ["plan", str(proj)]).exit_code == 0
    assert runner.invoke(cli, ["approve", str(proj), "--confirm-all"]).exit_code == 0
    run_res = runner.invoke(cli, ["run", str(proj)])
    assert run_res.exit_code == 1, run_res.output
    run = _latest_run_json(ws)
    assert run["quality_disposition"] == "Rejected"
    assert run["quality_gates"]["passed"] is False
