"""G3 manual-testing fix: generated tests deselected by `-m unit`.

User Windows run: plan bound generated files into pytest selectors,
run passed 3/3 checks, but pytest executed only existing tests —
generated tests carried no `unit` marker, so `-m unit` deselected
all 21 and every case reported pending. Fixes: generated files carry
`pytestmark = [pytest.mark.unit, pytest.mark.<type>]`, the planner
drops the marker filter when an applied generated file lacks the
marker, and run summaries distinguish not_executed from pending.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from click.testing import CliRunner

from asta.cases.models import TestCaseBundle
from asta.cases.plan import case_plan_payload, summarize_case_results
from asta.cli import cli
from asta.codegen.models import DeclinedCase
from asta.codegen.service import build_codegen_bundle
from asta.codegen.storage import load_codegen, save_codegen
from asta.codegen.templates import markers_for, render_ai_file
from asta.models import Project
from tests.test_g3_cli import _seeded
from tests.test_g3_concretize import _case, _index


def test_generated_files_carry_unit_and_type_markers() -> None:
    assert markers_for("api") == ["unit", "api"]
    assert markers_for("unit") == ["unit"]
    bundle = build_codegen_bundle([_case()], _index())
    content = bundle.files[0].content
    assert "import pytest" in content
    assert "pytestmark = [pytest.mark.unit, pytest.mark.api]" in content

    unit_case = _case(id="TC-009", type="unit", level="unit")
    bundle = build_codegen_bundle([unit_case], _index())
    if bundle.files:  # template may decline; marker rule checked above
        assert "pytest.mark.unit" in bundle.files[0].content


def test_ai_generated_file_carries_markers() -> None:
    case = _case()
    bundle = build_codegen_bundle([case], _index())
    test = bundle.tests[0]
    test.generator = "ai"
    test.code = "def test_tc_001_positive_values():\n    assert True\n"
    from asta.codegen.concretize import concretize_case

    gen_file = render_ai_file([(case, concretize_case(case, _index()), test)])
    assert "import pytest" in gen_file.content
    assert "pytestmark = [pytest.mark.unit, pytest.mark.api]" in gen_file.content


def test_generated_test_selected_by_marker_unit(tmp_path: Path) -> None:
    """Real pytest: `-m unit` must collect/run the generated test."""
    bundle = build_codegen_bundle([_case()], _index())
    gen_file = bundle.files[0]
    backend = tmp_path / "backend"
    dest = tmp_path / Path(*gen_file.path.split("/"))
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(gen_file.content)
    (backend / "app.py").write_text(
        "from fastapi import FastAPI\n"
        "from pydantic import BaseModel\n\n"
        "app = FastAPI()\n\n\n"
        "class CalcRequest(BaseModel):\n"
        "    operation: str\n    a: float\n    b: float\n\n\n"
        "@app.post('/calc')\n"
        "def calc(req: CalcRequest):\n"
        "    return {'result': req.a + req.b, 'operation': req.operation}\n"
    )
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-o", "addopts=",
         "-p", "no:cacheprovider", "-m", "unit", str(dest)],
        capture_output=True, text=True, timeout=120,
        cwd=tmp_path,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "1 passed" in proc.stdout


def _payload_with_declined():  # type: ignore[no-untyped-def]
    cases = [_case(), _case(id="TC-002", title="Health: valid request succeeds")]
    case_bundle = TestCaseBundle(cases=cases)
    codegen = build_codegen_bundle([cases[0]], _index())
    codegen.tests[0].status = "applied"  # type: ignore[assignment]
    codegen.declined = [
        DeclinedCase(case_id="TC-002",
                     reason="symbol health is async; template declines")
    ]
    return case_plan_payload(case_bundle, codegen), codegen


def test_case_results_passed_not_executed_and_declined_pending() -> None:
    payload, codegen = _payload_with_declined()
    checks = [{
        "capability_id": "pytest_unit",
        "attempts": [{"adapter_output": {"cases": [{
            "name": codegen.tests[0].test_name,
            "outcome": "passed", "message": "",
        }]}}],
    }]
    summary = summarize_case_results(payload, checks)
    assert summary is not None
    assert summary["results"]["TC-001"]["status"] == "passed"
    assert summary["counts"]["passed"] == 1
    # Declined: pending, with the reason named.
    assert summary["results"]["TC-002"]["status"] == "pending"
    assert "async" in summary["results"]["TC-002"]["message"]
    assert summary["counts"]["pending"] == 1

    # Bound node absent from JUnit (deselected): not_executed, never
    # silently pending.
    summary = summarize_case_results(payload, [])
    assert summary is not None
    assert summary["results"]["TC-001"]["status"] == "not_executed"
    assert "deselected" in summary["results"]["TC-001"]["message"]
    assert summary["counts"]["not_executed"] == 1
    assert summary["results"]["TC-002"]["status"] == "pending"


def test_plan_drops_marker_filter_for_unmarked_generated_file(
    tmp_path, monkeypatch  # type: ignore[no-untyped-def]
) -> None:
    """Already-applied pre-fix files (no marker) must not be deselected."""
    proj = _seeded(tmp_path, monkeypatch)
    runner = CliRunner()
    assert runner.invoke(cli, ["codegen", str(proj), "--no-ai"]).exit_code == 0
    assert runner.invoke(
        cli, ["codegen", str(proj), "--approve-all"]).exit_code == 0
    project = Project.load(str(proj), tmp_path)
    assert project is not None
    bundle = load_codegen(tmp_path, project.id)
    assert bundle is not None
    for test in bundle.tests:
        test.status = "applied"
    bundle.applied_branch = "asta/generated-tests-test"
    save_codegen(tmp_path, project.id, bundle)
    for gen_file in bundle.files:
        dest = proj / Path(*gen_file.path.split("/"))
        dest.parent.mkdir(parents=True, exist_ok=True)
        # Simulate a file applied before markers existed.
        content = "\n".join(
            line for line in gen_file.content.splitlines()
            if not line.startswith("pytestmark")
        )
        dest.write_text(content)
    # Existing unit-marked test so `-m unit` would normally be added.
    existing = proj / "backend" / "tests" / "unit" / "test_existing.py"
    existing.parent.mkdir(parents=True, exist_ok=True)
    existing.write_text(
        "import pytest\n\n\n@pytest.mark.unit\ndef test_existing():\n"
        "    assert True\n"
    )

    result = runner.invoke(
        cli, ["plan", str(proj), "--from-cases", "--name", "g3-fix-plan",
              "--no-ai", "--json"],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)["data"]
    assert "pytest_unit" in payload["included_checks"]
    plan = project.get_plan(tmp_path, payload["plan_revision"])
    assert plan is not None
    pytest_checks = [
        c for c in plan.get_included_checks()
        if c.capability_id == "pytest_unit"
    ]
    assert pytest_checks
    argv = pytest_checks[0].execution_spec.get("command_argv") or []
    pairs = list(zip(argv, argv[1:], strict=False))
    assert ("-m", "unit") not in pairs, argv
