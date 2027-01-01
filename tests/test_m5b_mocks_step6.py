"""M5b step 6: http_mock runtime, journal verification, plan integration."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from asta.cli import cli
from asta.evaluator import AttemptStatus, CheckEvaluation, DeterministicEvaluator
from asta.mocks.config import (
    build_mock_plan_config,
    parse_expected_call,
    reject_external_mock_targets,
    wiremock_mappings,
)
from asta.mocks.models import ExpectedCall, MockBundle, MockStub
from asta.mocks.server import StubServer, make_http_server
from asta.mocks.verification import normalize_wiremock_journal, verify_journal
from asta.worker.sidecars import SidecarManager, http_mock_spec, wiremock_spec


def _stub(**kw) -> MockStub:  # type: ignore[no-untyped-def]
    base = {"id": "MOCK-001", "name": "get-health", "service": "default",
            "method": "GET", "path_pattern": "/health",
            "response_body": {"ok": True}, "status": "approved"}
    return MockStub(**{**base, **kw})


def test_stub_server_match_unstubbed_faults_journal() -> None:
    server = StubServer([
        _stub(),
        _stub(id="MOCK-002", name="boom", path_pattern="/boom",
              fault_mode="error_500"),
        _stub(id="MOCK-003", name="bad", path_pattern="/bad",
              fault_mode="malformed"),
    ])
    status, _, body = server.handle("GET", "/health", {})
    assert status == 200 and json.loads(body) == {"ok": True}
    status, _, body = server.handle("GET", "/nope", {})
    assert status == 404 and json.loads(body)["error"] == "unstubbed"
    assert server.handle("GET", "/boom", {})[0] == 500
    assert server.handle("GET", "/bad", {})[2] == b"{not valid json"
    # Admin endpoints are not journaled.
    assert server.handle("GET", "/__asta/health", {})[0] == 200
    journal = json.loads(server.handle("GET", "/__asta/journal", {})[2])
    assert [e["unstubbed"] for e in journal["entries"]] == [
        False, True, False, False]


def test_stub_server_over_real_http() -> None:
    httpd = make_http_server([_stub()], "default", host="127.0.0.1", port=0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        port = httpd.server_address[1]
        with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/health", timeout=5) as resp:
            assert json.loads(resp.read()) == {"ok": True}
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/trap", timeout=5)
        assert exc.value.code == 404
    finally:
        httpd.shutdown()


def test_journal_verification_expected_and_unstubbed_never_passes() -> None:
    journals = {"default": [
        {"seq": 1, "service": "default", "method": "GET", "path": "/health",
         "matched": True, "unstubbed": False, "status": 200},
        {"seq": 2, "service": "default", "method": "GET", "path": "/trap",
         "matched": False, "unstubbed": True, "status": 404},
    ]}
    result = verify_journal(
        requires_mocks=["default"],
        expected_calls=[ExpectedCall(method="GET", path_pattern="/health"),
                        ExpectedCall(method="POST", path_pattern="/charge")],
        journals=journals)
    assert result["verified"] is False
    assert any("Unstubbed" in f for f in result["findings"])
    assert any("POST /charge" in f for f in result["findings"])
    ok = verify_journal(
        requires_mocks=["default"],
        expected_calls=[ExpectedCall(method="GET", path_pattern="/health")],
        journals={"default": journals["default"][:1]})
    assert ok["verified"] is True and ok["egress_disabled"] is True

    # Evaluator: journal failure flips an otherwise-passing run.
    from asta.evaluator import ExpectationSource

    check = CheckEvaluation(
        check_id="c1", check_key="k", capability_id="pytest_integration",
        status=AttemptStatus.PASSED,
        attempt_statuses=(AttemptStatus.PASSED,),
        expectation_source=ExpectationSource.EXISTING_TEST,
        reason="ok", evidence_verified=True)
    evaluation = DeterministicEvaluator().evaluate_run(
        [check], ["integration"], mocks=result)
    assert evaluation.overall_verdict.value == "Failures found"
    assert evaluation.mocks is not None


def test_plan_config_validation_and_external_rejection() -> None:
    bundle = MockBundle(project_id="p1", stubs=[_stub()])
    config = build_mock_plan_config(
        bundle, requires_mocks=["default"],
        expected_calls=[parse_expected_call("GET /health x2",
                                           default_service="default")])
    assert config.env_for_checks() == {
        "ASTA_MOCK_DEFAULT_URL": "http://mock-default:8080"}
    assert config.expected_calls[0].min_count == 2
    assert parse_expected_call(
        "payments POST /charge", default_service="default").service == "payments"
    with pytest.raises(ValueError, match="external/production"):
        reject_external_mock_targets(target_url="https://api.example.com/")
    with pytest.raises(ValueError, match="No approved"):
        build_mock_plan_config(
            MockBundle(stubs=[_stub(status="proposed")]),
            requires_mocks=["default"])
    with pytest.raises(ValueError, match="No mock stubs"):
        build_mock_plan_config(None, requires_mocks=["default"])
    mappings = wiremock_mappings([_stub(path_pattern="/items/{id}")])
    assert mappings[0]["request"]["urlPathPattern"] == "/items/[^/]+"
    entries = normalize_wiremock_journal(
        {"requests": [{"request": {"method": "GET", "url": "/x?a=1"},
                       "response": {"status": 404}, "wasMatched": False}]},
        "default")
    assert entries[0]["unstubbed"] is True and entries[0]["path"] == "/x"


def test_sidecar_specs_and_fake_docker_lifecycle(tmp_path: Path) -> None:
    spec = http_mock_spec("payments", str(tmp_path / "stubs.json"))
    assert spec.image == "asta-worker:1.0"
    assert spec.entrypoint == ["python", "-m", "asta.mocks.server"]
    assert spec.aliases == ["mock-payments"]
    assert spec.volumes[0].endswith(":ro")
    wm = wiremock_spec("payments", str(tmp_path))
    assert wm.image.startswith("wiremock/wiremock:")
    assert wm.aliases == ["mock-payments"]

    # Fake Docker: start -> healthy -> journal -> cleanup finally.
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

        def exec_run(self, argv):  # type: ignore[no-untyped-def]
            calls.append("exec")
            return SimpleNamespace(
                exit_code=0,
                output=json.dumps({"entries": [
                    {"seq": 1, "service": "default", "method": "GET",
                     "path": "/health", "matched": True,
                     "unstubbed": False, "status": 200}]}).encode())

        def kill(self, signal=None) -> None:  # type: ignore[no-untyped-def]
            calls.append("kill")

        def remove(self, v=True, force=True) -> None:  # type: ignore[no-untyped-def]
            calls.append("remove")

    class FakeNetwork:
        def connect(self, container, aliases=None) -> None:  # type: ignore[no-untyped-def]
            calls.append(f"connect:{','.join(aliases or [])}")

        def remove(self) -> None:
            calls.append("network-remove")

    container = FakeContainer()
    fake_client = SimpleNamespace(
        images=SimpleNamespace(get=lambda image: object()),
        networks=SimpleNamespace(
            create=lambda **kw: FakeNetwork(),
            get=lambda name: FakeNetwork()),
        api=SimpleNamespace(
            create_host_config=lambda **kw: kw,
            create_container=lambda **kw: {"Id": "abc"}),
        containers=SimpleNamespace(get=lambda cid: container),
        close=lambda: calls.append("close"),
    )
    manager = SidecarManager(docker_client=fake_client, run_id="run_x")
    try:
        manager.create_network("asta-sidecar-run_x", internal=True)
        manager.start_sidecar(
            "http_mock:default",
            spec=http_mock_spec("default", str(tmp_path / "stubs.json")))
        assert manager.wait_for_healthy("http_mock:default", timeout=5)
        assert manager.build_mock_env() == {
            "ASTA_MOCK_DEFAULT_URL": "http://mock-default:8080"}
        journal = manager.fetch_mock_journal("default")
        assert journal[0]["path"] == "/health"
    finally:
        manager.cleanup_all()
    # Aliases ride networking_config at create time (post-create
    # connect is rejected by Docker); see test_m5b_mock_manual_fixes.
    assert not any(c.startswith("connect:") for c in calls)
    assert calls[-4:] == ["kill", "remove", "network-remove", "close"]


def _mock_project(tmp_path: Path, monkeypatch) -> Path:  # type: ignore[no-untyped-def]
    proj = tmp_path / "proj"
    (proj / "backend").mkdir(parents=True)
    (proj / "tests").mkdir()
    (proj / "backend" / "app.py").write_text(
        "from fastapi import FastAPI\napp = FastAPI()\n"
        "@app.get('/health')\ndef health():\n    return {'ok': True}\n")
    (proj / "tests" / "test_integration.py").write_text(
        "import os, urllib.request, json\n"
        "def test_mock_health():\n"
        "    url = os.environ['ASTA_MOCK_DEFAULT_URL'] + '/health'\n"
        "    assert json.load(urllib.request.urlopen(url))['ok']\n")
    (proj / "pyproject.toml").write_text(
        "[project]\nname='proj'\nversion='0.1'\n"
        "[tool.pytest.ini_options]\nmarkers=['integration']\n")
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    for args in (["project", "add", str(proj), "--confirm-ownership"],
                 ["understand", str(proj), "--no-ai"],
                 ["mocks", "generate", str(proj)],
                 ["mocks", "approve", str(proj), "--all"]):
        result = runner.invoke(cli, args)
        assert result.exit_code == 0, (args, result.output)
    return proj


def test_plan_binds_mocks_hash_and_rejects_external(
        tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    proj = _mock_project(tmp_path, monkeypatch)
    runner = CliRunner()
    result = runner.invoke(cli, [
        "plan", str(proj), "--types", "integration",
        "--requires-mocks", "default",
        "--mock-expect", "GET /health", "--no-ai", "--json"])
    assert result.exit_code == 0, result.output
    plan_files = sorted((tmp_path / ".asta").rglob("plan_*.json"))
    assert plan_files
    plan = json.loads(plan_files[-1].read_text())
    checks = plan.get("checks") or []
    bound = [c for c in checks
             if (c.get("execution_spec") or {}).get("requires_mocks")]
    assert bound, plan
    spec = bound[0]["execution_spec"]
    assert spec["mocks"]["egress_disabled"] is True
    assert spec["mocks"]["expected_calls"][0]["path_pattern"] == "/health"
    assert spec["mocks"]["stubs"][0]["status"] == "approved"
    provenance = plan.get("provenance") or {}
    assert provenance.get("mocks", {}).get("approved_hash")

    result = runner.invoke(cli, [
        "plan", str(proj), "--types", "integration",
        "--requires-mocks", "default",
        "--target-url", "https://api.example.com/", "--no-ai"])
    assert result.exit_code == 2
    assert "external/production" in result.output

    result = runner.invoke(cli, [
        "plan", str(proj), "--types", "integration",
        "--requires-mocks", "nope", "--no-ai"])
    assert result.exit_code == 2 and "No approved" in result.output
