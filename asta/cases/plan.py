"""Case-plan composition (G2 step 5): approved cases -> execution plan detail.

Approved cases are the primary plan the user reads; existing deterministic
checks are execution detail mapped to the cases they will execute. Manual
cases and automatable cases with no executable check yet (code arrives in
G3) are listed as manual/pending — never silently dropped.
"""

from __future__ import annotations

from typing import Any

from asta.cases.models import TestCaseBundle

# Case type -> plan check test_types that can execute it.
CASE_TYPE_TO_CHECK_TYPES: dict[str, tuple[str, ...]] = {
    "unit": ("unit",),
    "integration": ("integration",),
    "api": ("api",),
    "system": ("system", "ui", "api"),
    "ui": ("ui",),
    "accessibility": ("accessibility",),
    "security": ("security",),
    "regression": ("unit", "integration", "api", "system", "ui", "regression"),
}
CATALOGUE_TYPES = frozenset(CASE_TYPE_TO_CHECK_TYPES)


def approved_cases(bundle: TestCaseBundle) -> list:
    return [c for c in bundle.cases if c.status == "approved"]


def case_plan_payload(bundle: TestCaseBundle) -> dict[str, Any]:
    """Hash-bound payload stored in plan provenance."""
    approved = approved_cases(bundle)
    if not approved:
        raise ValueError(
            "No approved test cases. Run 'asta cases <project>' and approve "
            "cases with 'asta cases <project> --approve-all' first."
        )
    return {
        "selection": bundle.selection.model_dump(),
        "case_ids": [c.id for c in approved],
        "cases": [
            {
                "id": c.id,
                "use_case_id": c.use_case_id,
                "title": c.title,
                "type": c.type,
                "level": c.level,
                "technique": c.technique,
                "execution": c.execution,
                "signature": c.signature(),
            }
            for c in approved
        ],
        "manual_case_ids": [c.id for c in approved if c.execution == "manual"],
        "rejected_case_ids": [
            c.id for c in bundle.cases if c.status == "rejected"
        ],
    }


def scope_types_from_cases(bundle: TestCaseBundle) -> list[str]:
    types: list[str] = []
    for case in approved_cases(bundle):
        if case.execution == "automated" and case.type in CATALOGUE_TYPES:
            if case.type not in types:
                types.append(case.type)
    return types


def map_cases_to_checks(
    bundle: TestCaseBundle,
    included_checks: list[Any],
    all_checks: list[Any] | None = None,
) -> dict[str, Any]:
    """Map each approved case to included checks, or manual/pending.

    Deterministic rule: a case maps to every *included* check whose
    test_type matches the case type (CASE_TYPE_TO_CHECK_TYPES). Pending
    cases carry an explicit reason so the plan never looks arbitrary.
    """
    mapping: dict[str, list[str]] = {}
    reasons: dict[str, str] = {}
    manual: list[str] = []
    pending: list[str] = []
    included_types = sorted({c.test_type for c in included_checks})
    for case in approved_cases(bundle):
        if case.execution == "manual":
            manual.append(case.id)
            mapping[case.id] = []
            reasons[case.id] = "manual checklist (never automated)"
            continue
        wanted = CASE_TYPE_TO_CHECK_TYPES.get(case.type, ())
        checks = [
            c.capability_id for c in included_checks if c.test_type in wanted
        ]
        mapping[case.id] = checks
        if checks:
            reasons[case.id] = (
                f"{case.type} case -> included {case.type} check(s)"
            )
        else:
            pending.append(case.id)
            blockers = [
                c for c in (all_checks or [])
                if c.test_type in wanted
                and getattr(c, "state", "") != "included"
            ]
            if blockers:
                detail = "; ".join(
                    f"{c.capability_id}: {c.state}"
                    + (f" ({c.reason})" if getattr(c, "reason", "") else "")
                    for c in blockers
                )
                reasons[case.id] = (
                    f"pending — no included {case.type} check in this plan; "
                    f"{detail}. Case code arrives in G3."
                )
            else:
                reasons[case.id] = (
                    f"pending — no included {case.type} check in this plan "
                    f"(included check types: "
                    f"{', '.join(included_types) or 'none'}); "
                    "case code arrives in G3."
                )
    return {
        "mapping": mapping,
        "reasons": reasons,
        "manual_case_ids": manual,
        "pending_case_ids": pending,
    }
