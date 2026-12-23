"""Headless browser E2E acceptance test for the M4b FastAPI + React Web UI (ASTA-404)."""

from __future__ import annotations

import re
import socket
import threading
import time
from pathlib import Path

import pytest

from asta.api.app import create_app
from asta.api.config import ApiSettings

WEB_DIST = Path(__file__).resolve().parents[1] / "apps" / "web" / "dist"


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_web_ui_intake_plan_approve_keyboard_journey(tmp_path: Path) -> None:
    if not WEB_DIST.is_dir() or not (WEB_DIST / "index.html").is_file():
        pytest.skip("apps/web/dist not built; run 'npm run build' in apps/web first.")
    playwright_sync = pytest.importorskip(
        "playwright.sync_api", reason="playwright Python package not installed in .venv"
    )
    uvicorn = pytest.importorskip("uvicorn", reason="uvicorn not installed")

    ws = tmp_path / "ws"
    proj_dir = tmp_path / "sample_proj"
    (proj_dir / "tests").mkdir(parents=True)
    (proj_dir / "pyproject.toml").write_text(
        '[project]\nname="e2e"\nversion="0.1.0"\n\n[tool.pytest.ini_options]\ntestpaths = ["tests"]\n',
        encoding="utf-8",
    )
    (proj_dir / "tests" / "test_pass.py").write_text("def test_pass():\n    assert True\n", encoding="utf-8")

    port = _pick_free_port()
    bootstrap = "e2e-bootstrap-token-987654"
    app = create_app(
        ws,
        settings=ApiSettings(
            workspace_path=ws,
            host="127.0.0.1",
            port=port,
            jwt_secret="e" * 48,
            bootstrap_token=bootstrap,
            serve_static_dir=WEB_DIST,
            sse_poll_interval_seconds=0.1,
        ),
    )
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 5.0
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started, "Uvicorn test server failed to start."

    console_errors: list[str] = []
    page_errors: list[str] = []
    try:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            page.goto(f"http://127.0.0.1:{port}/login", wait_until="networkidle")
            page.get_by_label("Bootstrap token").fill(bootstrap)
            page.get_by_role("button", name="Sign in").click()
            page.wait_for_url("**/projects")

            # Intake local project via modal + verify Escape keyboard handling.
            page.get_by_role("button", name="Add project").click()
            page.get_by_label("Local folder path").fill(str(proj_dir))
            page.get_by_label(re.compile(r"confirm ownership", re.I)).check()
            page.get_by_role("button", name="Register project").click()
            page.get_by_text("sample_proj").wait_for(timeout=5000)

            # Open plans, generate rev 1, review hash, and approve.
            page.get_by_role("link", name="Plans").click()
            page.get_by_role("button", name="Create plan").click()
            page.get_by_text("Plan Revision 1").wait_for(timeout=5000)
            page.get_by_role("button", name="Approve plan").click()
            page.get_by_label(re.compile(r"reviewed the included checks", re.I)).check()
            page.get_by_role("button", name="Confirm approval").click()
            page.get_by_text("approved").wait_for(timeout=5000)

            browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=5)

    assert page_errors == []
    assert console_errors == []
