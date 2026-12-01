"""Live mixed unit/API M1 release benchmark using the isolated Docker worker."""

from __future__ import annotations

import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from asta.cli import cli
from asta.models import Project
from asta.worker.docker_sandbox import DockerSandbox
from asta.worker.runner import WorkerRunner, compute_source_tree_hash

SECRET = "ASTA_BUG_GARDEN_SECRET_CANARY_7e9c"


class _BugGardenHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        token = self.headers.get("Authorization", "")
        body = json.dumps({"ok": False, "echo": token}).encode("utf-8")
        self.send_response(500)
        self.send_header("Content-Type", "application/json")
        self.send_header("Set-Cookie", f"session={SECRET}")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, _format: str, *_args: Any) -> None:
        pass


def _tree_hash(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        relative = path.relative_to(root).as_posix()
        digest.update(relative.encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


@pytest.fixture
def bug_garden_server():
    server = ThreadingHTTPServer(("0.0.0.0", 0), _BugGardenHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.fixture(scope="module")
def require_m1c_docker() -> None:
    sandbox = DockerSandbox(image="asta-worker:1.0", pull_policy="never")
    try:
        available = sandbox.is_available
    finally:
        sandbox.cleanup()
    if not available:
        pytest.skip("M1c Bug Garden requires the Linux Docker daemon and local asta-worker:1.0 image")


@pytest.mark.usefixtures("require_m1c_docker")
def test_mixed_unit_api_bug_garden_cli_report_and_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bug_garden_server: int
) -> None:
    source = tmp_path / "bug-garden-project"
    workspace = tmp_path / "asta-workspace"
    source.mkdir()
    workspace.mkdir()
    (source / "tests").mkdir()
    (source / "tests" / "test_planted_bug.py").write_text(
        "def test_planted_unit_defect():\n    assert 2 + 2 == 5\n", encoding="utf-8"
    )
    (source / "pyproject.toml").write_text(
        '[project]\nname = "bug-garden"\nversion = "0.1.0"\nrequires-python = ">=3.12"\n'
        '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n',
        encoding="utf-8",
    )
    (source / "openapi.yaml").write_text(
        "openapi: 3.0.3\ninfo:\n  title: Bug Garden\n  version: 1.0.0\n"
        "paths:\n  /api/contract:\n    get:\n      responses:\n"
        "        '200':\n          description: expected success\n",
        encoding="utf-8",
    )
    (source / "asta.toml").write_text(
        'schema_version = 1\n\n[project]\nname = "bug-garden"\nsource = "."\n\n'
        '[scope]\ntypes = ["unit", "api"]\nrisk_approval = "high"\n\n'
        '[execution]\ntimeout_seconds = 60\nmax_workers = 1\n\n'
        '[api]\nallow_private_targets = true\nopenapi_spec = "openapi.yaml"\n'
        'credential_reference = "os-keyring:asta-api:bug-garden"\n'
        'assertions = [{ id = "planted-api-defect", path = "/api/assert", expected_status = 200 }]\n',
        encoding="utf-8",
    )

    source_hash_before = compute_source_tree_hash(source)
    full_source_hash_before = _tree_hash(source)
    monkeypatch.chdir(workspace)

    from asta.commands import run as run_command

    original_runner = WorkerRunner

    class _KeyringWorkerRunner(original_runner):
        def __init__(self, workspace_path, **kwargs):
            kwargs["keyring_backend"] = {("asta-api", "bug-garden"): SECRET}
            super().__init__(workspace_path, **kwargs)

    monkeypatch.setattr(run_command, "WorkerRunner", _KeyringWorkerRunner)
    cli_runner = CliRunner()
    target = f"http://host.docker.internal:{bug_garden_server}"

    add = cli_runner.invoke(cli, ["project", "add", str(source), "--types", "unit,api"], input="y\n")
    assert add.exit_code == 0, add.output
    inspect = cli_runner.invoke(cli, ["inspect", str(source)])
    assert inspect.exit_code == 0, inspect.output
    plan = cli_runner.invoke(
        cli, ["plan", str(source), "--target-url", target, "--openapi-spec", "openapi.yaml"]
    )
    assert plan.exit_code == 0, plan.output
    assert "API Contract Testing (Schemathesis)" in plan.output
    assert "API Assertion Testing (HTTPX)" in plan.output
    approve = cli_runner.invoke(cli, ["approve", str(source), "--confirm-all"])
    assert approve.exit_code == 0, approve.output

    run = cli_runner.invoke(cli, ["run", str(source)])
    assert run.exit_code == 1, run.output
    assert "Overall Verdict: Failures found" in run.output
    assert "pytest_unit: Failed" in run.output
    assert "schemathesis_api: Failed" in run.output
    assert "httpx_api_assert: Failed" in run.output
    assert "Source Unchanged: True" in run.output
    assert SECRET not in run.output
    assert compute_source_tree_hash(source) == source_hash_before
    assert _tree_hash(source) == full_source_hash_before

    project = Project.load(str(source.resolve()), workspace)
    assert project is not None
    summaries = [json.loads(path.read_text(encoding="utf-8")) for path in project.get_runs_dir(workspace).glob("run_*.json")]
    summary = next(item for item in summaries if item["verdict"] == "Failures found")
    summary_text = json.dumps(summary)
    assert SECRET not in summary_text
    assert summary["source_unchanged"] is True
    assert summary["checks_total"] == 3
    assert summary["failed_count"] == 3

    report = cli_runner.invoke(cli, ["report", str(source), "--run-id", summary["run_id"]])
    assert report.exit_code == 0, report.output
    report_dir = workspace / "reports" / summary["run_id"]
    before = {path.name: path.read_bytes() for path in report_dir.iterdir() if path.is_file()}
    assert {"report.json", "report_unit.md", "report_api.md", "report_consolidated.md"} <= set(before)
    report_json = json.loads(before["report.json"])
    assert report_json["schema_version"] == "1.0.0"
    assert report_json["verdict"] == "Failures found"
    assert all(SECRET.encode() not in content for content in before.values())

    replay = cli_runner.invoke(
        cli, ["report", str(source), "--run-id", summary["run_id"], "--replay"]
    )
    assert replay.exit_code == 0, replay.output
    assert "no worker was started" in replay.output.lower()
    after = {path.name: path.read_bytes() for path in report_dir.iterdir() if path.is_file()}
    assert after == before

