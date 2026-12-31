"""G2 step 1: case model, storage, selection validation matrix."""

from __future__ import annotations

import pytest

from asta.cases.models import CaseStep, Selection, TestCase, TestCaseBundle
from asta.cases.selection import parse_csv, propose_selection, validate_selection
from asta.cases.storage import load_cases, save_cases
from asta.understand.models import Evidence, UseCase


def test_valid_selection_passes() -> None:
    sel = Selection(types=["unit", "api"], techniques=["boundary", "equivalence"])
    assert validate_selection(sel) is sel


def test_invalid_technique_type_rejected_with_rule() -> None:
    sel = Selection(types=["accessibility"], techniques=["boundary"])
    with pytest.raises(ValueError, match="cannot design cases for any selected type"):
        validate_selection(sel)


def test_invalid_level_rejected() -> None:
    sel = Selection(types=["unit"], level="acceptance", techniques=["equivalence"])
    with pytest.raises(ValueError, match="cannot be designed at level 'acceptance'"):
        validate_selection(sel)


def test_unknown_values_rejected() -> None:
    with pytest.raises(ValueError, match="Unknown testing type 'perf'"):
        validate_selection(Selection(types=["perf"]))
    with pytest.raises(ValueError, match="Unknown design technique"):
        validate_selection(Selection(types=["unit"], techniques=["magic"]))


def test_checklist_only_manual_types() -> None:
    with pytest.raises(ValueError, match="checklist"):
        validate_selection(Selection(types=["unit"], techniques=["checklist"]))
    validate_selection(Selection(types=["exploratory"], techniques=["checklist"]))


def test_parse_csv_power_shell_style() -> None:
    assert parse_csv(["unit,api", "ui"]) == ["unit", "api", "ui"]
    assert parse_csv(["State Transition"]) == ["state_transition"]


def test_propose_selection_from_route_evidence() -> None:
    uc = UseCase(
        id="UC-001", title="Calculate", flows=["Call POST /calc"],
        evidence=[Evidence(file="backend/app.py", line_start=33, route="POST /calc")],
        status="approved",
    )
    sel = propose_selection([uc])
    assert "api" in sel.types and sel.proposed and sel.reasons
    validate_selection(sel)


def test_storage_round_trip(tmp_path) -> None:  # type: ignore[no-untyped-def]
    bundle = TestCaseBundle(
        project_id="proj_1",
        selection=Selection(types=["api"], techniques=["boundary"]),
        cases=[TestCase(
            id="TC-001", use_case_id="UC-001", title="Zero boundary",
            type="api", level="system", technique="boundary",
            steps=[CaseStep(action="POST /calc", input="a=0")],
            expected_result="Result returned", expected_source="inferred",
        )],
    )
    save_cases(tmp_path, "proj_1", bundle)
    loaded = load_cases(tmp_path, "proj_1")
    assert loaded is not None and loaded.cases[0].id == "TC-001"
    assert loaded.to_dict()["count"] == 1
    assert load_cases(tmp_path, "proj_missing") is None
