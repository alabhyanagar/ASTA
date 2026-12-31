"""M5b step 2: mutmut adapter, sandbox-copy worker, plan spec, preflight."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

from asta.adapters.manifest import AdapterRegistry, validate_command_args
from asta.adapters.mutation_adapter import MUTATION_WORKER_ARGV
from asta.adapters.mutmut_adapter import (
    MutmutAdapter,
    parse_meta_file,
    parse_results_text,
    select_mutants,
    status_for_exit_code,
)
from asta.evaluator import AttemptStatus, DeterministicEvaluator
from asta.mutation.models import MutationConfig, MutationResult
from asta.worker.mutation_worker import (
    run_mutmut,
    scrub_env,
    write_mutmut_config,
)

META = {
    "exit_code_by_key": {
        "calc.x_add__mutmut_1": 1,
        "calc.x_add__mutmut_2": 0,
        "calc.x_add__mutmut_3": 36,
        "calc.x_add__mutmut_4": 33,
        "calc.x_add__mutmut_5": 35,
        "calc.x_add__mutmut_6": 37,
        "calc.x_add__mutmut_7": None,
        "calc.x_add__mutmut_8": 99,
    },
    "source_span_by_key": {
        f"calc.x_add__mutmut_{i}": [2, 11, 2, 16] for i in range(1, 9)
    },
    "durations_by_key": {"calc.x_add__mutmut_1": 0.05},
    "type_check_error_by_key": {"calc.x_add__mutmut_6": "incompatible types"},
}


def test_status_mapping_all_normalized_states() -> None:
    assert status_for_exit_code(1)[0] == "killed"
    assert status_for_exit_code(0)[0] == "survived"
    assert status_for_exit_code(36)[0] == "timeout"
    assert status_for_exit_code(33)[0] == "no_coverage"
    assert status_for_exit_code(35)[0] == "error"
    # Type-check catches are not counted as killed by tests.
    status, reason = status_for_exit_code(37)
    assert status == "error" and "type check" in reason
    assert status_for_exit_code(None)[0] == "error"
    assert status_for_exit_code(12345)[0] == "error"


def test_parse_meta_and_results_text() -> None:
    diffs = {"calc.x_add__mutmut_2": "--- a\n+++ b\n-    return a + b\n+    return a - b"}
    records = parse_meta_file(META, file="src/calc.py", diffs=diffs)
    by_status = {}
    for record in records:
        by_status.setdefault(record.status, []).append(record.id)
    assert by_status["killed"] == ["calc.x_add__mutmut_1"]
    assert by_status["survived"] == ["calc.x_add__mutmut_2"]
    assert by_status["timeout"] == ["calc.x_add__mutmut_3"]
    assert by_status["no_coverage"] == ["calc.x_add__mutmut_4"]
    assert len(by_status["error"]) == 4
    survivor = next(r for r in records if r.status == "survived")
    assert survivor.original == "return a + b"
    assert survivor.mutated == "return a - b"
    assert survivor.line == 2
    assert survivor.killing_test_node is None
    parsed = parse_results_text(
        "    calc.x_add__mutmut_1: killed\n"
        "    calc.x_add__mutmut_2: survived\n"
        "    calc.x_add__mutmut_3: no tests\n"
    )
    assert parsed == {
        "calc.x_add__mutmut_1": "killed",
        "calc.x_add__mutmut_2": "survived",
        "calc.x_add__mutmut_3": "no_coverage",
    }
    with pytest.raises(ValueError, match="exit_code_by_key"):
        parse_meta_file({}, file="src/calc.py")


def test_cap_selection_deterministic() -> None:
    names = [f"m.x__mutmut_{i}" for i in (5, 3, 1, 4, 2)]
    selected, capped = select_mutants(names, 3)
    assert selected == ["m.x__mutmut_1", "m.x__mutmut_2", "m.x__mutmut_3"]
    assert capped is True
    selected, capped = select_mutants(names, 200)
    assert len(selected) == 5 and capped is False


def test_manifest_registered_and_argv_allowlisted() -> None:
    registry = AdapterRegistry()
    manifest = registry.get("mutmut_adapter")
    assert manifest is not None
    assert manifest.tool_version == "3.10.0"
    assert validate_command_args(manifest, list(MUTATION_WORKER_ARGV)) == (
        MUTATION_WORKER_ARGV
    )
    assert MutmutAdapter().build_command() == MUTATION_WORKER_ARGV


def _result_bytes(**kwargs) -> bytes:
    result = MutationResult(tool="mutmut", tool_version="3.10.0", **kwargs)
    return result.model_dump_json().encode()


def test_adapter_parse_measured_not_measured_malformed() -> None:
    adapter = MutmutAdapter()
    from asta.mutation.models import MutantRecord

    mutants = [
        MutantRecord(id="a__mutmut_1", tool="mutmut", file="src/a.py",
                     status="killed"),
        MutantRecord(id="a__mutmut_2", tool="mutmut", file="src/a.py",
                     status="survived"),
    ]
    out = adapter.parse_output(
        exit_code=0, duration_seconds=1.0,
        mutation_json_bytes=_result_bytes(mutants=mutants),
    )
    assert out.raw_outcome == "mutation_measured"
    assert out.mutation["mutation_score"] == 0.5
    assert out.junit_valid is False  # never faked
    evaluation = DeterministicEvaluator().evaluate_attempt(
        adapter_output=out, expectation_source="defined_universal_check"
    )
    assert evaluation.status == AttemptStatus.PASSED
    assert "50.0%" in evaluation.reason

    out = adapter.parse_output(
        exit_code=0, duration_seconds=1.0, mutation_json_bytes=_result_bytes()
    )
    assert out.raw_outcome == "mutation_not_measured"
    evaluation = DeterministicEvaluator().evaluate_attempt(
        adapter_output=out, expectation_source="defined_universal_check"
    )
    assert evaluation.status == AttemptStatus.INCONCLUSIVE

    for bad in (None, b"not json", b'{"mutation_score": 0.9}'):
        out = adapter.parse_output(
            exit_code=0, duration_seconds=1.0, mutation_json_bytes=bad
        )
        assert out.raw_outcome == "malformed_output"
        assert out.mutation is None

    out = adapter.parse_output(
        exit_code=-1, duration_seconds=600.0,
        mutation_json_bytes=_result_bytes(mutants=mutants), timed_out=True,
    )
    assert out.raw_outcome == "timed_out"
    assert out.mutation is None  # partial score never trusted


def _fixture_project(root: Path) -> Path:
    (root / "src").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "src" / "calc.py").write_text(
        "def add(a, b):\n    return a + b\n", encoding="utf-8"
    )
    (root / "tests" / "test_calc.py").write_text(
        "def test_add():\n    assert True\n", encoding="utf-8"
    )
    (root / "pyproject.toml").write_text(
        '[project]\nname="fixture"\nversion="0.1.0"\n\n'
        "[tool.mutmut]\n"
        'source_paths=["."]\n'
        'only_mutate=["**/*.py"]\n',
        encoding="utf-8",
    )
    return root


def _tree_hash(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def test_worker_config_overrides_project_mutmut_config(tmp_path: Path) -> None:
    work = _fixture_project(tmp_path / "work")
    write_mutmut_config(
        work, target_paths=["src/calc.py"], test_paths=["tests"],
        per_mutant_timeout_seconds=60,
    )
    assert "[tool.mutmut]" not in (work / "pyproject.toml").read_text()
    setup_cfg = (work / "setup.cfg").read_text()
    assert "only_mutate=\n    src/calc.py" in setup_cfg
    assert "source_paths=\n    src" in setup_cfg
    assert "tests" in setup_cfg


def test_worker_fake_runner_cap_and_source_unchanged(tmp_path: Path) -> None:
    source = _fixture_project(tmp_path / "source")
    before = _tree_hash(source)
    outputs = tmp_path / "outputs"
    calls: list[list[str]] = []

    def fake_generate(work: Path) -> int:
        meta_dir = work / "mutants" / "src"
        meta_dir.mkdir(parents=True)
        meta = {
            "exit_code_by_key": {
                f"calc.x_add__mutmut_{i}": None for i in range(1, 6)
            },
            "source_span_by_key": {
                f"calc.x_add__mutmut_{i}": [2, 11, 2, 16] for i in range(1, 6)
            },
        }
        (meta_dir / "calc.py.meta").write_text(json.dumps(meta))
        return 0

    def fake_runner(argv, *, cwd, timeout, env):
        calls.append(list(argv))
        assert "/workspace/source" not in env.get("PYTHONPATH", "")
        if "run" in argv:
            selected = [a for a in argv if "__mutmut_" in a]
            assert len(selected) == 2  # cap enforced before run
            meta_path = cwd / "mutants" / "src" / "calc.py.meta"
            meta = json.loads(meta_path.read_text())
            meta["exit_code_by_key"][selected[0]] = 1
            meta["exit_code_by_key"][selected[1]] = 0
            meta_path.write_text(json.dumps(meta))
            return subprocess.CompletedProcess(argv, 0, "done", "")
        if "show" in argv:
            return subprocess.CompletedProcess(
                argv, 0,
                "# x: survived\n--- src/calc.py\n+++ src/calc.py\n"
                "-    return a + b\n+    return a - b\n",
                "",
            )
        raise AssertionError(argv)

    result = run_mutmut(
        source=source, outputs=outputs,
        config=MutationConfig(
            target_paths=["src/calc.py"], max_mutants=2, timeout_seconds=120
        ),
        target_paths=["src/calc.py"], test_paths=["tests"],
        runner=fake_runner, generate=fake_generate,
    )
    assert result.total_generated == 5
    assert result.selected_count == 2
    assert result.capped is True
    assert result.cap_enforced_before_run is True
    assert result.measured is True
    assert result.mutation_score == 0.5
    assert result.survivors[0].diff
    assert _tree_hash(source) == before
    assert not (outputs / "mutation_work").exists()


def test_worker_timeout_is_structured_error(tmp_path: Path) -> None:
    source = _fixture_project(tmp_path / "source")

    def fake_generate(work: Path) -> int:
        meta_dir = work / "mutants" / "src"
        meta_dir.mkdir(parents=True)
        (meta_dir / "calc.py.meta").write_text(json.dumps({
            "exit_code_by_key": {"calc.x_add__mutmut_1": None},
            "source_span_by_key": {"calc.x_add__mutmut_1": [2, 11, 2, 16]},
        }))
        return 0

    def slow_runner(argv, *, cwd, timeout, env):
        raise subprocess.TimeoutExpired(argv, timeout)

    result = run_mutmut(
        source=source, outputs=tmp_path / "outputs",
        config=MutationConfig(target_paths=["src/calc.py"], timeout_seconds=60),
        target_paths=["src/calc.py"], test_paths=["tests"],
        runner=slow_runner, generate=fake_generate,
    )
    assert result.measured is False
    assert result.mutation_score is None
    assert "exceeded" in result.error


def test_scrub_env_removes_source_mount() -> None:
    env = scrub_env({"PYTHONPATH": "/workspace/source:/opt/asta", "X": "1"})
    assert env["PYTHONPATH"] == "/opt/asta"
    assert env["X"] == "1"


@pytest.mark.skipif(
    importlib.util.find_spec("mutmut") is None,
    reason="mutmut not installed on host (sandbox-only tool); fixture verified "
           "separately in an isolated venv",
)
def test_real_mutmut_fixture(tmp_path: Path) -> None:
    source = _fixture_project(tmp_path / "source")
    (source / "tests" / "test_calc.py").write_text(
        "import sys\nfrom pathlib import Path\n"
        "sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))\n"
        "from calc import add\n\n"
        "def test_add():\n    assert add(2, 3) == 5\n",
        encoding="utf-8",
    )
    before = _tree_hash(source)
    result = run_mutmut(
        source=source, outputs=tmp_path / "outputs",
        config=MutationConfig(target_paths=["src/calc.py"], timeout_seconds=300),
        target_paths=["src/calc.py"], test_paths=["tests"],
    )
    assert result.measured is True
    assert result.counts["killed"] >= 1
    assert _tree_hash(source) == before


def test_plan_spec_and_preflight_binding(tmp_path: Path) -> None:
    from asta.capability import CapabilityRegistry
    from asta.models import (
        Project,
        ProjectConfig,
        ProjectCredentials,
        ProjectDependencies,
        ProjectProfile,
        ProjectScope,
        ProjectType,
    )
    from asta.planner import DeterministicPlanner
    from asta.recommendation import ApprovalBinding
    from asta.worker.preflight import (
        PreflightError,
        validate_approval_and_execution_bindings,
    )

    (tmp_path / "backend").mkdir()
    (tmp_path / "backend" / "app.py").write_text(
        "def add(a, b):\n    return a + b\n", encoding="utf-8"
    )
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_app.py").write_text(
        "def test_add():\n    assert True\n", encoding="utf-8"
    )
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname="demo"\nversion="0.1.0"\n', encoding="utf-8"
    )
    project = Project(
        id="demo", name="demo", source_path=str(tmp_path),
        created_at="2026-12-31T00:00:00Z", updated_at="2026-12-31T00:00:00Z",
        profile=ProjectProfile(
            detected_type=ProjectType.PYTHON, language="python", frameworks=["pytest"],
            manifests=["pyproject.toml"], test_commands=["pytest"],
            confidence=0.9,
        ),
        scope=ProjectScope(types=["unit"]),
        config=ProjectConfig(timeout_seconds=300, max_workers=1),
        credentials=ProjectCredentials(),
        dependencies=ProjectDependencies(),
        ownership_confirmed=True, authorization_confirmed=True,
    )
    facts = [
        {"category": "manifest", "name": "pyproject.toml", "evidence": []},
        {"category": "tool", "name": "pytest", "evidence": []},
        {"category": "test_file", "name": "Python test files", "evidence": []},
    ]
    plan = DeterministicPlanner(CapabilityRegistry()).create_plan(
        project, facts, ProjectScope(types=["unit"]),
        {"mutation": {
            "enabled": True, "techniques": ["mutation"],
            "target_paths": ["backend/app.py"], "max_mutants": 25,
            "timeout_seconds": 300, "per_mutant_timeout_seconds": 30,
        }},
    )
    check = next(c for c in plan.checks if c.capability_id == "mutmut_mutation")
    assert check.state == "included"
    spec = check.execution_spec
    assert spec["command_argv"] == MUTATION_WORKER_ARGV
    assert spec["target_paths"] == ["backend/app.py"]
    assert spec["mutation"]["max_mutants"] == 25
    assert spec["mutation_input"]["config"] == spec["mutation"]
    assert spec["network_policy"]["enabled"] is False
    assert spec["limits"]["timeout_seconds"] == 300
    assert spec["tool_versions"]["mutmut"] == "3.10.0"

    included = plan.get_included_checks()
    binding = ApprovalBinding(
        binding_id="bind-test",
        plan_content_hash=plan.content_hash,
        plan_revision=plan.plan_revision,
        project_name=plan.project_name,
        scope_types=list(plan.scope_types),
        risk_approval=plan.risk_approval,
        policy_version=plan.provenance.policy_version,
        approved_checks=[c.capability_id for c in included],
        source_path=str(tmp_path.resolve()),
        execution_bindings={c.capability_id: c.execution_spec for c in included},
    )
    from asta.adapters.manifest import AdapterRegistry

    validated = validate_approval_and_execution_bindings(
        project=project, plan=plan, binding=binding,
        selected_types=["unit"], adapter_registry=AdapterRegistry(),
    )
    assert any(c.capability_id == "mutmut_mutation" for c in validated)

    # Tampered caps after approval are rejected by preflight binding.
    check.execution_spec = {
        **spec,
        "mutation": {**spec["mutation"], "max_mutants": 9999},
    }
    with pytest.raises(PreflightError):
        validate_approval_and_execution_bindings(
            project=project, plan=plan, binding=binding,
            selected_types=["unit"], adapter_registry=AdapterRegistry(),
        )
