"""M5b step 1: mutation model/storage, capabilities, G2 technique, plan opt-in."""

from __future__ import annotations

from pathlib import Path

import pytest

from asta.capability import ApplicabilityEvaluator, CapabilityRegistry
from asta.cases.generate import generate_cases
from asta.cases.models import Selection
from asta.cases.selection import TECHNIQUE_TYPES, validate_selection
from asta.models import (
    Project,
    ProjectConfig,
    ProjectCredentials,
    ProjectDependencies,
    ProjectProfile,
    ProjectScope,
    ProjectType,
)
from asta.mutation.models import (
    MutantRecord,
    MutationConfig,
    MutationResult,
    aggregate_results,
    compute_score,
    validate_mutation_summary,
)
from asta.mutation.storage import load_mutation_bundle, record_mutation_result
from asta.planner import DeterministicPlanner
from asta.understand.models import Evidence, UseCase


def _mutant(status: str, idx: int = 1, file: str = "src/calc.py") -> MutantRecord:
    return MutantRecord(
        id=f"calc.x__mutmut_{idx}", tool="mutmut", file=file, line=idx,
        operator="arithmetic", original="a + b", mutated="a - b",
        diff="- a + b\n+ a - b", status=status,  # type: ignore[arg-type]
    )


def test_score_math_excludes_timeout_no_coverage_error() -> None:
    result = MutationResult(
        tool="mutmut",
        mutants=[
            _mutant("killed", 1), _mutant("killed", 2), _mutant("killed", 3),
            _mutant("survived", 4), _mutant("timeout", 5),
            _mutant("no_coverage", 6), _mutant("error", 7),
        ],
    )
    assert result.measured is True
    assert result.mutation_score == pytest.approx(0.75)
    assert result.counts == {
        "killed": 3, "survived": 1, "timeout": 1,
        "no_coverage": 1, "error": 1, "total": 7,
    }
    assert result.per_file[0].mutation_score == pytest.approx(0.75)
    assert [m.id for m in result.survivors] == ["calc.x__mutmut_4"]


def test_no_scored_mutants_is_not_measured_never_estimated() -> None:
    assert compute_score(0, 0) is None
    result = MutationResult(tool="mutmut", mutants=[_mutant("timeout")])
    assert result.measured is False
    assert result.mutation_score is None
    assert result.score_label() == "not measured"
    # A bare stored score without mutant records is not trusted.
    assert validate_mutation_summary({"mutation_score": 0.9}) is None
    aggregate = aggregate_results([result])
    assert aggregate is not None and aggregate["measured"] is False
    assert validate_mutation_summary(aggregate) is None


def test_config_defaults_and_validation() -> None:
    config = MutationConfig()
    assert config.max_mutants == 200
    assert config.timeout_seconds == 600
    with pytest.raises(ValueError, match="max_mutants"):
        MutationConfig(max_mutants=0)
    with pytest.raises(ValueError, match="must not exceed"):
        MutationConfig(timeout_seconds=60, per_mutant_timeout_seconds=120)
    with pytest.raises(ValueError, match="test file"):
        MutationConfig(target_paths=["tests/test_calc.py"])
    with pytest.raises(ValueError, match="relative"):
        MutationConfig(target_paths=["/etc/passwd"])
    with pytest.raises(ValueError, match="\\.\\."):
        MutationConfig(target_paths=["../outside.py"])


def test_storage_round_trip_and_upsert(tmp_path: Path) -> None:
    result = MutationResult(
        run_id="run-1", capability_id="mutmut_mutation", tool="mutmut",
        mutants=[_mutant("killed")],
    )
    record_mutation_result(tmp_path, "proj-1", result)
    bundle = load_mutation_bundle(tmp_path, "proj-1")
    assert bundle is not None
    assert bundle.results[0].mutation_score == 1.0
    assert (tmp_path / ".asta/projects/proj-1/mutation/mutation.json").is_file()
    # Same run+capability replaces, not duplicates.
    record_mutation_result(tmp_path, "proj-1", result)
    bundle = load_mutation_bundle(tmp_path, "proj-1")
    assert bundle is not None and len(bundle.results) == 1


def _facts(*, python: bool = False, js: bool = False) -> list[dict]:
    facts: list[dict] = []
    if python:
        facts += [
            {"category": "manifest", "name": "pyproject.toml", "evidence": []},
            {"category": "tool", "name": "pytest", "evidence": []},
            {"category": "test_file", "name": "Python test files", "evidence": []},
        ]
    if js:
        facts += [
            {"category": "manifest", "name": "package.json", "evidence": []},
            {"category": "tool", "name": "vitest.config.ts", "evidence": []},
            {"category": "test_file", "name": "JavaScript test files", "evidence": []},
        ]
    return facts


