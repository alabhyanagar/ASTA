"""G2 step 2: deterministic generators, dedupe/caps, service."""

from __future__ import annotations

import pytest

from asta.cases.generate import generate_cases
from asta.cases.models import Selection
from asta.cases.service import export_cases, generate_case_bundle
from asta.context_extractor import RouteContract, SchemaContract
from asta.understand.models import CodeIndex, Evidence, IndexedFile, UseCase, UseCaseBundle
from asta.understand.storage import save_index, save_use_cases


def _polycalc_index() -> CodeIndex:
    return CodeIndex(
        project_id="proj_1", index_hash="abc",
        files=[IndexedFile(
            path="backend/app.py", language="python",
            routes=[RouteContract(method="POST", path="/calc", handler="calculate",
                                  framework="fastapi", source_file="backend/app.py",
                                  request_schema="CalcRequest")],
            schemas=[SchemaContract(
                name="CalcRequest", kind="pydantic", source_file="backend/app.py",
                fields=[{"name": "operation", "type": "str"},
                        {"name": "a", "type": "float"},
                        {"name": "b", "type": "float"}],
            )],
        )],
    )


def _uc(status: str = "approved") -> UseCase:
    return UseCase(
        id="UC-002", title="Perform Calculation", goal="POST /calc via calculate",
        flows=["Call POST /calc", "Verify response"],
        evidence=[Evidence(file="backend/app.py", line_start=33, symbol="calculate",
                           route="POST /calc")],
        confidence="high", status=status, project_id="proj_1",  # type: ignore[arg-type]
    )


def test_boundary_equivalence_cases_for_numeric_schema() -> None:
    sel = Selection(types=["api"], techniques=["boundary", "equivalence"])
    cases, dup, capped = generate_cases([_uc()], sel, index=_polycalc_index())
    titles = " ".join(c.title.lower() for c in cases)
    assert "zero" in titles and "positive" in titles and "valid request" in titles
    assert all(c.expected_source in {"evidence", "inferred"} for c in cases)
    assert any(c.expected_source == "inferred" for c in cases)
    assert cases[0].id == "TC-001"


def test_only_approved_use_cases() -> None:
    sel = Selection(types=["api"], techniques=["equivalence"])
    with pytest.raises(ValueError, match="No approved use cases"):
        generate_cases([_uc(status="proposed")], sel, index=_polycalc_index())


def test_manual_cases_never_automated() -> None:
    sel = Selection(types=["exploratory", "acceptance"], techniques=["checklist"])
    cases, _, _ = generate_cases([_uc()], sel, index=_polycalc_index())
    assert cases and all(c.execution == "manual" for c in cases)


def test_error_guessing_divide_by_zero_and_cap() -> None:
    sel = Selection(types=["api", "system"], techniques=["error_guessing"])
    cases, _, _ = generate_cases([_uc()], sel, index=_polycalc_index())
    assert any("division by zero" in c.title.lower() for c in cases)
    assert sum(1 for c in cases if c.technique == "error_guessing") <= 3


def test_service_preserves_review_state_and_exports(tmp_path) -> None:  # type: ignore[no-untyped-def]
    save_use_cases(tmp_path, "proj_1", UseCaseBundle(
        project_id="proj_1", use_cases=[_uc()]))
    save_index(tmp_path, "proj_1", _polycalc_index())

    class Project:
        id = "proj_1"
        name = "polycalc"

    bundle = generate_case_bundle(tmp_path, Project())
    assert bundle.cases and bundle.selection.proposed
    first_id = bundle.cases[0].id
    from asta.cases.service import set_case_status

    set_case_status(tmp_path, "proj_1", first_id, "approved")
    again = generate_case_bundle(tmp_path, Project())
    approved = [c for c in again.cases if c.status == "approved"]
    assert approved and approved[0].id == first_id
    assert "TC-" in export_cases(again, "csv")
    assert "# Test Cases" in export_cases(again, "md")
