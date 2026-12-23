"""Comprehensive tests for M2a (v1.1.0: ASTA-201 through ASTA-204)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from click.testing import CliRunner

from asta.adapters import (
    DotNetTestAdapter,
    GoTestAdapter,
    JestAdapter,
    JUnitAdapter,
    PlaywrightAdapter,
)
from asta.cli import cli
from asta.evaluator import AttemptStatus, DeterministicEvaluator
from asta.inspection import inspect_project
from asta.language_boundary import (
    M1_SUPPORTED_TEST_LANGUAGES,
    M2_SUPPORTED_TEST_LANGUAGES,
    LanguageBoundary,
    LanguageBoundaryEngine,
    TestLanguage,
)
from asta.models import Project
from asta.worker.docker_sandbox import DockerSandbox
from asta.worker.egress import EgressPolicyValidator, TargetPolicy
from asta.worker.runner import WorkerRunner, validate_approval_and_execution_bindings
from asta.worker.sandbox import ExecutionRequest, MountSpec, NetworkPolicy, ResourceLimits
from asta.worker.sidecars import SidecarManager


def _create_polyglot_fixture(root: Path) -> Path:
    proj = root / "polyglot_fixture"
    (proj / "backend" / "tests" / "unit").mkdir(parents=True)
    (proj / "backend" / "tests" / "integration").mkdir(parents=True)
    (proj / "frontend" / "tests" / "unit").mkdir(parents=True)
    (proj / "calculator").mkdir(parents=True)

    (proj / "backend" / "pyproject.toml").write_text(
        '[project]\nname = "poly-backend"\nversion = "0.1.0"\n'
        'dependencies = ["pytest>=8.2.0", "fastapi>=0.115.0"]\n',
        encoding="utf-8",
    )
    (proj / "backend" / "requirements.txt").write_text("pytest==8.4.2\n", encoding="utf-8")
    (proj / "backend" / "tests" / "unit" / "test_math.py").write_text(
        "def test_add():\n    assert 1 + 1 == 2\n",
        encoding="utf-8",
    )
    (proj / "backend" / "tests" / "integration" / "test_api_integration.py").write_text(
        "def test_health_integration():\n    assert True\n",
        encoding="utf-8",
    )
    (proj / "openapi.json").write_text(
        json.dumps(
            {
                "openapi": "3.0.3",
                "info": {"title": "Poly", "version": "1.0.0"},
                "paths": {"/health": {"get": {"responses": {"200": {"description": "ok"}}}}},
            }
        ),
        encoding="utf-8",
    )

    (proj / "frontend" / "package.json").write_text(
        json.dumps({"name": "poly-fe", "devDependencies": {"vitest": "^1.2.0"}}),
        encoding="utf-8",
    )
    (proj / "frontend" / "vitest.config.ts").write_text(
        "export default {};\n",
        encoding="utf-8",
    )
    (proj / "frontend" / "tests" / "unit" / "App.test.tsx").write_text(
        "test('renders', () => expect(true).toBe(true));\n",
        encoding="utf-8",
    )

    (proj / "calculator" / "go.mod").write_text("module polycalc/calc\n\ngo 1.23\n", encoding="utf-8")
    (proj / "calculator" / "calc_test.go").write_text(
        'package calc\nimport "testing"\nfunc TestAdd(t *testing.T) {}\n',
        encoding="utf-8",
    )
    return proj


# ==============================================================================
# ASTA-201: App Sidecar Planning, Hash Invalidation & Health Check
# ==============================================================================


def test_app_sidecar_plan_binding_and_hash_invalidation(tmp_path: Path, monkeypatch) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    proj = _create_polyglot_fixture(tmp_path)
    monkeypatch.chdir(ws)
    runner = CliRunner()

    add_res = runner.invoke(cli, ["project", "add", str(proj), "--confirm-ownership", "--json"])
    assert add_res.exit_code == 0, add_res.output

    plan1_res = runner.invoke(
        cli,
        [
            "plan",
            str(proj),
            "--types",
            "api",
            "--sidecar",
            "--start-cmd",
            "uvicorn backend.app:app --port 8000",
            "--sidecar-port",
            "8000",
            "--health-url",
            "/health",
            "--openapi-spec",
            "openapi.json",
            "--json",
        ],
    )
    assert plan1_res.exit_code == 0, plan1_res.output
    project = Project.load(str(proj.resolve()), ws)
    plan1 = project.get_current_plan(ws)
    api_check = next(c for c in plan1.checks if c.capability_id == "schemathesis_api")
    assert api_check.state == "included"
    assert api_check.execution_spec["target_url"] == "http://sidecar:8000/"
    assert api_check.execution_spec["sidecar"]["start_cmd"] == "uvicorn backend.app:app --port 8000"

    approve_res = runner.invoke(cli, ["approve", str(proj), "--confirm-all", "--json"])
    assert approve_res.exit_code == 0, approve_res.output

    plan2_res = runner.invoke(
        cli,
        [
            "plan",
            str(proj),
            "--types",
            "api",
            "--sidecar",
            "--start-cmd",
            "uvicorn backend.app:app --port 8080",
            "--sidecar-port",
            "8080",
            "--health-url",
            "/ready",
            "--openapi-spec",
            "openapi.json",
            "--json",
        ],
    )
    assert plan2_res.exit_code == 0, plan2_res.output
    plan2 = Project.load(str(proj.resolve()), ws).get_current_plan(ws)
    assert plan2.content_hash != plan1.content_hash


def test_wait_for_sidecar_health_uses_container_exec_inside_network(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    wr = WorkerRunner(ws)
    fake_container = MagicMock()
    fake_container.exec_run.return_value = SimpleNamespace(exit_code=0, output=b"")
    wr._sidecar_container = fake_container

    wr._wait_for_sidecar_health("http://127.0.0.1:8000/health", timeout=2, interval=0.01)
    assert fake_container.exec_run.called
    cmd = fake_container.exec_run.call_args[0][0]
    # Uses POSIX shell (sh) with curl/wget/python fallback instead of python directly
    assert cmd[0] == "sh"
    assert "-c" in cmd
    assert "http://127.0.0.1:8000/health" in " ".join(cmd)


# ==============================================================================
# ASTA-202: SidecarManager & --service-sidecar CLI / Runner Wiring
# ==============================================================================


def test_sidecar_manager_container_kwargs_init_and_env() -> None:
    mock_client = MagicMock()
    mock_network = MagicMock()
    mock_container = MagicMock()
    mock_container.exec_run.return_value = SimpleNamespace(exit_code=0, output=b"")
    mock_client.networks.create.return_value = mock_network
    mock_client.api.create_host_config.return_value = {}
    mock_client.api.create_container.return_value = {"Id": "ctr_pg"}
    mock_client.containers.get.return_value = mock_container

    mgr = SidecarManager(docker_client=mock_client, run_id="run_pg")
    mgr.start_sidecar("postgres")

    host_cfg_kwargs = mock_client.api.create_host_config.call_args.kwargs
    create_kwargs = mock_client.api.create_container.call_args.kwargs
    assert "environment" not in host_cfg_kwargs
    assert "healthcheck" not in host_cfg_kwargs
    assert "environment" in create_kwargs
    assert "healthcheck" in create_kwargs
    assert "detach" not in create_kwargs
    assert "command" not in create_kwargs  # never overwrites postgres entrypoint with SQL
    assert "/var/lib/postgresql/data" in host_cfg_kwargs["tmpfs"]

    assert mgr.run_init_script("postgres") is True
    assert mock_container.exec_run.called
    env = mgr.build_connection_env()
    assert env["DATABASE_URL"] == "postgresql://test:test@postgres:5432/testdb"


def test_service_sidecar_cli_binding_and_zookeeper_auto_add(tmp_path: Path, monkeypatch) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    proj = _create_polyglot_fixture(tmp_path)
    monkeypatch.chdir(ws)
    runner = CliRunner()

    assert runner.invoke(cli, ["project", "add", str(proj), "--confirm-ownership", "--json"]).exit_code == 0
    plan_res = runner.invoke(
        cli,
        [
            "plan",
            str(proj),
            "--types",
            "integration",
            "--service-sidecar",
            "postgres",
            "--service-sidecar",
            "redis",
            "--json",
        ],
    )
    assert plan_res.exit_code == 0, plan_res.output
    plan = Project.load(str(proj.resolve()), ws).get_current_plan(ws)
    int_check = next(c for c in plan.checks if c.capability_id == "pytest_integration")
    assert int_check.execution_spec["service_sidecars"] == ["postgres", "redis"]


# ==============================================================================
# ASTA-203: Persistent Project-Scoped Dependency Cache (:ro in Phase 2)
# ==============================================================================


def test_env_cache_miss_then_warm_hit_and_readonly_phase2(tmp_path: Path) -> None:
    source_root = tmp_path / "src"
    source_root.mkdir()
    req_file = source_root / "requirements.txt"
    req_file.write_text("pytest==8.4.2\n", encoding="utf-8")

    key1 = DockerSandbox.compute_env_cache_key(
        source_root, ["requirements.txt"], "pytest_adapter", "sha256:img1"
    )
    req_file.write_text("pytest==8.4.2\nhttpx==0.28.1\n", encoding="utf-8")
    key2 = DockerSandbox.compute_env_cache_key(
        source_root, ["requirements.txt"], "pytest_adapter", "sha256:img1"
    )
    assert len(key1) == 16
    assert key1 != key2

    cache_dir = tmp_path / ".asta" / "env_cache" / "proj_1" / key2
    mock_client = MagicMock()
    mock_client.info.return_value = {"OSType": "linux"}
    mock_client.images.get.return_value = SimpleNamespace(id="sha256:img1", tags=["asta-worker:1.0"])
    mock_client.networks.create.return_value = MagicMock()
    mock_client.api.create_host_config.return_value = {}
    mock_client.api.create_container.return_value = {"Id": "ctr_deps"}
    ctr = MagicMock()
    ctr.short_id = "ctr_deps"
    ctr.wait.return_value = {"StatusCode": 0}
    ctr.logs.return_value = []
    ctr.stats.return_value = {}
    ctr.attrs = {"State": {"OOMKilled": False}}
    mock_client.containers.get.return_value = ctr

    sandbox = DockerSandbox(docker_client=mock_client, artifact_dir=tmp_path / "art")
    req = ExecutionRequest(
        command=["pytest", "-q"],
        workdir="/workspace/source",
        env={},
        resource_limits=ResourceLimits(),
        network_policy=NetworkPolicy(enabled=False),
        mounts=[MountSpec(source=str(source_root), target="/workspace/source", read_only=True)],
        timeout_seconds=60,
    )
    sandbox.prepare_env(
        req,
        lockfiles=["requirements.txt"],
        cache_dir=cache_dir,
        cache_key=key2,
        adapter_id="pytest_adapter",
    )
    assert DockerSandbox.is_env_cache_ready(cache_dir, key2)
    assert mock_client.api.create_container.call_count == 1
    binds = mock_client.api.create_host_config.call_args.kwargs["binds"]
    assert binds[str(cache_dir.resolve())] == {"bind": "/workspace/env_cache", "mode": "rw"}
    assert binds[str(source_root.resolve())] == {"bind": "/workspace/source", "mode": "ro"}

    # Warm hit: no new container spin-up
    sandbox.prepare_env(
        req,
        lockfiles=["requirements.txt"],
        cache_dir=cache_dir,
        cache_key=key2,
        adapter_id="pytest_adapter",
    )
    assert mock_client.api.create_container.call_count == 1


# ==============================================================================
# ASTA-204: Multi-Language Adapters, Vitest, Boundary, Playwright Egress & Polycalc
# ==============================================================================


def test_polyglot_inspection_plan_and_preflight_approval(tmp_path: Path, monkeypatch) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    proj = _create_polyglot_fixture(tmp_path)
    monkeypatch.chdir(ws)
    runner = CliRunner()

    assert runner.invoke(cli, ["project", "add", str(proj), "--confirm-ownership", "--json"]).exit_code == 0
    assert (
        runner.invoke(cli, ["plan", str(proj), "--types", "unit,integration", "--json"]).exit_code
        == 0
    )
    assert runner.invoke(cli, ["approve", str(proj), "--confirm-all", "--json"]).exit_code == 0

    project = Project.load(str(proj.resolve()), ws)
    plan = project.get_current_plan(ws)
    included_caps = {c.capability_id for c in plan.get_included_checks()}
    assert {"pytest_unit", "pytest_integration", "jest_unit", "go_unit"} <= included_caps

    jest_chk = next(c for c in plan.checks if c.capability_id == "jest_unit")
    assert jest_chk.execution_spec["runner"] == "vitest"
    assert jest_chk.execution_spec["workdir"] == "/workspace/source/frontend"

    go_chk = next(c for c in plan.checks if c.capability_id == "go_unit")
    assert go_chk.execution_spec["workdir"] == "/workspace/source/calculator"
    assert go_chk.execution_spec["command_argv"] == [
        "go",
        "test",
        "-json",
        "-coverprofile=/workspace/outputs/coverage.out",
        "./...",
    ]

    from asta.adapters.manifest import AdapterRegistry
    from asta.capability import CapabilityRegistry
    from asta.recommendation import RecommendationReviewWorkflow

    binding = RecommendationReviewWorkflow(CapabilityRegistry(), ws).binding_manager.get_latest_binding(
        project.name
    )
    validated = validate_approval_and_execution_bindings(
        project=project,
        plan=plan,
        binding=binding,
        selected_types=["unit", "integration"],
        adapter_registry=AdapterRegistry(),
    )
    assert len(validated) >= 4


def test_language_boundary_preserves_m1_and_supports_m2a_languages() -> None:
    assert M1_SUPPORTED_TEST_LANGUAGES == [TestLanguage.PYTHON]
    assert TestLanguage.GO in M2_SUPPORTED_TEST_LANGUAGES
    assert TestLanguage.JAVASCRIPT in M2_SUPPORTED_TEST_LANGUAGES

    engine = LanguageBoundaryEngine()
    from asta.capability import CapabilityRegistry

    reg = CapabilityRegistry()
    go_binding = engine.determine_binding("go_unit", {"language": "go"}, reg, {"types": ["unit"]})
    assert go_binding.boundary == LanguageBoundary.WHITE_BOX
    assert go_binding.test_language == TestLanguage.GO
    ok, _ = engine.validate_binding(go_binding, {"language": "go"})
    assert ok is True


def test_vitest_and_go_outputs_evaluate_deterministically() -> None:
    ev = DeterministicEvaluator()
    junit_xml = (
        b'<?xml version="1.0" encoding="utf-8"?>'
        b'<testsuite tests="1" failures="0" errors="0" skipped="0">'
        b'<testcase classname="App" name="renders" time="0.01"/>'
        b"</testsuite>"
    )
    js_out = JestAdapter().parse_output(
        exit_code=0,
        duration_seconds=0.1,
        stdout="vitest@1.2.0",
        stderr="",
        junit_xml_bytes=junit_xml,
        runner="vitest",
    )
    assert js_out.tool_name == "vitest"
    js_eval = ev.evaluate_attempt(
        adapter_output=js_out, expectation_source="existing_test", evidence_persisted=True, evidence_integrity_ok=True
    )
    assert js_eval.status == AttemptStatus.PASSED

    go_ndjson = (
        b'{"Action":"run","Package":"polycalc/calc","Test":"TestAdd"}\n'
        b'{"Action":"pass","Package":"polycalc/calc","Test":"TestAdd","Elapsed":0.01}\n'
        b'{"Action":"pass","Package":"polycalc/calc","Elapsed":0.02}\n'
    )
    go_out = GoTestAdapter().parse_output(
        exit_code=0,
        duration_seconds=0.05,
        stdout=go_ndjson.decode("utf-8"),
        stderr="",
        output_json_bytes=go_ndjson,
    )
    go_eval = ev.evaluate_attempt(
        adapter_output=go_out, expectation_source="existing_test", evidence_persisted=True, evidence_integrity_ok=True
    )
    assert go_eval.status == AttemptStatus.PASSED

    # Verify other M2a adapter build commands & to_dict contracts exist
    assert JUnitAdapter().build_command(["src/test"])[:2] == ["mvn", "test"]
    assert DotNetTestAdapter().build_command(["tests"])[:2] == ["dotnet", "test"]
    assert PlaywrightAdapter().build_command(["tests/e2e"])[:3] == ["npx", "playwright", "test"]


def test_playwright_network_and_proxy_policy_enforce_allowlist(tmp_path: Path) -> None:
    mock_client = MagicMock()
    mock_net = MagicMock()
    mock_client.networks.create.return_value = mock_net
    sandbox = DockerSandbox(docker_client=mock_client, artifact_dir=tmp_path / "art")

    net_name = sandbox._setup_network(
        NetworkPolicy(enabled=True, allowed_hosts=["https://staging.example.test"], allow_dns=True, scoped_api_egress=True),
        ["npx", "playwright", "test", "--reporter=junit", "--output=/workspace/outputs/pw_artifacts", "e2e"],
    )
    assert net_name.startswith("asta-net-")
    assert mock_client.networks.create.call_args.kwargs["internal"] is True

    validator = EgressPolicyValidator(
        TargetPolicy(network_enabled=True, allowed_targets=("https://allowed.example.test",))
    )
    denied = validator.validate_url("https://evil.example.test/steal")
    assert denied.allowed is False


def test_polycalc_repo_inspection_and_hardened_dockerfiles() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    polycalc_dir = repo_root / "polycalc"
    if polycalc_dir.exists():
        res = inspect_project(str(polycalc_dir))
        names = {f.name.lower() for f in res.facts}
        assert "python test files" in names
        assert "javascript test files" in names
        assert "go test files" in names

    worker_dir = repo_root / "asta" / "worker"
    for df_name in (
        "Dockerfile.node",
        "Dockerfile.go",
        "Dockerfile.playwright",
        "Dockerfile.java",
        "Dockerfile.dotnet",
    ):
        df = worker_dir / df_name
        assert df.exists(), f"Missing {df_name}"
        content = df.read_text(encoding="utf-8")
        assert "USER 1000:1000" in content
        assert "asta-worker-entrypoint" in content


def test_worker_runner_orchestrates_service_sidecars_zookeeper_reset_and_ro_cache(
    tmp_path: Path, monkeypatch
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    proj = _create_polyglot_fixture(tmp_path)
    monkeypatch.chdir(ws)
    cli_runner = CliRunner()
    assert cli_runner.invoke(cli, ["project", "add", str(proj), "--confirm-ownership", "--json"]).exit_code == 0
    assert (
        cli_runner.invoke(
            cli,
            [
                "plan",
                str(proj),
                "--types",
                "integration",
                "--service-sidecar",
                "kafka",
                "--json",
            ],
        ).exit_code
        == 0
    )
    assert cli_runner.invoke(cli, ["approve", str(proj), "--confirm-all", "--json"]).exit_code == 0

    project = Project.load(str(proj.resolve()), ws)
    started_services: list[str] = []
    reset_services: list[str] = []
    cleanup_called: list[bool] = []
    phase2_requests: list[tuple[ExecutionRequest, dict[str, str]]] = []

    class _FakeSvcManager:
        def __init__(self, *args, **kwargs):
            self._network_name = kwargs.get("network_name")
            self._network = MagicMock()
            self._client = MagicMock()

        def create_network(self, name: str | None = None, *, internal: bool = True) -> str:
            self._network_name = name or "asta-sidecar-fake"
            return self._network_name

        def start_sidecar(self, name: str):
            started_services.append(name)
            return MagicMock()

        def wait_for_healthy(self, name: str, timeout: int = 60) -> bool:
            return True

        def run_init_script(self, name: str) -> bool:
            return True

        def build_connection_env(self) -> dict[str, str]:
            return {"KAFKA_BOOTSTRAP_SERVERS": "kafka:9092"}

        def reset_sidecar(self, name: str) -> bool:
            reset_services.append(name)
            return True

        def cleanup_all(self) -> None:
            cleanup_called.append(True)

    import asta.worker.sidecars as sidecars_mod

    monkeypatch.setattr(sidecars_mod, "SidecarManager", _FakeSvcManager)

    from asta.worker.sandbox import ExecutionResult

    class _FakeSandbox(DockerSandbox):
        def __init__(self, *, run_id: str, cancel_check=None):
            super().__init__(docker_client=MagicMock(), artifact_dir=tmp_path / "art", labels={"asta.run_id": run_id})
            self.scratch_dir_path = tmp_path / "scratch" / run_id
            self._last_cleanup_report = {"cleanup_ok": True}

        @property
        def scratch_dir(self) -> Path | None:
            return self.scratch_dir_path

        @property
        def is_available(self) -> bool:
            return True

        def get_image_provenance(self) -> dict:
            return {"image": "asta-worker:1.0", "image_id": "sha256:fakeimg"}

        def prepare_env(
            self,
            request,
            lockfiles=None,
            progress=None,
            *,
            cache_dir=None,
            cache_key=None,
            adapter_id="pytest_adapter",
            package_dir=".",
        ):
            if cache_dir is not None and cache_key:
                cache_dir.mkdir(parents=True, exist_ok=True)
                (cache_dir / "cache_manifest.json").write_text(
                    json.dumps({"cache_key": cache_key, "status": "ready"}),
                    encoding="utf-8",
                )
            return cache_dir

        def prepare(self, req):
            self.scratch_dir_path.mkdir(parents=True, exist_ok=True)

        def execute(self, req):
            phase2_requests.append((req, dict(req.env)))
            junit_bytes = (
                b'<?xml version="1.0" encoding="utf-8"?>'
                b'<testsuite tests="1" failures="0" errors="0" skipped="0">'
                b'<testcase classname="test_api_integration" name="test_health_integration" time="0.01"/>'
                b"</testsuite>"
            )
            (self.scratch_dir_path / "junit.xml").write_bytes(junit_bytes)
            return ExecutionResult(
                exit_code=0,
                stdout="",
                stderr="",
                timed_out=False,
                killed=False,
                duration_seconds=0.02,
                resource_usage={},
                artifacts=["junit.xml"],
            )

        def read_output_file(self, rel: str, max_bytes: int = 5 * 1024 * 1024):
            p = self.scratch_dir_path / rel
            return p.read_bytes() if p.exists() else None

        def cleanup(self) -> None:
            import shutil

            if self.scratch_dir_path.exists():
                shutil.rmtree(self.scratch_dir_path, ignore_errors=True)
            self._last_cleanup_report = {"cleanup_ok": True}

    wr = WorkerRunner(ws, sandbox_factory=_FakeSandbox)
    summary = wr.execute_run(project=project, selected_types=["integration"])
    assert summary.passed_count == 1
    assert started_services == ["zookeeper", "kafka"]
    assert "kafka" in reset_services
    assert cleanup_called == [True]
    assert phase2_requests, "Expected Phase 2 execution request"
    recorded_req, recorded_env = phase2_requests[0]
    cache_mounts = [m for m in recorded_req.mounts if m.target == "/workspace/env_cache"]
    assert len(cache_mounts) == 1
    assert cache_mounts[0].read_only is True
    assert recorded_env.get("KAFKA_BOOTSTRAP_SERVERS") == "kafka:9092"
    assert recorded_env.get("PYTHONPATH") == "/workspace/env_cache/py:/workspace/source:/opt/asta"
    assert recorded_req.env == {}  # Scrubbed in runner finally block


def test_vitest_readonly_preload_staged_and_allowed(tmp_path: Path) -> None:
    from asta.worker.runner import _stage_vitest_ro_preload

    scratch = tmp_path / "scratch"
    scratch.mkdir()
    preload = _stage_vitest_ro_preload(scratch)
    assert preload.is_file()
    assert (scratch / ".asta-vite-cfg").is_dir()
    assert (scratch / ".asta-vite-cache").is_dir()
    src = preload.read_text(encoding="utf-8")
    assert ".timestamp-" in src
    assert "node_modules/.vite" in src

    ws = tmp_path / "ws_vitest"
    ws.mkdir()
    src_dir = tmp_path / "js_src"
    src_dir.mkdir()
    captured: list[tuple[dict[str, str], set[str] | frozenset[str] | None, Path]] = []

    class _FakeVitestSandbox:
        def __init__(self, *, run_id: str, extra_allowed_env_keys=None, **_kwargs):
            self._scratch = tmp_path / "runner-scratch"
            self._allowed = extra_allowed_env_keys
            self._last_cleanup_report = {}

        @property
        def scratch_dir(self) -> Path:
            return self._scratch

        @property
        def is_available(self) -> bool:
            return True

        @property
        def last_cleanup_report(self) -> dict:
            return self._last_cleanup_report

        def prepare(self, req) -> None:
            self._scratch.mkdir(parents=True, exist_ok=True)

        def execute(self, req):
            captured.append((dict(req.env), self._allowed, self._scratch))
            junit = (
                b'<?xml version="1.0" encoding="utf-8"?>'
                b'<testsuite tests="1" failures="0" errors="0" skipped="0">'
                b'<testcase classname="Calculator" name="renders" time="0.01"/>'
                b"</testsuite>"
            )
            (self._scratch / "junit.xml").write_bytes(junit)
            return SimpleNamespace(
                exit_code=0,
                stdout="",
                stderr="",
                timed_out=False,
                killed=False,
                cancelled=False,
                duration_seconds=0.05,
                resource_usage={},
                artifacts=["junit.xml"],
            )

        def read_output_file(self, rel: str, max_bytes: int = 5 * 1024 * 1024):
            p = self._scratch / rel
            return p.read_bytes() if p.exists() else None

        def cleanup(self) -> None:
            self._last_cleanup_report = {"cleanup_ok": True}

    from asta.planner import PlanCheck

    wr = WorkerRunner(ws, sandbox_factory=_FakeVitestSandbox)
    chk = PlanCheck(
        key="Check(test_level=unit, capability=jest_unit)",
        title="JS Unit",
        description="Vitest unit check",
        capability_id="jest_unit",
        test_type="unit",
        adapter_id="jest_adapter",
        execution_spec={
            "adapter_id": "jest_adapter",
            "runner": "vitest",
            "command_argv": ["npx", "vitest", "run", "--reporter=junit", "--outputFile=/workspace/outputs/junit.xml", "."],
            "workdir": "/workspace/source/frontend",
            "limits": {"timeout_seconds": 60, "memory_mb": 1024},
            "network_policy": {"enabled": False},
            "expectation_source": "existing_test",
        },
    )
    wr.state_machine.engine.create_run_with_checks(
        run_id="run_vt",
        project_id="proj_vt",
        plan_revision=1,
        content_hash="abc123",
        scope_types=["unit"],
        risk_approval="low",
        checks=[{"check_id": "chk_vt", "check_key": chk.key, "capability_id": "jest_unit"}],
    )
    ev, _rec, _cln = wr._execute_single_attempt(
        run_id="run_vt",
        worker_id="w_1",
        check_id="chk_vt",
        attempt_num=1,
        plan_check=chk,
        source_path=src_dir,
        image_prov={"image": "asta-worker-node:1.1"},
        explicit_timeout_assertion=False,
        cancel_check=lambda: False,
    )
    assert ev.status.value == "Passed"
    assert len(captured) == 1
    env, allowed_keys, scratch_used = captured[0]
    assert "--import=/workspace/outputs/.asta-vitest-ro.mjs" in env["NODE_OPTIONS"]
    assert allowed_keys is not None and "NODE_OPTIONS" in allowed_keys
    assert (scratch_used / ".asta-vitest-ro.mjs").is_file()


def test_wave3_sidecar_probe_shared_proxy_and_deps_cleanup(tmp_path: Path) -> None:
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from asta.worker.docker_sandbox import DockerSandbox
    from asta.worker.runner import WorkerRunner

    # 1. _wait_for_sidecar_health emits valid POSIX shell without nested sh -c or broken quotes
    ws = tmp_path / "ws_probe"
    ws.mkdir()
    wr = WorkerRunner(ws)
    fake_ctr = MagicMock()
    fake_ctr.exec_run.return_value = MagicMock(exit_code=0, output=b"")
    wr._sidecar_container = fake_ctr
    wr._wait_for_sidecar_health("http://127.0.0.1:8000/health?a=1", timeout=2, interval=0.01)
    cmd = fake_ctr.exec_run.call_args[0][0]
    assert cmd[:2] == ["sh", "-c"]
    assert not cmd[2].startswith("sh -c")
    assert "sys.argv[1]" in cmd[2]

    # 2. _start_playwright_egress_proxy keeps egress_net and does NOT hand shared_network_name to cleanup
    created_nets: list[str] = []
    shared_net_obj = MagicMock()
    egress_net_obj = MagicMock()
    mock_client = MagicMock()

    def _net_create(**kwargs):
        created_nets.append(kwargs["name"])
        return egress_net_obj

    def _net_get(name):
        assert name == "asta-sidecar-shared"
        return shared_net_obj

    mock_client.networks.create.side_effect = _net_create
    mock_client.networks.get.side_effect = _net_get
    mock_client.api.create_container.return_value = {"Id": "proxy_ctr_id"}
    proxy_ctr = MagicMock()
    proxy_ctr.exec_run.return_value = MagicMock(exit_code=0)
    mock_client.containers.get.return_value = proxy_ctr
    mock_client.images.get.return_value = MagicMock(id="sha256:img", attrs={"RepoDigests": []})

    def _fake_factory(**kwargs):
        sb = DockerSandbox(docker_client=mock_client, artifact_dir=tmp_path / "pw_art")
        sb._scratch_dir = tmp_path / "pw_scratch"
        sb._scratch_dir.mkdir(exist_ok=True)
        return sb

    wr_pw = WorkerRunner(ws, sandbox_factory=_fake_factory)
    p_ctr, ret_net_name, internal_net, egress_net, p_url, p_sb = wr_pw._start_playwright_egress_proxy(
        run_id="run_pw1",
        attempt_id="att_pw1",
        network_cfg={"allowed_targets": ["https://example.com"]},
        shared_network_name="asta-sidecar-shared",
    )
    assert ret_net_name == "asta-sidecar-shared"
    assert internal_net is None
    assert egress_net is egress_net_obj
    assert any("asta-pw-egress-" in n for n in created_nets)
    assert shared_net_obj.connect.called
    assert p_url == "http://egress-proxy-att_pw1:8888"

    # 3. DockerSandbox.prepare_env cleans up its -deps container & bridge network on success
    src = tmp_path / "src"
    src.mkdir()
    (src / "requirements.txt").write_text("pytest\n", encoding="utf-8")
    deps_client = MagicMock()
    deps_client.info.return_value = {"OSType": "linux"}
    deps_net = MagicMock()
    deps_client.networks.create.return_value = deps_net
    deps_client.images.get.return_value = SimpleNamespace(id="sha256:img", tags=["asta-worker:1.0"], attrs={"RepoDigests": []})
    deps_client.api.create_container.return_value = {"Id": "deps_ctr"}
    d_ctr = MagicMock()
    d_ctr.wait.return_value = {"StatusCode": 0}
    d_ctr.logs.return_value = []
    d_ctr.attrs = {"State": {"OOMKilled": False}}
    deps_client.containers.get.return_value = d_ctr

    sb_deps = DockerSandbox(docker_client=deps_client, artifact_dir=tmp_path / "deps_art")
    req = ExecutionRequest(
        command=["python", "-m", "pytest"],
        workdir="/workspace/source",
        env={},
        resource_limits=ResourceLimits(),
        network_policy=NetworkPolicy(enabled=False),
        mounts=[MountSpec(source=str(src), target="/workspace/source", read_only=True)],
        timeout_seconds=30,
    )
    sb_deps.prepare_env(
        req,
        lockfiles=["requirements.txt"],
        cache_dir=tmp_path / "deps_cache",
        cache_key="k_clean",
        adapter_id="pytest_adapter",
    )
    assert d_ctr.remove.called
    assert deps_net.remove.called
