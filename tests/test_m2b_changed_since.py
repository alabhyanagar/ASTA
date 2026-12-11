"""ASTA-212: --changed-since regression scoping (FR-INS-007)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from asta.inspection import (
    ChangedFilesResult,
    inspect_git_diff,
    inspect_project,
    map_changed_files_to_tests,
    validate_git_ref,
)


def _git(cwd: Path, *args: str) -> None:
    import os

    env = {
        k: v
        for k, v in os.environ.items()
        if k not in {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"}
    }
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    cmd = ["git", "-C", str(cwd)]
    if args and args[0] == "commit":
        cmd += ["-c", "commit.gpgsign=false", "-c", "core.hooksPath="]
    subprocess.run(
        [*cmd, *args], check=True, capture_output=True, text=True, timeout=30, env=env
    )


def _write(root: Path, rel: str, content: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


@pytest.fixture()
def git_project(tmp_path: Path) -> Path:
    if shutil.which("git") is None:
        pytest.skip("git not available")
    root = tmp_path / "proj"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "test@example.invalid")
    _git(root, "config", "user.name", "Test")
    _write(root, "pyproject.toml", '[project]\nname = "demo"\nversion = "0.1.0"\n')
    _write(root, "pytest.ini", "[pytest]\ntestpaths = tests\n")
    _write(root, "src/pkg/__init__.py", "")
    _write(root, "src/pkg/mod.py", "def add(a, b):\n    return a + b\n")
    _write(root, "src/pkg/util.py", "def util():\n    return 1\n")
    _write(root, "tests/test_mod.py", "from pkg.mod import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n")
    _write(root, "tests/test_util.py", "def test_util():\n    assert True\n")
    _write(root, "tests/test_unrelated.py", "def test_unrelated():\n    assert True\n")
    _write(root, "README.md", "# demo\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "initial")
    return root


def _commit_change(root: Path, rel: str, content: str, message: str = "change") -> None:
    _write(root, rel, content)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", message)


class TestRefSanitization:
    @pytest.mark.parametrize(
        "ref",
        ["", "-x", "--upload-pack=touch", "a;rm -rf", "a b", "../etc", "main..HEAD", "a|b", "$(x)", "a`b`"],
    )
    def test_bad_refs_rejected(self, ref: str) -> None:
        with pytest.raises(ValueError):
            validate_git_ref(ref)

    @pytest.mark.parametrize("ref", ["HEAD", "HEAD~1", "HEAD^", "HEAD^^2", "main", "v1.0.0", "feature/x-1.2"])
    def test_good_refs_accepted(self, ref: str) -> None:
        assert validate_git_ref(ref) == ref

    @pytest.mark.parametrize("ref", ["HEAD^^^", "main~1", "origin/main~2", "main^2"])
    def test_revspec_suffixes_accepted(self, ref: str) -> None:
        assert validate_git_ref(ref) == ref


class TestInspectGitDiff:
    def test_detects_changed_file(self, git_project: Path) -> None:
        _commit_change(git_project, "src/pkg/mod.py", "def add(a, b):\n    return a + b + 0\n")
        result = inspect_git_diff(git_project, "HEAD~1")
        assert result.base_ref == "HEAD~1"
        assert len(result.resolved_ref) == 40
        assert "src/pkg/mod.py" in result.changed_files
        assert "tests/test_mod.py" not in result.changed_files

    def test_bad_ref_raises(self, git_project: Path) -> None:
        with pytest.raises(ValueError):
            inspect_git_diff(git_project, "no-such-ref-xyz")

    def test_non_repo_raises(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError):
            inspect_git_diff(tmp_path, "HEAD")

    def test_untracked_counted_as_added(self, git_project: Path) -> None:
        _write(git_project, "src/pkg/newmod.py", "X = 1\n")
        result = inspect_git_diff(git_project, "HEAD")
        assert "src/pkg/newmod.py" in result.changed_files
        assert "src/pkg/newmod.py" in result.added_files


class TestMapper:
    def test_import_graph_impacts_test(self, git_project: Path) -> None:
        _commit_change(git_project, "src/pkg/mod.py", "def add(a, b):\n    return a + b + 0\n")
        changed = inspect_git_diff(git_project, "HEAD~1")
        mapping = map_changed_files_to_tests(git_project, changed)
        assert "tests/test_mod.py" in mapping.impacted_files
        assert "tests/test_unrelated.py" not in mapping.impacted_files

    def test_naming_fallback(self, git_project: Path) -> None:
        # test_util.py does not import util; naming convention must still map.
        _commit_change(git_project, "src/pkg/util.py", "def util():\n    return 2\n")
        changed = inspect_git_diff(git_project, "HEAD~1")
        mapping = map_changed_files_to_tests(git_project, changed)
        assert "tests/test_util.py" in mapping.impacted_files

    def test_changed_test_maps_to_itself(self, git_project: Path) -> None:
        _commit_change(git_project, "tests/test_unrelated.py", "def test_unrelated():\n    assert 1 == 1\n")
        changed = inspect_git_diff(git_project, "HEAD~1")
        mapping = map_changed_files_to_tests(git_project, changed)
        assert "tests/test_unrelated.py" in mapping.impacted_files

    def test_config_change_is_uncertain(self, git_project: Path) -> None:
        _commit_change(git_project, "pyproject.toml", '[project]\nname = "demo2"\nversion = "0.2.0"\n')
        changed = inspect_git_diff(git_project, "HEAD~1")
        mapping = map_changed_files_to_tests(git_project, changed)
        assert "pyproject.toml" in mapping.uncertain_files

    def test_docs_change_ignored_not_uncertain(self, git_project: Path) -> None:
        _commit_change(git_project, "README.md", "# demo v2\n")
        changed = inspect_git_diff(git_project, "HEAD~1")
        mapping = map_changed_files_to_tests(git_project, changed)
        assert mapping.impacted_files == []
        assert mapping.uncertain_files == []

    def test_conftest_is_uncertain(self, git_project: Path) -> None:
        _write(git_project, "tests/conftest.py", "X = 1\n")
        changed = ChangedFilesResult(
            base_ref="HEAD~1", resolved_ref="0" * 40, changed_files=["tests/conftest.py"]
        )
        mapping = map_changed_files_to_tests(git_project, changed)
        assert "tests/conftest.py" in mapping.uncertain_files


class TestImportGraphCompleteness:
    """Final-review explore#3: `from pkg import mod` must edge to pkg/mod.py."""

    def test_from_pkg_import_mod_impacts_importer(self, git_project: Path) -> None:
        _write(git_project, "tests/test_other_mod.py", "from pkg import mod\n\n\ndef test_other():\n    assert mod.add(1, 2) == 3\n")
        _git(git_project, "add", "-A")
        _git(git_project, "commit", "-qm", "other importer base")
        _commit_change(git_project, "src/pkg/mod.py", "def add(a, b):\n    return a + b + 0\n")
        changed = inspect_git_diff(git_project, "HEAD~1")
        mapping = map_changed_files_to_tests(git_project, changed)
        assert "tests/test_other_mod.py" in mapping.impacted_files
        assert "tests/test_mod.py" in mapping.impacted_files

    def test_deleted_test_file_not_impacted_selector(self, git_project: Path) -> None:
        _git(git_project, "rm", "-q", "tests/test_unrelated.py")
        _git(git_project, "commit", "-qm", "delete unrelated test")
        changed = inspect_git_diff(git_project, "HEAD~1")
        assert "tests/test_unrelated.py" in changed.changed_files
        mapping = map_changed_files_to_tests(git_project, changed)
        assert "tests/test_unrelated.py" not in mapping.impacted_files

    def test_uncertain_forces_planner_full_fallback(self, git_project: Path) -> None:
        _commit_change(git_project, "pyproject.toml", '[project]\nname = "demo2"\nversion = "0.2.0"\n[tool.pytest.ini_options]\n')
        changed = inspect_git_diff(git_project, "HEAD~1")
        mapping = map_changed_files_to_tests(git_project, changed)
        plan = _make_plan(git_project, mapping, changed)
        unit = next(c for c in plan["checks"] if c["capability_id"] == "pytest_unit")
        assert unit["state"] == "included"
        assert unit["execution_spec"]["changed_since"]["mode"] == "uncertain_fallback"
        assert unit["execution_spec"]["selectors"] == ["tests"]


