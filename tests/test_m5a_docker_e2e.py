"""Live Docker E2E verification for M5a (ASTA-501 responsive audit + ASTA-502 cross-browser & visual diff).

Skipped cleanly only when the Docker daemon or local ``asta-worker-playwright:1.1``
image is unavailable. Uses strictly local deterministic HTTP fixtures with zero
internet dependency.
"""

from __future__ import annotations

import json
import re
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from asta.cli import cli
from asta.persistence import PersistenceManager
from asta.worker.docker_sandbox import DockerSandbox

PLAYWRIGHT_IMAGE = "asta-worker-playwright:1.1"

_OK_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>ASTA M5a OK Fixture</title>
  <style>
    :root { color-scheme: light dark; }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      padding: 24px;
      font-family: Arial, Helvetica, sans-serif;
      font-size: 16px;
      line-height: 1.5;
      background-color: #ffffff;
      color: #111827;
    }
    main { max-width: 720px; margin: 0 auto; }
    h1 { margin: 0 0 12px 0; font-size: 28px; color: #111827; }
    p { margin: 0 0 16px 0; color: #1f2937; }
    button {
      padding: 10px 18px;
      font-size: 16px;
      color: #ffffff;
      background-color: #1d4ed8;
      border: 0;
      border-radius: 4px;
    }
    @media (prefers-color-scheme: dark) {
      body { background-color: #111827; color: #f9fafb; }
      h1 { color: #f9fafb; }
      p { color: #e5e7eb; }
      button { color: #111827; background-color: #93c5fd; }
    }
  </style>
</head>
<body>
  <main>
    <h1>Responsive Fixture OK</h1>
    <p>Clean high-contrast layout with zero overflow, zero overlap, and zero clipping.</p>
    <button type="button">Primary Action</button>
  </main>
</body>
</html>
"""

_BROKEN_LAYOUT_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>ASTA M5a Broken Layout Fixture</title>
  <style>
    * { box-sizing: border-box; }
    body {
      margin: 0;
      padding: 16px;
      font-family: Arial, Helvetica, sans-serif;
      background-color: #ffffff;
      color: #111827;
    }
    .wide-overflow {
      width: 2400px;
      height: 32px;
      background-color: #1e40af;
      color: #ffffff;
      margin-bottom: 16px;
      padding: 4px 8px;
    }
    .overlap-wrap {
      position: relative;
      width: 240px;
      height: 60px;
      margin-bottom: 16px;
    }
    .overlap-btn {
      position: absolute;
      width: 140px;
      height: 44px;
      background-color: #1d4ed8;
      color: #ffffff;
      border: 1px solid #1e3a8a;
      font-size: 14px;
    }
    #overlap-a { left: 0; top: 0; }
    #overlap-b { left: 24px; top: 6px; background-color: #b91c1c; border-color: #7f1d1d; }
    #clipped-text {
      width: 60px;
      height: 22px;
      overflow: hidden;
      white-space: nowrap;
      color: #111827;
      background-color: #f3f4f6;
      margin-bottom: 16px;
    }
    #low-contrast {
      color: #bbbbbb;
      background-color: #ffffff;
      font-size: 14px;
      margin: 0;
    }
  </style>
</head>
<body>
  <main>
    <h1>Broken Layout Defects</h1>
    <div class="wide-overflow" id="overflow-bar">Intentional horizontal overflow element</div>
    <div class="overlap-wrap">
      <button type="button" class="overlap-btn" id="overlap-a">Action A</button>
      <button type="button" class="overlap-btn" id="overlap-b">Action B</button>
    </div>
    <div id="clipped-text">This text is intentionally far wider than sixty pixels and gets clipped</div>
    <p id="low-contrast">Intentional low contrast paragraph text on white background</p>
  </main>
</body>
</html>
"""


def _visual_html(version: str) -> str:
    if version == "v2":
        banner_bg = "#cc0022"
        label = "Visual Baseline Banner V2"
    else:
        banner_bg = "#0044cc"
        label = "Visual Baseline Banner V1"
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>ASTA M5a Visual Fixture</title>
  <style>
    :root {{ color-scheme: light; }}
    * {{ box-sizing: border-box; }}
    html, body {{
      margin: 0;
      padding: 0;
      background-color: #ffffff;
      color: #111827;
      font-family: Arial, Helvetica, sans-serif;
    }}
    .banner {{
      width: 100%;
      height: 240px;
      background-color: {banner_bg};
      color: #ffffff;
      display: flex;
      align-items: center;
      justify-content: center;
      font-size: 32px;
      font-weight: 700;
    }}
    main {{
      padding: 32px;
      min-height: 480px;
      background-color: #ffffff;
    }}
    p {{
      margin: 0;
      font-size: 16px;
      color: #111827;
    }}
  </style>
</head>
<body>
  <header class="banner">{label}</header>
  <main>
    <p>Deterministic visual regression target page.</p>
  </main>
</body>
</html>
"""


class _FixtureState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.visual_version = "v1"

    def get_visual_version(self) -> str:
        with self.lock:
            return self.visual_version

    def set_visual_version(self, version: str) -> None:
        with self.lock:
            self.visual_version = version


def _require_playwright_docker(tmp_path: Path) -> None:
    probe = DockerSandbox(
        image=PLAYWRIGHT_IMAGE,
        pull_policy="never",
        artifact_dir=tmp_path / "probe-scratch",
    )
    try:
        if not probe.is_available:
            pytest.skip(
                f"M5a Docker E2E skipped: Docker daemon unreachable or '{PLAYWRIGHT_IMAGE}' missing."
            )
    finally:
        probe.cleanup()


def _assert_no_asta_networks() -> None:
    res = subprocess.run(
        ["docker", "network", "ls", "--filter", "name=asta-", "--format", "{{.Name}}"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert res.returncode == 0, res.stderr
    leftover = [line.strip() for line in res.stdout.splitlines() if line.strip()]
    assert leftover == [], f"Leaked ASTA Docker networks detected: {leftover}"


@pytest.fixture
def m5a_fixture_server() -> Any:
    state = _FixtureState()

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            if path == "/ok":
                body = _OK_HTML.encode("utf-8")
            elif path == "/broken-layout":
                body = _BROKEN_LAYOUT_HTML.encode("utf-8")
            elif path == "/visual":
                body = _visual_html(state.get_visual_version()).encode("utf-8")
            else:
                body = b"<!doctype html><html lang='en'><head><title>404</title></head><body>Not found</body></html>"
                self.send_response(404)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format: str, *_args: Any) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}", state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _load_run_summary(ws: Path, run_id: str) -> dict[str, Any]:
    for path in sorted(ws.rglob("run_*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("run_id") == run_id:
            return data
    raise AssertionError(f"Run summary JSON not found for {run_id}")


def _read_artifact_json(pm: PersistenceManager, artifact_ref: dict[str, Any]) -> dict[str, Any]:
    art_id = str(artifact_ref["artifact_id"])
    raw = pm.artifact_manager.get_artifact(art_id)
    assert raw is not None, f"Artifact {art_id} bytes missing"
    return json.loads(raw.decode("utf-8"))


def test_m5a_responsive_layout_defects_docker_e2e(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, m5a_fixture_server: tuple[str, _FixtureState]
) -> None:
    """ASTA-501: Detect all 4 deterministic CSS layout defect classes in real Docker Playwright."""
    _require_playwright_docker(tmp_path)
    base_url, _state = m5a_fixture_server
    target_url = f"{base_url}/broken-layout"

    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.chdir(ws)
    runner = CliRunner()

    add_res = runner.invoke(
        cli, ["project", "add", target_url, "--black-box", "--confirm-ownership", "--types", "ui", "--json"]
    )
    assert add_res.exit_code == 0, add_res.output

    plan_res = runner.invoke(
        cli,
        [
            "plan",
            target_url,
            "--types",
            "ui",
            "--responsive",
            "--viewports",
            "mobile,desktop",
            "--themes",
            "light,dark",
            "--json",
        ],
    )
    assert plan_res.exit_code == 0, plan_res.output

    approve_res = runner.invoke(cli, ["approve", target_url, "--confirm-all", "--json"])
    assert approve_res.exit_code == 0, approve_res.output

    run_res = runner.invoke(cli, ["run", target_url, "--json"])
    assert run_res.exit_code == 1, run_res.output
    run_id = json.loads(run_res.stdout)["data"]["run_id"]
    summary = _load_run_summary(ws, run_id)

    pm = PersistenceManager(ws)
    ui_checks = [c for c in summary["checks"] if c["capability_id"] == "playwright_ui"]
    assert len(ui_checks) == 1
    check = ui_checks[0]
    assert check["status"] == "Failed"

    attempt = check["attempts"][0]
    layout_ref = attempt["artifacts"]["layout_audit"]
    layout_json = _read_artifact_json(pm, layout_ref)
    assert len(layout_json["entries"]) == 4  # 2 viewports x 2 themes

    audit_kinds = {
        d.get("kind")
        for entry in layout_json["entries"]
        for d in (entry.get("defects") or [])
    }
    expected_kinds = {"horizontal_overflow", "element_overlap", "clipped_text", "contrast_low"}
    assert expected_kinds <= audit_kinds, f"Missing layout defect kinds in layout_audit.json: {audit_kinds}"

    attempt_kinds = {d.get("kind") for d in (attempt.get("layout_defects") or [])}
    assert expected_kinds <= attempt_kinds, f"Missing layout defect kinds in attempt summary: {attempt_kinds}"

    rep_res = runner.invoke(
        cli, ["report", target_url, "--run-id", run_id, "--format", "json", "--json"]
    )
    assert rep_res.exit_code == 0, rep_res.output
    report = json.loads((ws / "reports" / run_id / "report.json").read_text(encoding="utf-8"))
    report_text = json.dumps(report["findings"])
    for kind in sorted(expected_kinds):
        assert kind in report_text, f"Expected '{kind}' in report findings"

    _assert_no_asta_networks()


def test_m5a_cross_browser_matrix_docker_e2e(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, m5a_fixture_server: tuple[str, _FixtureState]
) -> None:
    """ASTA-502: Run chromium, firefox, and webkit against /ok in asta-worker-playwright:1.1."""
    _require_playwright_docker(tmp_path)
    base_url, _state = m5a_fixture_server
    target_url = f"{base_url}/ok"

    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.chdir(ws)
    runner = CliRunner()

    add_res = runner.invoke(
        cli, ["project", "add", target_url, "--black-box", "--confirm-ownership", "--types", "ui", "--json"]
    )
    assert add_res.exit_code == 0, add_res.output

    plan_res = runner.invoke(
        cli,
        [
            "plan",
            target_url,
            "--types",
            "ui",
            "--browsers",
            "chromium,firefox,webkit",
            "--responsive",
            "--viewports",
            "mobile,desktop",
            "--themes",
            "light,dark",
            "--json",
        ],
    )
    assert plan_res.exit_code == 0, plan_res.output

    approve_res = runner.invoke(cli, ["approve", target_url, "--confirm-all", "--json"])
    assert approve_res.exit_code == 0, approve_res.output

    run_res = runner.invoke(cli, ["run", target_url, "--json"])
    assert run_res.exit_code == 0, run_res.output
    run_id = json.loads(run_res.stdout)["data"]["run_id"]
    summary = _load_run_summary(ws, run_id)

    pm = PersistenceManager(ws)
    ui_checks = [c for c in summary["checks"] if c["capability_id"] == "playwright_ui"]
    assert len(ui_checks) == 3

    check_keys = {c["check_key"] for c in ui_checks}
    assert len(check_keys) == 3

    seen_engines: set[str] = set()
    for check in ui_checks:
        assert check["status"] == "Passed", check
        attempt = check["attempts"][0]
        meta_json = _read_artifact_json(pm, attempt["artifacts"]["worker_meta"])
        engine = str(meta_json.get("browser_engine") or "")
        version = str(meta_json.get("browser_version") or "")
        assert engine in {"chromium", "firefox", "webkit"}, meta_json
        assert version != "", f"Missing browser_version for engine {engine}: {meta_json}"
        seen_engines.add(engine)

    assert seen_engines == {"chromium", "firefox", "webkit"}
    _assert_no_asta_networks()


def test_m5a_visual_baseline_roundtrip_docker_e2e(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, m5a_fixture_server: tuple[str, _FixtureState]
) -> None:
    """ASTA-502: Run no_baseline -> baseline approve -> clean pass -> v2 visual regression + HTML viewer."""
    _require_playwright_docker(tmp_path)
    base_url, state = m5a_fixture_server
    target_url = f"{base_url}/visual"
    state.set_visual_version("v1")

    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.chdir(ws)
    runner = CliRunner()

    add_res = runner.invoke(
        cli, ["project", "add", target_url, "--black-box", "--confirm-ownership", "--types", "ui", "--json"]
    )
    assert add_res.exit_code == 0, add_res.output

    plan_res = runner.invoke(
        cli,
        [
            "plan",
            target_url,
            "--types",
            "ui",
            "--visual",
            "--browsers",
            "chromium",
            "--viewports",
            "desktop",
            "--themes",
            "light",
            "--json",
        ],
    )
    assert plan_res.exit_code == 0, plan_res.output

    approve_res = runner.invoke(cli, ["approve", target_url, "--confirm-all", "--json"])
    assert approve_res.exit_code == 0, approve_res.output

    # Run 1 against v1: no approved baseline yet, functional check passes.
    r1_res = runner.invoke(cli, ["run", target_url, "--name", "vis-r1", "--json"])
    assert r1_res.exit_code == 0, r1_res.output
    r1_id = json.loads(r1_res.stdout)["data"]["run_id"]
    r1_summary = _load_run_summary(ws, r1_id)
    r1_check = next(c for c in r1_summary["checks"] if c["capability_id"] == "playwright_ui")
    assert r1_check["status"] == "Passed", r1_check
    r1_diffs = r1_check["attempts"][0]["visual_diffs"]
    assert len(r1_diffs) == 1
    assert r1_diffs[0]["status"] == "no_baseline"

    # Approve the v1 baseline from Run 1.
    bl_approve = runner.invoke(
        cli, ["baseline", "approve", target_url, "--run-id", r1_id, "--all", "--json"]
    )
    assert bl_approve.exit_code == 0, bl_approve.output
    bl_data = json.loads(bl_approve.stdout)["data"]
    assert bl_data["count"] == 1

    # Run 2 against v1: baseline matches identically (within max_diff_ratio).
    r2_res = runner.invoke(cli, ["run", target_url, "--name", "vis-r2", "--json"])
    assert r2_res.exit_code == 0, r2_res.output
    r2_id = json.loads(r2_res.stdout)["data"]["run_id"]
    r2_summary = _load_run_summary(ws, r2_id)
    r2_check = next(c for c in r2_summary["checks"] if c["capability_id"] == "playwright_ui")
    assert r2_check["status"] == "Passed", r2_check
    r2_diffs = r2_check["attempts"][0]["visual_diffs"]
    assert len(r2_diffs) == 1
    assert r2_diffs[0]["status"] == "passed"
    assert r2_diffs[0]["diff_ratio"] <= r2_diffs[0]["max_diff_ratio"]

    # Switch fixture to v2 (large crimson banner change > 10%).
    state.set_visual_version("v2")

    # Run 3 against v2: deterministic visual regression + diff/baseline artifacts + HTML viewer.
    r3_res = runner.invoke(cli, ["run", target_url, "--name", "vis-r3", "--json"])
    assert r3_res.exit_code == 1, r3_res.output
    r3_id = json.loads(r3_res.stdout)["data"]["run_id"]
    r3_summary = _load_run_summary(ws, r3_id)
    r3_check = next(c for c in r3_summary["checks"] if c["capability_id"] == "playwright_ui")
    assert r3_check["status"] == "Failed", r3_check

    r3_attempt = r3_check["attempts"][0]
    r3_diffs = r3_attempt["visual_diffs"]
    assert len(r3_diffs) == 1
    diff_entry = r3_diffs[0]
    assert diff_entry["status"] == "failed"
    assert diff_entry["diff_ratio"] > 0.10
    assert diff_entry["baseline_artifact_id"] is not None
    assert diff_entry["actual_artifact_id"] is not None
    assert diff_entry["diff_artifact_id"] is not None
    assert "visual_baseline" in r3_attempt["artifacts"]
    assert "visual_diff" in r3_attempt["artifacts"]

    pm = PersistenceManager(ws)
    for art_key in ("visual_baseline", "visual_diff"):
        art_meta = pm.artifact_manager.get_artifact_metadata(
            r3_attempt["artifacts"][art_key]["artifact_id"], include_file_path=False
        )
        assert art_meta is not None
        assert art_meta["run_id"] == r3_id
        assert art_meta["artifact_type"] == art_key

    rep_res = runner.invoke(
        cli, ["report", target_url, "--run-id", r3_id, "--format", "all", "--json"]
    )
    assert rep_res.exit_code == 0, rep_res.output
    report_dir = ws / "reports" / r3_id
    html_text = (report_dir / "report.html").read_text(encoding="utf-8")
    assert "visual-diffs-section" in html_text
    assert "Baseline" in html_text and "Actual" in html_text and "Diff" in html_text
    for art_id in (
        diff_entry["baseline_artifact_id"],
        diff_entry["actual_artifact_id"],
        diff_entry["diff_artifact_id"],
    ):
        assert f"media/{art_id}.png" in html_text
        assert (report_dir / "media" / f"{art_id}.png").is_file()
    assert re.search(r"media/art_[A-Za-z0-9_-]+\.png", html_text) is not None

    _assert_no_asta_networks()
