"""Tests for M3d opt-in branch-isolated source fix mode (v1.8.0 — ASTA-307, ASTA-308)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from click.testing import CliRunner

from asta.ai.fixer import (
    FixExportBlockedError,
    FixOutcome,
    SourceFixConfig,
    SourceFixEngine,
    compute_source_tree_hash,
    export_fix_patch,
)
from asta.ai.prompts import SourceFixPayload, SourcePatchFile
from asta.cli import cli
from asta.mcp_server import create_mcp_server
from asta.models import Project
from asta.ui.shell import _VALUE_OPTIONS, SLASH_COMMANDS
from asta.worker.docker_sandbox import DockerSandbox
from asta.worker.runner import FixRegressionResult


def _seed_buggy_project(
    tmp_path: Path, *, check_reason: str = "AssertionError: add(2, 3) returned -1 != 5"
) -> tuple[Path, Path, Project]:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    repo = tmp_path / "calc_app"
    (repo / "src").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)
    (repo / "pyproject.toml").write_text(
        '[project]\nname="calc"\nversion="0.1.0"\ndependencies=["pytest"]\n\n[tool.pytest.ini_options]\ntestpaths = ["tests"]\npythonpath = ["src"]\n',
        encoding="utf-8",
    )
    (repo / "src" / "calc.py").write_text(
        "def add(a: int, b: int) -> int:\n    return a - b\n", encoding="utf-8"
    )
    (repo / "tests" / "test_calc.py").write_text(
        "from calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n", encoding="utf-8"
    )
    proj = Project.create(str(repo), ws, scope_types=["unit"], name="calc-app")
    proj.ownership_confirmed = True
    proj.save(ws)

    runs_dir = proj.get_runs_dir(ws)
    runs_dir.mkdir(parents=True, exist_ok=True)
    (runs_dir / "run_1.json").write_text(
        json.dumps(
            {
                "run_id": "run_fix_001",
                "project_id": proj.id,
                "project_name": proj.name,
                "status": "completed",
                "verdict": "Failures found",
                "checks": [
                    {
                        "check_id": "chk_unit",
                        "check_key": "pytest_unit",
                        "capability_id": "pytest_unit",
                        "test_type": "unit",
                        "status": "Failed",
                        "reason": check_reason,
                        "attempts": [],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return ws, repo, proj


def _fake_fix_llm(patches: list[SourcePatchFile]) -> Any:
    class _LLM:
        def generate_structured(self, **kwargs: Any) -> Any:
            return SimpleNamespace(
                model="mock-fix-v1",
                parsed=SourceFixPayload(
                    diagnosis_summary="Fixed subtraction typo in add().",
                    confidence=0.92,
                    patches=patches,
                ),
            )

    return _LLM()


def test_fix_requires_explicit_opt_in_across_engine_cli_and_mcp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws, repo, proj = _seed_buggy_project(tmp_path)
    before = compute_source_tree_hash(repo)

    manifest = SourceFixEngine(ws).propose_and_verify_fix(
        project=proj,
        config=SourceFixConfig(allow_source_fix=False, run_id="run_fix_001"),
        llm_client=_fake_fix_llm([]),
        ai_enabled=True,
    )
    assert manifest.outcome == FixOutcome.OPT_IN_REQUIRED
    assert manifest.export_allowed is False
    assert compute_source_tree_hash(repo) == before

    monkeypatch.chdir(ws)
    runner = CliRunner()
    res = runner.invoke(cli, ["fix", str(repo), "--run-id", "run_fix_001", "--json"])
    assert res.exit_code == 2
    assert json.loads(res.output)["status"] == "opt_in_required"

    mcp = create_mcp_server(ws)
    tools = getattr(getattr(mcp, "_tool_manager", None), "_tools", {})
    assert "asta_fix" in tools
    mcp_res = tools["asta_fix"].fn(path_or_url=str(repo), run_id="run_fix_001")
    assert mcp_res["ok"] is False
    assert mcp_res["status"] == "opt_in_required"

    assert any(cmd == "/fix" for cmd, _, _ in SLASH_COMMANDS)
    assert {"--run-id", "--bug-id", "--selector", "--export"} <= _VALUE_OPTIONS["fix"]


def test_fix_refuses_non_app_bug_and_unsafe_patch_paths(tmp_path: Path) -> None:
    ws1, repo1, proj1 = _seed_buggy_project(
        tmp_path / "sidecar", check_reason="postgres connection refused at 127.0.0.1:5432"
    )
    m_sidecar = SourceFixEngine(ws1).propose_and_verify_fix(
        project=proj1,
        config=SourceFixConfig(allow_source_fix=True, run_id="run_fix_001"),
        llm_client=_fake_fix_llm([]),
        ai_enabled=True,
    )
    assert m_sidecar.outcome == FixOutcome.NOT_APP_BUG
    assert m_sidecar.export_allowed is False

    ws2, repo2, proj2 = _seed_buggy_project(tmp_path / "unsafe")
    before = compute_source_tree_hash(repo2)
    m_bad = SourceFixEngine(ws2).propose_and_verify_fix(
        project=proj2,
        config=SourceFixConfig(allow_source_fix=True, run_id="run_fix_001"),
        llm_client=_fake_fix_llm(
            [
                SourcePatchFile(path="../escape.py", content="x = 1\n"),
                SourcePatchFile(path="tests/test_calc.py", content="def test_add(): pass\n"),
                SourcePatchFile(path="asta.toml", content="schema_version = 1\n"),
            ]
        ),
        ai_enabled=True,
    )
    assert m_bad.outcome == FixOutcome.PATCH_REJECTED
    assert len(m_bad.rejected_files) == 3
    assert m_bad.export_allowed is False
    assert compute_source_tree_hash(repo2) == before


def test_isolated_branch_fix_preserves_primary_checkout_and_gates_export(
    tmp_path: Path,
) -> None:
    ws, repo, proj = _seed_buggy_project(tmp_path)
    primary_before = compute_source_tree_hash(repo)
    seen_isolated_dir: list[Path] = []

    def _passing_reg(
        *, project: Project, isolated_source_dir: Path, selectors: list[str], timeout_seconds: int
    ) -> FixRegressionResult:
        seen_isolated_dir.append(isolated_source_dir)
        patched_txt = (isolated_source_dir / "src" / "calc.py").read_text(encoding="utf-8")
        assert "return a + b" in patched_txt
        return FixRegressionResult(
            docker_ready=True,
            passed=True,
            exit_code=0,
            duration_seconds=0.8,
            stdout="1 passed",
            selectors_run=tuple(selectors),
        )

    export_ok_path = tmp_path / "verified.patch"
    engine_ok = SourceFixEngine(ws, regression_runner=_passing_reg)
    manifest = engine_ok.propose_and_verify_fix(
        project=proj,
        config=SourceFixConfig(
            allow_source_fix=True,
            run_id="run_fix_001",
            export_path=export_ok_path,
        ),
        llm_client=_fake_fix_llm(
            [
                SourcePatchFile(
                    path="src/calc.py",
                    content="def add(a: int, b: int) -> int:\n    return a + b\n",
                    change_summary="Fix add() operator",
                )
            ]
        ),
        ai_enabled=True,
    )
    assert manifest.outcome == FixOutcome.VERIFIED_READY
    assert manifest.source_unchanged is True
    assert manifest.original_failing_passed is True
    assert manifest.regression_passed is True
    assert manifest.export_allowed is True
    assert manifest.branch_name and manifest.branch_name.startswith("asta-fix/")
    assert seen_isolated_dir and seen_isolated_dir[0].resolve() != repo.resolve()
    assert compute_source_tree_hash(repo) == primary_before
    assert "return a - b" in (repo / "src" / "calc.py").read_text(encoding="utf-8")
    assert export_ok_path.is_file()
    assert "-    return a - b" in export_ok_path.read_text(encoding="utf-8")
    assert "+    return a + b" in export_ok_path.read_text(encoding="utf-8")

    # Regression failure blocks export completely
    def _failing_reg(
        *, project: Project, isolated_source_dir: Path, selectors: list[str], timeout_seconds: int
    ) -> FixRegressionResult:
        return FixRegressionResult(
            docker_ready=True,
            passed=False,
            exit_code=1,
            stderr="1 failed",
            selectors_run=tuple(selectors),
        )

    export_fail_path = tmp_path / "blocked.patch"
    m_fail = SourceFixEngine(ws, regression_runner=_failing_reg).propose_and_verify_fix(
        project=proj,
        config=SourceFixConfig(
            allow_source_fix=True,
            run_id="run_fix_001",
            export_path=export_fail_path,
        ),
        llm_client=_fake_fix_llm(
            [
                SourcePatchFile(
                    path="src/calc.py",
                    content="def add(a: int, b: int) -> int:\n    return a * b\n",
                )
            ]
        ),
        ai_enabled=True,
    )
    assert m_fail.outcome == FixOutcome.REGRESSION_FAILED
    assert m_fail.export_allowed is False
    assert not export_fail_path.exists()
    with pytest.raises(FixExportBlockedError):
        export_fix_patch(m_fail, export_fail_path)

    # Docker unavailable blocks export completely
    def _no_docker(
        *, project: Project, isolated_source_dir: Path, selectors: list[str], timeout_seconds: int
    ) -> FixRegressionResult:
        return FixRegressionResult(
            docker_ready=False, sandbox_error="Docker daemon unavailable"
        )

    export_nodocker_path = tmp_path / "nodocker.patch"
    m_nd = SourceFixEngine(ws, regression_runner=_no_docker).propose_and_verify_fix(
        project=proj,
        config=SourceFixConfig(
            allow_source_fix=True,
            run_id="run_fix_001",
            export_path=export_nodocker_path,
        ),
        llm_client=_fake_fix_llm(
            [
                SourcePatchFile(
                    path="src/calc.py",
                    content="def add(a: int, b: int) -> int:\n    return a + b\n",
                )
            ]
        ),
        ai_enabled=True,
    )
    assert m_nd.outcome == FixOutcome.DOCKER_UNAVAILABLE
    assert m_nd.export_allowed is False
    assert not export_nodocker_path.exists()


def test_live_docker_isolated_fix_regression_gate(tmp_path: Path) -> None:
    probe = DockerSandbox(
        image="asta-worker:1.0",
        pull_policy="never",
        artifact_dir=tmp_path / "probe-scratch",
    )
    try:
        if not probe.is_available:
            pytest.skip("M3d Docker fix test skipped: start Docker Desktop + build 'asta-worker:1.0'.")
    finally:
        probe.cleanup()

    ws, repo, proj = _seed_buggy_project(tmp_path)
    primary_before = compute_source_tree_hash(repo)
    export_path = tmp_path / "docker_verified.patch"
    manifest = SourceFixEngine(ws).propose_and_verify_fix(
        project=proj,
        config=SourceFixConfig(
            allow_source_fix=True,
            run_id="run_fix_001",
            selectors=["tests/test_calc.py"],
            export_path=export_path,
        ),
        llm_client=_fake_fix_llm(
            [
                SourcePatchFile(
                    path="src/calc.py",
                    content="def add(a: int, b: int) -> int:\n    return a + b\n",
                )
            ]
        ),
        ai_enabled=True,
    )
    assert manifest.outcome == FixOutcome.VERIFIED_READY, manifest.message
    assert manifest.export_allowed is True
    assert manifest.source_unchanged is True
    assert compute_source_tree_hash(repo) == primary_before
    assert export_path.is_file()


def test_wave1_execute_source_fix_regression_pass_gate_and_primary_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Wave 1.1: pass gate checks dict 'outcome'/raw_outcome/junit_valid/counts & env uses primary_path."""
    from asta.adapters.pytest_adapter import PytestExecutionOutput
    from asta.worker.runner import WorkerRunner
    from asta.worker.sandbox import ExecutionResult

    ws, repo, proj = _seed_buggy_project(tmp_path)
    iso = tmp_path / "iso_copy"
    iso.mkdir()
    runner = WorkerRunner(ws)
    monkeypatch.setattr(runner, "_check_docker_worker_ready", lambda _rid: (True, "ok", {}))

    env_paths: list[Path] = []

    def _fake_prep(_proj: Any, _checks: Any, src_path: Path) -> dict[str, Any]:
        env_paths.append(Path(src_path).resolve())
        return {}

    monkeypatch.setattr(runner, "_prepare_environments", _fake_prep)

    class _FakeSandbox:
        def prepare(self, _req: Any) -> None:
            pass

        def execute(self, _req: Any) -> ExecutionResult:
            return ExecutionResult(
                exit_code=0,
                stdout="",
                stderr="",
                timed_out=False,
                killed=False,
                duration_seconds=0.1,
                resource_usage={},
                artifacts=[],
            )

        def read_output_file(self, _name: str) -> bytes | None:
            return None

        def cleanup(self) -> None:
            pass

    monkeypatch.setattr(runner, "_create_sandbox", lambda **_kw: _FakeSandbox())

    # Subdirectory inside primary_path rejected
    nested = repo / "sub"
    nested.mkdir()
    res_nested = runner.execute_source_fix_regression(
        project=proj, isolated_source_dir=nested, selectors=["tests"]
    )
    assert res_nested.passed is False
    assert "inside primary source checkout" in (res_nested.sandbox_error or "")

    # 1) all_skipped -> passed MUST be False
    monkeypatch.setattr(
        runner.pytest_adapter,
        "parse_output",
        lambda **_kw: PytestExecutionOutput(
            adapter_id="pytest_adapter",
            adapter_version="1.0.0",
            tool_name="pytest",
            tool_version="8.0",
            exit_code=0,
            duration_seconds=0.1,
            raw_outcome="all_skipped",
            tests_total=1,
            tests_executed=0,
            passed_count=0,
            failed_count=0,
            error_count=0,
            skipped_count=1,
            junit_valid=True,
            cases=[{"name": "test_a", "outcome": "skipped"}],
        ),
    )
    r_skip = runner.execute_source_fix_regression(
        project=proj, isolated_source_dir=iso, selectors=["tests"]
    )
    assert r_skip.passed is False
    assert env_paths[-1] == repo.resolve()

    # 2) malformed_output -> passed MUST be False
    monkeypatch.setattr(
        runner.pytest_adapter,
        "parse_output",
        lambda **_kw: PytestExecutionOutput(
            adapter_id="pytest_adapter",
            adapter_version="1.0.0",
            tool_name="pytest",
            tool_version="8.0",
            exit_code=0,
            duration_seconds=0.1,
            raw_outcome="malformed_output",
            tests_total=1,
            tests_executed=1,
            passed_count=1,
            failed_count=0,
            error_count=0,
            skipped_count=0,
            junit_valid=False,
            cases=[{"name": "test_a", "outcome": "passed"}],
        ),
    )
    r_bad_xml = runner.execute_source_fix_regression(
        project=proj, isolated_source_dir=iso, selectors=["tests"]
    )
    assert r_bad_xml.passed is False

    # 3) Failed dict case with exit_code=0 -> passed MUST be False
    monkeypatch.setattr(
        runner.pytest_adapter,
        "parse_output",
        lambda **_kw: PytestExecutionOutput(
            adapter_id="pytest_adapter",
            adapter_version="1.0.0",
            tool_name="pytest",
            tool_version="8.0",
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
            cases=[{"name": "test_a", "outcome": "failed"}],
        ),
    )
    r_case_fail = runner.execute_source_fix_regression(
        project=proj, isolated_source_dir=iso, selectors=["tests"]
    )
    assert r_case_fail.passed is False

    # 4) Genuine passing dict case -> passed is True
    monkeypatch.setattr(
        runner.pytest_adapter,
        "parse_output",
        lambda **_kw: PytestExecutionOutput(
            adapter_id="pytest_adapter",
            adapter_version="1.0.0",
            tool_name="pytest",
            tool_version="8.0",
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
            cases=[{"name": "test_a", "outcome": "passed"}],
        ),
    )
    r_ok = runner.execute_source_fix_regression(
        project=proj, isolated_source_dir=iso, selectors=["tests"]
    )
    assert r_ok.passed is True


