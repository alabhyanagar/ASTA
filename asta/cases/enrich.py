"""AI enrichment for G2 test cases (step 3).

AI may expand coverage and improve titles/steps, but every added case must
reference an approved use case id; expected results without evidence are
forced to ``inferred``. On any provider failure the deterministic cases are
returned with a clear notice — never raises, never fake-automates manual work.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from asta.cases.models import MANUAL_TYPES, CaseStep, TestCase, use_case_hash
from asta.cases.selection import TECHNIQUE_TYPES, box_for, level_for
from asta.understand.models import UseCase


class _AICase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    use_case_id: str
    title: str
    type: str = "system"
    technique: str = "use_case_scenario"
    steps: list[str] = Field(default_factory=list)
    input: str = ""
    expected_result: str = ""
    expected_source: str = "inferred"


class _AICasesPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cases: list[_AICase] = Field(default_factory=list)


def enrich_cases_with_ai(
    cases: list[TestCase],
    approved_use_cases: list[UseCase],
    llm_client: Any,
    *,
    confirm_remote_cb: Any = None,
) -> tuple[list[TestCase], str | None]:
    if not approved_use_cases:
        return cases, None
    from asta.ai.provider import AITask

    listing = "\n".join(
        f"- {uc.id}: {uc.title} ({uc.goal}) flows={uc.flows} "
        f"evidence={[e.citation() for e in uc.evidence]}"
        for uc in approved_use_cases
    )
    existing = "\n".join(f"- {c.use_case_id}: {c.title}" for c in cases)
    try:
        result = llm_client.generate_structured(
            task=AITask.CASE_DESIGN,
            system_prompt=(
                "You are a software tester designing test cases from approved "
                "use cases. Propose additional cases only; every case MUST "
                "reference a use_case_id from the list. Never invent behaviour. "
                "Mark expected_source 'evidence' only when the expected result "
                "is directly supported by the cited evidence, else 'inferred'."
            ),
            user_prompt=(
                "Design additional test cases. Return JSON {cases: "
                "[{use_case_id, title, type, technique, steps, input, "
                "expected_result, expected_source}]}. Existing cases are in "
                "the context; do not repeat them."
            ),
            response_model=_AICasesPayload,
            untrusted_context=listing + "\nExisting cases:\n" + existing,
            confirm_remote_cb=confirm_remote_cb,
        )
    except Exception as exc:
        return cases, (
            f"AI test-case enrichment skipped ({exc}); "
            "showing deterministic cases."
        )
    by_id = {uc.id: uc for uc in approved_use_cases}
    seen = {c.signature() for c in cases}
    added: list[TestCase] = []
    for item in result.parsed.cases:
        uc = by_id.get(item.use_case_id)
        if uc is None:
            continue  # uncited: dropped, never presented as fact
        case_type = item.type if item.type in TECHNIQUE_TYPES.get(
            item.technique, frozenset()
        ) else None
        if case_type is None:
            continue  # invalid type/technique pairing
        # Evidence-backed expectations require actual evidence on the use case.
        source = item.expected_source
        if source not in {"evidence", "spec", "inferred"} or (
            source == "evidence" and not uc.evidence
        ):
            source = "inferred"
        steps = [CaseStep(action=s) for s in item.steps] or [
            CaseStep(action=uc.goal or uc.title, input=item.input)
        ]
        if item.input and steps and not steps[0].input:
            steps[0].input = item.input
        case = TestCase(
            id="",
            use_case_id=uc.id,
            title=item.title,
            type=case_type,  # type: ignore[arg-type]
            level=level_for(case_type, None),  # type: ignore[arg-type]
            technique=item.technique,  # type: ignore[arg-type]
            box=box_for(case_type),  # type: ignore[arg-type]
            preconditions=list(uc.preconditions),
            steps=steps,
            expected_result=item.expected_result,
            expected_source=source,  # type: ignore[arg-type]
            execution="manual" if case_type in MANUAL_TYPES else "automated",
            evidence=list(uc.evidence),
            confidence="medium" if source != "inferred" else "low",
            project_id=uc.project_id,
            use_case_hash=use_case_hash(uc),
        )
        if case.signature() in seen:
            continue
        seen.add(case.signature())
        added.append(case)
    if not added:
        return cases, (
            "AI test-case enrichment returned no cited cases; "
            "showing deterministic cases."
        )
    return cases + added, None
