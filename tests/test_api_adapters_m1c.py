"""Unit tests for API adapters and checked outbound transport."""

from __future__ import annotations

import hashlib
import http.server
import json
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from click.testing import CliRunner

from asta.adapters.httpx_adapter import CheckedResponse, HttpxAdapter
from asta.adapters.pytest_adapter import PytestExecutionOutput
from asta.adapters.schemathesis_adapter import SchemathesisAdapter
from asta.cli import cli
from asta.models import Project
from asta.worker.api_worker import run_payload
from asta.worker.egress import EgressPolicyValidator, NetworkPhase, TargetPolicy
from asta.worker.runner import WorkerRunner, _redact_api_worker_stdout, _serialize_adapter_output


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Set-Cookie", "session=server-secret")
        self.end_headers()
        self.wfile.write(b'{"ok":true}')

    def log_message(self, _format: str, *_args: Any) -> None:
        pass


@pytest.fixture
def local_server():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_httpx_adapter_records_assertion_evidence_without_auth_secrets() -> None:
    secret = "ASTA_API_AUTH_SECRET"
    observed: dict[str, Any] = {}

    def request_fn(url, method, headers, body, timeout):
        observed.update(url=url, method=method, headers=headers, body=body, timeout=timeout)
        return CheckedResponse(
            status_code=200,
            headers={"Content-Type": "application/json", "Set-Cookie": "session=other-secret"},
            content=(f'{{"ok":true,"echo":"{secret}"}}').encode(),
            elapsed_seconds=0.025,
        )

    output = HttpxAdapter().execute(
        target_url="https://api.example.test",
        assertions=[
            {"id": "health", "path": "/health", "expected_status": 200, "json_equals": {"ok": True}},
        ],
        request_fn=request_fn,
        credential=secret,
    )

    assert output["raw_outcome"] == "passed", output
    assert observed["headers"]["authorization"] == f"Bearer {secret}"
    assert output["cases"][0]["request_headers"]["authorization"] == "[REDACTED]"
    assert output["cases"][0]["response_headers"]["Set-Cookie"] == "[REDACTED]"
    assert output["cases"][0]["expected"] == {
        "expected_status": 200,
        "json_equals": {"ok": True},
    }


def test_httpx_adapter_does_not_pass_when_no_expected_result_is_defined() -> None:
    output = HttpxAdapter().execute(
        target_url="https://api.example.test",
        assertions=[{"path": "/health"}],
        request_fn=lambda *_args: CheckedResponse(200, {}, b"ok", 0.01),
    )
    assert output["raw_outcome"] == "error"
    assert "expected result" in output["failure_reason"]


def test_schemathesis_adapter_detects_an_openapi_contract_failure() -> None:
    schema = {
        "openapi": "3.0.3",
        "info": {"title": "Fixture API", "version": "1.0.0"},
        "paths": {
            "/health": {
                "get": {"responses": {"200": {"description": "healthy"}}},
            },
        },
    }
    output = SchemathesisAdapter().execute(
        target_url="https://api.example.test",
        schema=schema,
        request_fn=lambda *_args: CheckedResponse(500, {"Content-Type": "text/plain"}, b"broken", 0.01),
    )

    assert output["tests_executed"] == 1
    assert output["failed_count"] == 1
    assert output["raw_outcome"] == "failed"


def test_checked_transport_pins_loopback_only_when_explicitly_allowed(local_server: int) -> None:
    origin = f"http://127.0.0.1:{local_server}"
    policy = TargetPolicy(
        phase=NetworkPhase.EXECUTION,
        network_enabled=True,
        allowed_targets=(origin,),
        allow_loopback_targets=True,
    )
    response = EgressPolicyValidator(policy).request_http_checked(f"{origin}/ok")
    assert response.status_code == 200
    assert response.body == b'{"ok":true}'


def test_checked_transport_rejects_ssrf_redirect_before_following(local_server: int) -> None:
    origin = f"http://127.0.0.1:{local_server}"
    policy = TargetPolicy(
        phase=NetworkPhase.EXECUTION,
        network_enabled=True,
        allowed_targets=(origin,),
        allow_loopback_targets=True,
    )
    with pytest.raises(PermissionError, match="Cross-origin redirects are denied"):
        EgressPolicyValidator(policy).request_http_checked(f"{origin}/redirect")


def test_api_worker_checks_target_scope_before_request(local_server: int) -> None:
    origin = f"http://127.0.0.1:{local_server}"
    spec = {
        "adapter_id": "httpx_adapter",
        "target_url": origin,
        "assertions": [{"id": "ok", "path": "/ok", "expected_status": 200}],
        "limits": {"timeout_seconds": 10},
        "network_policy": {
            "enabled": True,
            "allowed_targets": [origin],
            "allow_private_targets": False,
            "allow_loopback_targets": True,
        },
    }
    output = run_payload({"spec": spec}, credential="worker-only-secret")

    assert output["raw_outcome"] == "passed", output
    assert output["tests_executed"] == 1
    assert output["cases"][0]["response_headers"]["Set-Cookie"] == "[REDACTED]"
    assert "worker-only-secret" not in json.dumps(output)


