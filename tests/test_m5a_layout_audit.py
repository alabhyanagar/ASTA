"""M5a Task 2 tests: shared deterministic layout audit probe and explorer multi-viewport support."""

from __future__ import annotations

import ast
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from asta.ai.explorer import (
    _NODE_EXPLORE_SCRIPT,
    ExplorationReport,
    ExploratoryBrowserAgent,
    ExploreConfig,
    ExploreFinding,
    ExploreOutcome,
    _build_deterministic_playwright_drafts,
    parse_explore_result_bytes,
)
from asta.models import Project
from asta.worker.docker_sandbox import DockerSandbox
from asta.worker.layout_audit import (
    DEFAULT_THEMES,
    DEFAULT_VIEWPORTS,
    LAYOUT_AUDIT_JS_FUNCTION,
    RESPONSIVE_DEFECT_KINDS,
    SUPPORTED_BROWSERS,
    build_layout_audit_snippet,
    parse_browsers_list,
    parse_themes_list,
    parse_viewport_spec,
    parse_viewports_list,
)
from asta.worker.sandbox import ExecutionResult


def test_constants_match_contract() -> None:
    assert DEFAULT_VIEWPORTS == {
        "mobile": (390, 844),
        "tablet": (768, 1024),
        "desktop": (1280, 720),
    }
    assert DEFAULT_THEMES == ("light", "dark")
    assert SUPPORTED_BROWSERS == ("chromium", "firefox", "webkit")
    assert RESPONSIVE_DEFECT_KINDS == (
        "horizontal_overflow",
        "element_overlap",
        "clipped_text",
        "contrast_low",
    )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("mobile", ("mobile", 390, 844)),
        ("tablet", ("tablet", 768, 1024)),
        ("desktop", ("desktop", 1280, 720)),
        (" MOBILE ", ("mobile", 390, 844)),
        ("390x844", ("390x844", 390, 844)),
        (" 1440x900 ", ("1440x900", 1440, 900)),
        ("1920X1080", ("1920x1080", 1920, 1080)),
        ("240x240", ("240x240", 240, 240)),
        ("3840x2160", ("3840x2160", 3840, 2160)),
    ],
)
def test_parse_viewport_spec_valid(raw: str, expected: tuple[str, int, int]) -> None:
    assert parse_viewport_spec(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "0x100",
        "239x500",
        "5000x100",
        "3841x720",
        "100x3000",
        "1280x239",
        "1280x2161",
        "abc",
        "",
        "   ",
        "1280x",
        "x720",
        "1280*720",
        "-390x844",
        "١٢٨٠x٧٢٠",
        "３９０x８４４",
    ],
)
def test_parse_viewport_spec_invalid(raw: str) -> None:
    with pytest.raises(ValueError):
        parse_viewport_spec(raw)


def test_toml_schema_viewport_rejects_unicode_digits() -> None:
    import jsonschema

    from asta.schema import ASTA_TOML_SCHEMA

    validator = jsonschema.Draft7Validator(ASTA_TOML_SCHEMA)
    for bad_vp in ("١٢٨٠x٧٢٠", "３９０x８４４"):
        doc = {
            "schema_version": 1,
            "project": {"name": "demo", "source": "."},
            "scope": {"types": ["ui"], "risk_approval": "high"},
            "execution": {"timeout_seconds": 60, "max_workers": 1},
            "visual": {"enabled": True, "viewports": [bad_vp]},
        }
        assert list(validator.iter_errors(doc)), f"Expected schema rejection for {bad_vp!r}"


def test_parse_viewports_list_dedup_and_comma_string() -> None:
    from_list = parse_viewports_list(["mobile", "tablet", "mobile", " 1440x900 ", "390x844"])
    assert from_list == [
        {"name": "mobile", "width": 390, "height": 844},
        {"name": "tablet", "width": 768, "height": 1024},
        {"name": "1440x900", "width": 1440, "height": 900},
    ]

    from_str = parse_viewports_list("mobile, desktop, mobile, 1024x768")
    assert from_str == [
        {"name": "mobile", "width": 390, "height": 844},
        {"name": "desktop", "width": 1280, "height": 720},
        {"name": "1024x768", "width": 1024, "height": 768},
    ]

    for empty_val in ("", " , ", []):
        with pytest.raises(ValueError):
            parse_viewports_list(empty_val)

    with pytest.raises(ValueError):
        parse_viewports_list([""])


