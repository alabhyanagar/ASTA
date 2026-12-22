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
    assert "@pytest.mark.asyncio" in integ_draft["content"]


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

        assert _raw_send("not-a-number").splitlines()[0].startswith((b"HTTP/1.0 400", b"HTTP/1.1 400"))
        assert _raw_send("-5").splitlines()[0].startswith((b"HTTP/1.0 400", b"HTTP/1.1 400"))
        assert _raw_send(str(10 * 1024 * 1024 + 1)).splitlines()[0].startswith((b"HTTP/1.0 413", b"HTTP/1.1 413"))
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
