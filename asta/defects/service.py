"""G4 defect service: deterministic creation/dedupe/lifecycle (§3.4).

Creation is from stored per-case results (the report ``test_cases``
section, itself built only from stored run data) for failed/error
cases only, and is idempotent: rebuilding a report or re-syncing the
same run never duplicates a defect or its history. A later full-run
pass never auto-closes a defect — only the retest flow
(``record_retest_result``, step 5) or an explicit user close changes
status, and ``severity_confirmed`` is user-set only.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from asta import __version__
from asta.audit import SecretRedactor
from asta.defects.models import (
    SEVERITIES,
    Defect,
    DefectBundle,
    DefectEnvironment,
    DefectHistoryEntry,
    ReproStep,
    Severity,
    defect_signature_for_row,
)
from asta.defects.storage import defects_path, load_defects, save_defects
from asta.fs_utils import atomic_write_text
from asta.understand.models import utc_now_iso

FAILING_VERDICTS = ("failed", "error")


def suggest_severity(row: dict[str, Any]) -> Severity:
    """Deterministic tiers: error/crash > concrete failure > weak.

    - ``error`` verdict (crash/fixture/collection): ``critical``
    - failed against a concrete or user-confirmed expectation: ``high``
    - failed on weak/inferred assertions: ``medium`` (the expectation
      itself is unconfirmed, so the defect may be a bad oracle)
    """
    if str(row.get("verdict") or "").lower() == "error":
        return "critical"
    if row.get("expected_confirmed") or row.get("assertion_strength") in (
        "concrete", "user_confirmed",
    ):
        return "high"
    return "medium"


def _redact_value(value: Any) -> Any:
    if isinstance(value, str):
        return SecretRedactor.redact_text(value)[0]
    if isinstance(value, list):
        return [_redact_value(item) for item in value]
    if isinstance(value, dict):
        return {
            str(key): (
                "[REDACTED]"
                if SecretRedactor.is_secret_key(key) and item not in (None, "")
                else _redact_value(item)
            )
            for key, item in value.items()
        }
    return value


def _load_bundle(workspace_path: Path, project_id: str) -> DefectBundle:
    bundle = load_defects(workspace_path, project_id)
    if bundle is None:
        if defects_path(workspace_path, project_id).is_file():
            # Never silently overwrite an unreadable store.
            raise ValueError(
                "Stored defects file is unreadable/corrupt; refusing "
                "to overwrite it. Inspect "
                f"{defects_path(workspace_path, project_id)}")
        bundle = DefectBundle(project_id=project_id)
    if bundle.project_id is None:
        bundle.project_id = project_id
    return bundle


def _environment(
    report: dict[str, Any],
    row: dict[str, Any],
    summary: dict[str, Any] | None,
) -> DefectEnvironment:
    summary = summary or {}
    plan = report.get("plan") or {}
    adapter = None
    for check in report.get("checks") or []:
        # Row check_id may be the capability id (step-1 results), so
        # match any of the check's identifiers.
        if isinstance(check, dict) and row.get("check_id") in (
            check.get("check_id"), check.get("capability_id"),
            check.get("check_key"),
        ):
            adapter = check.get("capability_id") or check.get("test_type")
            break
    return DefectEnvironment(
        run_id=str(report.get("run_id") or summary.get("run_id") or ""),
        plan_name=summary.get("plan_name") or summary.get("run_name"),
        plan_revision=plan.get("revision"),
        plan_hash=plan.get("content_hash") or summary.get("content_hash"),
        check_id=row.get("check_id"),
        adapter=str(adapter) if adapter else None,
        branch=summary.get("branch") or summary.get("git_branch"),
        commit=summary.get("commit") or summary.get("git_commit"),
        asta_version=__version__,
    )


def _triage_cluster_id(
    report: dict[str, Any], row: dict[str, Any]
) -> str | None:
    triage = report.get("triage") or {}
    for cluster in triage.get("clusters") or []:
        if isinstance(cluster, dict) and row.get("check_id") in (
            cluster.get("check_ids") or []
        ):
            return str(cluster.get("cluster_id") or "") or None
    return None


def _evidence_refs(row: dict[str, Any]) -> list[str]:
    refs: list[str] = []
    if row.get("node_id"):
        refs.append(f"node:{row['node_id']}")
    if row.get("check_id"):
        refs.append(f"check:{row['check_id']}")
    for item in row.get("evidence") or []:
        if isinstance(item, dict) and item.get("citation"):
            refs.append(str(item["citation"]))
    return list(dict.fromkeys(refs))


def sync_defects_from_report(
    workspace_path: Path,
    project_id: str,
    report: dict[str, Any],
    *,
    summary: dict[str, Any] | None = None,
    timestamp: str | None = None,
) -> list[Defect]:
    """Create/update defects from a report's failed/error case rows.

    Idempotent per run: a run already in a defect's history changes
    nothing. A new run with the same signature appends history and
    refreshes actual/environment; a defect that recurs after
    ``retest_passed`` becomes ``still_failing``, after user ``closed``
    it reopens (history note says so). Returns the defects linked to
    this report's failing rows, in row order. Passing rows never
    create or close defects.
    """
    section = report.get("test_cases")
    if not isinstance(section, dict) or not section.get("cases"):
        return []
    run_id = str(report.get("run_id") or (summary or {}).get("run_id") or "")
    if not run_id:
        return []
    stamp = (
        timestamp
        or (report.get("timestamps") or {}).get("completed_at")
        or utc_now_iso()
    )
    bundle = _load_bundle(Path(workspace_path), project_id)
    linked: list[Defect] = []
    changed = False
    for row in section["cases"]:
        if not isinstance(row, dict):
            continue
        verdict = str(row.get("verdict") or "").lower()
        if verdict not in FAILING_VERDICTS:
            continue
        signature = defect_signature_for_row(row)
        defect = bundle.by_signature(signature)
        if defect is None:
            defect = Defect(
                id=f"DEF-{bundle.next_number:03d}",
                signature=signature,
                case_id=str(row.get("case_id") or ""),
                use_case_id=row.get("use_case_id"),
                title=_redact_value(
                    str(row.get("title") or row.get("case_id") or "Defect")),
                severity_suggestion=suggest_severity(row),
                status="open",
                first_seen_run=run_id,
                last_seen_run=run_id,
                history=[DefectHistoryEntry(
                    run_id=run_id, verdict=verdict, timestamp=stamp)],
                preconditions=_redact_value(
                    [str(p) for p in row.get("preconditions") or []]),
                steps=[
                    ReproStep(
                        action=_redact_value(str(s.get("action") or "")),
                        input=_redact_value(str(s.get("input") or "")),
                    )
                    for s in row.get("steps") or [] if isinstance(s, dict)
                ],
                concrete_inputs=_redact_value(
                    row.get("concrete_inputs") or {}),
                expected=_redact_value(row.get("expected_result")),
                expected_source=row.get("expected_source"),
                expected_confirmed=bool(row.get("expected_confirmed")),
                actual=_redact_value(row.get("actual")),
                failure_detail=_redact_value(row.get("failure_detail")),
                message=_redact_value(str(row.get("message") or "")),
                environment=_environment(report, row, summary),
                evidence_refs=_evidence_refs(row),
                triage_cluster_id=_triage_cluster_id(report, row),
                created_at=stamp,
                updated_at=stamp,
            )
            bundle.next_number += 1
            bundle.defects.append(defect)
            changed = True
        elif not any(
            entry.run_id == run_id and entry.verdict == verdict
            for entry in defect.history
        ):
            note = ""
            if defect.status == "closed":
                defect.status = "open"
                note = "recurred after user close; reopened"
            elif defect.status == "retest_passed":
                defect.status = "still_failing"
                note = "failed again after retest pass"
            defect.history.append(DefectHistoryEntry(
                run_id=run_id, verdict=verdict, timestamp=stamp, note=note))
            defect.last_seen_run = run_id
            defect.actual = _redact_value(row.get("actual"))
            defect.failure_detail = _redact_value(row.get("failure_detail"))
            defect.message = _redact_value(str(row.get("message") or ""))
            defect.environment = _environment(report, row, summary)
            defect.evidence_refs = _evidence_refs(row)
            defect.triage_cluster_id = (
                _triage_cluster_id(report, row) or defect.triage_cluster_id)
            defect.updated_at = stamp
            changed = True
        linked.append(defect)
    if changed:
        save_defects(Path(workspace_path), project_id, bundle)
    return linked


def list_defects(
    workspace_path: Path,
    project_id: str,
    *,
    status: str | None = None,
) -> list[Defect]:
    bundle = load_defects(Path(workspace_path), project_id)
    if bundle is None:
        return []
    defects = sorted(bundle.defects, key=lambda d: d.id)
    if status:
        defects = [d for d in defects if d.status == status]
    return defects


def get_defect(
    workspace_path: Path, project_id: str, defect_id: str
) -> Defect | None:
    bundle = load_defects(Path(workspace_path), project_id)
    return bundle.by_id(defect_id) if bundle is not None else None


def _require_user(actor: str, action: str) -> None:
    if actor != "user":
        raise ValueError(
            f"Only the user can {action}; actor {actor!r} refused.")


def _mutate(
    workspace_path: Path, project_id: str, defect_id: str
) -> tuple[DefectBundle, Defect]:
    bundle = _load_bundle(Path(workspace_path), project_id)
    defect = bundle.by_id(defect_id)
    if defect is None:
        raise ValueError(f"Defect {defect_id} not found for this project.")
    return bundle, defect


def close_defect(
    workspace_path: Path,
    project_id: str,
    defect_id: str,
    *,
    actor: str = "user",
    timestamp: str | None = None,
) -> Defect:
    """User-only close. Sync/retest/AI can never close a defect."""
    _require_user(actor, "close a defect")
    bundle, defect = _mutate(workspace_path, project_id, defect_id)
    stamp = timestamp or utc_now_iso()
    if defect.status != "closed":
        defect.status = "closed"
        defect.history.append(DefectHistoryEntry(
            run_id=defect.last_seen_run, verdict="closed",
            timestamp=stamp, note="closed by user"))
        defect.updated_at = stamp
        save_defects(Path(workspace_path), project_id, bundle)
    return defect


def set_defect_severity(
    workspace_path: Path,
    project_id: str,
    defect_id: str,
    severity: str,
    *,
    actor: str = "user",
    timestamp: str | None = None,
) -> Defect:
    """User-only severity confirmation (suggestion stays untouched)."""
    _require_user(actor, "confirm defect severity")
    value = str(severity or "").strip().lower()
    if value not in SEVERITIES:
        raise ValueError(
            f"Severity must be one of {', '.join(SEVERITIES)}; got {severity!r}.")
    bundle, defect = _mutate(workspace_path, project_id, defect_id)
    defect.severity_confirmed = value  # type: ignore[assignment]
    defect.updated_at = timestamp or utc_now_iso()
    save_defects(Path(workspace_path), project_id, bundle)
    return defect


def record_retest_result(
    workspace_path: Path,
    project_id: str,
    defect_id: str,
    *,
    run_id: str,
    verdict: str,
    timestamp: str | None = None,
) -> Defect:
    """Record a retest outcome (G4 step 5 entry point).

    ``passed`` -> ``retest_passed`` (a user-closed defect stays
    closed), ``failed``/``error`` -> ``still_failing``; other
    verdicts append history without a status change. Idempotent per
    (run_id, verdict).
    """
    bundle, defect = _mutate(workspace_path, project_id, defect_id)
    stamp = timestamp or utc_now_iso()
    verdict = str(verdict or "").lower()
    if any(
        entry.run_id == run_id and entry.verdict == verdict
        for entry in defect.history
    ):
        return defect
    note = "retest"
    if verdict == "passed":
        if defect.status != "closed":
            defect.status = "retest_passed"
        else:
            note = "retest passed; defect already closed by user"
    elif verdict in FAILING_VERDICTS:
        if defect.status != "closed":
            defect.status = "still_failing"
        else:
            note = "retest still failing; defect already closed by user"
    defect.history.append(DefectHistoryEntry(
        run_id=run_id, verdict=verdict, timestamp=stamp, note=note))
    defect.last_seen_run = run_id
    defect.updated_at = stamp
    save_defects(Path(workspace_path), project_id, bundle)
    return defect


def render_defect_markdown(defect: Defect) -> str:
    """One tracker-ready Markdown defect report."""
    env = defect.environment
    severity = defect.effective_severity
    severity_note = (
        "user-confirmed" if defect.severity_confirmed
        else f"suggested (deterministic; confirm with "
             f"`asta defects --severity {defect.id} <level>`)"
    )
    lines = [
        f"# {defect.id} — {defect.title}",
        "",
        f"- **Status:** {defect.status}",
        f"- **Severity:** {severity} ({severity_note})",
        f"- **Case:** {defect.case_id}"
        + (f" (use case {defect.use_case_id})" if defect.use_case_id else ""),
        f"- **First seen:** {defect.first_seen_run} | "
        f"**Last seen:** {defect.last_seen_run}",
        "",
        "## Steps to reproduce",
        "",
    ]
    if defect.preconditions:
        lines.append("Preconditions:")
        lines.extend(f"- {p}" for p in defect.preconditions)
        lines.append("")
    if defect.steps:
        for idx, step in enumerate(defect.steps, 1):
            step_input = f" (input: {step.input})" if step.input else ""
            lines.append(f"{idx}. {step.action}{step_input}")
    else:
        lines.append("(no steps recorded)")
    if defect.concrete_inputs:
        import json

        lines += [
            "",
            "Concrete inputs: `"
            + json.dumps(defect.concrete_inputs, sort_keys=True) + "`",
        ]
    provenance = defect.expected_source or "unknown"
    if defect.expected_confirmed:
        provenance += ", user-confirmed"
    lines += [
        "",
        "## Expected vs actual",
        "",
        f"- **Expected ({provenance}):** {defect.expected or 'not recorded'}",
        f"- **Actual:** {defect.actual or 'not recorded'}",
    ]
    if defect.failure_detail:
        detail = defect.failure_detail.replace("```", "` ` `")
        lines += ["", "Failure detail:", "", "```text", detail, "```"]
    lines += [
        "",
        "## Environment",
        "",
        f"- Run: {env.run_id}",
        f"- Plan: {env.plan_name or 'not recorded'} "
        f"(revision {env.plan_revision if env.plan_revision is not None else '?'}, "
        f"hash {env.plan_hash or 'not recorded'})",
        f"- Check/adapter: {env.check_id or 'not recorded'} / "
        f"{env.adapter or 'not recorded'}",
        f"- Branch/commit: {env.branch or 'not recorded'} / "
        f"{env.commit or 'not recorded'}",
        f"- ASTA version: {env.asta_version or 'not recorded'}",
    ]
    if defect.evidence_refs:
        lines += ["", "## Evidence", ""]
        lines.extend(f"- `{ref}`" for ref in defect.evidence_refs)
    if defect.triage_cluster_id:
        lines.append(f"- Triage cluster: `{defect.triage_cluster_id}`")
    if defect.ai_advisory is not None:
        lines += [
            "",
            "## AI advisory (inferred, non-authoritative)",
            "",
            defect.ai_advisory.text,
        ]
    lines += ["", "## History", ""]
    for entry in defect.history:
        note = f" — {entry.note}" if entry.note else ""
        lines.append(
            f"- {entry.timestamp} run `{entry.run_id}`: "
            f"{entry.verdict}{note}")
    return "\n".join(lines) + "\n"


def render_defects_index_markdown(defects: list[Defect]) -> str:
    lines = ["# Defects", ""]
    if not defects:
        lines.append("No defects recorded.")
        return "\n".join(lines) + "\n"
    lines += [
        "| Defect | Status | Severity | Case | Title | Last seen |",
        "|---|---|---|---|---|---|",
    ]
    for defect in defects:
        title = defect.title.replace("|", "/")
        lines.append(
            f"| [{defect.id}]({defect.id}.md) | {defect.status} | "
            f"{defect.effective_severity} | {defect.case_id} | {title} | "
            f"{defect.last_seen_run} |")
    return "\n".join(lines) + "\n"


def export_defects_markdown(
    defects: list[Defect], output_dir: Path
) -> list[Path]:
    """Write ``DEF-###.md`` per defect plus ``index.md``."""
    base = Path(output_dir)
    written: list[Path] = []
    for defect in defects:
        target = base / f"{defect.id}.md"
        atomic_write_text(target, render_defect_markdown(defect))
        written.append(target)
    index = base / "index.md"
    atomic_write_text(index, render_defects_index_markdown(defects))
    written.append(index)
    return written


