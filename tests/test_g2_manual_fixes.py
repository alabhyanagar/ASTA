"""G2 manual-testing fixes: unique ids, route bodies, review, mapping."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from types import SimpleNamespace

from click.testing import CliRunner

from asta.cases.generate import generate_cases
from asta.cases.models import Selection, TestCase, TestCaseBundle
from asta.cases.plan import map_cases_to_checks
from asta.cases.service import generate_case_bundle
from asta.cases.storage import load_cases, save_cases
from asta.cli import cli
from asta.context_extractor import RouteContract, SchemaContract
from asta.understand.models import (
    CodeIndex,
    Evidence,
    IndexedFile,
    UseCase,
    UseCaseBundle,
)
from asta.understand.storage import save_index, save_use_cases

REPO = Path(__file__).resolve().parents[1]
FIXTURE = REPO / "ASTA_Smoke_Fixtures" / "projects" / "passing_python"


def _index() -> CodeIndex:
    return CodeIndex(
        project_id="proj_1", index_hash="abc",
        files=[IndexedFile(
            path="backend/app.py", language="python",
            routes=[
                RouteContract(method="GET", path="/health", handler="health",
                              framework="fastapi", source_file="backend/app.py"),
                RouteContract(method="POST", path="/calc", handler="calculate",
                              framework="fastapi", source_file="backend/app.py",
                              request_schema="CalcRequest"),
            ],
            schemas=[SchemaContract(
                name="CalcRequest", kind="pydantic", source_file="backend/app.py",
                fields=[{"name": "a", "type": "float"},
                        {"name": "b", "type": "float"}],
            )],
        )],
    )


def _uc(uc_id: str, title: str, route: str, symbol: str) -> UseCase:
    return UseCase(
        id=uc_id, title=title, goal=f"{route} via {symbol}",
        flows=[f"Call {route}", "Verify response"],
        evidence=[Evidence(file="backend/app.py", symbol=symbol, route=route)],
        confidence="high", status="approved", project_id="proj_1",  # type: ignore[arg-type]
    )


def _seed(tmp_path: Path) -> None:
    save_use_cases(tmp_path, "proj_1", UseCaseBundle(
        project_id="proj_1",
        use_cases=[
            _uc("UC-001", "Check Health", "GET /health", "health"),
            _uc("UC-002", "Perform Calculation", "POST /calc", "calculate"),
        ],
    ))
    save_index(tmp_path, "proj_1", _index())


class _Project:
    id = "proj_1"
    name = "polycalc"


def test_get_route_has_no_body_validation_cases() -> None:
    health = _uc("UC-001", "Check Health", "GET /health", "health")
    sel = Selection(types=["api"], techniques=["equivalence", "error_guessing"])
    cases, _, _ = generate_cases([health], sel, index=_index())
    titles = " ".join(c.title.lower() for c in cases)
    assert "valid request succeeds" in titles
    assert "missing required field" not in titles
    assert "wrong field type" not in titles
    assert "malformed payload" not in titles


def test_post_route_keeps_body_validation_cases() -> None:
    calc = _uc("UC-002", "Perform Calculation", "POST /calc", "calculate")
    sel = Selection(types=["api"], techniques=["equivalence"])
    cases, _, _ = generate_cases([calc], sel, index=_index())
    titles = " ".join(c.title.lower() for c in cases)
    assert "missing required field rejected" in titles
    assert "wrong field type rejected" in titles


def test_ids_unique_across_selection_change_and_stable(tmp_path) -> None:  # type: ignore[no-untyped-def]
    _seed(tmp_path)
    first = generate_case_bundle(
        tmp_path, _Project(),
        selection=Selection(types=["api"], techniques=["equivalence"]),
    )
    api_ids = {c.signature(): c.id for c in first.cases}
    assert len({c.id for c in first.cases}) == len(first.cases)

    second = generate_case_bundle(
        tmp_path, _Project(),
        selection=Selection(types=["unit", "api"],
                            techniques=["boundary", "equivalence"]),
    )
    ids = [c.id for c in second.cases]
    assert len(set(ids)) == len(ids), ids
    # Unchanged api cases keep their original ids.
    for case in second.cases:
        if case.signature() in api_ids:
            assert case.id == api_ids[case.signature()]

    third = generate_case_bundle(
        tmp_path, _Project(),
        selection=Selection(types=["unit", "api"],
                            techniques=["boundary", "equivalence"]),
    )
    assert {c.signature(): c.id for c in third.cases} == {
        c.signature(): c.id for c in second.cases
    }


def test_load_migrates_duplicate_ids(tmp_path) -> None:  # type: ignore[no-untyped-def]
    bundle = TestCaseBundle(cases=[
        TestCase(id="TC-001", use_case_id="UC-001", title="Unit case",
                 type="unit", level="unit", technique="equivalence"),
        TestCase(id="TC-001", use_case_id="UC-001", title="API case",
                 type="api", level="system", technique="equivalence"),
        TestCase(id="TC-002", use_case_id="UC-001", title="Other",
                 type="api", level="system", technique="boundary"),
    ])
    save_cases(tmp_path, "proj_1", bundle)
    loaded = load_cases(tmp_path, "proj_1")
    assert loaded is not None
    ids = [c.id for c in loaded.cases]
    assert len(set(ids)) == 3
    assert ids[0] == "TC-001" and ids[2] == "TC-002"


def test_review_actions_do_not_regenerate_or_replay_notice(
    tmp_path, monkeypatch  # type: ignore[no-untyped-def]
) -> None:
    proj = tmp_path / "proj"
    shutil.copytree(FIXTURE, proj, ignore=shutil.ignore_patterns("__pycache__"))
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    assert runner.invoke(
        cli, ["understand", str(proj), "--confirm-ownership", "--no-ai"]
    ).exit_code == 0
    assert runner.invoke(cli, ["usecases", str(proj), "--approve-all"]).exit_code == 0
    assert runner.invoke(cli, ["cases", str(proj), "--no-ai"]).exit_code == 0

    # Simulate a stored generation notice (e.g. AI fallback message).
    from asta.cases.storage import cases_dir

    stored = next((tmp_path / ".asta" / "projects").glob("*/cases/cases.json"))
    data = json.loads(stored.read_text(encoding="utf-8"))
    data["notice"] = "AI test-case enrichment skipped (boom)"
    generated_at = data["generated_at"]
    stored.write_text(json.dumps(data), encoding="utf-8")
    assert cases_dir(tmp_path, "x").name == "cases"

    for args in (["--list"], ["--approve-all"], ["--show", "TC-001"]):
        result = runner.invoke(cli, ["cases", str(proj), *args])
        assert result.exit_code == 0, result.output
        assert "enrichment skipped" not in result.output
    after = json.loads(stored.read_text(encoding="utf-8"))
    assert after["generated_at"] == generated_at
    assert all(c["status"] == "approved" for c in after["cases"])


def test_mapping_reasons_explain_pending() -> None:
    bundle = TestCaseBundle(cases=[
        TestCase(id="TC-001", use_case_id="UC-001", title="Unit case",
                 type="unit", level="unit", technique="equivalence",
                 status="approved"),
        TestCase(id="TC-002", use_case_id="UC-001", title="API case",
                 type="api", level="system", technique="equivalence",
                 status="approved"),
    ])
    included = [SimpleNamespace(capability_id="pytest_unit", test_type="unit",
                                state="included", reason="")]
    all_checks = included + [SimpleNamespace(
        capability_id="schemathesis_api", test_type="api",
        state="awaiting_authorization", reason="API target not authorized",
    )]
    result = map_cases_to_checks(bundle, included, all_checks)
    assert result["mapping"]["TC-001"] == ["pytest_unit"]
    assert result["mapping"]["TC-002"] == []
    assert result["pending_case_ids"] == ["TC-002"]
    assert "awaiting_authorization" in result["reasons"]["TC-002"]
    assert "no included api check" in result["reasons"]["TC-002"]
