"""Tests for M2c ASTA-224 URL-only black-box intake and sandboxed Playwright crawler."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from click.testing import CliRunner

from asta.adapters.playwright_crawler import BlackBoxCrawlConfig, crawl_black_box_target
from asta.cli import cli
from asta.models import Project


def test_black_box_intake_gate_preserves_m1_url_rejection(tmp_path: Path, monkeypatch) -> None:
    """Non-black-box URLs are still rejected; `--black-box` registers cleanly without crawling."""
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()

    # Without --black-box -> still unsupported (M1 invariant preserved)
    rejected = runner.invoke(
        cli, ["project", "add", "https://staging.example.com", "--confirm-ownership", "--json"]
    )
    assert rejected.exit_code == 2
    assert json.loads(rejected.output)["error"]["code"] == "unsupported_intake"

    # Embedded credentials rejected even with --black-box
    bad_creds = runner.invoke(
        cli,
        [
            "project",
            "add",
            "https://user:pass@staging.example.com",
            "--black-box",
            "--confirm-ownership",
            "--json",
        ],
    )
    assert bad_creds.exit_code == 2

    # Valid --black-box intake registers cleanly without touching live network
    added = runner.invoke(
        cli,
        [
            "project",
            "add",
            "https://staging.example.com/login/",
            "--black-box",
            "--confirm-ownership",
            "--types",
            "api",
            "--json",
        ],
    )
    assert added.exit_code == 0
    payload = json.loads(added.output)["data"]
    assert payload["intake_mode"] == "black_box"
    assert payload["target_url"] == "https://staging.example.com/login"

    # Plan resolves black-box project by URL cleanly
    planned = runner.invoke(cli, ["plan", "https://staging.example.com/login", "--json"])
    assert planned.exit_code == 0


def test_sandboxed_crawler_collects_and_redacts_page_contexts(tmp_path: Path) -> None:
    """Sandboxed Playwright crawler runs inside fake DockerSandbox and redacts tokens."""
    ws = tmp_path / "ws"
    ws.mkdir()
    proj = Project.create(
        "https://app.example.com",
        ws,
        scope_types=["api"],
        black_box=True,
    )

    seen_requests = []

    class _FakeCrawlerSandbox:
        def __init__(self, **_kwargs) -> None:
            self.is_available = True
            self.scratch_dir = ws / "scratch_crawl"
            self.scratch_dir.mkdir(parents=True, exist_ok=True)
            self._result = {
                "pages": [
                    {
                        "url": "https://app.example.com/login",
                        "title": "Login",
                        "status_code": 200,
                        "routes_discovered": ["https://app.example.com/dashboard"],
                        "forms": [
                            {
                                "action": "/session",
                                "method": "POST",
                                "fields": [
                                    {"name": "email", "input_type": "email", "required": True},
                                    {"name": "password", "input_type": "password", "required": True},
                                ],
                                "submit_text": "Sign in",
                            }
                        ],
                        "interactive_elements": [{"tag": "button", "role": "button", "text": "Sign in"}],
                        "aria_landmarks": ["main"],
                        "aria_issues": [],
                        "console_errors": ["Auth header failed: bearer secret-token-canary-123"],
                    }
                ]
            }

        def prepare(self, req) -> None:
            seen_requests.append(req)

        def execute(self, _req):
            (self.scratch_dir / "crawl_result.json").write_text(
                json.dumps(self._result), encoding="utf-8"
            )
            return SimpleNamespace(exit_code=0, stderr="")

        def read_output_file(self, rel: str, max_bytes: int = 4096):
            p = self.scratch_dir / rel
            return p.read_bytes() if p.exists() else None

        def cleanup(self) -> None:
            pass

    pages = crawl_black_box_target(
        workspace_path=ws,
        project_id=proj.id,
        config=BlackBoxCrawlConfig(target_url="https://app.example.com/login", max_pages=5),
        sandbox_factory=lambda **kw: _FakeCrawlerSandbox(**kw),
    )

    assert len(pages) == 1
    assert pages[0].forms[0].method == "POST"
    assert pages[0].forms[0].fields[1].input_type == "password"
    assert "secret-token-canary-123" not in pages[0].console_errors[0]
    assert "[REDACTED]" in pages[0].console_errors[0]
    assert seen_requests[0].network_policy.allowed_hosts == ["https://app.example.com"]
    saved = ws / ".asta" / "projects" / proj.id / "context" / "page_contexts.json"
    assert saved.is_file()


def test_load_page_contexts_preserves_captured_at_and_crawler_aria_parity(tmp_path: Path) -> None:
    """load_page_contexts preserves timestamps, and _NODE_CRAWLER_SCRIPT checks select/textarea/labelledby."""
    from asta.adapters.playwright_crawler import (
        _NODE_CRAWLER_SCRIPT,
        load_page_contexts,
        save_page_contexts,
    )
    from asta.context_extractor import PageContext

    ws = tmp_path / "ws_ts"
    ws.mkdir()
    orig_ts = "2025-01-15T10:20:30Z"
    save_page_contexts(
        ws,
        "proj_ts",
        [PageContext(url="https://example.test/", title="Home", status_code=200, captured_at=orig_ts)],
    )
    loaded = load_page_contexts(ws, "proj_ts")
    assert len(loaded) == 1
    assert loaded[0].captured_at == orig_ts
    assert "input, select, textarea" in _NODE_CRAWLER_SCRIPT
    assert "aria-labelledby" in _NODE_CRAWLER_SCRIPT