def test_malformed_api_worker_output_maps_to_error(tmp_path) -> None:
    runner = WorkerRunner(tmp_path)
    output = runner._parse_api_adapter_output(
        plan_check=SimpleNamespace(adapter_id="httpx_adapter"),
        exit_code=2,
        stdout="not-json",
        duration_seconds=0.1,
        timed_out=False,
        killed=False,
        cancelled=False,
        artifact_refs={},
    )

    assert output["raw_outcome"] == "malformed_output"
    assert output["error_count"] == 1
    assert "Invalid API adapter output" in output["failure_reason"]


def test_attempt_output_serialization_accepts_pytest_model_and_api_dict() -> None:
    pytest_output = PytestExecutionOutput(
        adapter_id="pytest_adapter",
        adapter_version="1.0.0",
        tool_name="pytest",
        tool_version="9.2.0",
        exit_code=0,
        duration_seconds=0.1,
        raw_outcome="passed",
        tests_total=1,
        tests_executed=1,
        passed_count=1,
        failed_count=0,
        error_count=0,
        skipped_count=0,
        junit_valid=True,
    )
    api_output = {
        "adapter_id": "httpx_adapter",
        "raw_outcome": "failed",
        "failed_count": 1,
        "cases": [{"id": "planted-defect", "status": "failed"}],
    }

    assert _serialize_adapter_output(pytest_output) == pytest_output.to_dict()
    assert _serialize_adapter_output(api_output) == api_output
    assert _serialize_adapter_output(api_output) is not api_output


def test_api_worker_stdout_redaction_preserves_valid_json_and_removes_secrets() -> None:
    secret = "live-test-secret"
    output = {
        "adapter_id": "httpx_adapter",
        "cases": [
            {
                "request_headers": {"authorization": f"Bearer {secret}"},
                "response_body": f'{{"echo":"Bearer {secret}"}}',
                "diagnostic": "custom-canary-value",
            }
        ],
    }

    redacted_stdout, redacted = _redact_api_worker_stdout(
        json.dumps(output), extra_canaries=(secret, "custom-canary-value")
    )
    parsed = json.loads(redacted_stdout)

    assert redacted is True
    assert secret not in redacted_stdout
    assert "custom-canary-value" not in redacted_stdout
    assert parsed["cases"][0]["request_headers"]["authorization"] == "[REDACTED]"


def test_api_plan_binds_target_assertions_and_openapi_hash(tmp_path: Path, monkeypatch) -> None:
    workspace = tmp_path / "workspace"
    source = tmp_path / "api-project"
    workspace.mkdir()
    source.mkdir()
    spec_bytes = (
        b"openapi: 3.0.3\ninfo:\n  title: API fixture\n  version: 1.0.0\n"
        b"paths:\n  /health:\n    get:\n      responses:\n        '200':\n          description: healthy\n"
    )
    (source / "openapi.yaml").write_bytes(spec_bytes)
    (source / "asta.toml").write_text(
        'schema_version = 1\n\n[project]\nname = "api-project"\nsource = "."\n\n'
        '[scope]\ntypes = ["api"]\nrisk_approval = "high"\n\n'
        '[execution]\ntimeout_seconds = 60\nmax_workers = 1\n\n'
        '[api]\nassertions = [{ id = "health", path = "/health", expected_status = 200 }]\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(workspace)
    cli_runner = CliRunner()

    added = cli_runner.invoke(cli, ["project", "add", str(source), "--types", "api"], input="y\n")
    assert added.exit_code == 0, added.output
    planned = cli_runner.invoke(
        cli,
        [
            "plan", str(source), "--target-url", "https://api.example.test/v1",
            "--openapi-spec", "openapi.yaml",
        ],
    )
    assert planned.exit_code == 0, planned.output

    project = Project.load(str(source.resolve()), workspace)
    assert project is not None
    plan = project.get_current_plan(workspace)
    assert plan is not None
    specs = {check.capability_id: check.execution_spec for check in plan.checks}
    assert specs["schemathesis_api"].get("target_url") == "https://api.example.test/v1", [
        (check.capability_id, check.state, check.reason, check.adapter_id, check.execution_spec)
        for check in plan.checks
        if check.capability_id in {"schemathesis_api", "httpx_api_assert"}
    ]
    assert specs["schemathesis_api"]["openapi_sha256"] == hashlib.sha256(spec_bytes).hexdigest()
    assert specs["schemathesis_api"]["network_policy"]["allowed_targets"] == [
        "https://api.example.test"
    ]
    assert specs["httpx_api_assert"]["assertions"] == [
        {"id": "health", "path": "/health", "expected_status": 200}
    ]


def test_schemathesis_preserves_lowercase_content_type_header() -> None:
    adapter = SchemathesisAdapter()
    spec = {
        "openapi": "3.1.0",
        "info": {"title": "Health API", "version": "1.0.0"},
        "paths": {
            "/health": {
                "get": {
                    "responses": {
                        "200": {
                            "description": "OK",
                            "content": {"application/json": {"schema": {"type": "object"}}},
                        }
                    }
                }
            }
        },
    }

    def _fake_request(url: str, method: str, _headers: dict[str, str], _body: bytes | None, _timeout: float) -> CheckedResponse:
        return CheckedResponse(
            status_code=200,
            headers={"content-type": "application/json"},
            content=b'{"status":"healthy"}',
            elapsed_seconds=0.01,
        )

    out = adapter.execute(
        target_url="http://127.0.0.1:8000",
        schema=spec,
        request_fn=_fake_request,
    )
    assert out["raw_outcome"] == "passed", out
    assert out["failed_count"] == 0
    assert out["passed_count"] == 1
