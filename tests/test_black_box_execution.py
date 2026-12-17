"""Tests for ASTA v1.3.2 black-box web/API execution, loopback gateway routing, and manual spec import."""

from __future__ import annotations

import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from click.testing import CliRunner

from asta.adapters.playwright_crawler import (
    import_workspace_playwright_specs,
    save_page_contexts,
)
from asta.cli import cli
from asta.context_extractor import PageContext, PageFormField, PageFormInfo
from asta.evaluator import AttemptStatus
from asta.models import Workspace
from asta.worker import api_worker
from asta.worker.black_box_web_worker import (
    BLACKBOX_WORKER_ARGV,
    stage_black_box_web_inputs,
)
from asta.worker.docker_sandbox import DockerSandbox
from asta.worker.egress import (
    EgressPolicyValidator,
    NetworkPhase,
    TargetPolicy,
    _resolve_connect_host,
)
from asta.worker.env_prep import prepare_adapter_environments
from asta.worker.runner import WorkerRunner
from asta.worker.sandbox import ExecutionRequest, ExecutionResult, NetworkPolicy, ResourceLimits


def _sample_openapi_doc(title: str = "PolyCalc API") -> dict[str, Any]:
    return {
        "openapi": "3.1.0",
        "info": {"title": title, "version": "1.0.0"},
        "paths": {
            "/health": {
                "get": {
                    "responses": {"200": {"description": "ok"}},
                }
            }
        },
    }


def _start_mock_server(
    routes: dict[str, tuple[int, dict[str, str], bytes]],
) -> tuple[ThreadingHTTPServer, int]:
    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path in routes:
                code, headers, body = routes[path]
            else:
                code, headers, body = 404, {"Content-Type": "text/plain"}, b"not found"
            self.send_response(code)
            for k, v in headers.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, server.server_address[1]


def _fake_resolver(mapping: dict[str, list[str]]):
    def _resolve(host: str, port: int) -> list[str]:
        return list(mapping.get(host, [host]))

    return _resolve


def test_egress_loopback_host_gateway_translation() -> None:
    resolver = _fake_resolver(
        {
            "localhost": ["127.0.0.1"],
            "host.docker.internal": ["192.168.65.254"],
        }
    )

    container_policy = TargetPolicy(
        phase=NetworkPhase.EXECUTION,
        network_enabled=True,
        allowed_targets=("http://localhost:8000",),
        allow_loopback_targets=True,
        translate_loopback_to_host_gateway=True,
    )
    container_validator = EgressPolicyValidator(container_policy, resolver=resolver)
    assert _resolve_connect_host("localhost", container_policy) == "host.docker.internal"
    decision = container_validator.validate_url("http://localhost:8000/openapi.json")
    assert decision.allowed is True
    assert decision.host == "localhost"
    assert decision.resolved_ips == ("192.168.65.254",)

    host_policy = TargetPolicy(
        phase=NetworkPhase.EXECUTION,
        network_enabled=True,
        allowed_targets=("http://localhost:8000",),
        allow_loopback_targets=True,
        translate_loopback_to_host_gateway=False,
    )
    host_validator = EgressPolicyValidator(host_policy, resolver=resolver)
    assert _resolve_connect_host("localhost", host_policy) == "localhost"
    host_decision = host_validator.validate_url("http://localhost:8000/openapi.json")
    assert host_decision.allowed is True
    assert host_decision.resolved_ips == ("127.0.0.1",)

    metadata_validator = EgressPolicyValidator(
        TargetPolicy(
            phase=NetworkPhase.EXECUTION,
            network_enabled=True,
            allowed_targets=("http://169.254.169.254",),
            allow_loopback_targets=True,
            allow_private_targets=True,
            translate_loopback_to_host_gateway=True,
        )
    )
    md_decision = metadata_validator.validate_url("http://169.254.169.254/latest/meta-data/")
    assert md_decision.allowed is False
    assert "metadata" in md_decision.reason.lower() or "blocked" in md_decision.reason.lower()


