"""G3 step 6: plan/run integration + sandbox preview run."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from click.testing import CliRunner

from asta.cases.models import TestCaseBundle
from asta.cases.plan import (
    case_plan_payload,
    map_cases_to_checks,
    scope_types_from_cases,
    summarize_case_results,
)
from asta.cli import cli
from asta.codegen.preview import run_codegen_preview
from asta.codegen.service import build_codegen_bundle
from asta.codegen.storage import load_codegen, save_codegen
from asta.models import Project
from asta.planner import PlanProvenance, compute_plan_content_hash
from tests.test_g3_cli import _seeded
from tests.test_g3_concretize import _case, _index


def _bundles(status: str = "applied"):  # type: ignore[no-untyped-def]
    cases = [_case(), _case(id="TC-002", execution="manual", type="exploratory",
                            technique="checklist", title="Explore")]
    case_bundle = TestCaseBundle(cases=cases)
    codegen = build_codegen_bundle(cases, _index())
    codegen.tests[0].status = status  # type: ignore[assignment]
    return case_bundle, codegen


def _check(capability_id="pytest_unit", test_type="unit", adapter="pytest_adapter"):  # type: ignore[no-untyped-def]
    return SimpleNamespace(
        capability_id=capability_id, test_type=test_type,
        adapter_id=adapter, state="included", reason="",
    )


def test_mapping_applied_node_and_pending_states() -> None:
    case_bundle, codegen = _bundles("applied")
    mapping = map_cases_to_checks(case_bundle, [_check()], [], codegen)
    node = codegen.tests[0].node_id
    assert mapping["generated_nodes"] == {"TC-001": node}
    assert mapping["mapping"]["TC-001"] == ["pytest_unit"]
    assert node in mapping["reasons"]["TC-001"]
    assert mapping["manual_case_ids"] == ["TC-002"]
    assert mapping["pending_case_ids"] == []
    assert "unit" in scope_types_from_cases(case_bundle, codegen)

    for status, needle in (
        ("approved", "--apply"),
        ("proposed", "approve"),
        ("stale", "regenerate"),
        ("rejected", "rejected"),
    ):
        case_bundle, codegen = _bundles(status)
        mapping = map_cases_to_checks(case_bundle, [_check()], [], codegen)
        assert mapping["pending_case_ids"] == ["TC-001"], status
        assert needle in mapping["reasons"]["TC-001"], status


def test_payload_generated_hash_bound_in_plan_hash() -> None:
    case_bundle, codegen = _bundles("applied")
    payload = case_plan_payload(case_bundle, codegen)
    gen = payload["generated"]["TC-001"]
    assert gen["node_id"] == codegen.tests[0].node_id
    assert gen["file_hash"] == codegen.files[0].hash
    assert payload["codegen_content_hash"] == codegen.content_hash()

    def _hash(payload_dict) -> str:  # type: ignore[no-untyped-def]
        prov = PlanProvenance(
            generated_at="2026-12-31T00:00:00Z", scope_types=["api", "unit"],
            test_cases=payload_dict,
        )
        return compute_plan_content_hash([], prov)

    changed = json.loads(json.dumps(payload))
    changed["generated"]["TC-001"]["file_hash"] = "0" * 64
    assert _hash(payload) != _hash(changed)
    assert _hash(payload) != _hash(case_plan_payload(case_bundle))


def test_summarize_case_results_keyed_by_node() -> None:
    case_bundle, codegen = _bundles("applied")
    payload = case_plan_payload(case_bundle, codegen)
    checks = [{
        "capability_id": "pytest_unit",
        "attempts": [{
            "adapter_output": {
                "adapter_id": "pytest_adapter",
                "cases": [{
                    "classname": "backend.tests.generated.test_asta_api_x",
                    "name": codegen.tests[0].test_name,
                    "outcome": "failed",
                    "message": "assert 1 == 2",
                }],
            }
        }],
    }]
    summary = summarize_case_results(payload, checks)
    assert summary is not None
    assert summary["results"]["TC-001"]["status"] == "failed"
    assert summary["results"]["TC-001"]["node_id"] == codegen.tests[0].node_id
    assert summary["results"]["TC-002"]["status"] == "manual"
    assert summary["counts"]["failed"] == 1
    assert summary["counts"]["manual"] == 1
    assert summary["node_to_case"] == {codegen.tests[0].node_id: "TC-001"}
    assert summarize_case_results(None, checks) is None
    # Not executed -> not_executed (distinct from pending), never
    # silently passed.
    summary = summarize_case_results(payload, [])
    assert summary is not None
    assert summary["results"]["TC-001"]["status"] == "not_executed"


class _FakeRunner:
    def __init__(self, *, docker_ready: bool = True, outcome: str = "passed"):
        self.docker_ready = docker_ready
        self.outcome = outcome
        self.calls: list[dict] = []

    def execute_draft_diagnostic(self, **kwargs):  # type: ignore[no-untyped-def]
        self.calls.append(kwargs)
        if not self.docker_ready:
            return SimpleNamespace(
                docker_ready=False, pytest_output=None, stdout="", stderr="",
                sandbox_error="Docker daemon unavailable",
            )
        cases = [
            {"name": "test_tc_001_positive_values", "outcome": self.outcome,
             "message": "" if self.outcome == "passed" else "boom"},
            {"name": "test_tc_003_division_by_zero", "outcome": "passed",
             "message": ""},
        ]
        return SimpleNamespace(
            docker_ready=True,
            pytest_output=SimpleNamespace(cases=cases, exit_code=0),
            stdout="2 passed", stderr="", sandbox_error=None,
        )


def test_preview_sandbox_and_unavailable(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    proj = _seeded(tmp_path, monkeypatch)
    runner = CliRunner()
    assert runner.invoke(cli, ["codegen", str(proj), "--no-ai"]).exit_code == 0
    project = Project.load(str(proj), tmp_path)
    assert project is not None

    fake = _FakeRunner()
    result = run_codegen_preview(tmp_path, project, runner=fake)
    assert result.mode == "sandbox" and result.exit_code == 0
    assert result.counts["passed"] == 2
    assert result.case_results["TC-001"]["status"] == "passed"
    # Staged under workspace, target repo untouched.
    staged = Path(fake.calls[0]["draft_dir"])
    assert str(staged).startswith(str(tmp_path / ".asta"))
    assert (staged / result.files[0]).is_file()
    assert not (proj / "backend").exists()

    failed = run_codegen_preview(
        tmp_path, project, runner=_FakeRunner(outcome="failed"))
    assert failed.exit_code == 1
    assert failed.case_results["TC-001"]["status"] == "failed"

    unavailable = run_codegen_preview(
        tmp_path, project, runner=_FakeRunner(docker_ready=False))
    assert unavailable.mode == "sandbox_unavailable"
    assert unavailable.exit_code == 2
    assert "never executed on the host" in unavailable.label
    assert unavailable.counts == {"pending": 2}


def test_codegen_run_cli_exit_codes(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    proj = _seeded(tmp_path, monkeypatch)
    runner = CliRunner()
    assert runner.invoke(cli, ["codegen", str(proj), "--no-ai"]).exit_code == 0
    monkeypatch.setattr(
        "asta.worker.runner.WorkerRunner",
        lambda workspace: _FakeRunner(),
    )
    result = runner.invoke(cli, ["codegen", str(proj), "--run"])
    assert result.exit_code == 0, result.output
    assert "Docker sandbox preview" in result.output
    assert "TC-001: passed" in result.output
    assert "weak assertions" in result.output

    monkeypatch.setattr(
        "asta.worker.runner.WorkerRunner",
        lambda workspace: _FakeRunner(docker_ready=False),
    )
    result = runner.invoke(cli, ["codegen", str(proj), "--run", "--json"])
    assert result.exit_code == 2, result.output
    payload = json.loads(result.output)["data"]
    assert payload["preview"]["mode"] == "sandbox_unavailable"


def test_plan_from_cases_binds_generated_node(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    proj = _seeded(tmp_path, monkeypatch)
    runner = CliRunner()
    assert runner.invoke(cli, ["codegen", str(proj), "--no-ai"]).exit_code == 0
    assert runner.invoke(
        cli, ["codegen", str(proj), "--approve-all"]).exit_code == 0
    project = Project.load(str(proj), tmp_path)
    assert project is not None
    bundle = load_codegen(tmp_path, project.id)
    assert bundle is not None
    # Simulate applied state + file present in repo (branch checked out).
    for test in bundle.tests:
        test.status = "applied"
    bundle.applied_branch = "asta/generated-tests-test"
    save_codegen(tmp_path, project.id, bundle)
    for gen_file in bundle.files:
        dest = proj / Path(*gen_file.path.split("/"))
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(gen_file.content)

    result = runner.invoke(
        cli, ["plan", str(proj), "--from-cases", "--name", "g3-plan",
              "--no-ai", "--json"],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)["data"]
    generated = payload["test_cases"]["generated"]
    assert generated["TC-001"]["node_id"].endswith(
        "::test_tc_001_positive_values")
    assert generated["TC-001"]["file_hash"]
    checks = payload.get("checks") or []
    pytest_checks = [
        c for c in checks if c.get("capability_id") == "pytest_unit"
    ]
    if pytest_checks:
        spec = pytest_checks[0].get("execution_spec") or {}
        selectors = spec.get("selectors") or []
        assert any("generated" in sel for sel in selectors), selectors

    result = runner.invoke(
        cli, ["plan", str(proj), "--from-cases", "--name", "g3-plan-2",
              "--no-ai"],
    )
    assert result.exit_code == 0, result.output
    assert "generated backend/tests/generated/" in result.output
    assert "test_tc_001_positive_values" in result.output
