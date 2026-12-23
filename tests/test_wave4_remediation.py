"""Targeted regression tests for Wave 4 remediation fixes."""

from __future__ import annotations

import json
import socket
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from asta.ai.advisor import recommend_plan_with_ai
from asta.ai.gap_analysis import (
    _suggest_python_integration_tests,
    _suggest_python_unit_tests,
    analyze_test_gaps,
)
from asta.ai.prompts import PlanAdvisoryPayload
from asta.ai.provider import AITask
from asta.cli import cli


def test_advisor_accepts_critical_risk_level() -> None:
    """Wave 4.2: recommend_plan_with_ai must preserve 'critical' instead of downgrading to 'low'."""

    class _FakeResult:
        parsed = PlanAdvisoryPayload(
            recommended_scope_types=["security"],
            recommended_risk_approval="critical",
            rationale="Auth flow changes require critical review ceiling.",
        )

    class _FakeClient:
        def generate_structured(self, **_kwargs: Any) -> _FakeResult:
            return _FakeResult()

    advisory = recommend_plan_with_ai(
        stacks=["python"],
        llm_client=_FakeClient(),
        ai_enabled=True,
    )
    assert advisory is not None
    assert advisory.recommended_risk_approval == "critical"


def test_gap_analysis_content_checks_pruned_walk_and_asyncio_marker(tmp_path: Path) -> None:
    """Wave 4.2: detect FastAPI/mutmut by content, skip ignored dirs, mark async integration test."""
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "sample"\n[tool.mutmut]\npaths_to_mutate = "app"\n',
        encoding="utf-8",
    )
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "service.py").write_text(
        "from fastapi import FastAPI\napp = FastAPI()\n",
        encoding="utf-8",
    )
    ignored = tmp_path / ".venv" / "pkg"
    ignored.mkdir(parents=True)
    (ignored / "aaa_ignored.py").write_text("x = 1\n", encoding="utf-8")

    result = analyze_test_gaps(str(tmp_path))
    gap_types = {g["type"] for g in result.gaps}
    assert "missing_api_tests" in gap_types
    assert "no_mutation_testing" not in gap_types

    unit_draft = _suggest_python_unit_tests(tmp_path)
    assert "aaa_ignored" not in unit_draft["content"]
    assert "service" in unit_draft["content"]

    integ_draft = _suggest_python_integration_tests(tmp_path)
    assert "@pytest.mark.asyncio" not in integ_draft["content"]
    assert "with Client(" in integ_draft["content"]


