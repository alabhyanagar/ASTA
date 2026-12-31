"""M5b manual-testing fix: Stryker selector double-prefix blocked the run.

PolyCalc layout: frontend/tests/unit/Calculator.test.tsx with
package_dir=frontend.  Selectors must be package-relative, a Python-only
--mutation-paths scope must not include Stryker, and a check with
missing selectors is downgraded at plan time, never blocking the run.
"""

from __future__ import annotations

from pathlib import Path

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
from asta.mutation.models import MutationConfig
from asta.planner import DeterministicPlanner
from asta.worker.preflight import check_target_prerequisites


def _polycalc_like(tmp_path: Path) -> Project:
    (tmp_path / "backend" / "tests" / "unit").mkdir(parents=True)
    (tmp_path / "backend" / "app.py").write_text(
        "def add(a, b):\n    return a + b\n"
    )
    (tmp_path / "backend" / "tests" / "unit" / "test_calc.py").write_text(
        "def test_add():\n    assert True\n"
    )
    (tmp_path / "frontend" / "src" / "components").mkdir(parents=True)
    (tmp_path / "frontend" / "tests" / "unit").mkdir(parents=True)
    (tmp_path / "frontend" / "package.json").write_text(
        '{"name": "polycalc-frontend", "devDependencies": {"vitest": "1"}}\n'
    )
    (tmp_path / "frontend" / "vitest.config.ts").write_text("export default {}\n")
    (tmp_path / "frontend" / "src" / "components" / "Calculator.tsx").write_text(
        "export const add = (a: number, b: number) => a + b;\n"
    )
    (tmp_path / "frontend" / "tests" / "unit" / "Calculator.test.tsx").write_text(
        "import { test } from 'vitest';\ntest('add', () => {});\n"
    )
    (tmp_path / "pyproject.toml").write_text("[project]\nname='polycalc'\n")
    return Project(
        id="polycalc-copy", name="polycalc-copy", source_path=str(tmp_path),
        created_at="2026-12-31T00:00:00Z", updated_at="2026-12-31T00:00:00Z",
        profile=ProjectProfile(
            detected_type=ProjectType.PYTHON, language="python",
            frameworks=["pytest", "vitest"],
            manifests=["pyproject.toml", "frontend/package.json"],
            test_commands=["pytest", "vitest"], confidence=0.9,
        ),
        scope=ProjectScope(types=["unit"]),
        config=ProjectConfig(timeout_seconds=300, max_workers=1),
        credentials=ProjectCredentials(),
        dependencies=ProjectDependencies(),
        ownership_confirmed=True, authorization_confirmed=True,
    )


_FACTS = [
    {"category": "manifest", "name": "pyproject.toml", "evidence": []},
    {"category": "manifest", "name": "package.json", "evidence": []},
    {"category": "tool", "name": "pytest", "evidence": []},
    {"category": "tool", "name": "vitest.config.ts", "evidence": []},
    {"category": "test_file", "name": "Python test files", "evidence": []},
    {"category": "test_file", "name": "JavaScript test files", "evidence": []},
]


def _plan(project: Project, target_paths: list[str]):
    return DeterministicPlanner(CapabilityRegistry()).create_plan(
        project, _FACTS, ProjectScope(types=["unit"]),
        {"mutation": {
            "enabled": True, "techniques": ["mutation"],
            "target_paths": target_paths, "max_mutants": 200,
            "timeout_seconds": 600, "per_mutant_timeout_seconds": 60,
        }},
    )


def test_targets_for_scopes_by_language() -> None:
    py_only = MutationConfig(
        target_paths=["backend/app.py"],
        python_target_paths=["backend/app.py"], js_target_paths=[],
    )
    assert py_only.targets_for("mutmut") == ["backend/app.py"]
    assert py_only.targets_for("stryker") == []
    js_only = MutationConfig(
        target_paths=["frontend/src/components/Calculator.tsx"],
        python_target_paths=[],
        js_target_paths=["frontend/src/components/Calculator.tsx"],
    )
    assert js_only.targets_for("mutmut") == []
    assert js_only.targets_for("stryker") == [
        "frontend/src/components/Calculator.tsx"
    ]
    unresolved = MutationConfig(target_paths=["backend/app.py"])
    assert unresolved.targets_for("stryker") == []


def test_python_only_mutation_plan_excludes_stryker(tmp_path: Path) -> None:
    project = _polycalc_like(tmp_path)
    plan = _plan(project, ["backend/app.py"])
    checks = {c.capability_id: c for c in plan.checks}
    assert checks["mutmut_mutation"].state == "included"
    assert checks["stryker_mutation"].state == "not_applicable"
    assert "no JS/TS" in checks["stryker_mutation"].reason
    assert check_target_prerequisites(
        project, plan.get_included_checks()
    ) is None


def test_stryker_selectors_package_relative_and_preflight_ok(
    tmp_path: Path,
) -> None:
    project = _polycalc_like(tmp_path)
    plan = _plan(project, ["frontend/src/components/Calculator.tsx"])
    check = next(
        c for c in plan.checks if c.capability_id == "stryker_mutation"
    )
    assert check.state == "included", check.reason
    spec = check.execution_spec
    assert spec["package_dir"] == "frontend"
    assert spec["selectors"] == ["tests/unit/Calculator.test.tsx"]
    assert spec["test_paths"] == ["frontend/tests/unit/Calculator.test.tsx"]
    assert check_target_prerequisites(
        project, plan.get_included_checks()
    ) is None


def test_preflight_accepts_legacy_project_relative_selector(
    tmp_path: Path,
) -> None:
    project = _polycalc_like(tmp_path)
    plan = _plan(project, ["frontend/src/components/Calculator.tsx"])
    check = next(
        c for c in plan.checks if c.capability_id == "stryker_mutation"
    )
    check.execution_spec = {
        **check.execution_spec,
        "selectors": ["frontend/tests/unit/Calculator.test.tsx"],
    }
    assert check_target_prerequisites(project, [check]) is None


def test_missing_selector_downgraded_at_plan_time(tmp_path: Path) -> None:
    project = _polycalc_like(tmp_path)
    plan = _plan(project, ["backend/app.py"])
    # Simulate a stale selector by deleting the JS test after planning
    # a JS mutation plan, then re-planning: guard must downgrade, and
    # preflight over included checks must not block.
    (tmp_path / "frontend" / "tests" / "unit" / "Calculator.test.tsx").unlink()
    plan2 = _plan(project, ["frontend/src/components/Calculator.tsx"])
    check = next(
        c for c in plan2.checks if c.capability_id == "stryker_mutation"
    )
    assert check.state != "included"
    assert check_target_prerequisites(
        project, plan2.get_included_checks()
    ) is None
    assert plan is not None