class TestMapperConservatism:
    """Final-review C3: mapping must fall back to uncertain, never narrow wrongly."""

    def test_conftest_mediated_impact_is_uncertain(self, git_project: Path) -> None:
        _write(git_project, "src/pkg/svc.py", "def svc():\n    return 1\n")
        _write(git_project, "tests/conftest.py", "from pkg.svc import svc\n\n\ndef fx():\n    return svc()\n")
        _write(git_project, "tests/test_svc.py", "def test_svc():\n    assert True\n")
        _git(git_project, "add", "-A")
        _git(git_project, "commit", "-qm", "svc base")
        _commit_change(git_project, "src/pkg/svc.py", "def svc():\n    return 2\n")
        changed = inspect_git_diff(git_project, "HEAD~1")
        mapping = map_changed_files_to_tests(git_project, changed)
        assert "src/pkg/svc.py" in mapping.uncertain_files

    def test_js_naming_only_is_uncertain(self, git_project: Path) -> None:
        _write(git_project, "src/foo.ts", "export const foo = 1;\n")
        _write(git_project, "src/foo.test.ts", "test('foo', () => {});\n")
        _write(git_project, "src/bar.spec.ts", "import { foo } from './foo';\ntest('bar', () => {});\n")
        _git(git_project, "add", "-A")
        _git(git_project, "commit", "-qm", "js base")
        _commit_change(git_project, "src/foo.ts", "export const foo = 2;\n")
        changed = inspect_git_diff(git_project, "HEAD~1")
        mapping = map_changed_files_to_tests(git_project, changed)
        assert "src/foo.ts" in mapping.uncertain_files

    def test_data_fixture_change_is_uncertain(self, git_project: Path) -> None:
        _write(git_project, "tests/fixtures/data.json", '{"a": 1}\n')
        _git(git_project, "add", "-A")
        _git(git_project, "commit", "-qm", "fixture base")
        _commit_change(git_project, "tests/fixtures/data.json", '{"a": 2}\n')
        changed = inspect_git_diff(git_project, "HEAD~1")
        mapping = map_changed_files_to_tests(git_project, changed)
        assert "tests/fixtures/data.json" in mapping.uncertain_files


