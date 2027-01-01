"""M5c manual fixes: app-sidecar DNS alias, WS transport error, mock guard.

Manual run (Windows/Docker): GraphQL/SOAP/async failed with DNS
resolution for 'sidecar', websocket ws-auth was mislabelled failed,
and pytest_integration failed only on a leftover M5b mock test.
"""

from __future__ import annotations

import socket
from pathlib import Path
from types import SimpleNamespace

from asta.planner_selectors import (
    mock_dependent_test_files,
    resolve_pytest_selectors,
)
from asta.protocols.models import ProtocolCheckSpec, aggregate_results
from asta.protocols.websocket_execution import run_websocket_check
from asta.worker.protocol_worker import WorkerContext
from asta.worker.runner import WorkerRunner


def test_app_sidecar_alias_registered_at_create_not_via_connect(
    tmp_path: Path,
) -> None:
    """Alias 'sidecar' must ride networking_config at create time.

    Creating with network_mode=<net> then network.connect(aliases=...)
    fails "already exists in network"; swallowing it left 'sidecar'
    unresolvable for protocol/async workers.
    """
    captured: dict = {}
    calls: list[str] = []

    class FakeContainer:
        def start(self) -> None:
            calls.append("start")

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
        networks=SimpleNamespace(
            create=lambda **kw: FakeNetwork(),
            get=lambda name: FakeNetwork(),
        ),
        api=SimpleNamespace(create_container=create_container),
        containers=SimpleNamespace(get=lambda cid: container),
    )
    fake_sandbox = SimpleNamespace(
        _client=fake_client,
        _image="asta-worker:1.0",
        _network_name=None,
        _network=None,
        _docker_mounts=None,
        _prepared=False,
        _prepare_mounts=lambda mounts: {},
        _build_host_config=lambda req: {"network_mode": "asta-sidecar-run_x"},
    )
    runner = object.__new__(WorkerRunner)
    runner._create_sandbox = lambda run_id: fake_sandbox  # type: ignore[method-assign]
    runner._sidecar_port = 8000

    started, network_name, health = runner._start_sidecar(
        run_id="run_x",
        worker_id="w1",
        source_path=tmp_path,
        sidecar_config={
            "start_cmd": "uvicorn backend.m5c_fixture:app --host 0.0.0.0 --port 8000",
            "health_url": "/health",
            "port": 8000,
        },
        existing_network_name="asta-sidecar-run_x",
    )
    assert started is container
    assert network_name == "asta-sidecar-run_x"
    assert health == "http://127.0.0.1:8000/health"
    endpoints = captured["networking_config"]["EndpointsConfig"]
    assert endpoints == {"asta-sidecar-run_x": {"Aliases": ["sidecar"]}}
    assert "network_mode" not in captured["host_config"]
    assert "connect" not in calls
    assert calls == ["start"]


def _ctx() -> WorkerContext:
    spec = {
        "adapter_id": "protocol_adapter",
        "target_url": "http://sidecar:8000/",
        "network_policy": {
            "enabled": True,
            "allowed_targets": ["http://sidecar:8000"],
            "allow_private_targets": True,
        },
        "credential_settings": {"header": "Authorization", "prefix": "Bearer "},
    }
    return WorkerContext(spec, None, env={})


def test_ws_auth_dns_failure_is_error_not_failed() -> None:
    def connect(url, *, headers, subprotocols, timeout):  # type: ignore[no-untyped-def]
        raise socket.gaierror(
            -3, "Temporary failure in name resolution")

    check = ProtocolCheckSpec.model_validate({
        "id": "ws-auth", "name": "auth", "protocol": "websocket",
        "target": "/ws/private", "messages": [],
        "expect_auth_rejection": True, "timeout_seconds": 5,
    })
    result = run_websocket_check(
        _ctx(), check, clients={"websocket_connect": connect})
    assert result["status"] == "error", result
    assert "name resolution" in (result["first_error"] or "")
    assert "transport" in (result["first_error"] or "")

    agg = aggregate_results([
        result,
        {"id": "ws-other", "status": "failed", "first_error": None,
         "unsupported_reason": None},
    ])
    assert agg["raw_outcome"] == "error"
    assert "name resolution" in agg["failure_reason"]
    assert "ws-other" in agg["failure_reason"]


def _polycalc_like(tmp_path: Path) -> Path:
    integ = tmp_path / "backend" / "tests" / "integration"
    integ.mkdir(parents=True)
    (integ / "test_api_integration.py").write_text(
        "def test_ok():\n    assert True\n")
    (integ / "test_mock_health.py").write_text(
        "import os\n\n\ndef test_mock_health():\n"
        "    url = os.environ['ASTA_MOCK_DEFAULT_URL'] + '/health'\n"
        "    assert url\n")
    return tmp_path


def test_mock_dependent_excluded_without_mocks(tmp_path: Path) -> None:
    root = _polycalc_like(tmp_path)
    assert mock_dependent_test_files(root) == [
        "backend/tests/integration/test_mock_health.py"]

    plan = resolve_pytest_selectors(
        root, {"pytest_integration"}, mocks_enabled=False)
    entry = plan["pytest_integration"]
    assert entry["selectors"] == [
        "backend/tests/integration/test_api_integration.py"]
    assert entry["excluded_mock_dependent"] == [
        "backend/tests/integration/test_mock_health.py"]

    # With mocks in the plan the file stays selected.
    plan = resolve_pytest_selectors(
        root, {"pytest_integration"}, mocks_enabled=True)
    assert "backend/tests/integration/test_mock_health.py" in (
        plan["pytest_integration"]["selectors"])


def test_mock_dependent_ignored_under_directory_selector(
    tmp_path: Path,
) -> None:
    integ = tmp_path / "tests" / "integration"
    integ.mkdir(parents=True)
    (integ / "test_api.py").write_text("def test_ok():\n    assert True\n")
    (integ / "test_mock_health.py").write_text(
        "import os\nURL = os.environ['ASTA_MOCK_DEFAULT_URL']\n")
    plan = resolve_pytest_selectors(
        tmp_path, {"pytest_integration"}, mocks_enabled=False)
    entry = plan["pytest_integration"]
    assert entry["selectors"] == ["tests/integration"]
    assert entry["ignore_paths"] == ["tests/integration/test_mock_health.py"]