# ---------------------------------------------------------------------------
# G4 step 7: shared read payloads for API / Web UI / MCP surfaces.
# ``case_report_payload`` is strictly read-only (builds the deterministic
# per-case section from stored run data; defect ids link only when a
# defect is already stored). ``sync_defects_for_run`` is the explicit,
# idempotent materialisation step — callers decide whether their surface
# may write (API write-scope / POST actions, report generation); MCP
# read tools never call it.
# ---------------------------------------------------------------------------


def _select_run_report(
    workspace_path: Path,
    *,
    project_id: str,
    source_path: str,
    run_id: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """(summary, report) for one run of this project, or None.

    ``ReportError`` (ambiguous selector) propagates to the caller.
    A run whose stored ``project_id`` disagrees with the requested
    project is treated as not found, never leaked across projects.
    """
    from asta.persistence import PersistenceManager
    from asta.reporting import ReportComposer

    workspace = Path(workspace_path)
    composer = ReportComposer(workspace)
    selected = composer.select_run(
        run_id=run_id, project_path=Path(source_path))
    if selected is None:
        return None
    summary, project_dict = selected
    owner = str(summary.get("project_id") or project_dict.get("id") or "")
    if owner and owner != str(project_id):
        return None
    report = composer.build_report(
        summary,
        project_dict,
        artifact_manager=PersistenceManager(workspace).artifact_manager,
    )
    return summary, report


def case_report_payload(
    workspace_path: Path,
    *,
    project_id: str,
    project_name: str,
    source_path: str,
    run_id: str | None = None,
) -> dict[str, Any] | None:
    """Per-case report payload for a run (latest when ``run_id`` is None).

    Returns None when no matching run exists. Runs without case
    results return an empty case list with a notice — verdicts are
    never invented for a run that has none.
    """
    from asta.reporting import CASE_VERDICTS

    selected = _select_run_report(
        workspace_path, project_id=project_id,
        source_path=source_path, run_id=run_id)
    if selected is None:
        return None
    summary, report = selected
    section = report.get("test_cases")
    if not isinstance(section, dict):
        counts = dict.fromkeys(CASE_VERDICTS, 0)
        counts["total"] = 0
        section = {
            "counts": counts,
            "detail_source": "unavailable",
            "detail_note": None,
            "groups": [],
            "cases": [],
            "rejected_case_ids": [],
        }
        notice: str | None = (
            "This run has no per-test-case results. Case results are "
            "recorded for runs of a plan created with --from-cases.")
    else:
        notice = None
    payload: dict[str, Any] = {
        "project_id": str(project_id),
        "project_name": project_name,
        "run_id": str(report.get("run_id") or summary.get("run_id") or ""),
        "run_name": summary.get("run_name"),
        "verdict": report.get("verdict"),
        "counts": section.get("counts") or {},
        "detail_source": section.get("detail_source"),
        "detail_note": section.get("detail_note"),
        "groups": section.get("groups") or [],
        "cases": section.get("cases") or [],
        "rejected_case_ids": section.get("rejected_case_ids") or [],
        "notice": notice,
    }
    if isinstance(section.get("regression"), dict):
        payload["regression"] = section["regression"]
    if isinstance(section.get("ai_narrative"), dict):
        payload["ai_narrative"] = section["ai_narrative"]
    return payload


def sync_defects_for_run(
    workspace_path: Path,
    *,
    project_id: str,
    source_path: str,
    run_id: str | None = None,
) -> list[Defect] | None:
    """Idempotently sync defects from a run's stored case results.

    Returns the defects linked to that run's failing rows, or None
    when no matching run exists. Same semantics as the ``asta
    defects`` CLI sync (latest run by default).
    """
    selected = _select_run_report(
        workspace_path, project_id=project_id,
        source_path=source_path, run_id=run_id)
    if selected is None:
        return None
    summary, report = selected
    return sync_defects_from_report(
        Path(workspace_path), str(project_id), report, summary=summary)