def test_test_dry_run_does_not_persist_new_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Wave 4.2: `asta test --dry-run` must not persist plan revisions or update selected plan."""
    ws = tmp_path / "ws"
    repo = tmp_path / "repo"
    ws.mkdir()
    (repo / "tests").mkdir(parents=True)
    (repo / "pyproject.toml").write_text(
        '[project]\nname = "dry"\nversion = "0.1.0"\ndependencies = ["pytest>=8.0"]\n',
        encoding="utf-8",
    )
    (repo / "tests" / "test_ok.py").write_text(
        "def test_ok() -> None:\n    assert 1 == 1\n",
        encoding="utf-8",
    )

    monkeypatch.chdir(ws)
    runner = CliRunner()
    add = runner.invoke(
        cli,
        ["project", "add", str(repo), "--confirm-ownership", "--types", "unit", "--json"],
    )
    assert add.exit_code == 0, add.output
    proj_id = json.loads(add.output)["data"]["project_id"]
    plans_dir = ws / ".asta" / "projects" / proj_id / "plans"
    before = sorted(p.name for p in plans_dir.glob("*.json")) if plans_dir.exists() else []

    dry = runner.invoke(
        cli,
        ["test", str(repo), "--types", "unit", "--dry-run", "--no-ai", "--json"],
    )
    assert dry.exit_code == 0, dry.output
    payload = json.loads(dry.output)["data"]
    assert payload["dry_run"] is True
    assert payload["persisted"] is False
    after = sorted(p.name for p in plans_dir.glob("*.json")) if plans_dir.exists() else []
    assert after == before


def test_egress_proxy_rejects_invalid_and_oversized_content_length(tmp_path: Path) -> None:
    """Wave 4.2: egress proxy returns HTTP 400 on invalid/negative and 413 on >10 MiB bodies."""
    import subprocess
    import sys
    import time

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = int(probe.getsockname()[1])

    cfg_path = tmp_path / "proxy.json"
    cfg_path.write_text(
        json.dumps({"allowed_targets": ["http://example.com"], "allowed_hosts": ["example.com"]}),
        encoding="utf-8",
    )
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "asta.worker.egress",
            "--proxy-config",
            str(cfg_path),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                    break
            except OSError:
                time.sleep(0.05)
        else:
            pytest.fail("egress proxy did not bind within 5s")

        def _raw_send(content_length: str) -> bytes:
            req = (
                f"POST http://example.com/submit HTTP/1.1\r\n"
                f"Host: example.com\r\n"
                f"Content-Length: {content_length}\r\n"
                f"Connection: close\r\n\r\n"
            ).encode("ascii")
            with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
                sock.sendall(req)
                chunks: list[bytes] = []
                while True:
                    data = sock.recv(4096)
                    if not data:
                        break
                    chunks.append(data)
                return b"".join(chunks)

        def _raw_send_headers(target_url: str, extra_headers: list[str]) -> bytes:
            hdrs = "\r\n".join(extra_headers)
            req = (
                f"POST {target_url} HTTP/1.1\r\n"
                f"{hdrs}\r\n"
                f"Connection: close\r\n\r\n"
            ).encode("ascii")
            with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
                sock.sendall(req)
                chunks: list[bytes] = []
                while True:
                    data = sock.recv(4096)
                    if not data:
                        break
                    chunks.append(data)
                return b"".join(chunks)

        assert _raw_send("not-a-number").splitlines()[0].startswith((b"HTTP/1.0 400", b"HTTP/1.1 400"))
        assert _raw_send("-5").splitlines()[0].startswith((b"HTTP/1.0 400", b"HTTP/1.1 400"))
        assert _raw_send("5, 5").splitlines()[0].startswith((b"HTTP/1.0 400", b"HTTP/1.1 400"))
        assert _raw_send(str(10 * 1024 * 1024 + 1)).splitlines()[0].startswith((b"HTTP/1.0 413", b"HTTP/1.1 413"))
        assert _raw_send_headers(
            "http://example.com/submit",
            ["Host: example.com", "Transfer-Encoding: chunked"],
        ).splitlines()[0].startswith((b"HTTP/1.0 501", b"HTTP/1.1 501"))
        assert _raw_send_headers(
            "http://example.com/submit",
            ["Host: example.com", "Content-Length: 4", "Content-Length: 8"],
        ).splitlines()[0].startswith((b"HTTP/1.0 400", b"HTTP/1.1 400"))
        assert _raw_send_headers(
            "not-a-url",
            ["Host: example.com"],
        ).splitlines()[0].startswith((b"HTTP/1.0 400", b"HTTP/1.1 400"))
        assert _raw_send_headers(
            "ws://example.com/ws",
            ["Host: evil.com", "Upgrade: websocket", "Connection: Upgrade"],
        ).splitlines()[0].startswith((b"HTTP/1.0 403", b"HTTP/1.1 403"))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=2)


def test_fix_source_task_enum_used_by_fixer() -> None:
    """Wave 4.2: AITask.FIX_SOURCE exists and asta/ai/fixer.py references it."""
    assert AITask.FIX_SOURCE.value == "fix_source"
    fixer_src = (Path(__file__).resolve().parent.parent / "asta" / "ai" / "fixer.py").read_text(
        encoding="utf-8"
    )
    assert "AITask.FIX_SOURCE" in fixer_src
    assert "AITask.HEAL_ERROR" not in fixer_src
    assert "from asta.triage import BugCard, build_triage_report" in fixer_src


def test_wss_default_port_is_443() -> None:
    """Ensure wss:// URLs default to port 443 instead of 80."""
    from asta.worker.egress import parse_and_normalize_url

    parsed = parse_and_normalize_url("wss://example.com/stream", allow_websocket_schemes=True)
    assert parsed.port == 443
    assert parsed.normalized_url == "wss://example.com/stream"