def test_capabilities_applicable_and_reasoned_when_unsupported() -> None:
    registry = CapabilityRegistry()
    assert registry.get("mutmut_mutation") is not None
    assert registry.get("stryker_mutation") is not None
    evaluator = ApplicabilityEvaluator(registry)
    py = evaluator.evaluate("mutmut_mutation", _facts(python=True), {}, {})
    assert py.state == "Applicable"
    js = evaluator.evaluate("stryker_mutation", _facts(js=True), {}, {})
    assert js.state == "Applicable"
    # Go-only style project: explicit unsupported reasons, not silent skips.
    go_facts = [
        {"category": "manifest", "name": "go.mod", "evidence": []},
        {"category": "test_file", "name": "Go test files", "evidence": []},
    ]
    mut = evaluator.evaluate("mutmut_mutation", go_facts, {}, {})
    assert mut.state == "Unsupported"
    assert "Python" in mut.reason
    stryker = evaluator.evaluate("stryker_mutation", go_facts, {}, {})
    assert stryker.state == "Unsupported"
    assert "JS/TS" in stryker.reason


def test_selection_mutation_valid_for_unit_integration_only() -> None:
    assert TECHNIQUE_TYPES["mutation"] == frozenset({"unit", "integration"})
    validate_selection(Selection(types=["unit"], techniques=["mutation"]))
    validate_selection(Selection(types=["integration"], techniques=["mutation"]))
    with pytest.raises(ValueError, match="mutation.*unit|valid for"):
        validate_selection(Selection(types=["api"], techniques=["mutation"]))


def test_generate_mutation_case_is_inferred_proposal() -> None:
    uc = UseCase(
        id="UC-001", title="Calculate", goal="Compute result", status="approved",
        evidence=[Evidence(file="backend/app.py", symbol="calculate")],
    )
    cases, _, _ = generate_cases(
        [uc], Selection(types=["unit"], techniques=["mutation"])
    )
    assert len(cases) == 1
    case = cases[0]
    assert case.technique == "mutation"
    assert case.status == "proposed"
    assert case.expected_source == "inferred"
    assert case.expected_confirmed is False


def _project(tmp_path: Path) -> Project:
    (tmp_path / "backend").mkdir(exist_ok=True)
    (tmp_path / "backend" / "app.py").write_text("def add(a, b):\n    return a + b\n")
    (tmp_path / "pyproject.toml").write_text("[project]\nname='demo'\n")
    return Project(
        id="demo", name="demo", source_path=str(tmp_path),
        created_at="2026-12-31T00:00:00Z", updated_at="2026-12-31T00:00:00Z",
        profile=ProjectProfile(
            detected_type=ProjectType.PYTHON, language="python",
            frameworks=["pytest"], manifests=["pyproject.toml"],
            test_commands=["pytest"], confidence=0.9,
        ),
        scope=ProjectScope(types=["unit"]),
        config=ProjectConfig(timeout_seconds=300, max_workers=1),
        credentials=ProjectCredentials(),
        dependencies=ProjectDependencies(),
    )


def _plan(tmp_path: Path, auth: dict, types: list[str] | None = None):
    project = _project(tmp_path)
    scope = ProjectScope(types=types or ["unit"])
    planner = DeterministicPlanner(CapabilityRegistry())
    return planner.create_plan(project, _facts(python=True), scope, auth)


def test_plan_mutation_excluded_without_opt_in(tmp_path: Path) -> None:
    plan = _plan(tmp_path, {})
    checks = {c.capability_id: c for c in plan.checks}
    assert checks["mutmut_mutation"].state == "excluded"
    assert "--techniques mutation" in checks["mutmut_mutation"].reason
    assert plan.provenance.mutation is None


def test_plan_mutation_opt_in_binds_scope_caps_in_hash(tmp_path: Path) -> None:
    auth = {"mutation": {
        "enabled": True, "techniques": ["mutation"],
        "target_paths": ["backend/app.py"],
        "max_mutants": 50, "timeout_seconds": 300,
        "per_mutant_timeout_seconds": 30,
    }}
    plan = _plan(tmp_path, auth)
    checks = {c.capability_id: c for c in plan.checks}
    assert checks["mutmut_mutation"].state == "included"
    assert checks["mutmut_mutation"].technique == "mutation"
    # JS stack absent: reasoned unsupported, not included/silent.
    assert checks["stryker_mutation"].state == "unsupported"
    assert plan.provenance.mutation["max_mutants"] == 50
    assert plan.provenance.mutation["python_target_paths"] == ["backend/app.py"]

    other = _plan(tmp_path, {"mutation": {**auth["mutation"], "max_mutants": 51}})
    assert other.content_hash != plan.content_hash
    scoped = _plan(tmp_path, {"mutation": {
        **auth["mutation"], "target_paths": ["backend"],
    }})
    assert scoped.provenance.mutation["python_target_paths"] == ["backend/app.py"]


def test_plan_mutation_integration_only_and_default_discovery(tmp_path: Path) -> None:
    plan = _plan(
        tmp_path,
        {"mutation": {"enabled": True, "techniques": ["mutation"]}},
        types=["integration"],
    )
    checks = {c.capability_id: c for c in plan.checks}
    assert checks["mutmut_mutation"].state == "included"
    assert checks["mutmut_mutation"].test_type == "integration"
    assert plan.provenance.mutation["target_paths"] == ["backend/app.py"]
    assert plan.provenance.mutation["max_mutants"] == 200
    assert plan.provenance.mutation["timeout_seconds"] == 600