def _make_plan(root: Path, mapping, changed) -> dict:
    from asta.capability import CapabilityRegistry
    from asta.models import Project, ProjectScope
    from asta.planner import DeterministicPlanner

    project = Project.load(str(root.resolve()), root.parent)  # may be None; fall through
    facts = inspect_project(str(root)).to_dict()["facts"]
    if project is None:
        from asta.models import (
            ProjectConfig,
            ProjectCredentials,
            ProjectDependencies,
            ProjectProfile,
        )

        project = Project(
            id="proj_test",
            name="demo",
            source_path=str(root.resolve()),
            created_at="2026-12-11T00:00:00Z",
            updated_at="2026-12-11T00:00:00Z",
            profile=ProjectProfile(detected_type="python", language="python"),
            scope=ProjectScope(types=["unit"], risk_approval="high"),
            config=ProjectConfig(timeout_seconds=300, max_workers=1),
            credentials=ProjectCredentials(),
            dependencies=ProjectDependencies(),
        )
    planner = DeterministicPlanner(CapabilityRegistry())
    plan = planner.create_plan(
        project=project,
        inspection_facts=facts,
        project_scope=ProjectScope(types=["unit"], risk_approval="high"),
        authorization_manifest={"allowed_targets": [], "authorized_risks": ["low", "medium", "high"]},
        changed_mapping=mapping,
        changed_result=changed,
    )
    return plan.to_dict()


class TestPlannerNarrowing:
    def test_plan_narrows_to_impacted_selectors(self, git_project: Path) -> None:
        _commit_change(git_project, "src/pkg/mod.py", "def add(a, b):\n    return a + b + 0\n")
        changed = inspect_git_diff(git_project, "HEAD~1")
        mapping = map_changed_files_to_tests(git_project, changed)
        plan = _make_plan(git_project, mapping, changed)
        unit = next(c for c in plan["checks"] if c["capability_id"] == "pytest_unit")
        assert unit["state"] == "included"
        selectors = unit["execution_spec"]["selectors"]
        assert selectors == ["tests/test_mod.py"]
        spec = unit["execution_spec"]["changed_since"]
        assert spec["base_ref"] == "HEAD~1"
        assert spec["resolved_ref"] == changed.resolved_ref
        assert spec["mode"] == "impacted"
        assert plan["provenance"]["changed_since_ref"] == "HEAD~1"
        assert plan["provenance"]["scoping_mode"] == "impacted"

    def test_plan_full_suite_override(self, git_project: Path) -> None:
        _commit_change(git_project, "src/pkg/mod.py", "def add(a, b):\n    return a + b + 0\n")
        changed = inspect_git_diff(git_project, "HEAD~1")
        mapping = map_changed_files_to_tests(git_project, changed)
        from asta.capability import CapabilityRegistry
        from asta.models import ProjectScope
        from asta.planner import DeterministicPlanner

        facts = inspect_project(str(git_project)).to_dict()["facts"]
        from tests.test_planner import TestDeterministicPlanner

        project = TestDeterministicPlanner().create_sample_project()
        project.source_path = str(git_project.resolve())
        planner = DeterministicPlanner(CapabilityRegistry())
        plan = planner.create_plan(
            project=project,
            inspection_facts=facts,
            project_scope=ProjectScope(types=["unit"], risk_approval="high"),
            authorization_manifest={"allowed_targets": [], "authorized_risks": ["low"]},
            changed_mapping=mapping,
            changed_result=changed,
            full_suite=True,
        )
        unit = next(c for c in plan.checks if c.capability_id == "pytest_unit")
        assert unit.state == "included"
        assert unit.execution_spec["changed_since"]["mode"] == "full_suite"
        assert unit.execution_spec["selectors"] != ["tests/test_mod.py"]

    def test_docs_only_change_excludes_check(self, git_project: Path) -> None:
        _commit_change(git_project, "README.md", "# demo v2\n")
        changed = inspect_git_diff(git_project, "HEAD~1")
        mapping = map_changed_files_to_tests(git_project, changed)
        plan = _make_plan(git_project, mapping, changed)
        unit = next(c for c in plan["checks"] if c["capability_id"] == "pytest_unit")
        assert unit["state"] == "excluded"
        assert "changed" in unit["reason"].lower() or "impacted" in unit["reason"].lower()
