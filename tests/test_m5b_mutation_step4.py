"""M5b step 4: StrykerJS adapter/parser, plan integration, worker.

Fixture/fake-runner verified only; live Docker Stryker is labelled
``not verified live`` in results and specs until a real run is recorded.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from asta.adapters.manifest import AdapterRegistry, validate_command_args
from asta.adapters.mutation_adapter import MUTATION_WORKER_ARGV
from asta.adapters.stryker_adapter import (
    StrykerAdapter,
    parse_stryker_report,
    status_for_stryker,
    truncate_mutants,
)
from asta.mutation.models import MutantRecord, MutationConfig, MutationResult
from asta.worker.stryker_worker import build_stryker_config, run_stryker

SOURCE = "export function add(a, b) {\n  return a + b;\n}\n"


def _mutant(idx: int, status: str, **extra) -> dict:
    return {
        "id": str(idx),
        "mutatorName": "ArithmeticOperator",
        "replacement": "a - b",
        "location": {
            "start": {"line": 2, "column": 9},
            "end": {"line": 2, "column": 14},
        },
        "status": status,
        **extra,
    }


REPORT = {
    "schemaVersion": "1.0",
    "files": {
        "src/calc.ts": {
            "language": "typescript",
            "source": SOURCE,
            "mutants": [
                _mutant(1, "Killed", killedBy=["add.test.ts::adds"], duration=12),
                _mutant(2, "Survived"),
                _mutant(3, "Timeout"),
                _mutant(4, "NoCoverage"),
                _mutant(5, "RuntimeError", statusReason="boom"),
                _mutant(6, "CompileError"),
                _mutant(7, "Ignored"),
                _mutant(8, "Pending"),
                _mutant(9, "SomethingElse"),
            ],
        }
    },
}


def test_status_mapping_all_normalized_states() -> None:
    assert status_for_stryker("Killed")[0] == "killed"
    assert status_for_stryker("Survived")[0] == "survived"
    assert status_for_stryker("Timeout")[0] == "timeout"
    assert status_for_stryker("NoCoverage")[0] == "no_coverage"
    for raw in ("RuntimeError", "CompileError", "Ignored", "Pending", "???"):
        assert status_for_stryker(raw)[0] == "error"


def test_parse_report_original_killed_by_and_package_prefix() -> None:
    records = parse_stryker_report(REPORT, package_dir="frontend")
    assert len(records) == 9
    assert all(r.file == "frontend/src/calc.ts" for r in records)
    killed = records[0]
    assert killed.status == "killed"
    assert killed.original == "a + b"
    assert killed.mutated == "a - b"
    assert killed.diff == "- a + b\n+ a - b"
    assert killed.killing_test_node == "add.test.ts::adds"
    assert killed.duration_seconds == pytest.approx(0.012)
    assert killed.operator == "ArithmeticOperator"
    assert killed.line == 2 and killed.column == 9
    by_status = {}
    for record in records:
        by_status.setdefault(record.status, []).append(record.id)
    assert by_status["survived"] == ["2"]
    assert by_status["timeout"] == ["3"]
    assert by_status["no_coverage"] == ["4"]
    assert len(by_status["error"]) == 5
    runtime = next(r for r in records if r.id == "5")
    assert "boom" in runtime.reason
    with pytest.raises(ValueError, match="files"):
        parse_stryker_report({})


def test_score_uses_asta_formula_not_stryker_formula() -> None:
    records = parse_stryker_report(REPORT)
    result = MutationResult(tool="stryker", mutants=records)
    # killed/(killed+survived) = 1/2; timeout/no-coverage/error excluded
    # even though Stryker's own score would count them differently.
    assert result.mutation_score == pytest.approx(0.5)
    assert result.counts == {
        "killed": 1, "survived": 1, "timeout": 1,
        "no_coverage": 1, "error": 5, "total": 9,
    }


def test_truncate_deterministic_and_labelled() -> None:
    records = [
        MutantRecord(
            id=str(i), tool="stryker", file="src/a.ts", line=i,
            status="survived",
        )
        for i in (5, 3, 1, 4, 2)
    ]
    selected, capped = truncate_mutants(records, 3)
    assert [r.id for r in selected] == ["1", "2", "3"]
    assert capped is True
    selected, capped = truncate_mutants(records, 200)
    assert len(selected) == 5 and capped is False


def test_manifest_registered_and_argv_allowlisted() -> None:
    registry = AdapterRegistry()
    manifest = registry.get("stryker_adapter")
    assert manifest is not None
    assert manifest.tool_version == "10.2.0"
    assert manifest.capabilities == ("stryker_mutation",)
    assert validate_command_args(manifest, list(MUTATION_WORKER_ARGV)) == (
        MUTATION_WORKER_ARGV
    )
    adapter = StrykerAdapter()
    assert adapter.build_command() == MUTATION_WORKER_ARGV
    assert adapter.is_applicable(
        {"js_manifest": True, "jest_config": True, "js_test_files": True}
    )
    assert not adapter.is_applicable({"js_manifest": True})
    payload = adapter.build_input(
        selectors=["src/calc.test.ts"], target_paths=["src/calc.ts"],
        test_runner="vitest", package_dir=".",
    )
    assert payload["tool"] == "stryker"
    assert payload["test_runner"] == "vitest"


def _result_bytes(**kwargs) -> bytes:
    result = MutationResult(tool="stryker", tool_version="10.2.0", **kwargs)
    return result.model_dump_json().encode()


def test_adapter_parse_measured_not_measured_malformed() -> None:
    adapter = StrykerAdapter()
    mutants = [
        MutantRecord(id="1", tool="stryker", file="src/a.ts", status="killed"),
        MutantRecord(id="2", tool="stryker", file="src/a.ts", status="survived"),
    ]
    out = adapter.parse_output(
        exit_code=0, duration_seconds=1.0,
        mutation_json_bytes=_result_bytes(mutants=mutants),
    )
    assert out.raw_outcome == "mutation_measured"
    assert out.mutation["mutation_score"] == 0.5
    assert out.junit_valid is False

    out = adapter.parse_output(
        exit_code=0, duration_seconds=1.0, mutation_json_bytes=_result_bytes()
    )
    assert out.raw_outcome == "mutation_not_measured"

    for bad in (None, b"not json", b'{"mutation_score": 0.9}'):
        out = adapter.parse_output(
            exit_code=0, duration_seconds=1.0, mutation_json_bytes=bad
        )
        assert out.raw_outcome == "malformed_output"
        assert out.mutation is None


def _tree_hash(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _js_project(root: Path) -> Path:
    (root / "frontend" / "src").mkdir(parents=True)
    (root / "frontend" / "src" / "calc.ts").write_text(SOURCE, encoding="utf-8")
    (root / "frontend" / "src" / "calc.test.ts").write_text(
        "import { add } from './calc';\n", encoding="utf-8"
    )
    (root / "frontend" / "package.json").write_text(
        '{"name":"frontend","devDependencies":{"vitest":"^2.0.0"}}\n',
        encoding="utf-8",
    )
    (root / "frontend" / "vitest.config.ts").write_text(
        "export default {};\n", encoding="utf-8"
    )
    # Project's own Stryker config must not widen the approved scope.
    (root / "frontend" / "stryker.config.json").write_text(
        '{"mutate":["**/*.ts"]}\n', encoding="utf-8"
    )
    return root


def test_worker_fake_runner_copy_config_cap_and_source_unchanged(
    tmp_path: Path,
) -> None:
    source = _js_project(tmp_path / "source")
    before = _tree_hash(source)
    seen: dict = {}

    def fake_runner(argv, *, cwd, timeout, env):
        seen["argv"] = argv
        seen["cwd"] = cwd
        seen["timeout"] = timeout
        config = json.loads(
            (cwd / "stryker.asta.config.json").read_text(encoding="utf-8")
        )
        seen["config"] = config
        report = {
            "files": {
                "src/calc.ts": {
                    "source": SOURCE,
                    "mutants": [
                        _mutant(1, "Killed", killedBy=["calc.test.ts"]),
                        _mutant(2, "Survived"),
                        _mutant(3, "Killed"),
                        # Outside approved scope: must be filtered out.
                    ],
                },
                "src/other.ts": {
                    "source": SOURCE,
                    "mutants": [_mutant(99, "Survived")],
                },
            }
        }
        target = cwd / "reports" / "mutation" / "mutation.json"
        target.parent.mkdir(parents=True)
        target.write_text(json.dumps(report), encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, stdout="ok", stderr="")

    result = run_stryker(
        source=source,
        outputs=tmp_path / "outputs",
        config=MutationConfig(
            target_paths=["frontend/src/calc.ts"], max_mutants=2,
            timeout_seconds=300, per_mutant_timeout_seconds=30,
        ),
        target_paths=["frontend/src/calc.ts"],
        test_paths=["frontend/src/calc.test.ts"],
        test_runner="vitest",
        package_dir="frontend",
        runner=fake_runner,
    )
    assert result.measured is True
    assert result.total_generated == 3  # other.ts filtered
    assert result.selected_count == 2
    assert result.capped is True and result.truncated is True
    assert result.cap_enforced_before_run is False
    assert result.mutation_score == pytest.approx(0.5)
    assert result.verified_live is False
    assert "not verified live" in result.verification_label
    assert seen["config"]["mutate"][0] == "src/calc.ts"
    assert "!**/*.test.*" in seen["config"]["mutate"]
    assert seen["config"]["testRunner"] == "vitest"
    assert seen["config"]["inPlace"] is False
    assert seen["config"]["thresholds"]["break"] is None
    assert seen["config"]["timeoutMS"] == 30000
    assert _tree_hash(source) == before
    assert not (tmp_path / "outputs" / "mutation_work").exists()


def test_worker_timeout_structured_error_no_score(tmp_path: Path) -> None:
    source = _js_project(tmp_path / "source")

    def timeout_runner(argv, *, cwd, timeout, env):
        raise subprocess.TimeoutExpired(argv, timeout)

    result = run_stryker(
        source=source,
        outputs=tmp_path / "outputs",
        config=MutationConfig(
            target_paths=["frontend/src/calc.ts"], timeout_seconds=60,
        ),
        target_paths=["frontend/src/calc.ts"],
        test_paths=["frontend/src/calc.test.ts"],
        test_runner="vitest",
        package_dir="frontend",
        runner=timeout_runner,
    )
    assert result.measured is False
    assert result.mutation_score is None
    assert "exceeded the approved 60s cap" in result.error
    assert not (tmp_path / "outputs" / "mutation_work").exists()


def test_build_config_jest_and_exclusions() -> None:
    config = build_stryker_config(
        target_paths=["src/calc.ts"],
        test_paths=["src/calc.test.ts"],
        test_runner="jest",
        package_dir=".",
        per_mutant_timeout_seconds=10,
        report_path="reports/mutation/mutation.json",
    )
    assert config["mutate"][0] == "src/calc.ts"
    assert config["jest"]["testFiles"] == ["src/calc.test.ts"]
    assert config["incremental"] is False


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

    _js_project(tmp_path)
    project = Project(
        id="demo-js", name="demo-js", source_path=str(tmp_path),
        created_at="2026-12-31T00:00:00Z", updated_at="2026-12-31T00:00:00Z",
        profile=ProjectProfile(
            detected_type=ProjectType.JAVASCRIPT, language="typescript",
            frameworks=["vitest"], manifests=["frontend/package.json"],
            test_commands=["vitest"], confidence=0.9,
        ),
        scope=ProjectScope(types=["unit"]),
        config=ProjectConfig(timeout_seconds=300, max_workers=1),
        credentials=ProjectCredentials(),
        dependencies=ProjectDependencies(),
        ownership_confirmed=True, authorization_confirmed=True,
    )
    facts = [
        {"category": "manifest", "name": "package.json", "evidence": []},
        {"category": "tool", "name": "vitest.config.ts", "evidence": []},
        {"category": "test_file", "name": "JavaScript test files", "evidence": []},
    ]
    plan = DeterministicPlanner(CapabilityRegistry()).create_plan(
        project, facts, ProjectScope(types=["unit"]),
        {"mutation": {
            "enabled": True, "techniques": ["mutation"],
            "target_paths": ["frontend/src/calc.ts"], "max_mutants": 25,
            "timeout_seconds": 300, "per_mutant_timeout_seconds": 30,
        }},
    )
    check = next(c for c in plan.checks if c.capability_id == "stryker_mutation")
    assert check.state == "included", check.reason
    spec = check.execution_spec
    assert spec["command_argv"] == MUTATION_WORKER_ARGV
    assert spec["target_paths"] == ["frontend/src/calc.ts"]
    assert spec["test_runner"] == "vitest"
    assert spec["package_dir"] == "frontend"
    assert spec["test_paths"] == ["frontend/src/calc.test.ts"]
    assert spec["mutation"]["max_mutants"] == 25
    assert spec["mutation_input"]["config"] == spec["mutation"]
    assert spec["network_policy"]["enabled"] is False
    assert spec["limits"]["timeout_seconds"] == 300
    assert spec["tool_versions"]["stryker"] == "10.2.0"
    assert spec["verified_live"] is False
    assert "not verified live" in spec["verification_label"]

    included = plan.get_included_checks()
    binding = ApprovalBinding(
        binding_id="bind-test-js",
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
    validated = validate_approval_and_execution_bindings(
        project=project, plan=plan, binding=binding,
        selected_types=["unit"], adapter_registry=AdapterRegistry(),
    )
    assert any(c.capability_id == "stryker_mutation" for c in validated)

    check.execution_spec = {
        **spec,
        "mutation": {**spec["mutation"], "max_mutants": 9999},
    }
    with pytest.raises(PreflightError):
        validate_approval_and_execution_bindings(
            project=project, plan=plan, binding=binding,
            selected_types=["unit"], adapter_registry=AdapterRegistry(),
        )