def test_test_dry_run_skips_generate_drafts_disk_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`asta test --dry-run --generate-drafts` must not write `.asta/drafts/` to disk."""
    ws = tmp_path / "ws"
    repo = tmp_path / "repo"
    ws.mkdir()
    (repo / "tests").mkdir(parents=True)
    (repo / "pyproject.toml").write_text(
        '[project]\nname = "drydraft"\nversion = "0.1.0"\ndependencies = ["pytest>=8.0"]\n',
        encoding="utf-8",
    )
    (repo / "tests" / "test_ok.py").write_text(
        "def test_ok() -> None:\n    assert 1 == 1\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(ws)
    runner = CliRunner()
    assert (
        runner.invoke(
            cli,
            ["project", "add", str(repo), "--confirm-ownership", "--types", "unit", "--json"],
        ).exit_code
        == 0
    )
    dry = runner.invoke(
        cli,
        ["test", str(repo), "--types", "unit", "--dry-run", "--generate-drafts", "--no-ai", "--json"],
    )
    assert dry.exit_code == 0, dry.output
    data = json.loads(dry.output)["data"]
    assert data["dry_run"] is True
    assert data["persisted"] is False
    assert data["drafts_skipped_dry_run"] is True
    assert not (repo / ".asta" / "drafts").exists()


def test_fixer_uses_canonical_report_triage_ids(tmp_path: Path) -> None:
    """SourceFixEngine must derive bug IDs from canonical redacted reports (matching status/report)."""
    from asta.ai.fixer import SourceFixEngine
    from asta.models import Project
    from asta.persistence import PersistenceManager
    from asta.reporting import ReportComposer
    from asta.triage import build_triage_report

    ws = tmp_path / "ws"
    repo = tmp_path / "repo"
    ws.mkdir()
    repo.mkdir()
    proj = Project.create(str(repo), ws, scope_types=["unit"], name="fix-triage")
    summary = {
        "run_id": "run_fix_triage_001",
        "project_id": proj.id,
        "project_name": proj.name,
        "status": "failed",
        "verdict": "Failures found",
        "quality_disposition": "Rejected",
        "started_at": "2026-12-23T00:00:00Z",
        "completed_at": "2026-12-23T00:00:01Z",
        "plan_revision": 1,
        "content_hash": "a" * 64,
        "binding_id": "bind_1",
        "scope_types": ["unit"],
        "source_hash_before": "b" * 64,
        "source_hash_after": "b" * 64,
        "source_unchanged": True,
        "unmeasured": {"coverage": "not measured", "mutation_score": "not measured"},
        "checks": [
            {
                "check_id": "chk_1",
                "check_key": "pytest_unit",
                "capability_id": "pytest_unit",
                "test_type": "unit",
                "status": "Failed",
                "reason": "AssertionError: nested finding failure",
                "findings": [
                    {
                        "title": "Nested bug finding",
                        "severity": "critical",
                        "file_path": "app/calc.py",
                        "message": "sk-secret1234567890abcdef1234567890 failed",
                    }
                ],
                "attempts": [
                    {
                        "attempt_id": "att_1",
                        "attempt_number": 1,
                        "status": "Failed",
                        "exit_code": 1,
                        "duration_seconds": 0.1,
                        "artifacts": {},
                    }
                ],
            }
        ],
    }
    runs_dir = ws / ".asta" / "projects" / proj.id / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    (runs_dir / "run_1.json").write_text(json.dumps(summary), encoding="utf-8")

    canonical = ReportComposer(ws).build_report(
        summary,
        proj.to_dict(),
        artifact_manager=PersistenceManager(ws).artifact_manager,
    )
    expected_triage = build_triage_report(canonical)
    expected_card = next((b for b in expected_triage.bug_cards if b.category == "app_bug"), expected_triage.bug_cards[0])

    _sel, card, err = SourceFixEngine(ws)._select_run_and_bug_card(proj, run_id="run_fix_triage_001", bug_id=expected_card.bug_id)
    assert err is None
    assert card is not None
    assert card.bug_id == expected_card.bug_id
    assert "sk-secret1234567890abcdef1234567890" not in card.model_dump_json()


def test_fs_utils_prunes_ignored_dirs_and_matches_relative_patterns(tmp_path: Path) -> None:
    """iter_pruned_files skips ignored dirs and matches filename and nested path globs."""
    from asta.fs_utils import has_pruned_file, iter_pruned_files

    (tmp_path / "node_modules" / "pkg").mkdir(parents=True)
    (tmp_path / "node_modules" / "pkg" / "ignored.csproj").write_text("", encoding="utf-8")
    (tmp_path / "src" / "__tests__").mkdir(parents=True)
    (tmp_path / "src" / "__tests__" / "app.js").write_text("", encoding="utf-8")
    (tmp_path / "src" / "app.csproj").write_text("", encoding="utf-8")

    found_csproj = list(iter_pruned_files(tmp_path, ("*.csproj",)))
    assert [p.relative_to(tmp_path).as_posix() for p in found_csproj] == ["src/app.csproj"]
    assert has_pruned_file(tmp_path, ("__tests__/*.js",)) is True
    assert has_pruned_file(tmp_path, ("*.sln",)) is False


def test_mcp_report_does_not_import_ai_triage_when_replay_or_no_ai() -> None:
    """Confirm mcp_server.py uses asta.triage for deterministic report triage."""
    mcp_src = (Path(__file__).resolve().parent.parent / "asta" / "mcp_server.py").read_text(
        encoding="utf-8"
    )
    assert "from asta.triage import build_triage_report" in mcp_src
    assert "from asta.ai.triage import build_triage_report" not in mcp_src