def test_parse_browsers_and_themes_allowlists() -> None:
    assert parse_browsers_list(["Chromium", "firefox", "CHROMIUM", "WebKit"]) == [
        "chromium",
        "firefox",
        "webkit",
    ]
    assert parse_browsers_list("firefox, chromium, firefox") == ["firefox", "chromium"]
    assert parse_themes_list(["Light", "DARK", "light"]) == ["light", "dark"]
    assert parse_themes_list("dark, light") == ["dark", "light"]

    for empty_val in ("", " , ", []):
        with pytest.raises(ValueError):
            parse_browsers_list(empty_val)
        with pytest.raises(ValueError):
            parse_themes_list(empty_val)

    for bad_browser in ("safari", "edge", ";rm -rf", "chromium;id", ""):
        with pytest.raises(ValueError):
            parse_browsers_list([bad_browser])

    for bad_theme in ("solarized", "high-contrast", ";rm -rf", ""):
        with pytest.raises(ValueError):
            parse_themes_list([bad_theme])


def test_layout_audit_js_contract_and_node_syntax(tmp_path: Path) -> None:
    snippet = build_layout_audit_snippet()
    assert LAYOUT_AUDIT_JS_FUNCTION in snippet
    assert "runAstaLayoutAudit" in snippet

    for required in (
        "horizontal_overflow",
        "element_overlap",
        "clipped_text",
        "contrast_low",
        "domFingerprint",
        "ellipsis",
        "pointerEvents",
        "opacity",
        "visibility",
        "backgroundImage",
        "aria-disabled",
        "dialog",
    ):
        assert required in LAYOUT_AUDIT_JS_FUNCTION

    for forbidden in ("import ", "require(", "fetch(", "XMLHttpRequest", "http://", "https://"):
        assert forbidden not in LAYOUT_AUDIT_JS_FUNCTION
        assert forbidden not in snippet

    # Ensure single source of truth: explorer script injects the shared snippet directly
    assert snippet in _NODE_EXPLORE_SCRIPT
    assert "Horizontal layout overflow detected at 1280px viewport" not in _NODE_EXPLORE_SCRIPT

    node_bin = shutil.which("node")
    if node_bin is None:
        pytest.skip("node binary is not installed")

    probe_file = tmp_path / "layout_audit_check.mjs"
    probe_file.write_text(f"{snippet}\nexport {{ runAstaLayoutAudit, runAstaLayoutAuditFn }};\n", encoding="utf-8")
    check_probe = subprocess.run([node_bin, "--check", str(probe_file)], capture_output=True, text=True)
    assert check_probe.returncode == 0, check_probe.stderr

    explorer_file = tmp_path / "explore_check.mjs"
    explorer_file.write_text(_NODE_EXPLORE_SCRIPT, encoding="utf-8")
    check_explorer = subprocess.run([node_bin, "--check", str(explorer_file)], capture_output=True, text=True)
    assert check_explorer.returncode == 0, check_explorer.stderr


def test_layout_audit_module_has_zero_ai_imports() -> None:
    mod_path = Path(__file__).resolve().parent.parent / "asta" / "worker" / "layout_audit.py"
    tree = ast.parse(mod_path.read_text(encoding="utf-8"), filename=str(mod_path))
    allowed_stdlib = {"__future__", "re", "typing"}
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    assert imported <= allowed_stdlib, f"Unexpected imports in layout_audit.py: {imported - allowed_stdlib}"


