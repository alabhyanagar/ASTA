"""Optional AI root-cause explanations for deterministic triage reports (M3c, v1.7.0).

Deterministic clustering, models, and Markdown renderers live in AI-free ``asta.triage``
and are re-exported here for backward compatibility.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from asta.ai.prompts import TriageExplanationPayload, build_triage_explain_prompts
from asta.ai.provider import AITask
from asta.triage import (
    BugCard,
    EvidenceRef,
    RootCauseCluster,
    SeverityLevel,
    TriageAIExplanation,
    TriageCategory,
    TriageReport,
    _index_verified_evidence,
    build_triage_report,
    render_bug_card_markdown,
    render_bug_cards_index_markdown,
)

logger = logging.getLogger(__name__)


def explain_triage_with_ai(
    triage_report: TriageReport,
    report_dict: dict[str, Any],
    *,
    llm_client: Any = None,
    ai_enabled: bool = False,
    confirm_remote_cb: Callable[[Any], bool] | None = None,
) -> TriageReport:
    """Attach strictly evidence-cited AI explanations to clusters & bug cards (ASTA-306).

    Any AI summary that omits citations OR cites even one nonexistent/unverified
    evidence ID is **rejected and omitted** so hallucinations never enter BugCards.
    """
    if not ai_enabled or llm_client is None or not triage_report.clusters:
        return triage_report

    # Map each cluster_id to its unique verified evidence ID set (artifacts + check IDs only).
    allowed_by_cluster: dict[str, set[str]] = {}
    prompt_clusters: list[dict[str, Any]] = []
    for cluster in triage_report.clusters:
        allowed_ids = {
            *(ref.artifact_id for ref in cluster.evidence_refs if ref.verified),
            *(cid for cid in cluster.check_ids if cid),
        }
        allowed_by_cluster[cluster.cluster_id] = allowed_ids
        prompt_clusters.append(
            {
                "cluster_id": cluster.cluster_id,
                "category": cluster.category,
                "title": cluster.title,
                "severity": cluster.severity,
                "domains": cluster.domains,
                "check_count": len(cluster.check_ids),
                "allowed_evidence_ids": sorted(allowed_ids),
            }
        )

    spec = build_triage_explain_prompts(triage_clusters=prompt_clusters)
    try:
        result = llm_client.generate_structured(
            task=AITask.REPORT_DIAGNOSE,
            system_prompt=spec.system_prompt,
            user_prompt=spec.user_prompt,
            response_model=TriageExplanationPayload,
            untrusted_context=spec.untrusted_context,
            confirm_remote_cb=confirm_remote_cb,
        )
        parsed = result.parsed
        if not isinstance(parsed, TriageExplanationPayload):
            parsed = TriageExplanationPayload.model_validate(parsed)
        model_name = str(getattr(result, "model", "") or parsed.model or "")
    except Exception as exc:
        logger.warning("AI triage explanation unavailable (%s); keeping deterministic bug cards.", exc)
        return triage_report

    accepted: dict[str, TriageAIExplanation] = {}
    rejected = 0
    reject_reasons: dict[str, int] = {}
    for item in parsed.cluster_explanations:
        if item.cluster_id in accepted:
            rejected += 1
            reject_reasons["duplicate_cluster"] = reject_reasons.get("duplicate_cluster", 0) + 1
            continue
        allowed_ids = allowed_by_cluster.get(item.cluster_id)
        if allowed_ids is None:
            rejected += 1
            reject_reasons["unknown_cluster"] = reject_reasons.get("unknown_cluster", 0) + 1
            continue
        cited = [cid.strip() for cid in item.cited_evidence_ids if isinstance(cid, str) and cid.strip()]
        if not cited:
            rejected += 1
            reject_reasons["missing_citations"] = reject_reasons.get("missing_citations", 0) + 1
            continue
        if any(cid not in allowed_ids for cid in cited):
            rejected += 1
            reject_reasons["unverified_citation"] = reject_reasons.get("unverified_citation", 0) + 1
            continue
        accepted[item.cluster_id] = TriageAIExplanation(
            inferred=True,
            advisory_only=True,
            confidence=item.confidence,
            summary=item.summary,
            likely_root_cause=item.likely_root_cause,
            recommended_fix_hint=item.recommended_fix_hint,
            cited_evidence_ids=list(dict.fromkeys(cited)),
            model=model_name,
        )
    if rejected:
        logger.warning(
            "Rejected %d AI triage explanation(s): %s", rejected, reject_reasons
        )

    updated_clusters = [
        c.model_copy(update={"ai_explanation": accepted[c.cluster_id]})
        if c.cluster_id in accepted
        else c
        for c in triage_report.clusters
    ]
    updated_cards = [
        card.model_copy(update={"ai_explanation": accepted[card.cluster_id]})
        if card.cluster_id in accepted
        else card
        for card in triage_report.bug_cards
    ]
    return triage_report.model_copy(
        update={
            "clusters": updated_clusters,
            "bug_cards": updated_cards,
            "rejected_ai_explanations": triage_report.rejected_ai_explanations + rejected,
        }
    )



__all__ = [
    "TriageCategory",
    "SeverityLevel",
    "EvidenceRef",
    "TriageAIExplanation",
    "RootCauseCluster",
    "BugCard",
    "TriageReport",
    "_index_verified_evidence",
    "build_triage_report",
    "explain_triage_with_ai",
    "render_bug_card_markdown",
    "render_bug_cards_index_markdown",
]
