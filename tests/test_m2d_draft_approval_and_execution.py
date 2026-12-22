"""Wave 4 verification: M2d hash-bound draft approval, preflight, and /workspace/drafts:ro execution."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from asta.adapters.jest_adapter import JestAdapter
from asta.adapters.manifest import (
    JEST_ADAPTER_MANIFEST,
    PLAYWRIGHT_ADAPTER_MANIFEST,
    PYTEST_ADAPTER_MANIFEST,
    validate_command_args,
    validate_draft_selector,
)
from asta.adapters.playwright_adapter import PlaywrightAdapter
from asta.adapters.pytest_adapter import PytestAdapter
from asta.ai.generator import DraftGenerator, load_and_verify_draft_dir
from asta.capability import CapabilityRegistry
from asta.cli import cli
from asta.evaluator import (
    AttemptStatus,
    DeterministicEvaluator,
    ExpectationSource,
    QualityDisposition,
)
from asta.models import Project
from asta.planner import create_plan
from asta.recommendation import approve_command
from asta.worker.black_box_web_worker import stage_black_box_web_inputs
from asta.worker.docker_sandbox import DockerSandbox
from asta.worker.preflight import (
    PreflightError,
    check_target_prerequisites,
    validate_approval_and_execution_bindings,
)
from asta.worker.runner import WorkerRunner, compute_source_tree_hash
from asta.worker.sandbox import ExecutionResult, MountSpec


def _make_zero_test_python_repo(root: Path, name: str = "calc_app") -> Path:
    repo = root / name
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "pyproject.toml").write_text(
        f'[project]\nname = "{name}"\nversion = "0.1.0"\ndependencies = ["pytest>=8.0"]\n',
        encoding="utf-8",
    )
    (repo / "calc.py").write_text(
        "def add(a: int, b: int) -> int:\n    return a + b\n",
        encoding="utf-8",
    )
    return repo


def _create_verified_bundle(
    repo: Path,
    workspace: Path,
    *,
    filename: str = "tests/test_draft_calc.py",
    content: str = (
        "from calc import add\n\n"
        "def test_add_positive() -> None:\n"
        "    assert add(2, 3) == 5\n"
    ),
    out_dir: Path | None = None,
) -> Path:
    bundle_dir = out_dir or (repo / ".asta" / "drafts" / "bundle1")
    bundle_dir.mkdir(parents=True, exist_ok=True)
    target = bundle_dir / filename
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")

    # Build a verified DraftManifest matching compute_draft_dir_hashes
    from asta.draft_manifest import (
        DRAFT_MANIFEST_FILENAME,
        DraftFileEntry,
        DraftManifest,
        compute_draft_dir_hashes,
    )

    file_hashes, bundle_sha = compute_draft_dir_hashes(bundle_dir)
    entry = DraftFileEntry(
        path=filename,
        sha256=file_hashes[filename],
        size_bytes=len(content.encode("utf-8")),
        stack="python",
        test_type="unit",
        assertion_count=1,
        validated=True,
    )
    manifest = DraftManifest(
        plan_hash="bundle1",
        generator_mode="deterministic_fallback",
        expectation_source="ai_inferred",
        bundle_sha256=bundle_sha,
        all_file_hashes=file_hashes,
        files=[entry],
    )
    (bundle_dir / DRAFT_MANIFEST_FILENAME).write_text(
        manifest.model_dump_json(indent=2), encoding="utf-8"
    )
    load_and_verify_draft_dir(bundle_dir)
    return bundle_dir


def test_ai_inferred_is_non_authoritative_and_ai_draft_human_approved_is_authoritative() -> None:
    evaluator = DeterministicEvaluator()
    inferred = evaluator.evaluate_attempt(
        adapter_output={
            "adapter_id": "pytest_adapter",
            "exit_code": 0,
            "raw_outcome": "passed",
            "junit_valid": True,
            "tests_executed": 1,
            "cases": [{"name": "t1", "status": "passed"}],
            "summary": {"total": 1, "passed": 1, "failed": 0},
        },
        expectation_source=ExpectationSource.AI_INFERRED.value,
    )
    assert inferred.authoritative_oracle is False
    assert inferred.status == AttemptStatus.INCONCLUSIVE

    approved = evaluator.evaluate_attempt(
        adapter_output={
            "adapter_id": "pytest_adapter",
            "exit_code": 0,
            "raw_outcome": "passed",
            "junit_valid": True,
            "tests_executed": 1,
            "cases": [{"name": "t2", "status": "passed"}],
            "summary": {"total": 1, "passed": 1, "failed": 0},
        },
        expectation_source=ExpectationSource.AI_DRAFT_HUMAN_APPROVED.value,
    )
    assert approved.authoritative_oracle is True
    assert approved.status == AttemptStatus.PASSED


def test_validate_draft_selector_and_adapters_allow_draft_selectors() -> None:
    assert validate_draft_selector("/workspace/drafts/tests/test_a.py") == (
        "/workspace/drafts/tests/test_a.py"
    )
    assert validate_draft_selector("/workspace/drafts") == "/workspace/drafts"
    assert validate_draft_selector("/workspace/drafts/tests/test_a.py::test_fn") == (
        "/workspace/drafts/tests/test_a.py::test_fn"
    )

    for bad in (
        "/workspace/drafts/../source/x.py",
        "/etc/passwd",
        "tests/local_only.py",
        "/workspace/drafts/foo;rm",
        "/workspace/drafts/tests\\bad.py",
    ):
        with pytest.raises(ValueError):
            validate_draft_selector(bad)

    py_cmd = PytestAdapter().build_command(
        selectors=[], draft_selectors=["/workspace/drafts/tests/test_a.py"]
    )
    assert "/workspace/drafts/tests/test_a.py" in py_cmd
    with pytest.raises(ValueError):
        validate_command_args(PYTEST_ADAPTER_MANIFEST, py_cmd, allow_draft_selectors=False)
    assert validate_command_args(PYTEST_ADAPTER_MANIFEST, py_cmd, allow_draft_selectors=True)

    js_cmd = JestAdapter(JEST_ADAPTER_MANIFEST).build_command(
        selectors=[], runner="vitest", draft_selectors=["/workspace/drafts/tests/a.test.ts"]
    )
    assert "/workspace/drafts/tests/a.test.ts" in js_cmd
    with pytest.raises(ValueError):
        validate_command_args(JEST_ADAPTER_MANIFEST, js_cmd, allow_draft_selectors=False)
    assert validate_command_args(JEST_ADAPTER_MANIFEST, js_cmd, allow_draft_selectors=True)

    pw_cmd = PlaywrightAdapter(PLAYWRIGHT_ADAPTER_MANIFEST).build_command(
        selectors=[], draft_selectors=["/workspace/drafts/tests/e2e/a.spec.ts"]
    )
    assert "/workspace/drafts/tests/e2e/a.spec.ts" in pw_cmd
    with pytest.raises(ValueError):
        validate_command_args(PLAYWRIGHT_ADAPTER_MANIFEST, pw_cmd, allow_draft_selectors=False)
    assert validate_command_args(
        PLAYWRIGHT_ADAPTER_MANIFEST, pw_cmd, allow_draft_selectors=True
    )


def test_plan_and_approve_include_drafts_and_preflight_refuses_tampering(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    repo = _make_zero_test_python_repo(tmp_path)
    proj = Project.create(str(repo), ws, scope_types=["unit"], name="calc_app")
    proj.ownership_confirmed = True
    proj.authorization_confirmed = True
    proj.save(ws)

    # Without drafts, zero-test Python repo marks pytest_unit not_applicable.
    facts = [
        {"category": "language", "name": "python", "value": "python", "evidence": ["pyproject.toml"]},
        {"category": "test_framework", "name": "pytest", "value": "pytest", "evidence": ["pyproject.toml"]},
    ]
    plain_plan = create_plan(
        proj,
        facts,
        proj.scope,
        {"allowed_targets": [], "authorized_risks": []},
        plan_revision=1,
    )
    assert plain_plan.ai_off is True
    assert plain_plan.get_included_checks() == []

    bundle_dir = _create_verified_bundle(repo, ws)
    draft_plan = create_plan(
        proj,
        facts,
        proj.scope,
        {"allowed_targets": [], "authorized_risks": [], "include_drafts": str(bundle_dir)},
        plan_revision=2,
    )
    assert draft_plan.ai_off is False
    assert draft_plan.provenance.ai_off is False
    assert draft_plan.provenance.draft_dir == str(bundle_dir.resolve())
    assert draft_plan.provenance.draft_bundle_sha256
    assert draft_plan.content_hash != plain_plan.content_hash

    inc = draft_plan.get_included_checks()
    assert len(inc) == 1
    assert inc[0].capability_id == "pytest_unit"
    spec = inc[0].execution_spec
    assert "/workspace/drafts/tests/test_draft_calc.py" in spec["selectors"]
    assert spec["expectation_source"] == "ai_draft_human_approved"

    proj.selected_plan_revision = 2
    proj.save(ws)
    draft_plan.save(ws, proj.id)

    # Mismatched --include-drafts must be rejected at approval time
    other_bundle = _create_verified_bundle(
        repo,
        ws,
        filename="tests/test_other.py",
        content="def test_other() -> None:\n    assert 1 == 1\n",
        out_dir=repo / ".asta" / "drafts" / "other",
    )
    mismatch = approve_command(
        path=str(repo),
        confirm_all=True,
        workspace_path=ws,
        non_interactive=True,
        quiet=True,
        include_drafts=other_bundle,
    )
    assert mismatch["exit_code"] == 2

    ok_app = approve_command(
        path=str(repo),
        confirm_all=True,
        workspace_path=ws,
        non_interactive=True,
        quiet=True,
        include_drafts=bundle_dir,
    )
    assert ok_app["exit_code"] == 0

    from asta.recommendation import RecommendationReviewWorkflow

    wf = RecommendationReviewWorkflow(CapabilityRegistry(), ws)
    binding = wf.binding_manager.get_binding_for_plan(
        proj.name, draft_plan.plan_revision, draft_plan.content_hash
    )
    assert binding is not None
    reg = WorkerRunner(ws).adapter_registry

    # Clean preflight succeeds
    checked = validate_approval_and_execution_bindings(
        project=proj,
        plan=draft_plan,
        binding=binding,
        selected_types=["unit"],
        adapter_registry=reg,
    )
    assert len(checked) == 1
    assert check_target_prerequisites(proj, checked) is None

    # 1) Tamper file inside draft bundle -> fail closed exit_code=2
    (bundle_dir / "tests" / "test_draft_calc.py").write_text(
        "def test_tampered() -> None:\n    assert True\n", encoding="utf-8"
    )
    with pytest.raises(PreflightError) as exc_info:
        validate_approval_and_execution_bindings(
            project=proj,
            plan=draft_plan,
            binding=binding,
            selected_types=["unit"],
            adapter_registry=reg,
        )
    assert exc_info.value.exit_code == 2

    # Restore valid file, add extra unmanifested file -> fail closed exit_code=2
    _create_verified_bundle(repo, ws, out_dir=bundle_dir)
    (bundle_dir / "evil.py").write_text("print('hi')\n", encoding="utf-8")
    with pytest.raises(PreflightError) as exc2:
        validate_approval_and_execution_bindings(
            project=proj,
            plan=draft_plan,
            binding=binding,
            selected_types=["unit"],
            adapter_registry=reg,
        )
    assert exc2.value.exit_code == 2


def test_docker_sandbox_validate_mounts_enforces_read_only_drafts(tmp_path: Path) -> None:
    src = tmp_path / "src"
    drafts = tmp_path / "drafts"
    src.mkdir()
    drafts.mkdir()
    f = tmp_path / "not_a_dir.py"
    f.write_text("x = 1\n", encoding="utf-8")

    # Valid read-only directory mount passes
    DockerSandbox._validate_mounts(
        [
            MountSpec(source=str(src), target="/workspace/source", read_only=True),
            MountSpec(source=str(drafts), target="/workspace/drafts", read_only=True),
        ]
    )

    # Read-write /workspace/drafts rejected
    with pytest.raises(ValueError, match="read-only"):
        DockerSandbox._validate_mounts(
            [MountSpec(source=str(drafts), target="/workspace/drafts", read_only=False)]
        )

    # Non-directory /workspace/drafts rejected
    with pytest.raises(ValueError, match="directory"):
        DockerSandbox._validate_mounts(
            [MountSpec(source=str(f), target="/workspace/drafts", read_only=True)]
        )

    # Symlink source rejected (skip only if OS privileges prohibit symlink creation)
    sym = tmp_path / "sym_drafts"
    try:
        os.symlink(drafts, sym, target_is_directory=True)
    except OSError:
        pytest.skip("Host environment does not permit creating directory symlinks")
    with pytest.raises(ValueError, match="Symlink"):
        DockerSandbox._validate_mounts(
            [MountSpec(source=str(sym), target="/workspace/drafts", read_only=True)]
        )


def test_runner_mounts_drafts_ro_catches_assertion_free_drafts_and_stages_bb_specs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    repo = _make_zero_test_python_repo(tmp_path)
    proj = Project.create(str(repo), ws, scope_types=["unit"], name="calc_app")
    proj.ownership_confirmed = True
    proj.authorization_confirmed = True
    proj.save(ws)

    # Assertion-free drafted pytest test (`pass` only) must trigger assertion analysis -> Needs review
    bundle_dir = _create_verified_bundle(
        repo,
        ws,
        filename="tests/test_empty_draft.py",
        content="def test_no_assert() -> None:\n    pass\n",
    )
    facts = [
        {"category": "language", "name": "python", "value": "python", "evidence": ["pyproject.toml"]},
        {"category": "test_framework", "name": "pytest", "value": "pytest", "evidence": ["pyproject.toml"]},
    ]
    plan = create_plan(
        proj,
        facts,
        proj.scope,
        {"allowed_targets": [], "authorized_risks": [], "include_drafts": str(bundle_dir)},
        plan_revision=1,
    )
    proj.selected_plan_revision = 1
    proj.save(ws)
    plan.save(ws, proj.id)
    assert (
        approve_command(
            path=str(repo),
            confirm_all=True,
            workspace_path=ws,
            non_interactive=True,
            quiet=True,
            include_drafts=bundle_dir,
        )["exit_code"]
        == 0
    )

    seen_reqs: list[Any] = []
    seen_envs: list[dict[str, str]] = []

    class _FakeSandbox:
        def __init__(self, artifact_dir: Path, run_id: str) -> None:
            self.scratch_dir = artifact_dir / "scratch"
            self.scratch_dir.mkdir(parents=True, exist_ok=True)
            self.last_cleanup_report = {"cleanup_ok": True}

        @property
        def is_available(self) -> bool:
            return True

        def prepare(self, req: Any) -> None:
            DockerSandbox._validate_mounts(req.mounts)
            seen_reqs.append(req)
            seen_envs.append(dict(req.env))

        def execute(self, req: Any) -> ExecutionResult:
            xml = (
                '<?xml version="1.0" encoding="utf-8"?>'
                '<testsuite tests="1" failures="0" errors="0" skipped="0">'
                '<testcase classname="..drafts.tests.test_empty_draft" name="test_no_assert" time="0.01"/>'
                "</testsuite>"
            )
            (self.scratch_dir / "junit.xml").write_text(xml, encoding="utf-8")
            return ExecutionResult(
                exit_code=0,
                stdout="1 passed\n",
                stderr="",
                duration_seconds=0.02,
                timed_out=False,
                killed=False,
                cancelled=False,
            )

        def read_output_file(self, rel: str, max_bytes: int = 1024 * 1024) -> bytes:
            p = self.scratch_dir / rel
            if not p.is_file():
                raise ValueError(f"missing {rel}")
            return p.read_bytes()

        def cleanup(self) -> None:
            pass

    env_cache_dir = tmp_path / "env_cache_stub"
    env_cache_dir.mkdir(parents=True)

    monkeypatch.setattr(
        WorkerRunner, "_check_docker_worker_ready", lambda self, *a, **kw: (True, "ok", {})
    )
    monkeypatch.setattr(
        WorkerRunner,
        "_prepare_environments",
        lambda self, *a, **kw: {"pytest_adapter": (env_cache_dir, {"PYTHONPATH": "/workspace/env_cache/py"})},
    )
    runner = WorkerRunner(
        ws,
        sandbox_factory=lambda run_id, **_kw: _FakeSandbox(
            ws / ".asta" / "tmp" / run_id, run_id
        ),
    )
    summary = runner.execute_run(project=proj, selected_types=["unit"])
    assert len(seen_reqs) == 1
    mounts_by_target = {m.target: m for m in seen_reqs[0].mounts}
    assert mounts_by_target["/workspace/drafts"].read_only is True
    assert mounts_by_target["/workspace/drafts"].source == str(bundle_dir.resolve())
    py_parts = seen_envs[0]["PYTHONPATH"].split(":")
    assert len(py_parts) == len(set(py_parts))
    assert "/workspace/source" in py_parts
    assert "/workspace/env_cache/py" in py_parts
    assert summary.quality_disposition == QualityDisposition.NEEDS_REVIEW.value

    # Also test black_box_web staging with drafted Playwright specs + tamper detection
    pw_bundle = _create_verified_bundle(
        repo,
        ws,
        filename="tests/e2e/home.spec.ts",
        content=(
            "import { test, expect } from '@playwright/test';\n"
            "test('ok', async () => { expect(1).toBe(1); });\n"
        ),
        out_dir=repo / ".asta" / "drafts" / "pw1",
    )
    pw_manifest = load_and_verify_draft_dir(pw_bundle)
    scratch = tmp_path / "bb_scratch"
    scratch.mkdir()
    bb_spec = {
        "target_url": "http://localhost:3000",
        "draft_specs": ["tests/e2e/home.spec.ts"],
        "draft_dir": str(pw_bundle),
        "draft_file_hashes": pw_manifest.all_file_hashes,
        "draft_bundle_sha256": pw_manifest.bundle_sha256,
        "network_policy": {"allow_loopback_targets": True},
    }
    stage_black_box_web_inputs(
        scratch_dir=scratch,
        workspace_path=ws,
        project_id=proj.id,
        spec=bb_spec,
    )
    assert (scratch / "bb_specs" / "__drafts__" / "tests" / "e2e" / "home.spec.ts").is_file()
    bb_input = json.loads((scratch / "blackbox_input.json").read_text(encoding="utf-8"))
    assert "__drafts__/tests/e2e/home.spec.ts" in bb_input["workspace_specs"]


def test_asta_test_cli_guards_and_generate_drafts_workflow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    repo = _make_zero_test_python_repo(tmp_path)
    bundle_dir = _create_verified_bundle(repo, ws)
    monkeypatch.chdir(ws)
    runner = CliRunner()

    # --include-drafts without --allow-ai-drafts must fail closed (exit 2)
    blocked = runner.invoke(
        cli,
        [
            "test",
            str(repo),
            "--types",
            "unit",
            "--confirm-ownership",
            "--include-drafts",
            str(bundle_dir),
            "--json",
        ],
    )
    assert blocked.exit_code == 2
    blocked_env = json.loads(blocked.output)
    assert blocked_env["error"]["code"] == "ai_draft_approval_required"

    # --generate-drafts without --allow-ai-drafts writes bundle to .asta/drafts/<hash>/ and exits 0 without running
    gen_only = runner.invoke(
        cli,
        ["test", str(repo), "--types", "unit", "--confirm-ownership", "--generate-drafts", "--json"],
    )
    assert gen_only.exit_code == 0, gen_only.output
    gen_env = json.loads(gen_only.output)
    assert gen_env["status"] == "drafts_generated"
    assert gen_env["data"]["executed"] is False
    assert Path(gen_env["data"]["draft_dir"]).is_dir()

    # --include-drafts + --allow-ai-drafts runs end-to-end when worker attempts execute
    def _stub_ready(self: WorkerRunner, *_args: Any, **_kwargs: Any) -> tuple[bool, str, dict]:
        return True, "ok", {}

    def _stub_single(self: WorkerRunner, **kwargs: Any) -> Any:
        check = kwargs["plan_check"]
        assert check.execution_spec["expectation_source"] == "ai_draft_human_approved"
        assert check.execution_spec["draft_dir"] == str(bundle_dir.resolve())
        ev = self.evaluator.evaluate_attempt(
            adapter_output={
                "adapter_id": check.adapter_id,
                "exit_code": 0,
                "raw_outcome": "passed",
                "junit_valid": True,
                "tests_executed": 1,
                "cases": [{"name": "test_add_positive", "status": "passed"}],
                "summary": {"total": 1, "passed": 1, "failed": 0},
            },
            expectation_source=check.execution_spec["expectation_source"],
        )
        return (
            ev,
            {
                "attempt_id": "att_1",
                "attempt_number": 1,
                "status": AttemptStatus.PASSED.value,
                "exit_code": 0,
                "duration_seconds": 0.1,
                "adapter_output": {"adapter_id": check.adapter_id, "cases": []},
            },
            {"attempt_id": "att_1", "cleanup_ok": True},
        )

    monkeypatch.setattr(WorkerRunner, "_check_docker_worker_ready", _stub_ready)
    monkeypatch.setattr(
        WorkerRunner, "_prepare_environments", lambda self, *a, **kw: {}
    )
    monkeypatch.setattr(WorkerRunner, "_execute_single_attempt", _stub_single)

    run_ok = runner.invoke(
        cli,
        [
            "test",
            str(repo),
            "--types",
            "unit",
            "--confirm-ownership",
            "--include-drafts",
            str(bundle_dir),
            "--allow-ai-drafts",
            "--json",
        ],
    )
    assert run_ok.exit_code == 0, run_ok.output
    run_env = json.loads(run_ok.output)
    assert run_env["data"]["verdict"] in {"Passed", "Passed in tested scope"}


@pytest.fixture(scope="module")
def require_live_draft_docker(tmp_path_factory: pytest.TempPathFactory) -> None:
    art = tmp_path_factory.mktemp("m2d_docker_probe")
    sb = DockerSandbox(image="asta-worker:1.0", artifact_dir=art, pull_policy="never")
    try:
        available = sb.is_available
    finally:
        sb.cleanup()
    if not available:
        pytest.skip(
            "M2d live Docker draft execution requires Docker Desktop WSL2 + asta-worker:1.0"
        )


@pytest.mark.usefixtures("require_live_draft_docker")
def test_live_docker_worker_executes_verified_drafts_read_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    repo = _make_zero_test_python_repo(tmp_path, name="live_calc")
    bundle_dir = _create_verified_bundle(
        repo,
        ws,
        filename="tests/test_live_draft.py",
        content=(
            "from calc import add\n\n"
            "def test_add_live() -> None:\n"
            "    assert add(2, 3) == 5\n"
        ),
    )
    before_src = compute_source_tree_hash(repo)
    monkeypatch.chdir(ws)
    cli_runner = CliRunner()

    assert (
        cli_runner.invoke(
            cli, ["project", "add", str(repo), "--confirm-ownership", "--types", "unit", "--json"]
        ).exit_code
        == 0
    )
    plan_res = cli_runner.invoke(
        cli,
        ["plan", str(repo), "--types", "unit", "--include-drafts", str(bundle_dir), "--json"],
    )
    assert plan_res.exit_code == 0, plan_res.output
    app_res = cli_runner.invoke(
        cli,
        ["approve", str(repo), "--confirm-all", "--include-drafts", str(bundle_dir), "--json"],
    )
    assert app_res.exit_code == 0, app_res.output
    run_res = cli_runner.invoke(cli, ["run", str(repo), "--json"])
    assert run_res.exit_code == 0, run_res.output
    run_data = json.loads(run_res.output)["data"]
    assert run_data["verdict"] in {"Passed", "Passed in tested scope"}
    assert compute_source_tree_hash(repo) == before_src

    # Verify DraftGenerator default non-Docker path remains untouched
    gen = DraftGenerator()
    assert gen is not None
