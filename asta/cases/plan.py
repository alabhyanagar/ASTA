"""Case-plan composition (G2 step 5, G3 step 6, G4 steps 1-2): cases -> plan.

Approved cases are the primary plan the user reads; deterministic checks
are execution detail. With a codegen bundle, each approved/applied
generated test maps its case to an exact pytest node
(``file::test_name``) bound into the plan hash via the payload's
``generated`` mapping (node + file hash). Manual cases and cases whose
generated code is not applied yet are manual/pending with named
reasons — never silently dropped. Run results are keyed back to case
ids through the same node mapping.

G4: the payload snapshots the full case detail (preconditions, steps,
expected result + provenance, evidence, assertion strength + concrete
inputs when a generated test is bound) so a report built later shows
the cases as approved for that run, not whatever the live bundle says
now. Plans predating the rich snapshot are labelled as such
(``detail_source == "current_bundle_fallback"``) — never presented as
historically exact. Actuals/verdicts/durations come only from stored
execution data; nothing here invents an actual result.
"""

from __future__ import annotations

import copy
import math
from pathlib import Path
from typing import Any

from asta.cases.models import TestCaseBundle

# Stored-entry text bounds (G4 §3.2). Console summaries stay terse by
# only printing pending/not_executed reasons; the stored entry carries
# the fuller, redacted detail reports and defects need.
MESSAGE_MAX_CHARS = 1000
ACTUAL_MAX_CHARS = 500
FAILURE_DETAIL_MAX_CHARS = 2000

CASE_RESULT_STATUSES = (
    "passed", "failed", "error", "skipped",
    "manual", "pending", "not_executed", "not_selected",
)

# Exact label for rows whose detail could not come from the plan
# snapshot (plan predates G4) and fell back to the live bundle.
OLD_PLAN_DETAIL_NOTE = (
    "case detail from current bundle (plan predates G4 snapshot)"
)
WEAK_ASSERTIONS_REASON = (
    "weak assertions — expected result inferred, not user-confirmed"
)


def _redact_bound(text: Any, max_chars: int) -> str:
    """Redact secrets, then bound length (deterministic truncation)."""
    from asta.audit import SecretRedactor

    redacted, _ = SecretRedactor.redact_text(str(text or ""))
    if len(redacted) > max_chars:
        return redacted[:max_chars] + "...[TRUNCATED]"
    return redacted


def _duration_seconds(entry: dict[str, Any]) -> float | None:
    """Per-case duration from adapter case data, or None if unrecorded.

    Pytest JUnit cases carry ``time_seconds``; other adapters use
    ``duration_seconds``/``time``. Invalid values are unrecorded, never
    estimated.
    """
    for key in ("time_seconds", "duration_seconds", "time"):
        value = entry.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        seconds = float(value)
        if math.isfinite(seconds) and seconds >= 0:
            return seconds
        return None
    return None


def _first_line(text: str) -> str:
    for line in text.splitlines():
        if line.strip():
            return line.strip()
    return ""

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