def test_docker_sandbox_allows_blackbox_worker_and_extra_hosts(tmp_path: Path) -> None:
    sb = DockerSandbox(artifact_dir=tmp_path)
    fake_client = MagicMock()
    fake_client.api.create_host_config.side_effect = lambda **kw: kw
    sb._docker_client = fake_client

    req = ExecutionRequest(
        command=list(BLACKBOX_WORKER_ARGV),
        workdir="/workspace/outputs",
        env={},
        resource_limits=ResourceLimits(),
        network_policy=NetworkPolicy(
            enabled=True,
            allowed_hosts=["http://localhost:3000"],
            scoped_api_egress=True,
            allow_loopback_targets=True,
        ),
        mounts=[],
        timeout_seconds=60,
        extra_hosts={"host.docker.internal": "host-gateway"},
    )
    host_cfg = sb._build_host_config(req)
    assert host_cfg["extra_hosts"] == {"host.docker.internal": "host-gateway"}

    sb._shared_network_name = "asta-bb-net"
    assert sb._setup_network(req.network_policy, list(BLACKBOX_WORKER_ARGV)) == "asta-bb-net"

    sb._shared_network_name = None
    with pytest.raises(ValueError, match="Scoped egress is permitted only"):
        sb._setup_network(req.network_policy, ["node", "-e", "console.log(1)"])


def test_plan_openapi_auto_fetches_and_caches_spec(tmp_path: Path, monkeypatch) -> None:
    doc = _sample_openapi_doc("AutoAPI")
    raw = json.dumps(doc).encode("utf-8")
    server, port = _start_mock_server(
        {"/openapi.json": (200, {"Content-Type": "application/json"}, raw)}
    )
    try:
        monkeypatch.chdir(tmp_path)
        runner = CliRunner()
        base_url = f"http://127.0.0.1:{port}"
        add_res = runner.invoke(
            cli,
            ["project", "add", base_url, "--black-box", "--confirm-ownership", "--types", "api", "--json"],
        )
        assert add_res.exit_code == 0, add_res.output
        project_id = json.loads(add_res.output)["data"]["project_id"]

        plan_res = runner.invoke(
            cli,
            ["plan", base_url, "--types", "api", "--openapi-spec", "auto", "--json"],
        )
        assert plan_res.exit_code == 0, plan_res.output

        proj = Workspace(tmp_path).get_project(project_id)
        assert proj is not None
        plan = proj.get_current_plan(tmp_path)
        assert plan is not None
        api_checks = [c for c in plan.get_included_checks() if c.adapter_id == "schemathesis_adapter"]
        assert len(api_checks) == 1
        spec = api_checks[0].execution_spec
        assert spec["network_policy"]["allow_loopback_targets"] is True
        cached_name = spec["openapi_cached_file"]
        assert cached_name and cached_name.startswith("openapi_cached_")
        cached_path = tmp_path / ".asta" / "projects" / project_id / "runs" / cached_name
        assert cached_path.is_file()
        assert hashlib.sha256(cached_path.read_bytes()).hexdigest() == spec["openapi_sha256"]
    finally:
        server.shutdown()
        server.server_close()


