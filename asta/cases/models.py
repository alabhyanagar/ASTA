"""Data models for G2 structured test cases.

Test cases are design proposals: generated only from approved use cases,
reviewed/approved by the user before any test code exists (G3). Expected
results trace to evidence/spec or are flagged ``inferred`` — never hidden.
AI never decides pass/fail anywhere in this package.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from asta.understand.models import Confidence, Evidence, utc_now_iso

CASE_SCHEMA_VERSION = "1.0"

CaseType = Literal[
    "unit", "integration", "api", "system", "ui", "accessibility", "security",
    "regression", "exploratory", "usability", "acceptance",
]
CaseLevel = Literal["unit", "integration", "system", "acceptance"]
Technique = Literal[
    "equivalence", "boundary", "decision_table", "state_transition",
    "error_guessing", "use_case_scenario", "checklist", "mutation",
    "protocol", "async", "db_migration", "authz", "load", "dast", "iac",
    "mobile_test",
]
CaseStatus = Literal["proposed", "approved", "rejected", "edited"]
Execution = Literal["automated", "manual"]
ExpectedSource = Literal["evidence", "spec", "inferred"]
Box = Literal["white", "black", "grey"]

CASE_TYPES: tuple[str, ...] = (
    "unit", "integration", "api", "system", "ui", "accessibility", "security",
    "regression", "exploratory", "usability", "acceptance",
)
CASE_LEVELS: tuple[str, ...] = ("unit", "integration", "system", "acceptance")
TECHNIQUES: tuple[str, ...] = (
    "equivalence", "boundary", "decision_table", "state_transition",
    "error_guessing", "use_case_scenario", "checklist", "mutation",
    "protocol", "async", "db_migration", "authz", "load", "dast", "iac",
    "mobile_test",
)
MANUAL_TYPES: frozenset[str] = frozenset({"exploratory", "usability", "acceptance"})


class CaseStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: str
    input: str = ""


class Selection(BaseModel):
    """User-selected (or ASTA-proposed) type/level/technique selection."""

    model_config = ConfigDict(extra="forbid")

    types: list[str] = Field(default_factory=list)
    level: str | None = None
    techniques: list[str] = Field(default_factory=list)
    proposed: bool = False
    reasons: list[str] = Field(default_factory=list)


class TestCase(BaseModel):
    __test__ = False
    model_config = ConfigDict(extra="forbid")

    id: str
    use_case_id: str
    title: str
    type: CaseType
    level: CaseLevel
    technique: Technique
    box: Box = "black"
    preconditions: list[str] = Field(default_factory=list)
    steps: list[CaseStep] = Field(default_factory=list)
    expected_result: str = ""
    expected_source: ExpectedSource = "inferred"
    # G3 user-confirmed oracle: the user vouched for expected_result via
    # --confirm-expected, unlocking concrete value assertions in codegen.
    expected_confirmed: bool = False
    execution: Execution = "automated"
    evidence: list[Evidence] = Field(default_factory=list)
    confidence: Confidence = "medium"
    status: CaseStatus = "proposed"
    stale: bool = False
    project_id: str | None = None
    use_case_hash: str = ""

    def signature(self) -> str:
        """Stable identity for dedupe / regeneration status preservation."""
        payload = {
            "use_case_id": self.use_case_id,
            "type": self.type,
            "level": self.level,
            "technique": self.technique,
            "title": self.title.strip().lower(),
            "steps": [(s.action, s.input) for s in self.steps],
        }
        return hashlib.sha256(
            json.dumps(payload, sort_keys=True).encode()
        ).hexdigest()[:16]

    def oracle_fingerprint(self) -> str:
        """Identity + expected-result provenance, for codegen staleness.

        ``signature()`` intentionally excludes the expected result (so
        regeneration preserves review state); codegen binds to this
        instead so editing/confirming the oracle marks generated code
        stale.
        """
        payload = {
            "signature": self.signature(),
            "expected_result": self.expected_result,
            "expected_source": self.expected_source,
            "expected_confirmed": self.expected_confirmed,
        }
        return hashlib.sha256(
            json.dumps(payload, sort_keys=True).encode()
        ).hexdigest()[:16]

    def to_dict(self) -> dict:
        data = self.model_dump()
        data["evidence"] = [
            {**e.model_dump(), "citation": e.citation()} for e in self.evidence
        ]
        data["signature"] = self.signature()
        return data


class TestCaseBundle(BaseModel):
    __test__ = False
    model_config = ConfigDict(extra="forbid")

    schema_version: str = CASE_SCHEMA_VERSION
    project_id: str | None = None
    selection: Selection = Field(default_factory=Selection)
    mode: Literal["deterministic", "ai_enriched"] = "deterministic"
    notice: str | None = None
    cases: list[TestCase] = Field(default_factory=list)
    duplicates_skipped: int = 0
    capped: int = 0
    generated_at: str = Field(default_factory=utc_now_iso)

    def to_dict(self) -> dict:
        return {
            "schema_version": self.schema_version,
            "project_id": self.project_id,
            "selection": self.selection.model_dump(),
            "mode": self.mode,
            "notice": self.notice,
            "generated_at": self.generated_at,
            "count": len(self.cases),
            "approved_count": sum(1 for c in self.cases if c.status == "approved"),
            "manual_count": sum(1 for c in self.cases if c.execution == "manual"),
            "duplicates_skipped": self.duplicates_skipped,
            "capped": self.capped,
            "cases": [c.to_dict() for c in self.cases],
        }


def use_case_hash(use_case) -> str:  # type: ignore[no-untyped-def]
    payload = {
        "id": use_case.id,
        "title": use_case.title,
        "goal": use_case.goal,
        "flows": use_case.flows,
        "alternate_flows": use_case.alternate_flows,
        "evidence": [e.citation() for e in use_case.evidence],
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]


def _case_id_number(case_id: str) -> int:
    match = re.fullmatch(r"TC-(\d+)", case_id or "")
    return int(match.group(1)) if match else 0


def ensure_unique_case_ids(cases: list[TestCase]) -> bool:
    """Renumber duplicate/empty case ids in place; first occurrence wins.

    Returns True if any id changed. New ids continue above the highest
    existing TC number so they cannot collide with preserved ids.
    """
    seen: set[str] = set()
    next_seq = max((_case_id_number(c.id) for c in cases), default=0) + 1
    changed = False
    for case in cases:
        if case.id and case.id not in seen:
            seen.add(case.id)
            continue
        while f"TC-{next_seq:03d}" in seen:
            next_seq += 1
        case.id = f"TC-{next_seq:03d}"
        seen.add(case.id)
        next_seq += 1
        changed = True
    return changed