def test_explore_models_and_parse_support_responsive_findings() -> None:
    cfg_default = ExploreConfig(target_url="https://app.example.com")
    assert cfg_default.viewports == ["mobile", "desktop"]
    assert cfg_default.browser == "chromium"

    cfg_custom = ExploreConfig(
        target_url="https://app.example.com",
        viewports=["tablet", "1440x900"],
        browser="firefox",
    )
    assert cfg_custom.viewports == ["tablet", "1440x900"]
    assert cfg_custom.browser == "firefox"

    with pytest.raises(ValidationError):
        ExploreConfig(target_url="https://app.example.com", browser="safari")  # type: ignore[arg-type]

    with pytest.raises(ValidationError):
        ExploreConfig(target_url="https://app.example.com", viewports=["not-a-viewport"])

    finding = ExploreFinding(
        finding_id="expf_001",
        category="element_overlap",
        severity="medium",
        url="https://app.example.com/",
        detail="Overlap",
        viewport="mobile",
        theme="dark",
        browser="webkit",
    )
    assert finding.expectation_source == "defined_universal_check"
    assert (finding.viewport, finding.theme, finding.browser) == ("mobile", "dark", "webkit")

    report = ExplorationReport(
        explore_id="explore_1",
        project_id="proj_1",
        target_url="https://app.example.com",
        origin="https://app.example.com",
        outcome=ExploreOutcome.COMPLETED,
        max_steps=3,
    )
    assert report.verdict == "Inconclusive"

    raw = json.dumps(
        {
            "steps_executed": 1,
            "visited_urls": ["http://127.0.0.1:4200/"],
            "discovered_routes": ["http://127.0.0.1:4200/"],
            "skipped_off_origin": [],
            "steps": [
                {"step": 1, "action": "navigate", "url": "http://127.0.0.1:4200/", "status_code": 200}
            ],
            "findings": [
                {
                    "category": "layout_overflow",
                    "severity": "medium",
                    "url": "http://127.0.0.1:4200/",
                    "step_index": 1,
                    "selector": ".hero",
                    "viewport": "mobile",
                    "theme": "light",
                    "browser": "chromium",
                    "detail": "[mobile] Horizontal overflow",
                },
                {
                    "category": "element_overlap",
                    "severity": "medium",
                    "url": "http://127.0.0.1:4200/",
                    "step_index": 1,
                    "selector": "#cta",
                    "viewport": "mobile",
                    "theme": "dark",
                    "browser": "firefox",
                    "detail": "[mobile] Elements overlap",
                },
                {
                    "category": "clipped_text",
                    "severity": "low",
                    "url": "http://127.0.0.1:4200/",
                    "step_index": 1,
                    "selector": ".badge",
                    "viewport": "tablet",
                    "theme": "light",
                    "browser": "webkit",
                    "detail": "[tablet] Clipped text",
                },
                {
                    "category": "contrast_low",
                    "severity": "medium",
                    "url": "http://127.0.0.1:4200/",
                    "step_index": 1,
                    "selector": "p.muted",
                    "viewport": "desktop",
                    "theme": "dark",
                    "browser": "chromium",
                    "detail": "[desktop] Contrast ratio 2.3 < 4.5",
                },
            ],
            "screenshots": [],
            "trace_file": None,
        }
    ).encode("utf-8")

    parsed = parse_explore_result_bytes(raw, expected_origin="http://127.0.0.1:4200")
    cats = [f.category for f in parsed["findings"]]
    assert cats == ["layout_overflow", "element_overlap", "clipped_text", "contrast_low"]
    assert [(f.viewport, f.theme, f.browser) for f in parsed["findings"]] == [
        ("mobile", "light", "chromium"),
        ("mobile", "dark", "firefox"),
        ("tablet", "light", "webkit"),
        ("desktop", "dark", "chromium"),
    ]
    assert all(f.expectation_source == "defined_universal_check" for f in parsed["findings"])