def generated_mapping(
    bundle: TestCaseBundle, codegen_bundle: Any | None,
    project_path: Path | str | None = None,
) -> dict[str, dict[str, Any]]:
    """case_id -> generated node/file hash for approved/applied tests.

    Only fresh tests (case approved, oracle fingerprint unchanged) are
    bound; stale/rejected/proposed generated tests never enter a plan.
    ``file_hash`` is the hash of the approved/applied-only file content
    exactly as applied, so plan approval binds cases *and* their code.
    When ``project_path`` is given, an applied test whose file is not
    in the current checkout (applied branch not checked out / deleted)
    is marked ``not_present`` — never bound as an executable selector
    that would block the run.
    """
    if codegen_bundle is None:
        return {}
    from asta.codegen.service import selected_files

    cases_by_id = {c.id: c for c in bundle.cases}
    try:
        files = selected_files(codegen_bundle, {"approved", "applied"})
    except ValueError:
        files = []
    file_hashes = {f.path: f.hash for f in files}
    mapping: dict[str, dict[str, Any]] = {}
    for test in codegen_bundle.tests:
        if test.status not in {"approved", "applied"}:
            continue
        case = cases_by_id.get(test.case_id)
        if (
            case is None or case.status != "approved" or case.stale
            or case.oracle_fingerprint() != test.case_signature
        ):
            continue
        status = test.status
        present = True
        if status == "applied" and project_path is not None:
            present = (
                Path(project_path) / Path(*test.target_file.split("/"))
            ).is_file()
            if not present:
                status = "not_present"
        mapping[test.case_id] = {
            "node_id": test.node_id,
            "file": test.target_file,
            "file_hash": file_hashes.get(test.target_file, ""),
            "test_hash": test.content_hash,
            "status": status,
            "present": present,
            "applied_branch": getattr(codegen_bundle, "applied_branch", None),
            "assertion_strength": test.assertion_strength,
            "concrete_inputs": copy.deepcopy(test.concrete_inputs or {}),
            "expected_source": test.expected_source,
            "generator": test.generator,
        }
    return mapping