def test_plan_openapi_auto_probes_swagger_fallback(tmp_path: Path, monkeypatch) -> None:
    doc = _sample_openapi_doc("SwaggerFallback")
    raw = json.dumps(doc).encode("utf-8")
    server, port = _start_mock_server(
        {"/swagger.json": (200, {"Content-Type": "application/json"}, raw)}
    )
    try:
        monkeypatch.chdir(tmp_path)
        runner = CliRunner()
        base_url = f"http://127.0.0.1:{port}"
        add_res = runner.invoke(
            cli,
            ["project", "add", base_url, "--black-box", "--confirm-ownership", "--types", "api", "--json"],
        )
        assert add_res.exit_code == 0, add_res.output
        project_id = json.loads(add_res.output)["data"]["project_id"]

        plan_res = runner.invoke(
            cli,
            ["plan", base_url, "--types", "api", "--openapi-spec", "auto", "--json"],
        )
        assert plan_res.exit_code == 0, plan_res.output
        proj = Workspace(tmp_path).get_project(project_id)
        assert proj is not None
        plan = proj.get_current_plan(tmp_path)
        assert plan is not None
        spec = next(
            c.execution_spec for c in plan.get_included_checks() if c.adapter_id == "schemathesis_adapter"
        )
        assert spec["openapi_spec"] == f"{base_url}/swagger.json"
    finally:
        server.shutdown()
        server.server_close()


def test_plan_openapi_cross_origin_rejected_and_cached_tamper_fails_closed(
    tmp_path: Path, monkeypatch
) -> None:
    doc = _sample_openapi_doc()
    server, port = _start_mock_server(
        {"/openapi.json": (200, {"Content-Type": "application/json"}, json.dumps(doc).encode("utf-8"))}
    )
    try:
        monkeypatch.chdir(tmp_path)
        runner = CliRunner()
        base_url = f"http://127.0.0.1:{port}"
        add_res = runner.invoke(
            cli,
            ["project", "add", base_url, "--black-box", "--confirm-ownership", "--types", "api", "--json"],
        )
        assert add_res.exit_code == 0, add_res.output
        project_id = json.loads(add_res.output)["data"]["project_id"]

        bad_plan = runner.invoke(
            cli,
            [
                "plan",
                base_url,
                "--types",
                "api",
                "--openapi-spec",
                f"http://127.0.0.1:{port + 1}/openapi.json",
                "--json",
            ],
        )
        assert bad_plan.exit_code != 0
        assert "origin" in bad_plan.output.lower()

        good_plan = runner.invoke(
            cli,
            ["plan", base_url, "--types", "api", "--openapi-spec", "auto", "--json"],
        )
        assert good_plan.exit_code == 0, good_plan.output
        proj = Workspace(tmp_path).get_project(project_id)
        assert proj is not None
        plan = proj.get_current_plan(tmp_path)
        assert plan is not None
        cached_name = next(
            c.execution_spec["openapi_cached_file"]
            for c in plan.get_included_checks()
            if c.adapter_id == "schemathesis_adapter"
        )
        assert runner.invoke(cli, ["approve", base_url, "--confirm-all", "--json"]).exit_code == 0

        # Tamper with cached OpenAPI JSON after approval -> WorkerRunner must fail closed.
        cached_file = tmp_path / ".asta" / "projects" / project_id / "runs" / cached_name
        cached_file.write_text('{"openapi":"3.1.0","info":{"title":"Evil"},"paths":{}}', encoding="utf-8")

        class _NoopSandbox:
            def __init__(self, **_kwargs: Any) -> None:
                self.scratch_dir = tmp_path / "noop_sb"
                self.scratch_dir.mkdir(parents=True, exist_ok=True)
                self.last_cleanup_report = {"cleanup_ok": True}

            @property
            def is_available(self) -> bool:
                return True

            def get_image_provenance(self) -> dict[str, Any]:
                return {"image": "asta-worker:1.0", "digest": "sha256:stub"}

            def prepare(self, request: ExecutionRequest) -> None:
                return None

            def execute(self, request: ExecutionRequest) -> ExecutionResult:
                raise AssertionError("Tampered OpenAPI cache should abort before execute()")

            def read_output_file(self, relative_path: str, max_bytes: int = 1024 * 1024) -> bytes | None:
                return None

            def cleanup(self) -> None:
                return None

        monkeypatch.setattr(
            WorkerRunner,
            "_check_docker_worker_ready",
            lambda self, r: (True, "ok", {"image": "asta-worker:1.0", "digest": "sha256:stub"}),
        )
        monkeypatch.setattr(
            WorkerRunner, "_prepare_environments", lambda self, p, c, s, progress_cb=None: {}
        )

        wr = WorkerRunner(tmp_path, sandbox_factory=lambda **kw: _NoopSandbox(**kw))
        summary = wr.execute_run(project=proj, selected_types=list(proj.scope.types))
        assert summary.verdict != "Passed"
        assert summary.checks
        assert summary.checks[0]["status"] in {"Error", "Failed", "Inconclusive"}
        assert "hash mismatch" in summary.checks[0]["attempts"][0]["reason"].lower()
    finally:
        server.shutdown()
        server.server_close()


