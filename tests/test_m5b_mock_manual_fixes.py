"""M5b manual mock fixes: sidecar DNS alias, vitest include, diagnosability."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from asta.adapters.jest_adapter import JestAdapter
from asta.adapters.manifest import JEST_ADAPTER_MANIFEST, PYTEST_ADAPTER_MANIFEST
from asta.adapters.pytest_adapter import PytestAdapter
from asta.planner_selectors import resolve_js_selectors
from asta.worker.sidecars import SidecarManager, http_mock_spec

ROOT = Path(__file__).resolve().parents[1]


def test_mock_alias_registered_at_create_not_via_connect(tmp_path: Path) -> None:
    """Aliases must ride networking_config at create time.

    Creating with network_mode=<net> then network.connect(aliases=...)
    fails "already exists in network", so mock-default never resolved,
    the test request never reached the stub, and journal stayed 0.
    """
    captured: dict = {}
    calls: list[str] = []

    class FakeContainer:
        short_id = "abc"
        name = "mock"
        attrs = {"State": {"Health": {"Status": "healthy"}},
                 "NetworkSettings": {"Networks": {}}}

        def start(self) -> None:
            calls.append("start")

        def reload(self) -> None:
            pass

        def kill(self, signal=None) -> None:  # type: ignore[no-untyped-def]
            calls.append("kill")

        def remove(self, v=True, force=True) -> None:  # type: ignore[no-untyped-def]
            calls.append("remove")

    class FakeNetwork:
        def connect(self, container, aliases=None) -> None:  # type: ignore[no-untyped-def]
            calls.append("connect")

        def remove(self) -> None:
            calls.append("network-remove")

    def create_container(**kw):  # type: ignore[no-untyped-def]
        captured.update(kw)
        return {"Id": "abc"}

    container = FakeContainer()
    fake_client = SimpleNamespace(
        images=SimpleNamespace(get=lambda image: object()),
        networks=SimpleNamespace(
            create=lambda **kw: FakeNetwork(),
            get=lambda name: FakeNetwork()),
        api=SimpleNamespace(
            create_host_config=lambda **kw: kw,
            create_container=create_container),
        containers=SimpleNamespace(get=lambda cid: container),
        close=lambda: calls.append("close"),
    )
    manager = SidecarManager(docker_client=fake_client, run_id="run_x")
    try:
        manager.create_network("asta-sidecar-run_x", internal=True)
        manager.start_sidecar(
            "http_mock:default",
            spec=http_mock_spec("default", str(tmp_path / "stubs.json")))
        assert manager.build_mock_env() == {
            "ASTA_MOCK_DEFAULT_URL": "http://mock-default:8080"}
    finally:
        manager.cleanup_all()
    endpoints = captured["networking_config"]["EndpointsConfig"]
    assert endpoints == {
        "asta-sidecar-run_x": {"Aliases": ["mock-default"]}}
    # Invalid DNS label "http_mock:default" must not be an alias, and no
    # post-create connect (which Docker rejects) is attempted.
    assert "connect" not in calls
    assert "network_mode" not in captured["host_config"]


def test_vitest_include_excludes_ts_integration_selector(tmp_path: Path) -> None:
    """PolyCalc shape: include only .test.tsx, integration file is .ts."""
    frontend = tmp_path / "frontend"
    (frontend / "tests" / "unit").mkdir(parents=True)
    (frontend / "tests" / "integration").mkdir(parents=True)
    (frontend / "vitest.config.ts").write_text(
        "export default { test: { include: ['tests/**/*.test.tsx'] } }\n")
    (frontend / "package.json").write_text(json.dumps({"name": "fe"}))
    (frontend / "tests" / "unit" / "Calculator.test.tsx").write_text("x")
    (frontend / "tests" / "integration" / "api.test.ts").write_text("x")

    pkg, runner, unit, _ = resolve_js_selectors(tmp_path, integration=False)
    assert (pkg, runner) == ("frontend", "vitest")
    assert unit == ["tests/unit/Calculator.test.tsx"]
    # Excluded by config include -> no selectors -> planner marks the
    # check unsupported instead of running vitest into "No test files
    # found" (exit 1, missing JUnit).
    _, _, integration, _ = resolve_js_selectors(tmp_path, integration=True)
    assert integration == []


def test_vitest_include_brace_expansion(tmp_path: Path) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "vitest.config.ts").write_text(
        "export default { test: { include: ['tests/**/*.{test,spec}.ts'] } }\n")
    (tmp_path / "package.json").write_text(json.dumps({"name": "fe"}))
    (tmp_path / "tests" / "a.test.ts").write_text("x")
    (tmp_path / "tests" / "b.spec.ts").write_text("x")
    _, _, selectors, _ = resolve_js_selectors(tmp_path, integration=False)
    assert selectors == ["tests/a.test.ts", "tests/b.spec.ts"]


def test_pytest_failure_reason_names_first_failure() -> None:
    junit = (
        b'<testsuites><testsuite tests="1" failures="1">'
        b'<testcase classname="t" name="test_mock_health">'
        b'<failure message="URLError: Name or service not known">x</failure>'
        b"</testcase></testsuite></testsuites>"
    )
    out = PytestAdapter(PYTEST_ADAPTER_MANIFEST).parse_output(
        exit_code=1, duration_seconds=1.0, stdout="", stderr="",
        junit_xml_bytes=junit)
    assert out.failure_reason is not None
    assert "1 test failure(s) reported" in out.failure_reason
    assert "test_mock_health" in out.failure_reason
    assert "Name or service not known" in out.failure_reason


def test_jest_missing_junit_includes_output_tail() -> None:
    out = JestAdapter(JEST_ADAPTER_MANIFEST).parse_output(
        exit_code=1, duration_seconds=1.0,
        stdout="No test files found, exiting with code 1",
        stderr="", junit_xml_bytes=None, runner="vitest")
    assert out.failure_reason is not None
    assert "missing or invalid (exit_code=1)" in out.failure_reason
    assert "No test files found" in out.failure_reason


def test_manual_script_powershell_body_json_escaped() -> None:
    text = (ROOT / "docs" / "manual-test-script-m5b.md").read_text()
    assert r"""--body-json '{\"ok\": true}'""" in text
    assert """--body-json '{"ok": true}'""" not in text
