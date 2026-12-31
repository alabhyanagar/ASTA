"""G2 step 3: AI enrichment citation/inferred enforcement (fake provider)."""

from __future__ import annotations

from types import SimpleNamespace

from asta.cases.enrich import _AICase, _AICasesPayload, enrich_cases_with_ai
from asta.cases.generate import generate_cases
from asta.cases.models import Selection
from asta.understand.models import Evidence, UseCase


def _uc() -> UseCase:
    return UseCase(
        id="UC-002", title="Perform Calculation", goal="POST /calc",
        flows=["Call POST /calc"],
        evidence=[Evidence(file="backend/app.py", line_start=33, route="POST /calc")],
        confidence="high", status="approved", project_id="proj_1",
    )


class FakeClient:
    def __init__(self, payload=None, fail=False):  # type: ignore[no-untyped-def]
        self.payload = payload
        self.fail = fail

    def generate_structured(self, **kwargs):  # type: ignore[no-untyped-def]
        if self.fail:
            raise RuntimeError("503 unavailable")
        return SimpleNamespace(parsed=self.payload)


def _deterministic():  # type: ignore[no-untyped-def]
    cases, _, _ = generate_cases(
        [_uc()], Selection(types=["api"], techniques=["equivalence"])
    )
    return cases


def test_ai_adds_cited_case_and_drops_uncited() -> None:
    payload = _AICasesPayload(cases=[
        _AICase(use_case_id="UC-002", title="Overflow result rejected",
                type="api", technique="boundary",
                steps=["POST /calc"], input="a=1e308, b=1e308, operation=add",
                expected_result="Overflow error", expected_source="inferred"),
        _AICase(use_case_id="UC-999", title="Invented feature",
                type="api", technique="equivalence",
                expected_result="Works", expected_source="evidence"),
        _AICase(use_case_id="UC-002", title="Bad pairing",
                type="accessibility", technique="boundary",
                expected_result="x"),
    ])
    cases, notice = enrich_cases_with_ai(
        _deterministic(), [_uc()], FakeClient(payload)
    )
    assert notice is None
    titles = [c.title for c in cases]
    assert "Overflow result rejected" in titles
    assert "Invented feature" not in titles and "Bad pairing" not in titles


def test_ai_failure_falls_back_with_notice() -> None:
    base = _deterministic()
    cases, notice = enrich_cases_with_ai(base, [_uc()], FakeClient(fail=True))
    assert cases == base and notice and "skipped" in notice


def test_ai_no_cited_cases_falls_back() -> None:
    base = _deterministic()
    payload = _AICasesPayload(cases=[
        _AICase(use_case_id="UC-999", title="Nope", type="api",
                technique="equivalence", expected_result="x"),
    ])
    cases, notice = enrich_cases_with_ai(base, [_uc()], FakeClient(payload))
    assert cases == base and notice and "no cited" in notice