def test_api_worker_loads_staged_cached_openapi_file(tmp_path: Path, monkeypatch) -> None:
    outputs_dir = tmp_path / "outputs"
    outputs_dir.mkdir()
    doc = _sample_openapi_doc("Staged")
    raw = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode("utf-8")
    sha = hashlib.sha256(raw).hexdigest()
    (outputs_dir / "openapi_cached.json").write_bytes(raw)

    real_path = Path

    class _FakePath:
        def __new__(cls, *args: Any):
            if args and str(args[0]) == "/workspace/outputs":
                return real_path(outputs_dir)
            return real_path(*args)

    monkeypatch.setattr(api_worker, "Path", _FakePath)
    loaded = api_worker._load_spec(
        "http://localhost:8000/openapi.json", sha, cached_file="openapi_cached_x.json"
    )
    assert loaded["info"]["title"] == "Staged"

    with pytest.raises(ValueError, match="hash differs"):
        api_worker._load_spec(
            "http://localhost:8000/openapi.json",
            "0" * 64,
            cached_file="openapi_cached_x.json",
        )


def test_crawl_contexts_feed_suggest_and_draft(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    url = "http://localhost:3000"
    add_res = runner.invoke(
        cli,
        ["project", "add", url, "--black-box", "--confirm-ownership", "--types", "ui,accessibility", "--json"],
    )
    assert add_res.exit_code == 0, add_res.output
    project_id = json.loads(add_res.output)["data"]["project_id"]

    save_page_contexts(
        tmp_path,
        project_id,
        [
            PageContext(
                url="http://localhost:3000/",
                title="PolyCalc",
                status_code=200,
                routes_discovered=["http://localhost:3000/history"],
                forms=[
                    PageFormInfo(
                        action="/calc",
                        method="POST",
                        fields=[PageFormField(name="expression", input_type="text")],
                        submit_text="=",
                    )
                ],
                interactive_elements=[{"tag": "button", "text": "="}],
            ),
            PageContext(
                url="http://localhost:3000/history",
                title="PolyCalc History",
                status_code=200,
                interactive_elements=[{"tag": "button", "text": "Clear"}],
            ),
        ],
    )

    sug_res = runner.invoke(cli, ["suggest", url, "--json"])
    assert sug_res.exit_code == 0, sug_res.output
    sug_data = json.loads(sug_res.output)["data"]
    assert any("playwright" in g.get("description", "").lower() for g in sug_data["gaps"])

    draft_res = runner.invoke(cli, ["draft", url, "--json"])
    assert draft_res.exit_code == 0, draft_res.output
    draft_data = json.loads(draft_res.output)["data"]
    assert draft_data["page_contexts_count"] == 2
    crawled_spec = (
        tmp_path / ".asta" / "projects" / project_id / "drafts" / "tests" / "e2e" / "crawled_web.spec.ts"
    )
    assert crawled_spec.is_file()
    content = crawled_spec.read_text(encoding="utf-8")
    assert "http://localhost:3000/history" in content
    assert json.dumps('[name="expression"]') in content


def test_import_spec_plan_approve_and_staging_tamper_guard(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    codegen_spec = tmp_path / "calculator.spec.ts"
    codegen_spec.write_text(
        "import { test, expect } from '@playwright/test';\n"
        "test('calc works', async ({ page }) => { await page.goto('/'); });\n",
        encoding="utf-8",
    )

    runner = CliRunner()
    url = "http://localhost:3000"
    add_res = runner.invoke(
        cli,
        ["project", "add", url, "--black-box", "--confirm-ownership", "--types", "ui,accessibility", "--json"],
    )
    assert add_res.exit_code == 0, add_res.output
    project_id = json.loads(add_res.output)["data"]["project_id"]

    plan_res = runner.invoke(
        cli,
        [
            "plan",
            url,
            "--types",
            "ui,accessibility",
            "--import-spec",
            str(codegen_spec),
            "--json",
        ],
    )
    assert plan_res.exit_code == 0, plan_res.output
    proj = Workspace(tmp_path).get_project(project_id)
    assert proj is not None
    plan = proj.get_current_plan(tmp_path)
    assert plan is not None
    cap_ids = {c.capability_id: c for c in plan.get_included_checks()}
    assert "playwright_ui" in cap_ids
    assert "playwright_accessibility" in cap_ids

    ui_spec = cap_ids["playwright_ui"].execution_spec
    assert ui_spec["execution_mode"] == "black_box_web"
    assert ui_spec["command_argv"] == BLACKBOX_WORKER_ARGV
    assert ui_spec["workspace_specs"] == ["calculator.spec.ts"]
    assert len(ui_spec["workspace_specs_sha256"]) == 64

    # env_prep must skip lockfile dependency staging for black_box_web checks.
    assert (
        prepare_adapter_environments(
            workspace_path=tmp_path,
            project=proj,
            checks=plan.get_included_checks(),
            source_path=tmp_path,
            image_resolver=lambda _aid: "asta-worker-playwright:1.1",
            sandbox_factory=lambda **_kw: MagicMock(),
        )
        == {}
    )

    scratch = tmp_path / "scratch_out"
    scratch.mkdir()
    stage_black_box_web_inputs(
        scratch_dir=scratch,
        workspace_path=tmp_path,
        project_id=project_id,
        spec=ui_spec,
    )
    assert (scratch / "asta_blackbox_audit.mjs").is_file()
    assert (scratch / "bb_specs" / "calculator.spec.ts").is_file()
    staged_cfg = json.loads((scratch / "blackbox_input.json").read_text(encoding="utf-8"))
    assert staged_cfg["workspace_specs"] == ["calculator.spec.ts"]

    # Editing workspace spec after plan breaks SHA-256 verification inside staging.
    ws_spec_copy = tmp_path / ".asta" / "projects" / project_id / "specs" / "calculator.spec.ts"
    ws_spec_copy.write_text("console.log('tampered');\n", encoding="utf-8")
    with pytest.raises(ValueError, match="hash differs"):
        stage_black_box_web_inputs(
            scratch_dir=scratch,
            workspace_path=tmp_path,
            project_id=project_id,
            spec=ui_spec,
        )

    # Also validate import helper rejects unsafe extensions cleanly.
    bad_ext = tmp_path / "not_a_spec.py"
    bad_ext.write_text("x = 1\n", encoding="utf-8")
    with pytest.raises(ValueError, match=".spec.ts"):
        import_workspace_playwright_specs(tmp_path, project_id, [bad_ext])


def test_black_box_web_run_with_mocked_sandbox_parses_junit_and_axe(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    url = "http://127.0.0.1:3000"
    add_res = runner.invoke(
        cli,
        ["project", "add", url, "--black-box", "--confirm-ownership", "--types", "ui,accessibility", "--json"],
    )
    assert add_res.exit_code == 0
    project_id = json.loads(add_res.output)["data"]["project_id"]
    save_page_contexts(tmp_path, project_id, [PageContext(url=f"{url}/", title="App", status_code=200)])

    plan_res = runner.invoke(cli, ["plan", url, "--types", "ui,accessibility", "--json"])
    assert plan_res.exit_code == 0, plan_res.output
    assert runner.invoke(cli, ["approve", url, "--confirm-all", "--json"]).exit_code == 0

    scenario: dict[str, list[dict[str, Any]]] = {"axe_violations": []}
    captured_cmds: list[list[str]] = []

    class _FakeBlackBoxSandbox:
        def __init__(self, **_kwargs: Any) -> None:
            self.scratch_dir: Path | None = None
            self.last_cleanup_report = {"cleanup_ok": True}

        @property
        def is_available(self) -> bool:
            return True

        def get_image_provenance(self) -> dict[str, Any]:
            return {"image": "asta-worker-playwright:1.1", "digest": "sha256:fake"}

        def prepare(self, request: ExecutionRequest) -> None:
            self.scratch_dir = tmp_path / f"sb_{id(self)}"
            self.scratch_dir.mkdir(parents=True, exist_ok=True)

        def execute(self, request: ExecutionRequest) -> ExecutionResult:
            assert self.scratch_dir is not None
            captured_cmds.append(list(request.command))
            assert (self.scratch_dir / "asta_blackbox_audit.mjs").is_file()
            assert (self.scratch_dir / "blackbox_input.json").is_file()
            cfg = json.loads((self.scratch_dir / "blackbox_input.json").read_text(encoding="utf-8"))
            assert cfg["allow_loopback_targets"] is True

            violations = scenario["axe_violations"]
            (self.scratch_dir / "pw_artifacts").mkdir(parents=True, exist_ok=True)
            (self.scratch_dir / "pw_artifacts" / "axe_results.json").write_text(
                json.dumps({"violations": violations}),
                encoding="utf-8",
            )
            (self.scratch_dir / "worker_meta.json").write_text(
                json.dumps({"playwright_version": "1.50.0"}),
                encoding="utf-8",
            )
            (self.scratch_dir / "junit.xml").write_text(
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<testsuites><testsuite name="black_box_web" tests="1" failures="0" errors="0" skipped="0">'
                '<testcase classname="black_box_web" name="audit" time="0.1" />'
                "</testsuite></testsuites>",
                encoding="utf-8",
            )
            return ExecutionResult(
                exit_code=0,
                stdout="black-box audit ran",
                stderr="",
                timed_out=False,
                killed=False,
                duration_seconds=0.1,
                resource_usage={},
                artifacts=["junit.xml", "worker_meta.json", "pw_artifacts/axe_results.json"],
            )

        def read_output_file(self, relative_path: str, max_bytes: int = 1024 * 1024) -> bytes | None:
            assert self.scratch_dir is not None
            target = self.scratch_dir / relative_path
            return target.read_bytes()[:max_bytes] if target.is_file() else None

        def cleanup(self) -> None:
            return None

    monkeypatch.setattr(WorkerRunner, "_check_docker_worker_ready", lambda self, r: (True, "ok", {}))
    monkeypatch.setattr(
        WorkerRunner, "_check_extra_adapter_images_ready", lambda self, r, c: (True, "ok")
    )
    monkeypatch.setattr(
        WorkerRunner, "_prepare_environments", lambda self, p, c, s, progress_cb=None: {}
    )

    wr = WorkerRunner(tmp_path, sandbox_factory=lambda **kw: _FakeBlackBoxSandbox(**kw))
    proj = Workspace(tmp_path).get_project(project_id)
    assert proj is not None

    pass_summary = wr.execute_run(
        project=proj, selected_types=list(proj.scope.types), run_name="bb-pass"
    )
    assert pass_summary.verdict == "Passed in tested scope", "; ".join(
        f"{c['capability_id']}:{c['status']}:{c['reason']}" for c in pass_summary.checks
    )
    assert all(cmd == BLACKBOX_WORKER_ARGV for cmd in captured_cmds)
    assert all(c["status"] == AttemptStatus.PASSED.value for c in pass_summary.checks)

    scenario["axe_violations"] = [
        {"id": "color-contrast", "impact": "serious", "description": "Insufficient contrast"}
    ]
    fail_summary = wr.execute_run(
        project=proj, selected_types=list(proj.scope.types), run_name="bb-fail"
    )
    assert fail_summary.verdict == "Failures found"
    assert any(c["status"] == AttemptStatus.FAILED.value for c in fail_summary.checks)


def test_wave4_gap_analysis_multilang_per_page_controls_and_suggest_oracles(
    tmp_path: Path, monkeypatch
) -> None:
    """Black-box gap analysis avoids pytest stubs/local repo heuristics, isolates per-page controls, and wires oracles."""
    from asta.ai.gap_analysis import analyze_test_gaps
    from asta.oracle_extractor import OracleBundle, RequirementOracle, save_project_oracles

    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    url = "http://localhost:3000"
    add_res = runner.invoke(
        cli,
        ["project", "add", url, "--black-box", "--confirm-ownership", "--types", "ui", "--json"],
    )
    assert add_res.exit_code == 0, add_res.output
    proj_id = json.loads(add_res.output)["data"]["project_id"]

    save_page_contexts(
        tmp_path,
        proj_id,
        [
            PageContext(
                url=f"{url}/login",
                status_code=200,
                forms=[PageFormInfo(fields=[PageFormField(name="username")])],
            ),
            PageContext(
                url=f"{url}/search",
                status_code=200,
                forms=[PageFormInfo(fields=[PageFormField(name="query")])],
            ),
        ],
    )
    save_project_oracles(
        tmp_path,
        proj_id,
        OracleBundle(
            project_id=proj_id,
            oracles=[
                RequirementOracle(
                    oracle_id="orc_bb_1",
                    title="US-99: Login Flow",
                    description="User signs in",
                    acceptance_criteria=["POST /session returns 200"],
                    source_file="story.md",
                    source_format="markdown",
                    content_hash="a" * 64,
                )
            ],
        ),
    )

    sug = runner.invoke(cli, ["suggest", url, "--json"])
    assert sug.exit_code == 0, sug.output
    sug_data = json.loads(sug.output)["data"]
    gap_types = {g["type"] for g in sug_data["gaps"]}
    assert "requirement_oracle" in gap_types
    assert not (gap_types & {"no_ci_cd", "no_test_config", "no_test_runner"})
    for s in sug_data["suggested_checks"]:
        assert not s["file"].endswith(".py")
        assert "pytest.skip" not in s["content"]

    crawled_draft = next(s for s in sug_data["suggested_checks"] if s["file"].endswith("crawled_web.spec.ts"))
    parts = crawled_draft["content"].split("test('crawled page ")
    page1_block = parts[1]
    page2_block = parts[2]
    assert json.dumps('[name="username"]') in page1_block
    assert json.dumps('[name="query"]') not in page1_block
    assert json.dumps('[name="query"]') in page2_block
    assert json.dumps('[name="username"]') not in page2_block

    # Go local project emits Go oracle draft and detects existing *_test.go files
    go_dir = tmp_path / "go_svc"
    go_dir.mkdir()
    (go_dir / "go.mod").write_text("module example.com/svc\n\ngo 1.22\n", encoding="utf-8")
    (go_dir / "main.go").write_text("package main\nfunc main() {}\n", encoding="utf-8")
    (go_dir / "main_test.go").write_text("package main\n", encoding="utf-8")
    go_gaps = analyze_test_gaps(
        str(go_dir),
        oracles=[
            RequirementOracle(
                oracle_id="orc_go_1",
                title="FR-1: Go Health",
                description="Health endpoint",
                acceptance_criteria=["GET /healthz ok"],
                source_file="spec.md",
                source_format="markdown",
                content_hash="b" * 64,
            )
        ],
    )
    assert go_gaps.existing_coverage["unit"] == 1
    assert not any(g["type"] == "missing_unit_tests" for g in go_gaps.gaps)
    assert go_gaps.suggested_checks[0]["file"].endswith("_test.go")


def test_wave4_import_spec_with_repo_pw_shard_and_worker_config(
    tmp_path: Path, monkeypatch
) -> None:
    """`--import-spec` is not dropped when repo has playwright.config.ts, `--shard` forwards, and worker merges specs XML."""
    from asta.worker.black_box_web_worker import _NODE_BLACKBOX_AUDIT_SCRIPT

    monkeypatch.chdir(tmp_path)
    repo = tmp_path / "hybrid_app"
    repo.mkdir()
    (repo / "package.json").write_text('{"name":"hybrid","version":"1.0.0"}', encoding="utf-8")
    (repo / "playwright.config.ts").write_text("export default {};\n", encoding="utf-8")
    (repo / "e2e").mkdir()
    (repo / "e2e" / "home.spec.ts").write_text("test('home', async () => {});\n", encoding="utf-8")

    manual = tmp_path / "imported_flow.spec.ts"
    manual.write_text("test('imported', async ({ page }) => { await page.goto('/'); });\n", encoding="utf-8")

    runner = CliRunner()
    add_res = runner.invoke(
        cli, ["project", "add", str(repo), "--confirm-ownership", "--types", "ui", "--json"]
    )
    assert add_res.exit_code == 0, add_res.output
    proj_id = json.loads(add_res.output)["data"]["project_id"]

    plan_res = runner.invoke(
        cli,
        [
            "plan",
            str(repo),
            "--types",
            "ui",
            "--target-url",
            "http://127.0.0.1:3000",
            "--import-spec",
            str(manual),
            "--shard",
            "1/2",
            "--json",
        ],
    )
    assert plan_res.exit_code == 0, plan_res.output
    plan = Workspace(tmp_path).get_project(proj_id).get_current_plan(tmp_path)
    ui_check = next(c for c in plan.get_included_checks() if c.capability_id == "playwright_ui")
    assert ui_check.execution_spec["execution_mode"] == "black_box_web"
    assert ui_check.execution_spec["workspace_specs"] == ["imported_flow.spec.ts"]
    assert ui_check.execution_spec["shard"] == "1/2"
    assert ui_check.execution_spec["expectation_source"] == "user_criteria"

    scratch = tmp_path / "bb_stage"
    scratch.mkdir()
    stage_black_box_web_inputs(
        scratch_dir=scratch,
        workspace_path=tmp_path,
        project_id=proj_id,
        spec=ui_check.execution_spec,
    )
    staged_cfg = json.loads((scratch / "blackbox_input.json").read_text(encoding="utf-8"))
    assert staged_cfg["shard"] == "1/2"
    assert "'--disable-dev-shm-usage'" in _NODE_BLACKBOX_AUDIT_SCRIPT
    assert "parseJunitTestCases" in _NODE_BLACKBOX_AUDIT_SCRIPT

    # Black-box plan without imported specs or oracles reports defined_universal_check honestly
    from asta.models import Project

    bb_url = "http://127.0.0.1:4111"
    assert (
        runner.invoke(
            cli, ["project", "add", bb_url, "--black-box", "--confirm-ownership", "--types", "ui", "--json"]
        ).exit_code
        == 0
    )
    bb_plan_res = runner.invoke(cli, ["plan", bb_url, "--types", "ui", "--json"])
    assert bb_plan_res.exit_code == 0, bb_plan_res.output
    bb_proj = Project.load(bb_url, tmp_path)
    assert bb_proj is not None
    bb_plan = bb_proj.get_current_plan(tmp_path)
    bb_ui = next(c for c in bb_plan.get_included_checks() if c.capability_id == "playwright_ui")
    assert bb_ui.execution_spec["expectation_source"] == "defined_universal_check"
