"""Live Docker E2E verification tests for M3a self-healing (skipped if Docker/image absent)."""

from __future__ import annotations

import json
import shutil
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from asta.cli import cli
from asta.draft_manifest import (
    DRAFT_MANIFEST_FILENAME,
    DraftFileEntry,
    DraftManifest,
    compute_draft_dir_hashes,
)
from asta.worker.docker_sandbox import DockerSandbox

PASSING_FIXTURE = (
    Path(__file__).resolve().parent.parent / "ASTA_Smoke_Fixtures" / "projects" / "passing_python"
)
FAILING_FIXTURE = (
    Path(__file__).resolve().parent.parent
    / "ASTA_Smoke_Fixtures"
    / "projects"
    / "controlled_failure_python"
)


def _require_docker_worker(tmp_path: Path) -> None:
    probe = DockerSandbox(
        image="asta-worker:1.0",
        pull_policy="never",
        artifact_dir=tmp_path / "probe-scratch",
    )
    try:
        if not probe.is_available:
            pytest.skip("M3a Docker E2E skipped: start Docker Desktop WSL2 + build 'asta-worker:1.0'.")
    finally:
        probe.cleanup()


def _start_heal_mock_openai(fixed_content: str) -> tuple[ThreadingHTTPServer, int, list[dict[str, Any]]]:
    recorded: list[dict[str, Any]] = []

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8", errors="replace"))
            recorded.append(body)
            payload = {
                "suspected_cause": "test_import",
                "diagnosis_summary": "Replaced missing import with smoke_app.pricing",
                "patches": [
                    {
                        "path": "tests/test_ai_pricing_heal.py",
                        "content": fixed_content,
                        "change_summary": "Fix import module path",
                    }
                ],
            }
            raw = json.dumps(
                {
                    "id": "chatcmpl-m3a",
                    "object": "chat.completion",
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": json.dumps(payload)},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 20, "completion_tokens": 25, "total_tokens": 45},
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, format: str, *args: object) -> None:
            return

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, int(srv.server_address[1]), recorded


def test_m3a_live_docker_heal_broken_import_and_execute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _require_docker_worker(tmp_path)
    if not PASSING_FIXTURE.is_dir():
        pytest.skip("passing_python fixture not found")

    ws = tmp_path / "ws"
    ws.mkdir()
    proj = tmp_path / "passing_python"
    shutil.copytree(PASSING_FIXTURE, proj)

    draft_dir = proj / ".asta" / "drafts" / "broken_import"
    (draft_dir / "tests").mkdir(parents=True)
    broken_content = (
        "from smoke_app.nonexistent import calculate_line_total_cents\n\n"
        "def test_ai_pricing_calculation() -> None:\n"
        "    assert calculate_line_total_cents(250, 4) == 1000\n"
    )
    fixed_content = (
        "from smoke_app.pricing import calculate_line_total_cents\n\n"
        "def test_ai_pricing_calculation() -> None:\n"
        "    assert calculate_line_total_cents(250, 4) == 1000\n"
    )
    (draft_dir / "tests" / "test_ai_pricing_heal.py").write_text(broken_content, encoding="utf-8")
    all_h, bundle = compute_draft_dir_hashes(draft_dir)
    manifest = DraftManifest(
        plan_hash="broken_import",
        generator_mode="ai_draft",
        ai_enabled=True,
        bundle_sha256=bundle,
        all_file_hashes=all_h,
        files=[
            DraftFileEntry(
                path="tests/test_ai_pricing_heal.py",
                sha256=all_h["tests/test_ai_pricing_heal.py"],
                size_bytes=len(broken_content.encode("utf-8")),
                stack="python",
                assertion_count=1,
            )
        ],
    )
    (draft_dir / DRAFT_MANIFEST_FILENAME).write_text(
        manifest.model_dump_json(indent=2), encoding="utf-8"
    )

    srv, port, _recorded = _start_heal_mock_openai(fixed_content)
    monkeypatch.chdir(ws)
    monkeypatch.setenv("ASTA_AI_API_KEY", "dummy-m3a-key")
    runner = CliRunner()
    try:
        assert (
            runner.invoke(
                cli,
                ["ai", "setup", "--endpoint", f"http://127.0.0.1:{port}/v1", "--model", "m3a-test", "--yes", "--allow-remote", "--no-preview-confirm", "--json"],
            ).exit_code
            == 0
        )
        assert (
            runner.invoke(
                cli, ["project", "add", str(proj), "--confirm-ownership", "--types", "unit", "--json"]
            ).exit_code
            == 0
        )
        heal_res = runner.invoke(
            cli,
            ["heal", str(proj), "--draft-dir", str(draft_dir), "--max-attempts", "3", "--yes", "--json"],
        )
        assert heal_res.exit_code == 0, heal_res.output
        heal_data = json.loads(heal_res.stdout or heal_res.output)["data"]
        assert heal_data["outcome"] == "healed"
        assert heal_data["attempts_used"] <= 3
        assert heal_data["source_unchanged"] is True
        assert heal_data["bundle_sha256_after"] != bundle

        run_res = runner.invoke(
            cli,
            [
                "test",
                str(proj),
                "--types",
                "unit",
                "--no-ai",
                "--include-drafts",
                str(draft_dir),
                "--allow-ai-drafts",
                "--json",
            ],
        )
        assert run_res.exit_code == 0, run_res.output
        run_data = json.loads(run_res.stdout or run_res.output)["data"]
        assert run_data["verdict"] == "Passed in tested scope"
    finally:
        srv.shutdown()
        srv.server_close()


def test_m3a_live_docker_heal_halts_on_app_bug(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _require_docker_worker(tmp_path)
    if not FAILING_FIXTURE.is_dir():
        pytest.skip("controlled_failure_python fixture not found")

    ws = tmp_path / "ws"
    ws.mkdir()
    proj = tmp_path / "controlled_failure_python"
    shutil.copytree(FAILING_FIXTURE, proj)

    draft_dir = proj / ".asta" / "drafts" / "app_bug"
    (draft_dir / "tests").mkdir(parents=True)
    draft_code = (
        "from smoke_app.pricing import calculate_line_total_cents\n\n"
        "def test_ai_catches_bug() -> None:\n"
        "    assert calculate_line_total_cents(250, 4) == -999\n"
    )
    (draft_dir / "tests" / "test_ai_app_bug.py").write_text(draft_code, encoding="utf-8")
    all_h, bundle = compute_draft_dir_hashes(draft_dir)
    manifest = DraftManifest(
        plan_hash="app_bug",
        generator_mode="ai_draft",
        ai_enabled=True,
        bundle_sha256=bundle,
        all_file_hashes=all_h,
        files=[
            DraftFileEntry(
                path="tests/test_ai_app_bug.py",
                sha256=all_h["tests/test_ai_app_bug.py"],
                size_bytes=len(draft_code.encode("utf-8")),
                stack="python",
                assertion_count=1,
            )
        ],
    )
    (draft_dir / DRAFT_MANIFEST_FILENAME).write_text(
        manifest.model_dump_json(indent=2), encoding="utf-8"
    )

    monkeypatch.chdir(ws)
    runner = CliRunner()
    assert (
        runner.invoke(
            cli, ["project", "add", str(proj), "--confirm-ownership", "--types", "unit", "--json"]
        ).exit_code
        == 0
    )
    heal_res = runner.invoke(
        cli,
        ["heal", str(proj), "--draft-dir", str(draft_dir), "--no-ai", "--json"],
    )
    assert heal_res.exit_code == 1, heal_res.output
    data = json.loads(heal_res.stdout or heal_res.output)["data"]
    assert data["outcome"] == "halted_app_bug"
    assert len(data["app_bug_findings"]) >= 1
    assert data["bundle_sha256_after"] == bundle
    assert (draft_dir / "tests" / "test_ai_app_bug.py").read_text(encoding="utf-8") == draft_code