def test_explorer_passes_viewports_and_browser_and_drafts_are_multi_viewport(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    proj = Project.create("http://127.0.0.1:4205", ws, black_box=True, scope_types=["ui"])
    recorded_cfgs: list[dict[str, Any]] = []

    class _CaptureSandbox(DockerSandbox):
        def __init__(self, *, run_id: str, **_kw: Any) -> None:
            super().__init__(
                docker_client=MagicMock(), artifact_dir=tmp_path / "art", labels={"run": run_id}
            )
            self._scratch_dir = tmp_path / "scratch" / run_id

        @property
        def is_available(self) -> bool:
            return True

        def prepare(self, req: Any) -> None:
            assert self._scratch_dir is not None
            self._scratch_dir.mkdir(parents=True, exist_ok=True)

        def execute(self, req: Any) -> ExecutionResult:
            assert self._scratch_dir is not None
            recorded_cfgs.append(
                json.loads((self._scratch_dir / "explore_config.json").read_text(encoding="utf-8"))
            )
            (self._scratch_dir / "explore_result.json").write_text(
                json.dumps(
                    {
                        "steps_executed": 1,
                        "visited_urls": ["http://127.0.0.1:4205/"],
                        "discovered_routes": ["http://127.0.0.1:4205/"],
                        "skipped_off_origin": [],
                        "steps": [
                            {
                                "step": 1,
                                "action": "navigate",
                                "url": "http://127.0.0.1:4205/",
                                "status_code": 200,
                            }
                        ],
                        "findings": [],
                        "screenshots": [],
                        "trace_file": None,
                    }
                ),
                encoding="utf-8",
            )
            return ExecutionResult(
                exit_code=0,
                stdout="",
                stderr="",
                timed_out=False,
                killed=False,
                duration_seconds=0.1,
                resource_usage={},
                artifacts=["explore_result.json"],
            )

        def read_output_file(self, rel: str, max_bytes: int = 5 * 1024 * 1024) -> bytes | None:
            assert self._scratch_dir is not None
            path = self._scratch_dir / rel
            return path.read_bytes() if path.is_file() else None

        def cleanup(self) -> None:
            pass

    agent = ExploratoryBrowserAgent(ws, sandbox_factory=_CaptureSandbox)
    report = agent.explore(
        project=proj,
        config=ExploreConfig(
            target_url="http://127.0.0.1:4205",
            viewports=["mobile", "1440x900"],
            browser="firefox",
            allow_loopback_targets=True,
        ),
    )
    assert report.outcome == ExploreOutcome.COMPLETED
    assert report.verdict == "Inconclusive"
    assert recorded_cfgs[0]["browser"] == "firefox"
    assert recorded_cfgs[0]["viewports"] == [
        {"name": "mobile", "width": 390, "height": 844},
        {"name": "1440x900", "width": 1440, "height": 900},
    ]

    assert report.draft_dir is not None
    draft_content = (Path(report.draft_dir) / report.draft_files[0]).read_text(encoding="utf-8")
    assert "setViewportSize" in draft_content
    assert '"mobile"' in draft_content and '"1440x900"' in draft_content

    direct_drafts = _build_deterministic_playwright_drafts(
        target_url="http://127.0.0.1:4205",
        focus=None,
        visited_urls=["http://127.0.0.1:4205/"],
        findings=[],
        max_files=1,
    )
    assert "setViewportSize" in direct_drafts[0].content
    assert '"mobile"' in direct_drafts[0].content and '"desktop"' in direct_drafts[0].content


def test_explorer_script_uses_engine_specific_launch_options() -> None:
    assert "browserName === 'chromium'" in _NODE_EXPLORE_SCRIPT
    assert "browserName === 'firefox'" in _NODE_EXPLORE_SCRIPT
    assert "browserName === 'webkit'" in _NODE_EXPLORE_SCRIPT
    assert "firefoxUserPrefs" in _NODE_EXPLORE_SCRIPT
    assert "network.proxy.allow_hijacking_localhost" in _NODE_EXPLORE_SCRIPT
    assert "--disable-dev-shm-usage" in _NODE_EXPLORE_SCRIPT
    assert "--proxy-bypass-list=<-loopback>" in _NODE_EXPLORE_SCRIPT
    # Ensure Chromium flags appear only once, inside the chromium branch
    assert _NODE_EXPLORE_SCRIPT.count("--disable-dev-shm-usage") == 1
    assert _NODE_EXPLORE_SCRIPT.count("--proxy-bypass-list=<-loopback>") == 1


def test_explorer_runs_a11y_before_layout_loop_with_per_viewport_cap() -> None:
    a11y_pos = _NODE_EXPLORE_SCRIPT.index("const a11y = await runA11yCheck(page);")
    vp_loop_pos = _NODE_EXPLORE_SCRIPT.index("for (const vp of viewports)")
    layout_call_pos = _NODE_EXPLORE_SCRIPT.index("await runAstaLayoutAudit(page)")
    assert a11y_pos < vp_loop_pos < layout_call_pos
    assert "maxTotalLayoutFindings" in _NODE_EXPLORE_SCRIPT
    assert "perViewportCap" in _NODE_EXPLORE_SCRIPT
    assert "balanced.length < perViewportCap" in _NODE_EXPLORE_SCRIPT  # round-robin by kind


def test_contrast_skips_unparseable_bg_and_translucent_ancestor(tmp_path: Path) -> None:
    node_bin = shutil.which("node")
    if node_bin is None:
        pytest.skip("node binary is not installed")

    harness = tmp_path / "contrast_harness.mjs"
    harness.write_text(
        f"const auditFn = {LAYOUT_AUDIT_JS_FUNCTION};\n"
        r"""
function makeEl(opts) {
  const el = {
    nodeType: 1,
    tagName: (opts.tag || 'P').toUpperCase(),
    id: opts.id || '',
    classList: [],
    childNodes: opts.text ? [{ nodeType: 3, nodeValue: opts.text }] : [],
    parentElement: opts.parent || null,
    clientWidth: opts.clientWidth ?? 100,
    clientHeight: opts.clientHeight ?? 20,
    scrollWidth: opts.scrollWidth ?? 100,
    scrollHeight: opts.scrollHeight ?? 20,
    disabled: false,
    children: [],
    getAttribute: () => null,
    closest: () => null,
    getBoundingClientRect: () => ({
      left: 0, top: 0, right: opts.width ?? 100, bottom: opts.height ?? 20,
      width: opts.width ?? 100, height: opts.height ?? 20,
    }),
    _style: {
      display: 'block',
      visibility: 'visible',
      opacity: '1',
      pointerEvents: 'auto',
      overflowX: 'visible',
      overflowY: 'visible',
      textOverflow: 'clip',
      backgroundImage: 'none',
      backgroundColor: 'rgba(0, 0, 0, 0)',
      color: 'rgb(255, 255, 255)',
      fontSize: '16px',
      fontWeight: '400',
      colorScheme: 'light',
      ...(opts.style || {}),
    },
  };
  return el;
}

function runScenario(elements) {
  const docEl = makeEl({ tag: 'HTML', style: { backgroundColor: 'rgb(255, 255, 255)' } });
  const body = makeEl({ tag: 'BODY', parent: docEl });
  const nodes = elements.map((spec) => spec(body));
  globalThis.window = {
    innerWidth: 1280,
    innerHeight: 720,
    getComputedStyle: (el) => el._style,
  };
  globalThis.document = {
    documentElement: docEl,
    body: {
      querySelectorAll: () => nodes,
    },
    querySelectorAll: () => [],
  };
  return auditFn(['contrast_low']);
}

const scenarios = {
  oklch_bg: runScenario([
    (body) => {
      const wrap = makeEl({
        tag: 'DIV',
        parent: body,
        style: { backgroundColor: 'oklch(0.2 0.05 260)' },
      });
      return makeEl({
        id: 'oklch-text',
        parent: wrap,
        text: 'Hello',
        style: { color: 'rgb(255, 255, 255)' },
      });
    },
  ]),
  lab_bg: runScenario([
    (body) => {
      const wrap = makeEl({
        tag: 'DIV',
        parent: body,
        style: { backgroundColor: 'lab(20% 10 -20)' },
      });
      return makeEl({
        id: 'lab-text',
        parent: wrap,
        text: 'Hello',
        style: { color: 'rgb(255, 255, 255)' },
      });
    },
  ]),
  color_srgb_bg: runScenario([
    (body) => {
      const wrap = makeEl({
        tag: 'DIV',
        parent: body,
        style: { backgroundColor: 'color(srgb 0.1 0.1 0.1)' },
      });
      return makeEl({
        id: 'srgb-text',
        parent: wrap,
        text: 'Hello',
        style: { color: 'rgb(255, 255, 255)' },
      });
    },
  ]),
  translucent_ancestor: runScenario([
    (body) => {
      const wrap = makeEl({
        tag: 'DIV',
        parent: body,
        style: { backgroundColor: 'rgb(0, 0, 0)', opacity: '0.5' },
      });
      return makeEl({
        id: 'op-text',
        parent: wrap,
        text: 'Hello',
        style: { color: 'rgb(255, 255, 255)' },
      });
    },
  ]),
  inline_low_contrast: runScenario([
    (body) => makeEl({
      tag: 'SPAN',
      id: 'muted-inline',
      parent: body,
      text: 'Muted',
      clientWidth: 0,
      clientHeight: 0,
      width: 60,
      height: 16,
      style: { display: 'inline', color: 'rgb(200, 200, 200)' },
    }),
  ]),
  opaque_high_contrast: runScenario([
    (body) => makeEl({
      id: 'ok-text',
      parent: body,
      text: 'Readable',
      style: { color: 'rgb(0, 0, 0)', backgroundColor: 'rgb(255, 255, 255)' },
    }),
  ]),
};

console.log(JSON.stringify(scenarios));
""",
        encoding="utf-8",
    )
    proc = subprocess.run([node_bin, str(harness)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    results = json.loads(proc.stdout)
    assert results["oklch_bg"]["defects"] == []
    assert results["lab_bg"]["defects"] == []
    assert results["color_srgb_bg"]["defects"] == []
    assert results["translucent_ancestor"]["defects"] == []
    assert results["opaque_high_contrast"]["defects"] == []
    assert len(results["inline_low_contrast"]["defects"]) == 1
    assert results["inline_low_contrast"]["defects"][0]["kind"] == "contrast_low"
    assert results["inline_low_contrast"]["defects"][0]["selector"] == "#muted-inline"


def test_hidden_and_sr_only_nodes_do_not_exhaust_scan_caps(tmp_path: Path) -> None:
    node_bin = shutil.which("node")
    if node_bin is None:
        pytest.skip("node binary is not installed")

    harness = tmp_path / "scan_cap_harness.mjs"
    harness.write_text(
        f"const auditFn = {LAYOUT_AUDIT_JS_FUNCTION};\n"
        r"""
function makeEl(opts) {
  return {
    nodeType: 1,
    tagName: (opts.tag || 'P').toUpperCase(),
    id: opts.id || '',
    classList: [],
    childNodes: opts.text ? [{ nodeType: 3, nodeValue: opts.text }] : [],
    parentElement: opts.parent || null,
    clientWidth: opts.clientWidth ?? 100,
    clientHeight: opts.clientHeight ?? 20,
    scrollWidth: opts.scrollWidth ?? 100,
    scrollHeight: opts.scrollHeight ?? 20,
    disabled: false,
    children: [],
    getAttribute: () => null,
    closest: () => null,
    getBoundingClientRect: () => ({
      left: 0, top: 0, right: opts.width ?? 100, bottom: opts.height ?? 20,
      width: opts.width ?? 100, height: opts.height ?? 20,
    }),
    _style: {
      display: 'block',
      visibility: 'visible',
      opacity: '1',
      pointerEvents: 'auto',
      overflowX: 'visible',
      overflowY: 'visible',
      textOverflow: 'clip',
      backgroundImage: 'none',
      backgroundColor: 'rgba(0, 0, 0, 0)',
      color: 'rgb(0, 0, 0)',
      fontSize: '16px',
      fontWeight: '400',
      colorScheme: 'light',
      ...(opts.style || {}),
    },
  };
}

const docEl = makeEl({ tag: 'HTML', style: { backgroundColor: 'rgb(255, 255, 255)' } });
const body = makeEl({ tag: 'BODY', parent: docEl });
const nodes = [];
for (let i = 0; i < 300; i += 1) {
  nodes.push(makeEl({
    id: `hidden-${i}`,
    parent: body,
    text: 'Hidden text',
    style: { display: 'none', color: 'rgb(200, 200, 200)', overflowX: 'hidden' },
    scrollWidth: 200,
  }));
}
for (let i = 0; i < 250; i += 1) {
  nodes.push(makeEl({
    id: `sr-${i}`,
    parent: body,
    text: 'Screen reader text',
    width: 1,
    height: 1,
    clientWidth: 1,
    clientHeight: 1,
    scrollWidth: 200,
    style: { color: 'rgb(200, 200, 200)', overflowX: 'hidden' },
  }));
}
nodes.push(makeEl({
  id: 'real-clipped',
  parent: body,
  text: 'Visible clipped text',
  clientWidth: 50,
  scrollWidth: 200,
  style: { overflowX: 'hidden', color: 'rgb(0, 0, 0)' },
}));
nodes.push(makeEl({
  id: 'real-low-contrast',
  parent: body,
  text: 'Visible low contrast',
  style: { color: 'rgb(210, 210, 210)' },
}));

globalThis.window = {
  innerWidth: 1280,
  innerHeight: 720,
  getComputedStyle: (el) => el._style,
};
globalThis.document = {
  documentElement: docEl,
  body: { querySelectorAll: () => nodes },
  querySelectorAll: () => [],
};
console.log(JSON.stringify(auditFn(['clipped_text', 'contrast_low'])));
""",
        encoding="utf-8",
    )
    proc = subprocess.run([node_bin, str(harness)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    defects = json.loads(proc.stdout)["defects"]
    by_kind = {d["kind"]: d["selector"] for d in defects}
    assert by_kind == {
        "clipped_text": "#real-clipped",
        "contrast_low": "#real-low-contrast",
    }