def test_wave1_fixer_blocklist_bounds_redaction_export_and_cleanup(tmp_path: Path) -> None:
    """Wave 1.2: expanded protected blocklist, patch bounds, secret rejection, export bounds, repo_copy cleanup."""
    from asta.worker.runner import compute_source_tree_hash as runner_hash

    assert compute_source_tree_hash is runner_hash

    ws, repo, proj = _seed_buggy_project(tmp_path)
    blocked_patches = [
        SourcePatchFile(path="pyproject.toml", content="[project]\nname='pwn'\n"),
        SourcePatchFile(path="requirements.txt", content="evil==1.0\n"),
        SourcePatchFile(path="pytest.ini", content="[pytest]\n"),
        SourcePatchFile(path="sitecustomize.py", content="import os\n"),
        SourcePatchFile(path=".github/workflows/ci.yml", content="name: ci\n"),
        SourcePatchFile(path="src/a.py:stream", content="x = 1\n"),
    ]
    m_blocked = SourceFixEngine(ws).propose_and_verify_fix(
        project=proj,
        config=SourceFixConfig(allow_source_fix=True, run_id="run_fix_001"),
        llm_client=_fake_fix_llm(blocked_patches),
        ai_enabled=True,
    )
    assert m_blocked.outcome == FixOutcome.PATCH_REJECTED
    assert len(m_blocked.rejected_files) == len(blocked_patches)
    assert m_blocked.repo_copy_dir is None
    assert not (ws / ".asta" / "fixes" / m_blocked.fix_id / "repo_copy").exists()

    # Too many files (>10) rejected & repo_copy cleaned up
    too_many = [SourcePatchFile(path=f"src/m{i}.py", content="x = 1\n") for i in range(11)]
    m_many = SourceFixEngine(ws).propose_and_verify_fix(
        project=proj,
        config=SourceFixConfig(allow_source_fix=True, run_id="run_fix_001"),
        llm_client=_fake_fix_llm(too_many),
        ai_enabled=True,
    )
    assert m_many.outcome == FixOutcome.PATCH_REJECTED
    assert m_many.repo_copy_dir is None

    # Secret introduced in patch rejected; diagnosis_summary redacted
    class _SecretLLM:
        def generate_structured(self, **_kw: Any) -> Any:
            return SimpleNamespace(
                model="mock-fix-v1",
                parsed=SourceFixPayload(
                    diagnosis_summary="Used key sk-proj-abcdefghijklmnopqrstuvwxyz012345",
                    confidence=0.8,
                    patches=[
                        SourcePatchFile(
                            path="src/calc.py",
                            content='API_KEY = "sk-proj-abcdefghijklmnopqrstuvwxyz012345"\n',
                        )
                    ],
                ),
            )

    m_sec = SourceFixEngine(ws).propose_and_verify_fix(
        project=proj,
        config=SourceFixConfig(allow_source_fix=True, run_id="run_fix_001"),
        llm_client=_SecretLLM(),
        ai_enabled=True,
    )
    assert m_sec.outcome == FixOutcome.PATCH_REJECTED
    assert "sk-proj-" not in m_sec.diagnosis_summary

    # Failed regression deletes repo_copy; verified export respects allowed_roots & .git/
    def _pass_reg(**kw: Any) -> FixRegressionResult:
        return FixRegressionResult(docker_ready=True, passed=True, exit_code=0, selectors_run=("tests",))

    def _fail_reg(**kw: Any) -> FixRegressionResult:
        return FixRegressionResult(docker_ready=True, passed=False, exit_code=1, selectors_run=("tests",))

    m_fail = SourceFixEngine(ws, regression_runner=_fail_reg).propose_and_verify_fix(
        project=proj,
        config=SourceFixConfig(allow_source_fix=True, run_id="run_fix_001"),
        llm_client=_fake_fix_llm(
            [SourcePatchFile(path="src/calc.py", content="def add(a: int, b: int) -> int:\n    return a * b\n")]
        ),
        ai_enabled=True,
    )
    assert m_fail.outcome == FixOutcome.REGRESSION_FAILED
    assert m_fail.repo_copy_dir is None
    assert not (ws / ".asta" / "fixes" / m_fail.fix_id / "repo_copy").exists()

    m_ok = SourceFixEngine(ws, regression_runner=_pass_reg).propose_and_verify_fix(
        project=proj,
        config=SourceFixConfig(allow_source_fix=True, run_id="run_fix_001"),
        llm_client=_fake_fix_llm(
            [SourcePatchFile(path="src/calc.py", content="def add(a: int, b: int) -> int:\n    return a + b\n")]
        ),
        ai_enabled=True,
    )
    assert m_ok.outcome == FixOutcome.VERIFIED_READY
    assert m_ok.repo_copy_dir is not None and Path(m_ok.repo_copy_dir).is_dir()

    with pytest.raises(ValueError, match="allowed directory roots"):
        export_fix_patch(
            m_ok,
            tmp_path / "outside.patch",
            allowed_roots=(ws / ".asta" / "fixes",),
        )
    with pytest.raises(ValueError, match=r"\.git"):
        export_fix_patch(m_ok, repo / ".git" / "hooks.patch")
    with pytest.raises(ValueError, match="protected file"):
        export_fix_patch(m_ok, tmp_path / "pyproject.toml")

    # MCP asta_fix rejects export_path outside .asta/fixes
    mcp = create_mcp_server(ws)
    tools = getattr(getattr(mcp, "_tool_manager", None), "_tools", {})
    mcp_res = tools["asta_fix"].fn(
        path_or_url=str(repo),
        allow_source_fix=True,
        run_id="run_fix_001",
        export_path=str(tmp_path / "evil.patch"),
        no_ai=True,
    )
    assert mcp_res["ok"] is False