def case_plan_payload(
    bundle: TestCaseBundle, codegen_bundle: Any | None = None,
    project_path: Path | str | None = None,
    regression: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Hash-bound payload stored in plan provenance.

    G4 step 6: ``regression`` (from
    ``asta.cases.regression.select_regression_cases``) is recorded
    verbatim plus selected/not-selected id lists, so plan approval
    covers exactly which cases execute and why the rest do not.
    """
    approved = approved_cases(bundle)
    if not approved:
        raise ValueError(
            "No approved test cases. Run 'asta cases <project>' and approve "
            "cases with 'asta cases <project> --approve-all' first."
        )
    generated = generated_mapping(bundle, codegen_bundle, project_path)
    payload = {
        "selection": bundle.selection.model_dump(),
        "case_ids": [c.id for c in approved],
        # G4 §3.1: rich per-case snapshot, hash-bound with the plan, so
        # reports show the case as approved for this run even if the
        # live bundle is edited afterwards. assertion_strength /
        # concrete_inputs are populated only when a generated test is
        # bound for the case (None / {} otherwise).
        "cases": [
            {
                "id": c.id,
                "use_case_id": c.use_case_id,
                "title": c.title,
                "type": c.type,
                "level": c.level,
                "technique": c.technique,
                "box": c.box,
                "execution": c.execution,
                "signature": c.signature(),
                "preconditions": list(c.preconditions),
                "steps": [
                    {"action": s.action, "input": s.input} for s in c.steps
                ],
                "expected_result": c.expected_result,
                "expected_source": c.expected_source,
                "expected_confirmed": c.expected_confirmed,
                "evidence": [
                    {**e.model_dump(), "citation": e.citation()}
                    for e in c.evidence
                ],
                "assertion_strength": (
                    generated[c.id].get("assertion_strength")
                    if c.id in generated else None
                ),
                "concrete_inputs": (
                    copy.deepcopy(generated[c.id].get("concrete_inputs") or {})
                    if c.id in generated else {}
                ),
            }
            for c in approved
        ],
        "manual_case_ids": [c.id for c in approved if c.execution == "manual"],
        "rejected_case_ids": [
            c.id for c in bundle.cases if c.status == "rejected"
        ],
        # G3: case -> generated node + file hash (plan-hash bound).
        "generated": generated,
        # Cases codegen declined stay pending *with the reason*, so a
        # run summary never shows an unexplained pending case.
        "declined": (
            {d.case_id: d.reason for d in codegen_bundle.declined}
            if codegen_bundle is not None
            else {}
        ),
        "codegen_content_hash": (
            codegen_bundle.content_hash() if codegen_bundle is not None else None
        ),
    }
    if regression is not None:
        approved_ids = {c.id for c in approved}
        selected = [
            str(cid) for cid in regression.get("selected_case_ids") or []
            if str(cid) in approved_ids
        ]
        not_selected = [
            item for item in regression.get("not_selected") or []
            if isinstance(item, dict)
            and str(item.get("case_id")) in approved_ids
        ]
        payload["regression"] = copy.deepcopy(regression)
        payload["selected_case_ids"] = selected
        payload["selection_reasons"] = copy.deepcopy(
            regression.get("reasons") or {})
        payload["not_selected_case_ids"] = [
            str(item["case_id"]) for item in not_selected
        ]
        payload["not_selected_reasons"] = {
            str(item["case_id"]): str(item.get("reason") or "")
            for item in not_selected
        }
    return payload


def scope_types_from_cases(
    bundle: TestCaseBundle, codegen_bundle: Any | None = None,
    project_path: Path | str | None = None,
) -> list[str]:
    types: list[str] = []
    for case in approved_cases(bundle):
        if case.execution == "automated" and case.type in CATALOGUE_TYPES:
            if case.type not in types:
                types.append(case.type)
    # Applied generated tests are pytest files executed by the unit
    # (pytest) check, whatever the case type (api cases included).
    generated = generated_mapping(bundle, codegen_bundle, project_path)
    if any(g["status"] == "applied" for g in generated.values()):
        if "unit" not in types:
            types.append("unit")
    return types


def _pytest_checks(included_checks: list[Any]) -> list[Any]:
    checks = [
        c for c in included_checks
        if getattr(c, "adapter_id", "") == "pytest_adapter"
        or str(getattr(c, "capability_id", "")).startswith("pytest_")
    ]
    # Prefer the unit pytest check: generated files are bound there.
    return sorted(
        checks,
        key=lambda c: (c.capability_id != "pytest_unit", c.capability_id),
    )


def map_cases_to_checks(
    bundle: TestCaseBundle,
    included_checks: list[Any],
    all_checks: list[Any] | None = None,
    codegen_bundle: Any | None = None,
    project_path: Path | str | None = None,
    regression: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Map each approved case to included checks / generated node.

    A case with an applied generated test maps to its exact node and
    the pytest check that will execute it. Approved-but-not-applied,
    proposed, stale, and declined generated tests are pending with the
    next action named. Without codegen, the G2 type mapping applies.
    """
    mapping: dict[str, list[str]] = {}
    reasons: dict[str, str] = {}
    manual: list[str] = []
    pending: list[str] = []
    generated = generated_mapping(bundle, codegen_bundle, project_path)
    generated_nodes = {cid: g["node_id"] for cid, g in generated.items()}
    gen_by_case = {}
    declined_by_case = {}
    if codegen_bundle is not None:
        gen_by_case = {t.case_id: t for t in codegen_bundle.tests}
        declined_by_case = {d.case_id: d.reason for d in codegen_bundle.declined}
    included_types = sorted({c.test_type for c in included_checks})
    not_selected: dict[str, str] = {}
    if regression is not None:
        for item in regression.get("not_selected") or []:
            if isinstance(item, dict) and item.get("case_id"):
                not_selected[str(item["case_id"])] = str(
                    item.get("reason") or "not selected for regression")
    for case in approved_cases(bundle):
        if case.id in not_selected:
            mapping[case.id] = []
            reasons[case.id] = (
                f"not selected for regression — {not_selected[case.id]}")
            continue
        if case.execution == "manual":
            manual.append(case.id)
            mapping[case.id] = []
            reasons[case.id] = "manual checklist (never automated)"
            continue
        gen = generated.get(case.id)
        if gen is not None and gen["status"] == "not_present":
            mapping[case.id] = []
            pending.append(case.id)
            branch = gen.get("applied_branch")
            where = (
                f"applied on branch '{branch}' but not in the current "
                f"checkout; check out '{branch}'"
                if branch else
                "marked applied but the file is not in the current "
                "checkout (applied branch deleted?)"
            )
            reasons[case.id] = (
                f"pending — generated {gen['node_id']} {where}, or "
                "re-approve + re-apply with 'asta codegen <project> "
                "--approve-all' then '--apply', then re-plan"
            )
            continue
        if gen is not None and gen["status"] == "applied":
            checks = _pytest_checks(included_checks)
            mapping[case.id] = [c.capability_id for c in checks[:1]]
            if checks:
                reasons[case.id] = (
                    f"generated {gen['node_id']} -> {checks[0].capability_id}"
                )
            else:
                pending.append(case.id)
                reasons[case.id] = (
                    f"pending — generated {gen['node_id']} is applied but "
                    "no included pytest check in this plan (include the "
                    "unit type / pytest check to execute it)"
                )
            continue
        if gen is not None:  # approved, not applied
            mapping[case.id] = []
            pending.append(case.id)
            reasons[case.id] = (
                f"pending — generated {gen['node_id']} approved but not "
                "applied; run 'asta codegen <project> --apply' (or "
                "'--run' to preview in the sandbox)"
            )
            continue
        test = gen_by_case.get(case.id)
        if test is not None and test.status in {"proposed", "stale", "rejected"}:
            mapping[case.id] = []
            pending.append(case.id)
            action = {
                "proposed": "approve it with 'asta codegen <project> "
                            "--approve-all', then '--apply'",
                "stale": "case changed; regenerate with "
                         "'asta codegen <project>' and re-review",
                "rejected": "generated test rejected; regenerate or "
                            "re-approve in codegen review",
            }[test.status]
            reasons[case.id] = (
                f"pending — generated test {test.status} ({test.node_id}); "
                f"{action}"
            )
            continue
        if case.id in declined_by_case:
            mapping[case.id] = []
            pending.append(case.id)
            reasons[case.id] = (
                f"pending — codegen declined: {declined_by_case[case.id]}"
            )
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
                    f"{detail}. Generate code with 'asta codegen <project>'."
                )
            else:
                reasons[case.id] = (
                    f"pending — no included {case.type} check in this plan "
                    f"(included check types: "
                    f"{', '.join(included_types) or 'none'}); "
                    "generate code with 'asta codegen <project>'."
                )
    return {
        "mapping": mapping,
        "reasons": reasons,
        "manual_case_ids": manual,
        "pending_case_ids": pending,
        "generated_nodes": generated_nodes,
        "generated": generated,
        "not_selected_case_ids": sorted(not_selected),
        "selection_reasons": (
            copy.deepcopy(regression.get("reasons") or {})
            if regression is not None else {}
        ),
    }


