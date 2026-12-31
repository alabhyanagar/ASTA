"""Data models for G4 defect reports (plan §3.4).

A defect is a deterministic record derived from a failed/error
per-case result. Severity is a labelled *suggestion* until the user
confirms an override (``severity_confirmed``, user-set only); status
``closed`` is likewise user-only. AI never decides severity, verdict,
or closure — ``ai_advisory`` is an optional labelled hint slot that
step 4 does not populate.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from asta.understand.models import utc_now_iso

DEFECT_SCHEMA_VERSION = "1.0"

Severity = Literal["critical", "high", "medium", "low"]
SEVERITIES: tuple[str, ...] = ("critical", "high", "medium", "low")
DefectStatus = Literal["open", "retest_passed", "still_failing", "closed"]
DEFECT_STATUSES: tuple[str, ...] = (
    "open", "retest_passed", "still_failing", "closed",
)


def normalize_failure_text(text: str) -> str:
    """Failure-signature normalization (triage-style + digit runs).

    UUIDs/hex/timestamps/ports collapse like triage
    ``_normalize_signature_text``; digit runs also collapse so the
    same assertion failing with different values (``assert 4 == 5``
    vs ``assert 3 == 5``) dedupes to one defect.
    """
    s = str(text or "").lower().strip()
    s = re.sub(
        r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
        "<uuid>", s)
    s = re.sub(r"\b[0-9a-f]{16,}\b", "<id>", s)
    s = re.sub(r"\d{4}-\d{2}-\d{2}[t ]\d{2}:\d{2}(:\d{2})?", "<ts>", s)
    s = re.sub(r":\d{2,5}\b", ":<port>", s)
    s = re.sub(r"\d+(?:\.\d+)?", "<n>", s)
    s = re.sub(r"\s+", " ", s)
    return s[:240].strip()


def defect_signature_for_row(row: dict[str, Any]) -> str:
    """Dedupe identity: stable case id + normalized failure signature.

    The report row carries no case ``signature()`` (step-2 interface),
    so the per-project stable ``case_id`` stands in for it; the same
    case failing a *different* way yields a different defect.
    """
    failure = (
        str(row.get("actual") or "").splitlines()[0]
        if row.get("actual") else ""
    ) or str(row.get("message") or "").splitlines()[0] \
        if row.get("message") else ""
    payload = "|".join([
        str(row.get("case_id") or ""),
        str(row.get("verdict") or ""),
        normalize_failure_text(failure),
    ])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class ReproStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: str
    input: str = ""


class DefectHistoryEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    verdict: str
    timestamp: str = Field(default_factory=utc_now_iso)
    note: str = ""


class DefectEnvironment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    plan_name: str | None = None
    plan_revision: int | None = None
    plan_hash: str | None = None
    check_id: str | None = None
    adapter: str | None = None
    branch: str | None = None
    commit: str | None = None
    asta_version: str = ""


class DefectAIAdvisory(BaseModel):
    """Optional root-cause hint; labelled, never deciding anything."""

    model_config = ConfigDict(extra="forbid")

    advisory_only: Literal[True] = True
    inferred: Literal[True] = True
    text: str = ""
    model: str = ""


class Defect(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    signature: str
    case_id: str
    use_case_id: str | None = None
    title: str
    severity_suggestion: Severity
    # User-confirmed override only; sync/AI must never set this.
    severity_confirmed: Severity | None = None
    status: DefectStatus = "open"
    first_seen_run: str
    last_seen_run: str
    history: list[DefectHistoryEntry] = Field(default_factory=list)
    preconditions: list[str] = Field(default_factory=list)
    steps: list[ReproStep] = Field(default_factory=list)
    concrete_inputs: dict[str, Any] = Field(default_factory=dict)
    expected: str | None = None
    expected_source: str | None = None
    expected_confirmed: bool = False
    actual: str | None = None
    failure_detail: str | None = None
    message: str = ""
    environment: DefectEnvironment
    evidence_refs: list[str] = Field(default_factory=list)
    triage_cluster_id: str | None = None
    ai_advisory: DefectAIAdvisory | None = None
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)

    @property
    def effective_severity(self) -> str:
        return self.severity_confirmed or self.severity_suggestion

    def to_dict(self) -> dict[str, Any]:
        data = self.model_dump()
        data["effective_severity"] = self.effective_severity
        return data


class DefectBundle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str = DEFECT_SCHEMA_VERSION
    project_id: str | None = None
    next_number: int = 1
    defects: list[Defect] = Field(default_factory=list)

    def by_id(self, defect_id: str) -> Defect | None:
        wanted = str(defect_id or "").strip().upper()
        for defect in self.defects:
            if defect.id.upper() == wanted:
                return defect
        return None

    def by_signature(self, signature: str) -> Defect | None:
        for defect in self.defects:
            if defect.signature == signature:
                return defect
        return None
