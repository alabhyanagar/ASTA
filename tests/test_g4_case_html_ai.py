"""G4 step 3: HTML per-case section + optional AI narrative."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from jsonschema import Draft202012Validator

from asta.ai.advisor import narrate_case_results_with_ai
from asta.ai.prompts import CaseNarrativePayload
from asta.reporting import (
    REPORT_JSON_SCHEMA,
    ReportComposer,
    validate_case_narrative,
)
from tests.test_g4_case_report import CANARY, _fixture


class _FakeLLM:
    """Fake provider: returns a fixed payload or raises."""

    def __init__(self, payload: Any = None, error: Exception | None = None):
        self.payload = payload
        self.error = error
        self.calls: list[dict[str, Any]] = []

    def generate_structured(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return SimpleNamespace(parsed=self.payload, model="fake-model")


def _report(tmp_path: Path, narrative: dict | None = None) -> tuple[Any, dict]:
    _, summary, project = _fixture()
    composer = ReportComposer(tmp_path)
    report = composer.build_report(
        copy.deepcopy(summary), project,
        extra_canaries=(CANARY,), ai_case_narrative=narrative)
    Draft202012Validator(REPORT_JSON_SCHEMA).validate(report)
    return composer, report


def test_html_per_case_section(tmp_path: Path) -> None:
    composer, report = _report(tmp_path)
    page = composer.render_html(report)
    assert '<section class="test-cases-panel"' in page
    assert "<h2>Test Cases</h2>" in page
    assert "passed=1" in page and "total=7" in page
    # Grouped by use case; every case exactly once as a table row.
    assert "<h3>Use case UC-001</h3>" in page
    assert "<h3>Use case UC-002</h3>" in page
    for case_id in (f"TC-00{i}" for i in range(1, 8)):
        assert page.count(f"<td><code>{case_id}</code></td>") == 1
    # Verdict badges incl. manual/pending/not_executed.
    for verdict in ("passed", "failed", "error", "skipped", "manual",
                    "pending", "not_executed"):
        assert f'class="status status-{verdict}"' in page
    # Flags: weak/inferred, user-confirmed, declined.
    assert "weak assertions" in page
    assert "expected inferred" in page
    assert "expected user-confirmed" in page
    assert "codegen declined" in page
    # Details expansion: passed compact, others open.
    assert page.count("<details><summary>Details</summary>") == 1
    assert page.count("<details open><summary>Details</summary>") == 6
    # Expected vs actual, steps, evidence citation, failure detail.
    assert "result == 5" in page
    assert "assert 4 == 5" in page
    assert "backend/app.py:3" in page
    assert "Failure detail:" in page
    assert "codegen declined: no concretizable inputs" in page
    assert "manual checklist (never automated)" in page
    assert "1.500s" in page
    assert CANARY not in page
    # Deterministic re-render.
    assert composer.render_html(report) == page


def test_html_no_cases_no_section(tmp_path: Path) -> None:
    _, summary, project = _fixture()
    summary = {k: v for k, v in summary.items() if k != "case_results"}
    composer = ReportComposer(tmp_path)
    report = composer.build_report(summary, project)
    assert '<section class="test-cases-panel"' not in composer.render_html(report)


def test_validate_case_narrative_numbers(tmp_path: Path) -> None:
    _, report = _report(tmp_path)
    section = report["test_cases"]
    # Counts are all 1, total 7: those numbers (and case ids) pass.
    assert validate_case_narrative(
        "1 passed and 1 failed of 7 cases; TC-005 failed.",
        section, ["TC-005"]) is None
    # Hallucinated count / percentage / unknown citation reject.
    assert "does not match" in validate_case_narrative(
        "3 passed of 7 cases.", section, [])
    assert "does not match" in validate_case_narrative(
        "50 percent passed.", section, [])
    assert "unknown case" in validate_case_narrative(
        "1 failed.", section, ["TC-999"])
    assert validate_case_narrative("  ", section, []) == "empty narrative"


def test_ai_narrative_valid_fake_provider(tmp_path: Path) -> None:
    composer, report = _report(tmp_path)
    fake = _FakeLLM(CaseNarrativePayload(
        narrative="1 of 7 cases passed; TC-005 failed against a "
                  "user-confirmed expectation and 1 case is pending.",
        cited_case_ids=["TC-005", "TC-003"]))
    payload = narrate_case_results_with_ai(
        report, llm_client=fake, ai_enabled=True)
    assert payload is not None
    assert payload["status"] == "accepted"
    assert payload["advisory_only"] is True
    assert payload["inferred"] is True
    assert payload["model"] == "fake-model"
    assert fake.calls and fake.calls[0]["response_model"] is CaseNarrativePayload

    _, with_ai = _report(tmp_path, narrative=payload)
    assert with_ai["test_cases"]["ai_narrative"]["status"] == "accepted"
    page = composer.render_html(with_ai)
    assert "AI Case Narrative (Inferred" in page
    assert "Advisory Only" in page and "fake-model" in page
    md = composer.render_markdown(with_ai)
    assert "AI Case Narrative (Inferred" in md
    assert CANARY not in json.dumps(with_ai)


def test_ai_narrative_hallucinated_rejected(tmp_path: Path) -> None:
    composer, report = _report(tmp_path)
    fake = _FakeLLM(CaseNarrativePayload(
        narrative="42 of 7 cases passed with flying colours.",
        cited_case_ids=["TC-001"]))
    payload = narrate_case_results_with_ai(
        report, llm_client=fake, ai_enabled=True)
    assert payload is not None
    assert payload["status"] == "rejected"
    assert payload["narrative"] == ""
    assert "deterministic" in payload["notice"]

    _, with_ai = _report(tmp_path, narrative=payload)
    assert with_ai["test_cases"]["ai_narrative"]["status"] == "rejected"
    page = composer.render_html(with_ai)
    assert "42 of 7" not in page
    assert "deterministic per-case counts" in page
    assert "deterministic per-case counts" in composer.render_markdown(with_ai)


def test_ai_narrative_provider_failure_fallback(tmp_path: Path) -> None:
    _, report = _report(tmp_path)
    fake = _FakeLLM(error=RuntimeError("provider down"))
    payload = narrate_case_results_with_ai(
        report, llm_client=fake, ai_enabled=True)
    assert payload is not None
    assert payload["status"] == "unavailable"
    assert "RuntimeError" in payload["notice"]
    _, with_ai = _report(tmp_path, narrative=payload)
    assert with_ai["test_cases"]["ai_narrative"]["status"] == "unavailable"


def test_ai_narrative_never_default_on(tmp_path: Path) -> None:
    _, report = _report(tmp_path)
    fake = _FakeLLM(CaseNarrativePayload(narrative="1 passed."))
    # Not enabled / no client / no case section -> None, no provider call.
    assert narrate_case_results_with_ai(
        report, llm_client=fake, ai_enabled=False) is None
    assert narrate_case_results_with_ai(
        report, llm_client=None, ai_enabled=True) is None
    assert narrate_case_results_with_ai(
        {"checks": []}, llm_client=fake, ai_enabled=True) is None
    assert fake.calls == []
    # No narrative key at all in a plain deterministic report.
    assert "ai_narrative" not in report["test_cases"]


def test_build_report_revalidates_and_redacts_narrative(
        tmp_path: Path) -> None:
    # Caller-supplied "accepted" payload with hallucinated numbers is
    # rejected at build time; secrets in accepted text are redacted.
    _, rejected = _report(tmp_path, narrative={
        "status": "accepted", "narrative": "99 cases passed.",
        "cited_case_ids": [], "model": "x", "notice": None,
        "advisory_only": True, "inferred": True})
    assert rejected["test_cases"]["ai_narrative"]["status"] == "rejected"
    assert "99 cases" not in json.dumps(rejected)

    _, accepted = _report(tmp_path, narrative={
        "status": "accepted",
        "narrative": "1 case failed; token=abcsecretxyz leaked.",
        "cited_case_ids": ["TC-005"], "model": "x", "notice": None,
        "advisory_only": False, "inferred": False})
    narrative = accepted["test_cases"]["ai_narrative"]
    assert narrative["status"] == "accepted"
    assert narrative["advisory_only"] is True  # forced labelling
    assert "abcsecretxyz" not in json.dumps(accepted)