def _snapshot_is_rich(payload: dict[str, Any]) -> bool:
    """True when every approved case carries the G4 rich snapshot."""
    cases = payload.get("cases")
    if not isinstance(cases, list) or not cases:
        return False
    by_id = {c.get("id"): c for c in cases if isinstance(c, dict)}
    return all(
        isinstance(by_id.get(case_id), dict)
        and "expected_result" in by_id[case_id]
        and "steps" in by_id[case_id]
        and "preconditions" in by_id[case_id]
        for case_id in payload.get("case_ids") or []
    )


def summarize_case_results(
    payload: dict[str, Any] | None,
    checks: list[dict[str, Any]],
    *,
    selected_case_ids: list[str] | None = None,
    not_selected_reason: str | None = None,
) -> dict[str, Any] | None:
    """Key pytest results back to case ids via the generated node map.

    ``payload`` is the plan-provenance ``test_cases`` payload; ``checks``
    are run-summary check dicts (attempts -> adapter_output -> cases).
    Returns per-case results + counts + the case snapshot, or None for
    non-case plans. The returned dict is persisted in the run summary
    (``case_results``) and is the sole input the G4 per-case report
    section needs, so reports stay historically correct.

    G4 §3.2 entry fields: ``status``, ``node_id``, ``check_id``,
    ``message`` (bounded), ``actual`` (bounded; derived only from
    execution — passed cases read "assertions passed (node …)", never
    an invented value), ``failure_detail`` (traceback excerpt, bounded
    + redacted), ``duration_seconds`` (None when unrecorded),
    ``attempt`` (how many attempts executed the case; the entry is the
    latest attempt's), ``attempt_number`` (that attempt's recorded
    number, else None), ``reason`` (why manual/pending/not_executed/
    skipped), ``declined``, ``weak_assertions`` + ``weak_reason``,
    ``assertion_strength``, ``expected_source``, ``expected_confirmed``.
    """
    if not payload or not payload.get("case_ids"):
        return None
    generated: dict[str, Any] = payload.get("generated") or {}
    declined: dict[str, Any] = payload.get("declined") or {}
    manual = set(payload.get("manual_case_ids") or [])
    snapshot = [
        c for c in (payload.get("cases") or []) if isinstance(c, dict)
    ]
    snapshot_by_id = {c.get("id"): c for c in snapshot}
    rich = _snapshot_is_rich(payload)
    node_to_case = {
        g["node_id"]: cid for cid, g in generated.items() if g.get("node_id")
    }
    # test_name -> (case_id, node_id); generated names embed the case id.
    by_test_name = {
        node.rsplit("::", 1)[-1]: (cid, node)
        for node, cid in node_to_case.items()
    }

    def _base_entry(case_id: str) -> dict[str, Any]:
        snap = snapshot_by_id.get(case_id) or {}
        gen = generated.get(case_id) or {}
        strength = snap.get("assertion_strength") or gen.get(
            "assertion_strength"
        )
        return {
            "status": "pending",
            "node_id": gen.get("node_id"),
            "check_id": None,
            "message": "",
            "actual": None,
            "failure_detail": None,
            "duration_seconds": None,
            "attempt": 0,
            "attempt_number": None,
            "reason": None,
            "declined": case_id in declined,
            "weak_assertions": False,
            "weak_reason": None,
            "assertion_strength": strength,
            "expected_source": snap.get("expected_source")
            or gen.get("expected_source"),
            "expected_confirmed": bool(snap.get("expected_confirmed")),
        }

    found: dict[str, dict[str, Any]] = {}
    for check in checks or []:
        if not isinstance(check, dict):
            continue
        # (attempt_number, adapter cases) per attempt, in recorded
        # order; the latest attempt executing a case wins its entry.
        attempt_cases: list[tuple[Any, list[dict[str, Any]]]] = []
        for attempt in check.get("attempts") or []:
            if not isinstance(attempt, dict):
                continue
            output = attempt.get("adapter_output")
            if isinstance(output, dict) and isinstance(
                output.get("cases"), list
            ):
                attempt_cases.append(
                    (attempt.get("attempt_number"), output["cases"])
                )
        if not attempt_cases and isinstance(check.get("pytest_cases"), list):
            attempt_cases.append((None, check["pytest_cases"]))
        for attempt_number, pytest_cases in attempt_cases:
            for entry in pytest_cases:
                if not isinstance(entry, dict):
                    continue
                hit = by_test_name.get(str(entry.get("name") or ""))
                if hit is None:
                    continue
                case_id, node_id = hit
                status = str(entry.get("outcome") or "error").lower()
                if status not in ("passed", "failed", "error", "skipped"):
                    status = "error"
                message = _redact_bound(
                    entry.get("message"), MESSAGE_MAX_CHARS
                )
                details = _redact_bound(
                    entry.get("details"), FAILURE_DETAIL_MAX_CHARS
                )
                if status == "passed":
                    # Derived from execution only — no invented value.
                    actual: str | None = f"assertions passed (node {node_id})"
                    failure_detail = None
                    reason = None
                elif status == "skipped":
                    actual = _redact_bound(
                        _first_line(message) or _first_line(details),
                        ACTUAL_MAX_CHARS,
                    ) or None
                    failure_detail = details or None
                    reason = actual or "skipped; reason not recorded in JUnit"
                else:  # failed / error
                    actual = _redact_bound(
                        _first_line(message) or _first_line(details),
                        ACTUAL_MAX_CHARS,
                    ) or None
                    failure_detail = details or None
                    reason = None
                result = _base_entry(case_id)
                weak = result["assertion_strength"] == "weak" or (
                    result["assertion_strength"] is None
                    and result["expected_source"] == "inferred"
                    and not result["expected_confirmed"]
                )
                result.update(
                    {
                        "status": status,
                        "node_id": node_id,
                        "check_id": check.get("capability_id")
                        or check.get("check_id"),
                        "message": message,
                        "actual": actual,
                        "failure_detail": failure_detail,
                        "duration_seconds": _duration_seconds(entry),
                        "attempt": (found.get(case_id) or {}).get(
                            "attempt", 0
                        ) + 1,
                        "attempt_number": (
                            attempt_number
                            if isinstance(attempt_number, int)
                            and not isinstance(attempt_number, bool)
                            else None
                        ),
                        "reason": reason,
                        "weak_assertions": weak,
                        "weak_reason": (
                            WEAK_ASSERTIONS_REASON if weak else None
                        ),
                    }
                )
                found[case_id] = result

    # M5c: protocol/async spec results keyed by spec case_id map back to
    # approved cases, so failures create defects and retest/regression
    # selection includes them unchanged.
    _case_id_set = {str(cid) for cid in payload.get("case_ids") or []}
    for check in checks or []:
        if not isinstance(check, dict):
            continue
        for attempt in check.get("attempts") or []:
            if not isinstance(attempt, dict):
                continue
            output = attempt.get("adapter_output")
            if not isinstance(output, dict):
                continue
            for key in ("protocol_results", "async_results", "m5d_results", "mobile_results"):
                for entry in output.get(key) or []:
                    if not isinstance(entry, dict):
                        continue
                    case_id = str(entry.get("case_id") or "")
                    if case_id not in _case_id_set:
                        continue
                    raw_status = str(entry.get("status") or "error").lower()
                    status = raw_status if raw_status in (
                        "passed", "failed", "error") else "skipped"
                    failed_assertions = [
                        a for a in entry.get("assertions") or []
                        if isinstance(a, dict) and not a.get("passed")
                    ]
                    detail_text = "; ".join(
                        str(a.get("message") or a.get("name"))
                        for a in failed_assertions
                    ) or str(entry.get("first_error") or "")
                    result = _base_entry(case_id)
                    result.update({
                        "status": status,
                        "node_id": f"{entry.get('kind')}:{entry.get('id')}",
                        "check_id": check.get("capability_id")
                        or check.get("check_id"),
                        "message": _redact_bound(detail_text, MESSAGE_MAX_CHARS),
                        "actual": (
                            f"assertions passed ({entry.get('kind')} "
                            f"check {entry.get('id')})"
                            if status == "passed"
                            else _redact_bound(
                                detail_text or raw_status, ACTUAL_MAX_CHARS)
                            or None
                        ),
                        "failure_detail": (
                            _redact_bound(detail_text, FAILURE_DETAIL_MAX_CHARS)
                            or None
                        ) if status in {"failed", "error"} else None,
                        "duration_seconds": _duration_seconds(entry),
                        "attempt": (found.get(case_id) or {}).get("attempt", 0) + 1,
                        "attempt_number": (
                            attempt.get("attempt_number")
                            if isinstance(attempt.get("attempt_number"), int)
                            else None
                        ),
                        "reason": (
                            str(entry.get("unsupported_reason")
                                or entry.get("first_error") or raw_status)
                            if status == "skipped" else None
                        ),
                        "weak_assertions": entry.get("expected_source") == "inferred"
                        and not entry.get("expected_confirmed"),
                        "weak_reason": (
                            WEAK_ASSERTIONS_REASON
                            if entry.get("expected_source") == "inferred"
                            and not entry.get("expected_confirmed") else None
                        ),
                    })
                    found[case_id] = result

    # G4 steps 5-6: explicit not-selected set (regression payload)
    # wins over every other status; a scoped-selection run (retest)
    # relabels bound-but-not-run cases not_selected instead of the
    # misleading not_executed, while manual/pending keep their status.
    explicit_not_selected = {
        str(cid) for cid in (payload.get("not_selected_case_ids") or [])
    }
    not_selected_reasons = payload.get("not_selected_reasons") or {}
    scoped_selected = (
        {str(cid) for cid in selected_case_ids}
        if selected_case_ids is not None else None
    )
    results: dict[str, dict[str, Any]] = {}
    counts = dict.fromkeys(CASE_RESULT_STATUSES, 0)
    for case_id in payload["case_ids"]:
        if case_id in explicit_not_selected:
            reason = str(
                not_selected_reasons.get(case_id)
                or "not selected for this run"
            )
            entry = _base_entry(case_id)
            entry.update(
                {"status": "not_selected", "message": reason,
                 "reason": reason}
            )
        elif case_id in manual:
            entry = _base_entry(case_id)
            entry.update(
                {
                    "status": "manual",
                    "node_id": None,
                    "message": "manual checklist (never automated)",
                    "reason": (
                        "manual checklist (never automated); no automated "
                        "outcome recorded for this run"
                    ),
                }
            )
        elif case_id in found:
            entry = found[case_id]
        elif case_id in generated and generated[case_id].get(
            "status"
        ) == "not_present":
            branch = generated[case_id].get("applied_branch")
            reason = (
                "generated file not in current checkout"
                + (f" (applied on branch '{branch}'; check it out)"
                   if branch else "")
            )
            entry = _base_entry(case_id)
            entry.update(
                {"status": "pending", "message": reason, "reason": reason}
            )
        elif case_id in generated:
            # Node was bound into the plan but absent from JUnit:
            # deselected (e.g. marker filter) or never collected.
            # Distinct from pending — this must not look like a case
            # that simply has no code yet. In a scoped run (retest)
            # an unselected case is not_selected, with the reason.
            if scoped_selected is not None and case_id not in scoped_selected:
                reason = not_selected_reason or (
                    "not selected for this scoped run"
                )
                entry = _base_entry(case_id)
                entry.update(
                    {
                        "status": "not_selected",
                        "message": reason,
                        "reason": reason,
                    }
                )
            else:
                reason = (
                    "generated test not executed in this run "
                    "(deselected or not collected; check markers/selectors)"
                )
                entry = _base_entry(case_id)
                entry.update(
                    {
                        "status": "not_executed",
                        "message": reason,
                        "reason": reason,
                    }
                )
        elif case_id in declined:
            reason = f"codegen declined: {declined[case_id]}"
            entry = _base_entry(case_id)
            entry.update(
                {
                    "status": "pending",
                    "node_id": None,
                    "message": reason,
                    "reason": reason,
                }
            )
        else:
            reason = "no generated test bound in this plan"
            entry = _base_entry(case_id)
            entry.update(
                {
                    "status": "pending",
                    "node_id": None,
                    "message": reason,
                    "reason": reason,
                }
            )
        results[case_id] = entry
        counts[entry["status"]] += 1
    return {
        "results": results,
        "counts": counts,
        "node_to_case": node_to_case,
        # G4: snapshot + labelling data persisted with the run so the
        # per-case report section needs no live-bundle lookup for
        # G4-era plans, and old plans are labelled, not faked.
        "case_ids": list(payload["case_ids"]),
        "cases": copy.deepcopy(snapshot),
        "manual_case_ids": list(payload.get("manual_case_ids") or []),
        "declined": dict(declined),
        "rejected_case_ids": list(payload.get("rejected_case_ids") or []),
        "snapshot_rich": rich,
        "detail_source": (
            "plan_snapshot" if rich else "current_bundle_fallback"
        ),
        "detail_note": None if rich else OLD_PLAN_DETAIL_NOTE,
        # G4 step 6: regression selection persisted with the run so
        # reports show selected/not_selected reasons historically.
        **(
            {
                "regression": copy.deepcopy(payload["regression"]),
                "selected_case_ids": list(
                    payload.get("selected_case_ids") or []),
                "not_selected_case_ids": list(
                    payload.get("not_selected_case_ids") or []),
            }
            if isinstance(payload.get("regression"), dict) else {}
        ),
    }
