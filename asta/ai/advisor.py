"""AI advisory helpers for test planning and failure diagnosis (ASTA-230, M2d).

All functions fail closed / degrade cleanly to ``None`` when AI is disabled,
unconfigured, or unreachable (UC-06), and never alter deterministic verdicts or
allowlisted container commands.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from asta.ai.prompts import (
    CaseNarrativePayload,
    PlanAdvisoryPayload,
    ReportDiagnosisPayload,
    build_case_narrative_prompts,
    build_plan_recommend_prompts,
    build_report_diagnose_prompts,
)
from asta.ai.provider import AITask

logger = logging.getLogger(__name__)

_VALID_SCOPE_TYPES = frozenset({"unit", "integration", "api", "ui", "accessibility", "security"})
_VALID_RISK_LEVELS = frozenset({"low", "medium", "high", "critical"})


def _collect_valid_report_evidence_ids(report_dict: dict[str, Any]) -> set[str]:
    """Collect every real check_id, check_key, and artifact_id present in the report."""
    valid_ids: set[str] = set()
    for check in report_dict.get("checks") or []:
        if not isinstance(check, dict):
            continue
        for key in ("check_id", "check_key", "capability_id"):
            val = check.get(key)
            if isinstance(val, str) and val.strip():
                valid_ids.add(val.strip())
        for attempt in check.get("attempts") or []:
            if not isinstance(attempt, dict):
                continue
            for ev in attempt.get("evidence") or []:
                if isinstance(ev, dict):
                    art_id = ev.get("artifact_id")
                    if isinstance(art_id, str) and art_id.strip():
                        valid_ids.add(art_id.strip())
    return valid_ids


def recommend_plan_with_ai(
    *,
    stacks: list[str],
    oracles: list[Any] | None = None,
    gaps: list[dict[str, Any]] | None = None,
    latest_failures: list[dict[str, Any]] | None = None,
    context_bundle: Any = None,
    llm_client: Any = None,
    ai_enabled: bool = False,
    confirm_remote_cb: Callable[[Any], bool] | None = None,
    intake_mode: str = "local",
) -> PlanAdvisoryPayload | None:
    """Return a non-authoritative AI plan recommendation, or ``None`` on fallback."""
    if not ai_enabled or llm_client is None:
        return None

    normalized_oracles: list[dict[str, Any]] | None = None
    if oracles:
        normalized_oracles = [
            item.model_dump() if hasattr(item, "model_dump") else dict(item)
            for item in oracles
        ]

    spec = build_plan_recommend_prompts(
        stacks=stacks,
        oracles=normalized_oracles,
        gaps=gaps,
        latest_failures=latest_failures,
        context_bundle=context_bundle,
    )
    try:
        result = llm_client.generate_structured(
            task=AITask.PLAN_RECOMMEND,
            system_prompt=spec.system_prompt,
            user_prompt=spec.user_prompt,
            response_model=PlanAdvisoryPayload,
            untrusted_context=spec.untrusted_context,
            confirm_remote_cb=confirm_remote_cb,
        )
        parsed = result.parsed
        if not isinstance(parsed, PlanAdvisoryPayload):
            parsed = PlanAdvisoryPayload.model_validate(parsed)
        # Black-box projects have no source: unit/integration/security
        # scopes cannot run, so never recommend them (manual-testing bug).
        allowed_scopes = (
            {"ui", "accessibility", "api"}
            if intake_mode == "black_box"
            else _VALID_SCOPE_TYPES
        )
        filtered_scopes = [
            s.strip().lower()
            for s in parsed.recommended_scope_types
            if isinstance(s, str) and s.strip().lower() in allowed_scopes
        ]
        if intake_mode == "black_box" and not filtered_scopes:
            filtered_scopes = ["ui", "accessibility"]
        risk = (parsed.recommended_risk_approval or "low").strip().lower()
        if risk not in _VALID_RISK_LEVELS:
            risk = "low"
        return parsed.model_copy(
            update={
                "recommended_scope_types": list(dict.fromkeys(filtered_scopes)),
                "recommended_risk_approval": risk,
            }
        )
    except Exception as exc:
        logger.warning("AI plan recommendation unavailable (%s); continuing deterministically.", exc)
        return None


def diagnose_report_with_ai(
    report_dict: dict[str, Any],
    *,
    llm_client: Any = None,
    ai_enabled: bool = False,
    confirm_remote_cb: Callable[[Any], bool] | None = None,
) -> ReportDiagnosisPayload | None:
    """Return an advisory failure diagnosis grounded in verified report IDs, or ``None``."""
    if not ai_enabled or llm_client is None:
        return None

    checks = report_dict.get("checks") or []
    has_non_passing = any(
        isinstance(c, dict) and c.get("status") in ("Failed", "Flaky", "Error", "Blocked")
        for c in checks
    )
    if not has_non_passing:
        return None

    valid_ids = _collect_valid_report_evidence_ids(report_dict)
    spec = build_report_diagnose_prompts(report_dict=report_dict)
    try:
        result = llm_client.generate_structured(
            task=AITask.REPORT_DIAGNOSE,
            system_prompt=spec.system_prompt,
            user_prompt=spec.user_prompt,
            response_model=ReportDiagnosisPayload,
            untrusted_context=spec.untrusted_context,
            confirm_remote_cb=confirm_remote_cb,
        )
        parsed = result.parsed
        if not isinstance(parsed, ReportDiagnosisPayload):
            parsed = ReportDiagnosisPayload.model_validate(parsed)

        top_cited = [eid for eid in parsed.cited_evidence_ids if eid in valid_ids]
        filtered_checks = [
            item.model_copy(
                update={
                    "cited_evidence_ids": [
                        eid for eid in item.cited_evidence_ids if eid in valid_ids
                    ]
                }
            )
            for item in parsed.check_diagnoses
        ]
        return parsed.model_copy(
            update={
                "cited_evidence_ids": top_cited,
                "check_diagnoses": filtered_checks,
                "model": str(getattr(result, "model", "") or parsed.model),
                "advisory_only": True,
            }
        )
    except Exception as exc:
        logger.warning("AI report diagnosis unavailable (%s); keeping deterministic report.", exc)
        return None


def narrate_case_results_with_ai(
    report_dict: dict[str, Any],
    *,
    llm_client: Any = None,
    ai_enabled: bool = False,
    confirm_remote_cb: Callable[[Any], bool] | None = None,
) -> dict[str, Any] | None:
    """Return the G4 advisory case-narrative payload, or ``None``.

    ``None`` only when AI was not enabled for the report command or
    the run has no per-case section (never default-on: the caller
    passes ``ai_enabled=True`` only for an explicit ``--ai``). When AI
    was requested but fails or hallucinates numbers/citations, a
    ``rejected``/``unavailable`` payload carrying the deterministic
    fallback notice is returned instead of narrative text.
    """
    section = report_dict.get("test_cases")
    if not ai_enabled or llm_client is None:
        return None
    if not isinstance(section, dict) or not section.get("cases"):
        return None
    from asta.reporting import (
        AI_NARRATIVE_FALLBACK_NOTICE,
        validate_case_narrative,
    )

    def _fallback(status: str, detail: str = "") -> dict[str, Any]:
        label = f"{status} ({detail})" if detail else status
        return {
            "advisory_only": True,
            "inferred": True,
            "status": status,
            "narrative": "",
            "cited_case_ids": [],
            "model": "",
            "notice": AI_NARRATIVE_FALLBACK_NOTICE.format(status=label),
        }

    spec = build_case_narrative_prompts(test_cases=section)
    try:
        result = llm_client.generate_structured(
            task=AITask.REPORT_DIAGNOSE,
            system_prompt=spec.system_prompt,
            user_prompt=spec.user_prompt,
            response_model=CaseNarrativePayload,
            untrusted_context=spec.untrusted_context,
            confirm_remote_cb=confirm_remote_cb,
        )
        parsed = result.parsed
        if not isinstance(parsed, CaseNarrativePayload):
            parsed = CaseNarrativePayload.model_validate(parsed)
    except Exception as exc:
        logger.warning(
            "AI case narrative unavailable (%s); deterministic report only.",
            exc)
        return _fallback("unavailable", type(exc).__name__)
    from asta.audit import SecretRedactor

    narrative = SecretRedactor.redact_text(parsed.narrative.strip())[0][:2000]
    cited = list(dict.fromkeys(
        cid.strip() for cid in parsed.cited_case_ids if cid.strip()))
    reason = validate_case_narrative(narrative, section, cited)
    if reason is not None:
        logger.warning("Rejecting AI case narrative: %s", reason)
        return _fallback("rejected", reason)
    return {
        "advisory_only": True,
        "inferred": True,
        "status": "accepted",
        "narrative": narrative,
        "cited_case_ids": cited,
        "model": str(getattr(result, "model", "") or parsed.model or ""),
        "notice": None,
    }


__all__ = [
    "recommend_plan_with_ai",
    "diagnose_report_with_ai",
    "narrate_case_results_with_ai",
]
