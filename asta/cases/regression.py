"""Regression case selection (G4 §3.6).

Selected = cases impacted by changed files UNION previously
failed/error cases UNION cases with open defects. Impact is
deterministic and evidence-based: a case's evidence files/symbols
(from the G1 index snapshot in the plan payload) against the changed
files, the changed-file -> impacted-test mapping
(``inspect_git_diff`` + ``map_changed_files_to_tests``), and the G1
graph (imports / symbol definition files / tests covering a symbol)
when an index is available. Every selected case carries stated
reasons; every unselected approved case is listed ``not_selected``
with its reason — visible, never dropped.

Uncertainty fallback (FR-INS-007 behaviour): when the changed-file
mapping reports uncertain files, the full approved set is selected
and the fallback reason is stated in the payload and per case.
"""

from __future__ import annotations

from typing import Any


def select_regression_cases(
    cases: list[dict[str, Any]],
    generated: dict[str, Any] | None = None,
    *,
    changed_since: str,
    resolved_ref: str | None = None,
    changed_files: list[str] | None = None,
    impacted_files: list[str] | None = None,
    uncertain_files: list[str] | None = None,
    graph: Any | None = None,
    previously_failed: dict[str, str] | None = None,
    open_defects: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    """Compute the hash-bound regression selection for a plan payload.

    ``cases`` are approved-case snapshots (id + evidence citations);
    ``generated`` is the payload generated-node map. ``graph`` is a
    G1 ``CodeGraph`` or None (selection still works evidence-only,
    and the payload records ``graph_available`` honestly).
    """
    changed = sorted(set(changed_files or []))
    impacted = sorted(set(impacted_files or []))
    uncertain = sorted(set(uncertain_files or []))
    changed_set, impacted_set = set(changed), set(impacted)
    generated = generated or {}
    previously_failed = previously_failed or {}
    open_defects = open_defects or {}

    reasons: dict[str, list[str]] = {}
    for case in cases:
        case_id = str(case.get("id") or "")
        if not case_id:
            continue
        case_reasons: list[str] = []
        for item in case.get("evidence") or []:
            if not isinstance(item, dict):
                continue
            ev_file = str(item.get("file") or "")
            symbol = str(item.get("symbol") or "")
            if ev_file and ev_file in changed_set:
                case_reasons.append(f"changed: {ev_file}")
            elif ev_file and ev_file in impacted_set:
                case_reasons.append(
                    f"impacted: {ev_file} (changed-file mapping)")
            if graph is not None and symbol:
                for defined_in in graph.symbol_files.get(symbol, []):
                    if defined_in in changed_set and defined_in != ev_file:
                        case_reasons.append(
                            f"changed: {defined_in} (symbol {symbol})")
                for test_file in graph.tests_covering(symbol):
                    if test_file in impacted_set:
                        case_reasons.append(
                            f"impacted: {test_file} covers {symbol} "
                            "(G1 graph)")
            if graph is not None and ev_file:
                for imported in graph.imports_of(ev_file):
                    if imported in changed_set:
                        case_reasons.append(
                            f"impacted: {ev_file} imports changed "
                            f"{imported} (G1 graph)")
        gen = generated.get(case_id) or {}
        gen_file = str(gen.get("file") or "")
        if gen_file and gen_file in changed_set:
            case_reasons.append(f"changed: generated {gen_file}")
        elif gen_file and gen_file in impacted_set:
            case_reasons.append(
                f"impacted: generated {gen_file} (changed-file mapping)")
        if case_id in previously_failed:
            case_reasons.append(
                f"previously failed: {previously_failed[case_id]}")
        for defect_id in open_defects.get(case_id, []):
            case_reasons.append(f"open defect: {defect_id}")
        reasons[case_id] = list(dict.fromkeys(case_reasons))

    uncertain_fallback = bool(uncertain)
    fallback_reason = None
    if uncertain_fallback:
        fallback_reason = (
            "uncertain mapping fallback: "
            + ", ".join(uncertain)
            + " could not be mapped confidently; full approved set "
              "selected"
        )
        for case_id in reasons:
            if not reasons[case_id]:
                reasons[case_id] = [fallback_reason]

    selected = [
        str(case["id"]) for case in cases
        if reasons.get(str(case.get("id") or ""))
    ]
    not_selected = [
        {
            "case_id": str(case["id"]),
            "reason": (
                f"no evidence impacted by changes since {changed_since}; "
                "not previously failed; no open defect"
            ),
        }
        for case in cases
        if not reasons.get(str(case.get("id") or ""))
    ]
    return {
        "mode": "regression",
        "changed_since": changed_since,
        "resolved_ref": resolved_ref,
        "changed_files": changed,
        "impacted_files": impacted,
        "uncertain_files": uncertain,
        "uncertain": uncertain_fallback,
        "fallback_reason": fallback_reason,
        "graph_available": graph is not None,
        "selected_case_ids": selected,
        "reasons": {cid: reasons[cid] for cid in selected},
        "not_selected": not_selected,
        "previously_failed": dict(sorted(previously_failed.items())),
        "open_defects": {
            cid: list(ids) for cid, ids in sorted(open_defects.items())
        },
    }
