"""Tests for M3a bounded self-healing engine and AST/anti-mocking guardrails (ASTA-301, ASTA-302)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from asta.draft_manifest import (
    DRAFT_MANIFEST_FILENAME,
    DraftFileEntry,
    DraftManifest,
    compute_draft_dir_hashes,
    load_and_verify_draft_dir,
    resign_draft_dir,
)
from asta.evaluator import (
    extract_sut_module_names,
    validate_heal_patch_ast,
)


def test_extract_sut_module_names_ignores_tests_and_envs(tmp_path: Path) -> None:
    (tmp_path / "pkg" / "sub").mkdir(parents=True)
    (tmp_path / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "pkg" / "sub" / "pricing.py").write_text("def price(): return 1\n", encoding="utf-8")
    (tmp_path / "calc.py").write_text("def add(a, b): return a + b\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_calc.py").write_text("assert True\n", encoding="utf-8")
    (tmp_path / ".venv" / "Lib").mkdir(parents=True)
    (tmp_path / ".venv" / "Lib" / "ignored.py").write_text("x = 1\n", encoding="utf-8")

    sut_mods = extract_sut_module_names(tmp_path)
    assert "calc" in sut_mods
    assert "pkg" in sut_mods
    assert "pkg.sub.pricing" in sut_mods
    assert "tests" not in sut_mods
    assert "ignored" not in sut_mods


def test_heal_guardrail_allows_valid_import_fix_with_intact_assertions(tmp_path: Path) -> None:
    baseline = (
        "from pkg.wrong import add\n\n"
        "def test_add_values() -> None:\n"
        "    assert add(2, 3) == 5\n"
        "    assert add(0, 0) == 0\n"
    )
    patched = (
        "from pkg.calc import add\n\n"
        "def test_add_values() -> None:\n"
        "    assert add(2, 3) == 5\n"
        "    assert add(0, 0) == 0\n"
    )
    report = validate_heal_patch_ast(
        rel_path="tests/test_ai_calc.py",
        baseline_content=baseline,
        patched_content=patched,
        sut_modules=frozenset({"pkg", "pkg.calc"}),
        allow_assertion_update=False,
    )
    assert report.passed is True, report.violations
    assert report.violations == ()


def test_heal_guardrail_rejects_tautology_and_is_not_none_downgrades() -> None:
    baseline = (
        "from pkg.calc import add, get_status\n\n"
        "def test_calc_and_status() -> None:\n"
        "    assert add(2, 3) == 5\n"
        "    assert get_status() == 200\n"
    )

    assert_true = validate_heal_patch_ast(
        rel_path="tests/test_ai_calc.py",
        baseline_content=baseline,
        patched_content=(
            "def test_calc_and_status() -> None:\n"
            "    assert True\n"
            "    assert 1 == 1\n"
        ),
        sut_modules=frozenset({"pkg", "pkg.calc"}),
    )
    assert assert_true.passed is False
    assert any(v.code == "tautological_assertion" for v in assert_true.violations)

    is_not_none = validate_heal_patch_ast(
        rel_path="tests/test_ai_calc.py",
        baseline_content=baseline,
        patched_content=(
            "from pkg.calc import add, get_status\n\n"
            "def test_calc_and_status() -> None:\n"
            "    assert add(2, 3) is not None\n"
            "    assert get_status() is not None\n"
        ),
        sut_modules=frozenset({"pkg", "pkg.calc"}),
    )
    assert is_not_none.passed is False
    assert any(v.code == "weakened_assertion" for v in is_not_none.violations)

    reduced = validate_heal_patch_ast(
        rel_path="tests/test_ai_calc.py",
        baseline_content=baseline,
        patched_content=(
            "from pkg.calc import add\n\n"
            "def test_calc_and_status() -> None:\n"
            "    assert add(2, 3) == 5\n"
        ),
        sut_modules=frozenset({"pkg", "pkg.calc"}),
    )
    assert reduced.passed is False
    assert any(v.code == "assertion_count_reduced" for v in reduced.violations)


def test_heal_guardrail_rejects_new_sut_mocks_unless_explicitly_allowed() -> None:
    baseline = (
        "from pkg.calc import add\n\n"
        "def test_add_real() -> None:\n"
        "    assert add(2, 3) == 5\n"
    )
    mocked_patch = (
        "from unittest.mock import patch as mpatch\n"
        "from pkg import calc\n\n"
        "def test_add_real() -> None:\n"
        '    with mpatch("pkg.calc.add", return_value=5):\n'
        "        assert calc.add(2, 3) == 5\n"
    )
    rejected = validate_heal_patch_ast(
        rel_path="tests/test_ai_calc.py",
        baseline_content=baseline,
        patched_content=mocked_patch,
        sut_modules=frozenset({"pkg", "pkg.calc"}),
        allow_assertion_update=False,
    )
    assert rejected.passed is False
    assert rejected.mock_check_passed is False
    assert any(v.code == "sut_mock_introduced" for v in rejected.violations)

    monkeypatched = validate_heal_patch_ast(
        rel_path="tests/test_ai_calc.py",
        baseline_content=baseline,
        patched_content=(
            "from pkg import calc\n\n"
            "def test_add_real(monkeypatch) -> None:\n"
            '    monkeypatch.setattr(calc, "add", lambda a, b: 5)\n'
            "    assert calc.add(2, 3) == 5\n"
        ),
        sut_modules=frozenset({"pkg", "pkg.calc"}),
        allow_assertion_update=False,
    )
    assert monkeypatched.passed is False
    assert any(v.code == "sut_mock_introduced" for v in monkeypatched.violations)

    allowed = validate_heal_patch_ast(
        rel_path="tests/test_ai_calc.py",
        baseline_content=baseline,
        patched_content=mocked_patch,
        sut_modules=frozenset({"pkg", "pkg.calc"}),
        allow_assertion_update=True,
    )
    assert allowed.passed is True


def test_resign_draft_dir_updates_hashes_and_invalidates_prior_binding(tmp_path: Path) -> None:
    draft_dir = tmp_path / "drafts"
    (draft_dir / "tests").mkdir(parents=True)
    test_file = draft_dir / "tests" / "test_sample.py"
    raw1 = "from missing_mod import fn\n\ndef test_fn() -> None:\n    assert fn() == 1\n"
    test_file.write_text(raw1, encoding="utf-8")
    all_hashes1, bundle1 = compute_draft_dir_hashes(draft_dir)
    manifest1 = DraftManifest(
        plan_hash="abc123",
        generator_mode="ai_draft",
        ai_enabled=True,
        bundle_sha256=bundle1,
        all_file_hashes=all_hashes1,
        files=[
            DraftFileEntry(
                path="tests/test_sample.py",
                sha256=all_hashes1["tests/test_sample.py"],
                size_bytes=len(raw1.encode("utf-8")),
                stack="python",
                assertion_count=1,
            )
        ],
    )
    (draft_dir / DRAFT_MANIFEST_FILENAME).write_text(
        manifest1.model_dump_json(indent=2), encoding="utf-8"
    )

    raw2 = "from real_mod import fn\n\ndef test_fn() -> None:\n    assert fn() == 1\n"
    test_file.write_text(raw2, encoding="utf-8")
    updated = resign_draft_dir(
        draft_dir,
        manifest=manifest1,
        heal_id="heal_001",
        heal_attempts=1,
    )
    assert updated.bundle_sha256 != bundle1
    assert updated.heal_attempts == 1
    assert updated.last_heal_id == "heal_001"
    loaded = load_and_verify_draft_dir(draft_dir)
    assert loaded.bundle_sha256 == updated.bundle_sha256
    with pytest.raises(ValueError, match="approved binding"):
        load_and_verify_draft_dir(draft_dir, expected_bundle_sha256=bundle1)


def test_worker_runner_execute_draft_diagnostic_fails_closed_without_docker(
    tmp_path: Path, monkeypatch
) -> None:
    from asta.models import Project
    from asta.worker.runner import WorkerRunner

    ws = tmp_path / "ws"
    ws.mkdir()
    proj_dir = tmp_path / "proj"
    proj_dir.mkdir()
    (proj_dir / "calc.py").write_text("def add(a, b): return a + b\n", encoding="utf-8")
    draft_dir = tmp_path / "drafts"
    (draft_dir / "tests").mkdir(parents=True)
    (draft_dir / "tests" / "test_ai.py").write_text(
        "from calc import add\ndef test_a(): assert add(1, 2) == 3\n", encoding="utf-8"
    )
    all_h, bundle = compute_draft_dir_hashes(draft_dir)
    manifest = DraftManifest(
        bundle_sha256=bundle,
        all_file_hashes=all_h,
        files=[
            DraftFileEntry(
                path="tests/test_ai.py",
                sha256=all_h["tests/test_ai.py"],
                size_bytes=50,
                stack="python",
                assertion_count=1,
            )
        ],
    )
    (draft_dir / DRAFT_MANIFEST_FILENAME).write_text(manifest.model_dump_json(), encoding="utf-8")

    project = Project.create(str(proj_dir), ws, scope_types=["unit"])
    runner = WorkerRunner(ws)
    monkeypatch.setattr(runner, "_check_docker_worker_ready", lambda *a, **kw: (False, "Docker daemon down", {}))

    diag = runner.execute_draft_diagnostic(
        project=project,
        draft_dir=draft_dir,
        draft_file_paths=["tests/test_ai.py"],
    )
    assert diag.docker_ready is False
    assert diag.pytest_output is None
    assert "Docker" in (diag.sandbox_error or "")
    assert list(ws.rglob("run_*.json")) == []


def test_worker_runner_execute_draft_diagnostic_mounts_ro_drafts_and_parses_junit(
    tmp_path: Path, monkeypatch
) -> None:
    from unittest.mock import MagicMock

    from asta.models import Project
    from asta.worker.docker_sandbox import DockerSandbox
    from asta.worker.runner import WorkerRunner
    from asta.worker.sandbox import ExecutionResult

    ws = tmp_path / "ws"
    ws.mkdir()
    proj_dir = tmp_path / "proj"
    proj_dir.mkdir()
    (proj_dir / "calc.py").write_text("def add(a, b): return a + b\n", encoding="utf-8")
    draft_dir = tmp_path / "drafts"
    (draft_dir / "tests").mkdir(parents=True)
    raw = "from calc import add\n\ndef test_a() -> None:\n    assert add(1, 2) == 3\n"
    (draft_dir / "tests" / "test_ai.py").write_text(raw, encoding="utf-8")
    all_h, bundle = compute_draft_dir_hashes(draft_dir)
    manifest = DraftManifest(
        bundle_sha256=bundle,
        all_file_hashes=all_h,
        files=[
            DraftFileEntry(
                path="tests/test_ai.py",
                sha256=all_h["tests/test_ai.py"],
                size_bytes=len(raw.encode("utf-8")),
                stack="python",
                assertion_count=1,
            )
        ],
    )
    (draft_dir / DRAFT_MANIFEST_FILENAME).write_text(manifest.model_dump_json(), encoding="utf-8")

    recorded: list[tuple[Any, dict[str, str]]] = []
    cleaned: list[bool] = []

    class _FakeSandbox(DockerSandbox):
        def __init__(self, *, run_id: str, cancel_check=None, image: str = DockerSandbox.DEFAULT_IMAGE):
            super().__init__(docker_client=MagicMock(), artifact_dir=tmp_path / "art", labels={"asta.run_id": run_id})
            self._scratch = tmp_path / "scratch" / run_id

        @property
        def is_available(self) -> bool:
            return True

        def get_image_provenance(self) -> dict[str, Any]:
            return {"image": self._image, "image_id": "sha256:fake"}

        def prepare(self, req) -> None:
            self._scratch.mkdir(parents=True, exist_ok=True)
            recorded.append((req, dict(req.env)))

        def execute(self, req):
            junit = (
                b'<?xml version="1.0" encoding="utf-8"?>'
                b'<testsuite tests="1" failures="0" errors="0" skipped="0">'
                b'<testcase classname="tests.test_ai" name="test_a" time="0.01"/>'
                b"</testsuite>"
            )
            (self._scratch / "junit.xml").write_bytes(junit)
            return ExecutionResult(
                exit_code=0,
                stdout="1 passed in 0.01s",
                stderr="",
                timed_out=False,
                killed=False,
                duration_seconds=0.02,
                resource_usage={},
                artifacts=["junit.xml"],
            )

        def read_output_file(self, rel: str, max_bytes: int = 5 * 1024 * 1024):
            p = self._scratch / rel
            return p.read_bytes() if p.exists() else None

        def cleanup(self) -> None:
            cleaned.append(True)

    project = Project.create(str(proj_dir), ws, scope_types=["unit"])
    runner = WorkerRunner(ws, sandbox_factory=_FakeSandbox)
    monkeypatch.setattr(runner, "_prepare_environments", lambda *a, **kw: {})

    diag = runner.execute_draft_diagnostic(
        project=project,
        draft_dir=draft_dir,
        draft_file_paths=["tests/test_ai.py"],
    )
    assert diag.docker_ready is True
    assert diag.pytest_output is not None
    assert diag.pytest_output.raw_outcome == "passed"
    assert diag.assertion_analysis is not None
    assert diag.assertion_analysis.status == "verified"
    assert cleaned
    assert recorded
    req, env_snap = recorded[0]
    targets = {m.target: m.read_only for m in req.mounts}
    assert targets["/workspace/source"] is True
    assert targets["/workspace/drafts"] is True
    assert req.network_policy.enabled is False
    assert "/workspace/drafts" in env_snap.get("PYTHONPATH", "")
    assert list(ws.rglob("run_*.json")) == []


def _make_heal_project_and_draft(
    tmp_path: Path,
    *,
    draft_code: str,
    sut_files: dict[str, str] | None = None,
) -> tuple[Path, Any, Path, str]:
    from asta.models import Project

    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    proj_dir = tmp_path / "proj"
    proj_dir.mkdir(parents=True, exist_ok=True)
    files = sut_files or {
        "pkg/__init__.py": "",
        "pkg/calc.py": "def add(a: int, b: int) -> int:\n    return a + b\n",
        "pyproject.toml": '[project]\nname="pkg"\nversion="0.1.0"\n',
    }
    for rel, content in files.items():
        fp = proj_dir / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(content, encoding="utf-8")

    draft_dir = proj_dir / ".asta" / "drafts" / "abc123"
    (draft_dir / "tests").mkdir(parents=True, exist_ok=True)
    test_file = draft_dir / "tests" / "test_ai_calc.py"
    test_file.write_text(draft_code, encoding="utf-8")
    all_h, bundle = compute_draft_dir_hashes(draft_dir)
    manifest = DraftManifest(
        plan_hash="abc123",
        generator_mode="ai_draft",
        ai_enabled=True,
        bundle_sha256=bundle,
        all_file_hashes=all_h,
        files=[
            DraftFileEntry(
                path="tests/test_ai_calc.py",
                sha256=all_h["tests/test_ai_calc.py"],
                size_bytes=len(draft_code.encode("utf-8")),
                stack="python",
                assertion_count=1,
            )
        ],
    )
    (draft_dir / DRAFT_MANIFEST_FILENAME).write_text(
        manifest.model_dump_json(indent=2), encoding="utf-8"
    )
    project = Project.create(str(proj_dir), ws, scope_types=["unit"])
    return ws, project, draft_dir, bundle


def test_self_healing_engine_fixes_broken_import_and_updates_manifest(
    tmp_path: Path, monkeypatch
) -> None:
    from types import SimpleNamespace

    from asta.adapters.pytest_adapter import PytestExecutionOutput
    from asta.ai.healer import HealOutcome, SelfHealingEngine
    from asta.evaluator import AssertionAnalysisResult
    from asta.worker.runner import DraftDiagnosticResult, WorkerRunner

    broken_code = (
        "from pkg.wrong import add\n\n"
        "def test_add_ok() -> None:\n"
        "    assert add(2, 3) == 5\n"
    )
    fixed_code = (
        "from pkg.calc import add\n\n"
        "def test_add_ok() -> None:\n"
        "    assert add(2, 3) == 5\n"
    )
    ws, project, draft_dir, old_bundle = _make_heal_project_and_draft(
        tmp_path, draft_code=broken_code
    )

    def _fake_diag(self, *, project, draft_dir, draft_file_paths, **kwargs):
        cur = (Path(draft_dir) / "tests" / "test_ai_calc.py").read_text(encoding="utf-8")
        if "pkg.wrong" in cur:
            out = PytestExecutionOutput(
                adapter_id="pytest_adapter",
                adapter_version="1.0.0",
                tool_name="pytest",
                tool_version="9.2.0",
                exit_code=2,
                duration_seconds=0.05,
                raw_outcome="error",
                tests_total=0,
                tests_executed=0,
                passed_count=0,
                failed_count=0,
                error_count=1,
                skipped_count=0,
                junit_valid=True,
                failure_reason="Pytest exited with collection/internal/usage error code 2",
                cases=[
                    {
                        "classname": "tests.test_ai_calc",
                        "name": "collection",
                        "outcome": "error",
                        "time_seconds": 0.0,
                        "message": "ModuleNotFoundError: No module named 'pkg.wrong'",
                        "details": "ImportError while importing test module",
                    }
                ],
            )
            return DraftDiagnosticResult(
                docker_ready=True,
                pytest_output=out,
                stderr="ModuleNotFoundError: No module named 'pkg.wrong'",
                duration_seconds=0.05,
            )
        out = PytestExecutionOutput(
            adapter_id="pytest_adapter",
            adapter_version="1.0.0",
            tool_name="pytest",
            tool_version="9.2.0",
            exit_code=0,
            duration_seconds=0.05,
            raw_outcome="passed",
            tests_total=1,
            tests_executed=1,
            passed_count=1,
            failed_count=0,
            error_count=0,
            skipped_count=0,
            junit_valid=True,
            cases=[{"classname": "tests.test_ai_calc", "name": "test_add_ok", "outcome": "passed"}],
        )
        return DraftDiagnosticResult(
            docker_ready=True,
            pytest_output=out,
            stdout="1 passed",
            duration_seconds=0.05,
            assertion_analysis=AssertionAnalysisResult(
                status="verified", needs_review=False, reason="", executed_cases=1, verified_cases=1
            ),
        )

    monkeypatch.setattr(WorkerRunner, "execute_draft_diagnostic", _fake_diag)

    class _FakeLLM:
        tokens_used = 0
        config = SimpleNamespace(enabled=True, max_tokens_per_run=32000, model="mock-heal")

        def generate_structured(self, *, task, response_model, **kwargs):
            from asta.ai.prompts import HealedFilePatch, HealPatchPayload

            self.tokens_used += 150
            return SimpleNamespace(
                parsed=HealPatchPayload(
                    suspected_cause="test_import",
                    diagnosis_summary="Fixed import path from pkg.wrong to pkg.calc",
                    patches=[
                        HealedFilePatch(
                            path="tests/test_ai_calc.py",
                            content=fixed_code,
                            change_summary="Fix import path",
                        )
                    ],
                ),
                usage=SimpleNamespace(total_tokens=150),
            )

    res = SelfHealingEngine(ws).heal_draft_bundle(
        project=project,
        draft_dir=draft_dir,
        max_attempts=3,
        llm_client=_FakeLLM(),
        ai_enabled=True,
    )
    assert res.outcome == HealOutcome.HEALED
    assert res.converged is True
    assert res.attempts_used == 1
    assert res.source_unchanged is True
    assert res.bundle_sha256_before == old_bundle
    assert res.bundle_sha256_after != old_bundle
    assert (draft_dir / "tests" / "test_ai_calc.py").read_text(encoding="utf-8") == fixed_code
    loaded = load_and_verify_draft_dir(draft_dir)
    assert loaded.bundle_sha256 == res.bundle_sha256_after
    assert loaded.heal_attempts == 1
    assert list((ws / ".asta" / "projects" / project.id / "heals").glob("heal_*.json"))


def test_self_healing_engine_halts_on_app_bug_without_mutating_assertions(
    tmp_path: Path, monkeypatch
) -> None:
    from asta.adapters.pytest_adapter import PytestExecutionOutput
    from asta.ai.healer import HealOutcome, SelfHealingEngine
    from asta.worker.runner import DraftDiagnosticResult, WorkerRunner

    code = "from pkg.calc import add\n\ndef test_add_bug() -> None:\n    assert add(2, 2) == 4\n"
    ws, project, draft_dir, old_bundle = _make_heal_project_and_draft(tmp_path, draft_code=code)

    def _fake_diag(self, *, project, draft_dir, draft_file_paths, **kwargs):
        out = PytestExecutionOutput(
            adapter_id="pytest_adapter",
            adapter_version="1.0.0",
            tool_name="pytest",
            tool_version="9.2.0",
            exit_code=1,
            duration_seconds=0.04,
            raw_outcome="failed",
            tests_total=1,
            tests_executed=1,
            passed_count=0,
            failed_count=1,
            error_count=0,
            skipped_count=0,
            junit_valid=True,
            failure_reason="1 test failure(s) reported",
            cases=[
                {
                    "classname": "tests.test_ai_calc",
                    "name": "test_add_bug",
                    "outcome": "failed",
                    "message": "AssertionError: assert 5 == 4",
                    "details": "E assert 5 == 4",
                }
            ],
        )
        return DraftDiagnosticResult(docker_ready=True, pytest_output=out, duration_seconds=0.04)

    monkeypatch.setattr(WorkerRunner, "execute_draft_diagnostic", _fake_diag)

    class _FailIfCalledLLM:
        tokens_used = 0
        config = None

        def generate_structured(self, **kwargs):
            raise AssertionError("AI must not be called on APP_BUG assertion failures")

    res = SelfHealingEngine(ws).heal_draft_bundle(
        project=project,
        draft_dir=draft_dir,
        max_attempts=3,
        llm_client=_FailIfCalledLLM(),
        ai_enabled=True,
    )
    assert res.outcome == HealOutcome.HALTED_APP_BUG
    assert res.converged is False
    assert len(res.app_bug_findings) == 1
    assert res.app_bug_findings[0].origin == "assertion_failure"
    assert res.bundle_sha256_after == old_bundle
    assert (draft_dir / "tests" / "test_ai_calc.py").read_text(encoding="utf-8") == code


def test_self_healing_engine_rejects_guardrail_violations_and_respects_budget(
    tmp_path: Path, monkeypatch
) -> None:
    from types import SimpleNamespace

    from asta.adapters.pytest_adapter import PytestExecutionOutput
    from asta.ai.healer import HealOutcome, SelfHealingEngine
    from asta.worker.runner import DraftDiagnosticResult, WorkerRunner

    broken_code = (
        "from pkg.wrong import add\n\n"
        "def test_add_ok() -> None:\n"
        "    assert add(2, 3) == 5\n"
    )
    ws, project, draft_dir, old_bundle = _make_heal_project_and_draft(
        tmp_path, draft_code=broken_code
    )

    def _always_error(self, **kwargs):
        out = PytestExecutionOutput(
            adapter_id="pytest_adapter",
            adapter_version="1.0.0",
            tool_name="pytest",
            tool_version="9.2.0",
            exit_code=2,
            duration_seconds=0.02,
            raw_outcome="error",
            tests_total=0,
            tests_executed=0,
            passed_count=0,
            failed_count=0,
            error_count=1,
            skipped_count=0,
            junit_valid=True,
            failure_reason="ImportError",
            cases=[
                {
                    "classname": "tests.test_ai_calc",
                    "name": "collection",
                    "outcome": "error",
                    "message": "ModuleNotFoundError: pkg.wrong",
                }
            ],
        )
        return DraftDiagnosticResult(docker_ready=True, pytest_output=out, stderr="ModuleNotFoundError")

    monkeypatch.setattr(WorkerRunner, "execute_draft_diagnostic", _always_error)

    bad_candidates = [
        "def test_add_ok() -> None:\n    assert True\n",
        (
            "from unittest.mock import patch\n"
            "def test_add_ok() -> None:\n"
            '    with patch("pkg.calc.add", return_value=5):\n'
            "        from pkg.calc import add\n"
            "        assert add(2, 3) == 5\n"
        ),
    ]
    call_idx = {"n": 0}

    class _BadPatchLLM:
        tokens_used = 0
        config = SimpleNamespace(enabled=True, max_tokens_per_run=32000, model="mock-heal")

        def generate_structured(self, **kwargs):
            from asta.ai.prompts import HealedFilePatch, HealPatchPayload

            content = bad_candidates[min(call_idx["n"], len(bad_candidates) - 1)]
            call_idx["n"] += 1
            self.tokens_used += 100
            return SimpleNamespace(
                parsed=HealPatchPayload(
                    suspected_cause="test_import",
                    diagnosis_summary="Cheat",
                    patches=[HealedFilePatch(path="tests/test_ai_calc.py", content=content, change_summary="bad")],
                ),
                usage=SimpleNamespace(total_tokens=100),
            )

    res = SelfHealingEngine(ws).heal_draft_bundle(
        project=project,
        draft_dir=draft_dir,
        max_attempts=2,
        llm_client=_BadPatchLLM(),
        ai_enabled=True,
    )
    assert res.outcome == HealOutcome.GUARDRAIL_REJECTED
    assert res.converged is False
    assert res.bundle_sha256_after == old_bundle
    assert (draft_dir / "tests" / "test_ai_calc.py").read_text(encoding="utf-8") == broken_code
    assert any(a.guardrail_violations for a in res.attempts)


def test_cli_heal_and_draft_auto_heal_parity(tmp_path: Path, monkeypatch) -> None:
    import json
    from types import SimpleNamespace

    from click.testing import CliRunner

    from asta.adapters.pytest_adapter import PytestExecutionOutput
    from asta.cli import cli
    from asta.evaluator import AssertionAnalysisResult
    from asta.worker.runner import DraftDiagnosticResult, WorkerRunner

    broken_code = (
        "from pkg.wrong import add\n\n"
        "def test_add_ok() -> None:\n"
        "    assert add(2, 3) == 5\n"
    )
    fixed_code = (
        "from pkg.calc import add\n\n"
        "def test_add_ok() -> None:\n"
        "    assert add(2, 3) == 5\n"
    )
    ws, project, draft_dir, old_bundle = _make_heal_project_and_draft(
        tmp_path, draft_code=broken_code
    )
    monkeypatch.chdir(ws)

    def _diag(self, *, draft_dir, **kwargs):
        cur = (Path(draft_dir) / "tests" / "test_ai_calc.py").read_text(encoding="utf-8")
        if "pkg.wrong" in cur:
            out = PytestExecutionOutput(
                adapter_id="pytest_adapter",
                adapter_version="1.0.0",
                tool_name="pytest",
                tool_version="9.2.0",
                exit_code=2,
                duration_seconds=0.02,
                raw_outcome="error",
                tests_total=0,
                tests_executed=0,
                passed_count=0,
                failed_count=0,
                error_count=1,
                skipped_count=0,
                junit_valid=True,
                cases=[{"classname": "tests.test_ai_calc", "name": "collect", "outcome": "error", "message": "ImportError"}],
            )
            return DraftDiagnosticResult(docker_ready=True, pytest_output=out, stderr="ModuleNotFoundError: pkg.wrong")
        out = PytestExecutionOutput(
            adapter_id="pytest_adapter",
            adapter_version="1.0.0",
            tool_name="pytest",
            tool_version="9.2.0",
            exit_code=0,
            duration_seconds=0.02,
            raw_outcome="passed",
            tests_total=1,
            tests_executed=1,
            passed_count=1,
            failed_count=0,
            error_count=0,
            skipped_count=0,
            junit_valid=True,
            cases=[{"classname": "tests.test_ai_calc", "name": "test_add_ok", "outcome": "passed"}],
        )
        return DraftDiagnosticResult(
            docker_ready=True,
            pytest_output=out,
            stdout="1 passed",
            assertion_analysis=AssertionAnalysisResult(
                status="verified", needs_review=False, reason="", executed_cases=1, verified_cases=1
            ),
        )

    monkeypatch.setattr(WorkerRunner, "execute_draft_diagnostic", _diag)

    class _MockClient:
        tokens_used = 0
        config = SimpleNamespace(enabled=True, max_tokens_per_run=32000, model="mock")

        def generate_structured(self, **kwargs):
            from asta.ai.prompts import HealedFilePatch, HealPatchPayload

            self.tokens_used += 50
            return SimpleNamespace(
                parsed=HealPatchPayload(
                    suspected_cause="test_import",
                    diagnosis_summary="Fixed import",
                    patches=[HealedFilePatch(path="tests/test_ai_calc.py", content=fixed_code)],
                ),
                usage=SimpleNamespace(total_tokens=50),
            )

    import asta.commands.common as cmd_common

    monkeypatch.setattr(
        cmd_common,
        "maybe_init_llm_client_with_consent",
        lambda *a, **kw: (_MockClient(), True, lambda _p: True),
    )

    runner = CliRunner()
    help_res = runner.invoke(cli, ["heal", "--help"])
    assert help_res.exit_code == 0, help_res.output

    heal_res = runner.invoke(
        cli,
        ["heal", str(project.source_path), "--draft-dir", str(draft_dir), "--max-attempts", "3", "--ai", "--yes", "--json"],
    )
    assert heal_res.exit_code == 0, heal_res.output
    data = json.loads(heal_res.stdout or heal_res.output)["data"]
    assert data["outcome"] == "healed"
    assert data["bundle_sha256_before"] == old_bundle
    assert data["bundle_sha256_after"] != old_bundle

    # Explicit asta heal fails closed with exit code 2 when Docker is unavailable
    monkeypatch.setattr(
        WorkerRunner,
        "execute_draft_diagnostic",
        lambda *a, **kw: DraftDiagnosticResult(docker_ready=False, sandbox_error="Docker daemon unreachable"),
    )
    docker_down = runner.invoke(
        cli,
        ["heal", str(project.source_path), "--draft-dir", str(draft_dir), "--json"],
    )
    assert docker_down.exit_code == 2

    # asta draft --auto-heal keeps generated drafts and reports skipped docker status
    draft_res = runner.invoke(
        cli,
        ["draft", str(project.source_path), "--no-ai", "--auto-heal", "--max-heal-attempts", "2", "--json"],
    )
    assert draft_res.exit_code == 0, draft_res.output
    draft_data = json.loads(draft_res.stdout or draft_res.output)["data"]
    assert "heal" in draft_data
    assert draft_data["heal"]["outcome"] in ("docker_unavailable", "ai_disabled", "already_passing")


def test_shell_and_mcp_heal_parity(tmp_path: Path, monkeypatch) -> None:
    import asyncio

    from asta.mcp_server import create_mcp_server
    from asta.ui.shell import _VALUE_OPTIONS, SLASH_COMMANDS, AstaInteractiveShell

    assert any(cmd == "/heal" for cmd, _, _ in SLASH_COMMANDS)
    assert "heal" in _VALUE_OPTIONS and "--draft-dir" in _VALUE_OPTIONS["heal"]
    assert "--max-heal-attempts" in _VALUE_OPTIONS["draft"]

    ws = tmp_path / "ws"
    ws.mkdir()
    invoked: list[list[str]] = []
    shell = AstaInteractiveShell(workspace_path=ws)
    monkeypatch.setattr(shell, "_invoke_cli", lambda argv: invoked.append(argv) or 0)
    assert shell.process_input("/heal --max-attempts 2 --json") is True
    assert invoked[-1] == ["heal", "--max-attempts", "2", "--json"]

    server = create_mcp_server(workspace_path=ws)
    tool_names = {t.name for t in asyncio.run(server.list_tools())}
    assert "asta_heal" in tool_names
    draft_tool = next(t for t in asyncio.run(server.list_tools()) if t.name == "asta_draft")
    props = (draft_tool.parameters or {}).get("properties", {}) if hasattr(draft_tool, "parameters") else {}
    if props:
        assert "auto_heal" in props

    # Live call check on asta_heal for missing manifest -> structured error
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "pyproject.toml").write_text('[project]\nname="r"\nversion="0.1.0"\n', encoding="utf-8")
    asyncio.run(server.call_tool("asta_project_add", {"path_or_url": str(repo), "confirm_ownership": True}))
    heal_call = asyncio.run(server.call_tool("asta_heal", {"path_or_url": str(repo), "no_ai": True}))
    assert heal_call.is_error is False
    assert heal_call.structured_content is not None
    assert heal_call.structured_content["error_code"] == "draft_not_found"


def test_self_healing_engine_edge_cases_budgets_trial_ast_and_app_bug_after_import_fix(
    tmp_path: Path, monkeypatch
) -> None:
    from types import SimpleNamespace

    from asta.adapters.pytest_adapter import PytestExecutionOutput
    from asta.ai.healer import HealOutcome, SelfHealingEngine
    from asta.ai.provider import TokenBudgetExceededError
    from asta.evaluator import AssertionAnalysisResult
    from asta.worker.runner import DraftDiagnosticResult, WorkerRunner

    # 1) Trial run returns assertion_free from analyze_executed_pytest_assertions -> rejected
    broken_syntax = "from pkg.calc import add\ndef test_s() -> None\n    assert add(1, 2) == 3\n"
    ws1, p1, d1, b1 = _make_heal_project_and_draft(tmp_path / "c1", draft_code=broken_syntax)

    def _syntax_then_assertion_free(self, *, draft_dir, **kwargs):
        cur = (Path(draft_dir) / "tests" / "test_ai_calc.py").read_text(encoding="utf-8")
        if "->" in cur and ") -> None\n" in cur:
            return DraftDiagnosticResult(
                docker_ready=True,
                pytest_output=PytestExecutionOutput(
                    adapter_id="pytest_adapter",
                    adapter_version="1.0.0",
                    tool_name="pytest",
                    tool_version="9.2.0",
                    exit_code=2,
                    duration_seconds=0.01,
                    raw_outcome="error",
                    tests_total=0,
                    tests_executed=0,
                    passed_count=0,
                    failed_count=0,
                    error_count=1,
                    skipped_count=0,
                    junit_valid=False,
                ),
                stderr="SyntaxError: expected ':'",
            )
        return DraftDiagnosticResult(
            docker_ready=True,
            pytest_output=PytestExecutionOutput(
                adapter_id="pytest_adapter",
                adapter_version="1.0.0",
                tool_name="pytest",
                tool_version="9.2.0",
                exit_code=0,
                duration_seconds=0.01,
                raw_outcome="passed",
                tests_total=1,
                tests_executed=1,
                passed_count=1,
                failed_count=0,
                error_count=0,
                skipped_count=0,
                junit_valid=True,
                cases=[{"classname": "tests.test_ai_calc", "name": "test_s", "outcome": "passed"}],
            ),
            assertion_analysis=AssertionAnalysisResult(
                status="assertion_free",
                needs_review=True,
                reason="Executed pytest tests contain no meaningful assertions: test_s",
                executed_cases=1,
                verified_cases=0,
                assertion_free_cases=("test_s",),
            ),
        )

    monkeypatch.setattr(WorkerRunner, "execute_draft_diagnostic", _syntax_then_assertion_free)

    class _TrialLLM:
        tokens_used = 0
        config = SimpleNamespace(enabled=True, max_tokens_per_run=32000, model="mock")

        def generate_structured(self, **kwargs):
            from asta.ai.prompts import HealedFilePatch, HealPatchPayload

            return SimpleNamespace(
                parsed=HealPatchPayload(
                    suspected_cause="test_syntax",
                    diagnosis_summary="Fixed colon",
                    patches=[
                        HealedFilePatch(
                            path="tests/test_ai_calc.py",
                            content="from pkg.calc import add\ndef test_s() -> None:\n    assert add(1, 2) == 3\n",
                        )
                    ],
                )
            )

    r_free = SelfHealingEngine(ws1).heal_draft_bundle(
        project=p1, draft_dir=d1, max_attempts=1, llm_client=_TrialLLM(), ai_enabled=True
    )
    assert r_free.outcome == HealOutcome.GUARDRAIL_REJECTED
    assert r_free.bundle_sha256_after == b1

    # 2) Valid import fix uncovers APP_BUG -> commits wiring fix cleanly and halts
    broken_imp = "from pkg.wrong import add\n\ndef test_bug() -> None:\n    assert add(2, 2) == 5\n"
    ws2, p2, d2, b2 = _make_heal_project_and_draft(tmp_path / "c2", draft_code=broken_imp)

    def _imp_then_app_bug(self, *, draft_dir, **kwargs):
        cur = (Path(draft_dir) / "tests" / "test_ai_calc.py").read_text(encoding="utf-8")
        if "pkg.wrong" in cur:
            return DraftDiagnosticResult(
                docker_ready=True,
                pytest_output=PytestExecutionOutput(
                    adapter_id="pytest_adapter",
                    adapter_version="1.0.0",
                    tool_name="pytest",
                    tool_version="9.2.0",
                    exit_code=2,
                    duration_seconds=0.01,
                    raw_outcome="error",
                    tests_total=0,
                    tests_executed=0,
                    passed_count=0,
                    failed_count=0,
                    error_count=1,
                    skipped_count=0,
                    junit_valid=False,
                ),
                stderr="ModuleNotFoundError: pkg.wrong",
            )
        return DraftDiagnosticResult(
            docker_ready=True,
            pytest_output=PytestExecutionOutput(
                adapter_id="pytest_adapter",
                adapter_version="1.0.0",
                tool_name="pytest",
                tool_version="9.2.0",
                exit_code=1,
                duration_seconds=0.01,
                raw_outcome="failed",
                tests_total=1,
                tests_executed=1,
                passed_count=0,
                failed_count=1,
                error_count=0,
                skipped_count=0,
                junit_valid=True,
                cases=[
                    {
                        "classname": "tests.test_ai_calc",
                        "name": "test_bug",
                        "outcome": "failed",
                        "message": "AssertionError: assert 4 == 5",
                    }
                ],
            ),
        )

    monkeypatch.setattr(WorkerRunner, "execute_draft_diagnostic", _imp_then_app_bug)

    class _ImportFixLLM:
        tokens_used = 0
        config = SimpleNamespace(enabled=True, max_tokens_per_run=32000, model="mock")

        def generate_structured(self, **kwargs):
            from asta.ai.prompts import HealedFilePatch, HealPatchPayload

            return SimpleNamespace(
                parsed=HealPatchPayload(
                    suspected_cause="test_import",
                    diagnosis_summary="Fixed import",
                    patches=[
                        HealedFilePatch(
                            path="tests/test_ai_calc.py",
                            content="from pkg.calc import add\n\ndef test_bug() -> None:\n    assert add(2, 2) == 5\n",
                        )
                    ],
                )
            )

    r_bug = SelfHealingEngine(ws2).heal_draft_bundle(
        project=p2, draft_dir=d2, max_attempts=3, llm_client=_ImportFixLLM(), ai_enabled=True
    )
    assert r_bug.outcome == HealOutcome.HALTED_APP_BUG
    assert r_bug.attempts_used == 1
    assert r_bug.bundle_sha256_after == b2
    # Explicit keep_partial=True writes the validated import fix while keeping assertion intact
    r_bug_keep = SelfHealingEngine(ws2).heal_draft_bundle(
        project=p2,
        draft_dir=d2,
        max_attempts=3,
        keep_partial=True,
        llm_client=_ImportFixLLM(),
        ai_enabled=True,
    )
    assert r_bug_keep.outcome == HealOutcome.HALTED_APP_BUG
    assert r_bug_keep.bundle_sha256_after != b2
    assert "assert add(2, 2) == 5" in (d2 / "tests" / "test_ai_calc.py").read_text(encoding="utf-8")

    # 3) Token budget exhaustion
    class _BudgetLLM:
        tokens_used = 0
        config = SimpleNamespace(enabled=True, max_tokens_per_run=10, model="mock")

        def generate_structured(self, **kwargs):
            raise TokenBudgetExceededError("Run token budget exceeded")

    ws3, p3, d3, b3 = _make_heal_project_and_draft(tmp_path / "c3", draft_code=broken_imp)
    r_budget = SelfHealingEngine(ws3).heal_draft_bundle(
        project=p3, draft_dir=d3, max_attempts=3, llm_client=_BudgetLLM(), ai_enabled=True
    )
    assert r_budget.outcome == HealOutcome.BUDGET_EXHAUSTED
    assert r_budget.bundle_sha256_after == b3


def test_m3a_audit_regression_fixes(tmp_path: Path, monkeypatch) -> None:
    """Verify M3a fixes: local-scope SUT mock bypass, compound tautologies, overlapping output_dir, subproject PYTHONPATH."""
    from unittest.mock import MagicMock

    from asta.ai.healer import HealOutcome, SelfHealingEngine
    from asta.evaluator import extract_sut_module_names, validate_heal_patch_ast
    from asta.models import Project
    from asta.worker.docker_sandbox import DockerSandbox
    from asta.worker.runner import WorkerRunner
    from asta.worker.sandbox import ExecutionResult

    src_root = tmp_path / "sut_src"
    (src_root / "pkg").mkdir(parents=True)
    (src_root / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (src_root / "pkg" / "calc.py").write_text("def add(a, b): return a + b\n", encoding="utf-8")
    sut_mods = extract_sut_module_names(src_root)

    baseline = "from pkg.wrong import add\n\ndef test_calc() -> None:\n    assert add(2, 3) == 5\n"

    # 1) Local-scope import inside test function must NOT bypass sut_mock_introduced
    local_mock_patch = (
        "def test_calc() -> None:\n"
        "    from unittest.mock import patch\n"
        "    from pkg import calc\n"
        "    with patch.object(calc, 'add', return_value=5):\n"
        "        assert calc.add(2, 3) == 5\n"
    )
    local_mock_res = validate_heal_patch_ast(
        rel_path="tests/test_calc.py",
        baseline_content=baseline,
        patched_content=local_mock_patch,
        sut_modules=sut_mods,
    )
    assert local_mock_res.passed is False
    assert any(v.code == "sut_mock_introduced" for v in local_mock_res.violations)

    # 2) Compound constant tautologies (e.g. True and True, 1 + 1 == 2) & Ellipsis stubs rejected
    boolop_taut = "def test_calc() -> None:\n    assert True and True\n"
    assert any(
        v.code == "tautological_assertion"
        for v in validate_heal_patch_ast(
            rel_path="tests/test_calc.py",
            baseline_content=baseline,
            patched_content=boolop_taut,
            sut_modules=sut_mods,
        ).violations
    )
    ellipsis_stub = "def test_calc() -> None:\n    ...\n"
    assert any(
        v.code == "stub_test_function"
        for v in validate_heal_patch_ast(
            rel_path="tests/test_calc.py",
            baseline_content=baseline,
            patched_content=ellipsis_stub,
            sut_modules=sut_mods,
        ).violations
    )

    # 3) Overlapping output_dir (parent or child of draft_dir) must raise ValueError cleanly without deleting draft_dir
    ws, project, draft_dir, bundle_sha = _make_heal_project_and_draft(
        tmp_path / "overlap", draft_code=baseline
    )
    with pytest.raises(ValueError):
        SelfHealingEngine(ws).heal_draft_bundle(
            project=project,
            draft_dir=draft_dir,
            output_dir=draft_dir.parent,
        )
    with pytest.raises(ValueError):
        SelfHealingEngine(ws).heal_draft_bundle(
            project=project,
            draft_dir=draft_dir,
            output_dir=draft_dir / "nested",
        )
    # Original draft dir remains untouched
    assert load_and_verify_draft_dir(draft_dir).bundle_sha256 == bundle_sha


    # When output_dir is separate and baseline healing halts/skips (e.g. Docker missing), draft_dir stays original
    nonexistent_out = tmp_path / "overlap" / "never_created"
    monkeypatch.setattr(
        WorkerRunner, "_check_docker_worker_ready", lambda self, *a, **kw: (False, "no docker", {})
    )
    res_no_docker = SelfHealingEngine(ws).heal_draft_bundle(
        project=project,
        draft_dir=draft_dir,
        output_dir=nonexistent_out,
    )
    assert res_no_docker.outcome == HealOutcome.DOCKER_UNAVAILABLE
    assert res_no_docker.draft_dir == str(draft_dir.resolve())
    assert not nonexistent_out.exists()

    # 4) Subproject Python root (e.g. backend/requirements.txt) sets package_dir & PYTHONPATH in execute_draft_diagnostic
    sub_ws = tmp_path / "sub_ws"
    sub_ws.mkdir()
    sub_proj = tmp_path / "monorepo"
    (sub_proj / "backend").mkdir(parents=True)
    (sub_proj / "backend" / "requirements.txt").write_text("pytest==8.0.0\n", encoding="utf-8")
    (sub_proj / "backend" / "app.py").write_text("def val(): return 7\n", encoding="utf-8")
    sub_draft = tmp_path / "sub_draft"
    (sub_draft / "tests").mkdir(parents=True)
    raw = "from app import val\n\ndef test_val() -> None:\n    assert val() == 7\n"
    (sub_draft / "tests" / "test_sub.py").write_text(raw, encoding="utf-8")
    all_h, b_sha = compute_draft_dir_hashes(sub_draft)
    m_obj = DraftManifest(
        bundle_sha256=b_sha,
        all_file_hashes=all_h,
        files=[
            DraftFileEntry(
                path="tests/test_sub.py",
                sha256=all_h["tests/test_sub.py"],
                size_bytes=len(raw.encode("utf-8")),
                stack="python",
                assertion_count=1,
            )
        ],
    )
    (sub_draft / DRAFT_MANIFEST_FILENAME).write_text(m_obj.model_dump_json(), encoding="utf-8")

    seen_pkg_dirs: list[str] = []
    seen_pypaths: list[str] = []

    class _SubSandbox(DockerSandbox):
        def __init__(self, *, run_id: str, cancel_check=None, image: str = DockerSandbox.DEFAULT_IMAGE):
            super().__init__(docker_client=MagicMock(), artifact_dir=tmp_path / "art2", labels={"asta.run_id": run_id})
            self._scratch = tmp_path / "scratch2" / run_id

        @property
        def is_available(self) -> bool:
            return True

        def prepare(self, req) -> None:
            self._scratch.mkdir(parents=True, exist_ok=True)
            seen_pypaths.append(req.env.get("PYTHONPATH", ""))

        def execute(self, req):
            (self._scratch / "junit.xml").write_bytes(
                b'<testsuite tests="1" failures="0" errors="0"><testcase classname="tests.test_sub" name="test_val"/></testsuite>'
            )
            return ExecutionResult(exit_code=0, stdout="1 passed", stderr="", timed_out=False, killed=False, duration_seconds=0.01, resource_usage={}, artifacts=["junit.xml"])

        def read_output_file(self, rel: str, max_bytes: int = 1024 * 1024):
            p = self._scratch / rel
            return p.read_bytes() if p.exists() else None

        def cleanup(self) -> None:
            pass

    sub_project = Project.create(str(sub_proj), sub_ws, scope_types=["unit"])
    monkeypatch.setattr(WorkerRunner, "_check_docker_worker_ready", lambda self, *a, **kw: (True, "ok", {}))
    sub_runner = WorkerRunner(sub_ws, sandbox_factory=_SubSandbox)
    monkeypatch.setattr(
        sub_runner,
        "_prepare_environments",
        lambda _p, checks, _s, *a, **kw: seen_pkg_dirs.append(
            str((checks[0].execution_spec or {}).get("package_dir"))
        ) or {},
    )
    diag_sub = sub_runner.execute_draft_diagnostic(
        project=sub_project,
        draft_dir=sub_draft,
        draft_file_paths=["tests/test_sub.py"],
    )
    assert diag_sub.docker_ready is True
    assert seen_pkg_dirs == ["backend"]
    assert "/workspace/source/backend" in seen_pypaths[0].split(":")

    # 5) execute_draft_diagnostic passes extra_allowed_env_keys so DockerSandbox preserves PYTHONPATH & COVERAGE_FILE
    captured_env_keys: list[set[str] | None] = []
    built_container_envs: list[dict[str, str]] = []

    class _RealEnvSandbox(DockerSandbox):
        def __init__(
            self,
            *,
            run_id: str,
            cancel_check=None,
            image: str = DockerSandbox.DEFAULT_IMAGE,
            extra_allowed_env_keys=None,
            **_kwargs,
        ):
            captured_env_keys.append(set(extra_allowed_env_keys) if extra_allowed_env_keys else None)
            super().__init__(
                docker_client=MagicMock(),
                artifact_dir=tmp_path / "art3",
                labels={"asta.run_id": run_id},
                extra_allowed_env_keys=extra_allowed_env_keys,
            )
            self._scratch = tmp_path / "scratch3" / run_id

        @property
        def is_available(self) -> bool:
            return True

        def prepare(self, req) -> None:
            self._scratch.mkdir(parents=True, exist_ok=True)
            built_container_envs.append(self._build_allowlisted_env(req.env))

        def execute(self, req):
            (self._scratch / "junit.xml").write_bytes(
                b'<testsuite tests="1" failures="0" errors="0"><testcase classname="tests.test_sub" name="test_val"/></testsuite>'
            )
            return ExecutionResult(
                exit_code=0, stdout="1 passed", stderr="", timed_out=False, killed=False,
                duration_seconds=0.01, resource_usage={}, artifacts=["junit.xml"],
            )

        def read_output_file(self, rel: str, max_bytes: int = 1024 * 1024):
            p = self._scratch / rel
            return p.read_bytes() if p.exists() else None

        def cleanup(self) -> None:
            pass

    real_env_runner = WorkerRunner(sub_ws, sandbox_factory=_RealEnvSandbox)
    monkeypatch.setattr(real_env_runner, "_prepare_environments", lambda *a, **kw: {})
    real_env_runner.execute_draft_diagnostic(
        project=sub_project,
        draft_dir=sub_draft,
        draft_file_paths=["tests/test_sub.py"],
    )
    assert captured_env_keys and {"PYTHONPATH", "COVERAGE_FILE"} <= (captured_env_keys[0] or set())
    assert "PYTHONPATH" in built_container_envs[0]
    assert "COVERAGE_FILE" in built_container_envs[0]

    # 6) src/ layout SUT module extraction & build_heal_error_prompts keeps traceback ahead of large files
    from asta.ai.prompts import build_heal_error_prompts

    src_layout = tmp_path / "src_layout"
    (src_layout / "src" / "mylib").mkdir(parents=True)
    (src_layout / "src" / "mylib" / "__init__.py").write_text("", encoding="utf-8")
    (src_layout / "src" / "mylib" / "core.py").write_text("def run(): return 1\n", encoding="utf-8")
    assert "mylib.core" in extract_sut_module_names(src_layout)

    huge_files = {f"tests/test_{i}.py": ("x = 1\n" * 1200) for i in range(4)}
    spec = build_heal_error_prompts(
        failing_files=huge_files,
        stderr="UNIQUE_TRACEBACK_MARKER_999",
        stdout="ok",
        junit_errors=[],
    )
    assert "UNIQUE_TRACEBACK_MARKER_999" in spec.untrusted_context


def test_wave3_ast_guardrails_sandbox_manifest_generator_and_recommendations(
    tmp_path: Path,
) -> None:
    """Wave 3.3/3.4: AST bypasses, /workspace/drafts/sub, empty bundle_sha256, FR-GEN-003, rec preservation."""
    from unittest.mock import MagicMock

    from asta.ai.generator import validate_generated_draft
    from asta.draft_manifest import (
        DRAFT_MANIFEST_FILENAME,
        DraftManifest,
        load_and_verify_draft_dir,
        sha256_bytes,
    )
    from asta.evaluator import validate_heal_patch_ast
    from asta.recommendation import Recommendation, RecommendationManager
    from asta.worker.docker_sandbox import DockerSandbox
    from asta.worker.sandbox import MountSpec

    sut = frozenset({"calc", "pkg.calc"})
    baseline = "from calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n"

    # skip/xfail added, assert expr or True, self-compare, try/except AssertionError, helper patch, setattr
    bad_cases = [
        "import pytest\nfrom calc import add\n\ndef test_add():\n    pytest.skip('no')\n    assert add(1, 2) == 3\n",
        "import pytest\nfrom calc import add\n\n@pytest.mark.xfail\ndef test_add():\n    assert add(1, 2) == 3\n",
        "from calc import add\n\ndef test_add():\n    assert add(1, 2) == 3 or True\n",
        "from calc import add\n\ndef test_add():\n    assert add(1, 2) == add(1, 2)\n",
        "from calc import add\n\ndef test_add():\n    try:\n        assert add(1, 2) == 3\n    except AssertionError:\n        pass\n",
        "from unittest.mock import patch\nfrom calc import add\n\ndef _helper():\n    return patch('calc.add')\n\ndef test_add():\n    _helper()\n    assert add(1, 2) == 3\n",
        "import calc\n\ndef test_add():\n    calc.add = lambda a, b: 3\n    assert calc.add(1, 2) == 3\n",
    ]
    for code in bad_cases:
        rep = validate_heal_patch_ast(
            rel_path="tests/test_a.py",
            baseline_content=baseline,
            patched_content=code,
            sut_modules=sut,
        )
        assert rep.passed is False, f"Expected guardrail rejection for:\n{code}"

    # app.skip_onboarding() must NOT be misclassified as a pytest skip stub
    legit_skip_name = "def test_onboarding(app):\n    res = app.skip_onboarding()\n    assert res.status == 'ok'\n"
    ok_rep = validate_heal_patch_ast(
        rel_path="tests/test_b.py",
        baseline_content=legit_skip_name,
        patched_content=legit_skip_name,
        sut_modules=sut,
    )
    assert ok_rep.passed is True

    # docker_sandbox rejects read_only=False on /workspace/drafts/<subpath>
    d = tmp_path / "drafts"
    d.mkdir()
    sb = DockerSandbox(docker_client=MagicMock(), artifact_dir=tmp_path / "art")
    with pytest.raises(ValueError, match="read-only"):
        sb._validate_mounts([MountSpec(source=str(d), target="/workspace/drafts/sub", read_only=False)])

    # draft_manifest rejects empty bundle_sha256 when files is non-empty
    test_x_bytes = b"def test_x():\n    assert 1 + 1 == 2\n"
    (d / "test_x.py").write_bytes(test_x_bytes)
    (d / DRAFT_MANIFEST_FILENAME).write_text(
        DraftManifest(
            project_id="p1",
            plan_hash="abc",
            bundle_sha256="",
            files=[
                {
                    "path": "test_x.py",
                    "sha256": sha256_bytes(test_x_bytes),
                    "size_bytes": len(test_x_bytes),
                    "stack": "python",
                    "test_type": "unit",
                }
            ],
        ).model_dump_json(),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="missing required bundle_sha256"):
        load_and_verify_draft_dir(d)

    # generator FR-GEN-003: assert True, JS // don't comment, empty 2nd test(), port pinning
    ok_t, _, _ = validate_generated_draft(
        "tests/test_t.py", "def test_t():\n    assert True\n", stack="python", is_ai_generated=True
    )
    assert ok_t is False
    ok_js, _, js_errs = validate_generated_draft(
        "tests/e2e/test_ok.spec.ts",
        "// don't break balance\nimport { test, expect } from '@playwright/test';\n"
        "test('a', async () => { expect(1 + 1).toBe(2); });\n",
        stack="playwright",
        is_ai_generated=True,
    )
    assert ok_js is True, js_errs
    ok_js2, _, _ = validate_generated_draft(
        "tests/e2e/test_empty2.spec.ts",
        "import { test, expect } from '@playwright/test';\n"
        "test('a', async () => { expect(1 + 1).toBe(2); });\n"
        "test('b', async () => {});\n",
        stack="playwright",
        is_ai_generated=True,
    )
    assert ok_js2 is False
    ok_port, _, _ = validate_generated_draft(
        "tests/e2e/test_port.spec.ts",
        "import { test, expect } from '@playwright/test';\n"
        "test('a', async ({ page }) => { await page.goto('http://localhost:9999'); expect(1 + 1).toBe(2); });\n",
        stack="playwright",
        allowed_targets=["http://localhost:3000"],
        is_ai_generated=True,
    )
    assert ok_port is False

    # upsert_pending_recommendations preserves prior declined decision
    from dataclasses import replace

    from asta.capability import CapabilityRegistry

    rm = RecommendationManager(CapabilityRegistry())
    rec = Recommendation(
        recommendation_id="rec_fixed",
        type="additional_check",
        capability_id="pytest_integration",
        title="Int",
        description="Desc",
        rationale="Because",
        risk_level="low",
        estimated_effort="low",
        status="pending",
        project_id="p1",
    )
    rm.upsert_pending_recommendations([rec])
    rm.review_recommendation("rec_fixed", "declined", reviewer="cli-user")
    rm.upsert_pending_recommendations([replace(rec, status="pending")])
    assert rm.recommendations["rec_fixed"].status == "declined"

