"""Retest selection + stale-code detection (G4 §3.5).

Retest is a scoped rerun: only the failed/error cases of a source run
(or of one defect) execute again, through their exact generated pytest
nodes. Manual/pending/not_executed/skipped cases are listed with
reasons, never run and never silently dropped.

Stale rule: application-code changes are the *point* of a retest (the
fix) and never block it. What blocks is the test itself changing —
the generated node/file hash bound into the approved plan no longer
matching the current plan payload or the file on disk. Executing a
changed generated test under the old approval would be stale
execution, so retest refuses and tells the user to re-plan and
re-approve instead (approval is a user action; retest never
auto-approves). When the plan hash is unchanged the existing approval
is reused, exactly like ``rerun``; when the plan changed but the
selected generated nodes are byte-identical, the current plan's own
approval is validated by the runner (re-approve if missing).
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

FAILING_STATUSES = ("failed", "error")
NOT_RUN_STATUSES = ("manual", "pending", "not_executed", "skipped")


def select_retest_cases(
    case_results: dict[str, Any] | None,
    *,
    only_case_id: str | None = None,
) -> dict[str, Any]:
    """Split a source run's case results into retest / not-run sets.

    ``selected``: failed/error cases with a generated node, in case-id
    order. A failed/error case without a node cannot execute and is
    listed in ``not_run`` with that reason instead of being dropped.
    ``only_case_id`` restricts selection to one case (defect retest);
    other failing cases are then listed as not run in this retest.
    """
    results = (case_results or {}).get("results") or {}
    selected: list[dict[str, Any]] = []
    not_run: list[dict[str, Any]] = []
    for case_id in sorted(results):
        entry = results[case_id]
        if not isinstance(entry, dict):
            continue
        status = str(entry.get("status") or "").lower()
        if status in FAILING_STATUSES:
            if only_case_id is not None and case_id != only_case_id:
                not_run.append({
                    "case_id": case_id, "status": status,
                    "reason": "not selected (single-defect retest)",
                })
            elif entry.get("node_id"):
                selected.append({
                    "case_id": case_id,
                    "node_id": str(entry["node_id"]),
                    "before": status,
                })
            else:
                not_run.append({
                    "case_id": case_id, "status": status,
                    "reason": (
                        "failed/error without a generated node bound in "
                        "the source plan; generate/apply code, re-plan, "
                        "then retest"
                    ),
                })
        elif status in NOT_RUN_STATUSES:
            if only_case_id is not None and case_id != only_case_id:
                continue
            not_run.append({
                "case_id": case_id, "status": status,
                "reason": str(
                    entry.get("reason") or entry.get("message")
                    or f"{status} in source run; not executed by retest"
                ),
            })
        # passed cases are simply not retested (not listed).
    return {"selected": selected, "not_run": not_run}


def _normalized_file_hash(path: Path) -> str | None:
    """SHA-256 of file text with newlines normalized to LF.

    Generated-file hashes are computed over LF text; a Windows
    checkout may carry CRLF, which must not read as a stale test.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def stale_generated_cases(
    *,
    project_path: Path,
    source_generated: dict[str, Any],
    current_generated: dict[str, Any],
    case_ids: list[str],
) -> list[dict[str, Any]]:
    """Selected cases whose generated test changed since the source run.

    Compares, per case, the node id + file hash bound in the source
    plan payload against the current plan payload, and the generated
    file on disk against the bound file hash. Any mismatch (including
    a missing file or a case no longer bound) is stale.
    """
    stale: list[dict[str, Any]] = []
    for case_id in case_ids:
        source = source_generated.get(case_id) or {}
        current = current_generated.get(case_id) or {}
        reasons: list[str] = []
        if not current:
            reasons.append(
                "case has no generated test bound in the current plan")
        else:
            if current.get("status") != "applied":
                reasons.append(
                    f"generated test is {current.get('status')!r} in the "
                    "current plan, not applied")
            if source.get("node_id") and (
                current.get("node_id") != source.get("node_id")
            ):
                reasons.append(
                    f"generated node changed ({source.get('node_id')} -> "
                    f"{current.get('node_id')})")
            if source.get("file_hash") and current.get("file_hash") and (
                current["file_hash"] != source["file_hash"]
            ):
                reasons.append("generated file hash changed since source run")
        file_rel = str(current.get("file") or source.get("file") or "")
        bound_hash = str(current.get("file_hash") or "")
        if file_rel and bound_hash:
            disk_hash = _normalized_file_hash(
                Path(project_path) / Path(*file_rel.split("/")))
            if disk_hash is None:
                reasons.append(
                    f"generated file {file_rel} is not in the current "
                    "checkout")
            elif disk_hash != bound_hash:
                reasons.append(
                    f"generated file {file_rel} on disk does not match "
                    "the hash bound in the approved plan")
        if reasons:
            stale.append({"case_id": case_id, "reasons": reasons})
    return stale
