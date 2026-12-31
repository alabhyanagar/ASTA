"""Orchestration for `asta cases` (G2): generate -> review -> export."""

from __future__ import annotations

import csv
import io
from pathlib import Path
from typing import Any

from asta.cases.generate import generate_cases
from asta.cases.models import (
    Selection,
    TestCaseBundle,
    ensure_unique_case_ids,
    use_case_hash,
)
from asta.cases.selection import propose_selection, validate_selection
from asta.cases.storage import load_cases, save_cases
from asta.understand.storage import load_index, load_use_cases


def generate_case_bundle(
    workspace_path: Path,
    project: Any,
    *,
    selection: Selection | None = None,
    llm_client: Any = None,
    confirm_remote_cb: Any = None,
) -> TestCaseBundle:
    """Generate test cases from approved use cases; preserve review state."""
    workspace_path = Path(workspace_path)
    project_id = str(project.id)
    uc_bundle = load_use_cases(workspace_path, project_id)
    if uc_bundle is None or not any(
        uc.status == "approved" for uc in uc_bundle.use_cases
    ):
        raise ValueError(
            "No approved use cases. Run 'asta understand <project>' and approve "
            "use cases with 'asta usecases <project> --approve-all' first."
        )
    index = load_index(workspace_path, project_id)
    approved = [uc for uc in uc_bundle.use_cases if uc.status == "approved"]
    if selection is None or (not selection.types and not selection.techniques):
        selection = propose_selection(approved, index)
    validate_selection(selection)

    cases, duplicates, capped = generate_cases(
        uc_bundle.use_cases, selection, index=index
    )
    mode = "deterministic"
    notice: str | None = None
    if llm_client is not None:
        from asta.cases.enrich import enrich_cases_with_ai

        cases, notice = enrich_cases_with_ai(
            cases, approved, llm_client, confirm_remote_cb=confirm_remote_cb
        )
        if notice is None:
            mode = "ai_enriched"

    # Preserve review state for unchanged cases; flag stale where the
    # underlying use case changed since the case was designed.
    previous = load_cases(workspace_path, project_id)
    preserved_ids: set[int] = set()
    if previous is not None:
        prev_by_sig: dict[str, Any] = {}
        for prev_case in previous.cases:
            prev_by_sig.setdefault(prev_case.signature(), prev_case)
        claimed: set[str] = set()
        for case in cases:
            prev = prev_by_sig.get(case.signature())
            if prev is not None and prev.id not in claimed:
                case.status = prev.status
                case.id = prev.id
                if prev.expected_confirmed:
                    # A user-confirmed oracle survives regeneration.
                    case.expected_result = prev.expected_result
                    case.expected_source = prev.expected_source
                    case.expected_confirmed = True
                claimed.add(prev.id)
                preserved_ids.add(id(case))
    # Unchanged cases keep their preserved ids; any newly generated case
    # whose fresh id collides with a preserved one is renumbered above the
    # highest existing number. Ids are globally unique within the bundle.
    for case in cases:
        if id(case) not in preserved_ids:
            case.id = ""
    ensure_unique_case_ids(cases)
    uc_hashes = {uc.id: use_case_hash(uc) for uc in approved}
    for case in cases:
        if uc_hashes.get(case.use_case_id) not in (None, case.use_case_hash):
            case.stale = True

    if capped:
        cap_notice = f"{capped} case(s) omitted by per-use-case caps."
        notice = f"{notice} {cap_notice}" if notice else cap_notice
    bundle = TestCaseBundle(
        project_id=project_id,
        selection=selection,
        mode=mode,  # type: ignore[arg-type]
        notice=notice,
        cases=cases,
        duplicates_skipped=duplicates,
        capped=capped,
    )
    save_cases(workspace_path, project_id, bundle)
    return bundle


def set_case_status(
    workspace_path: Path,
    project_id: str,
    case_id: str,
    status: str,
    *,
    title: str | None = None,
    expected_result: str | None = None,
    confirm_expected: bool = False,
) -> TestCaseBundle:
    bundle = load_cases(workspace_path, project_id)
    if bundle is None:
        raise ValueError("No test cases yet. Run 'asta cases <project>' first.")
    for case in bundle.cases:
        if case.id == case_id:
            case.status = status  # type: ignore[assignment]
            case.stale = False
            if title:
                case.title = title
            if expected_result:
                case.expected_result = expected_result
                case.expected_source = "evidence"
                if not confirm_expected:
                    case.expected_confirmed = False
            if confirm_expected:
                if not case.expected_result:
                    raise ValueError(
                        "--confirm-expected needs an expected result: pass "
                        "--expected \"result == 5 for a=2, b=3, operation=add\" "
                        "or confirm the existing expected result."
                    )
                # User vouches for this oracle: spec-equivalent, recorded
                # explicitly so codegen may assert concrete values.
                case.expected_confirmed = True
                case.expected_source = "spec"
            save_cases(workspace_path, project_id, bundle)
            return bundle
    raise ValueError(f"Test case '{case_id}' not found.")


def approve_all_cases(workspace_path: Path, project_id: str) -> TestCaseBundle:
    bundle = load_cases(workspace_path, project_id)
    if bundle is None:
        raise ValueError("No test cases yet. Run 'asta cases <project>' first.")
    for case in bundle.cases:
        if case.status == "proposed":
            case.status = "approved"
            case.stale = False
    save_cases(workspace_path, project_id, bundle)
    return bundle


def export_cases(bundle: TestCaseBundle, fmt: str) -> str:
    if fmt == "csv":
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow([
            "id", "use_case", "title", "type", "level", "technique", "box",
            "execution", "status", "confidence", "steps", "expected_result",
            "expected_source", "evidence",
        ])
        for c in bundle.cases:
            writer.writerow([
                c.id, c.use_case_id, c.title, c.type, c.level, c.technique,
                c.box, c.execution, c.status, c.confidence,
                " | ".join(
                    s.action + (f" [{s.input}]" if s.input else "") for s in c.steps
                ),
                c.expected_result, c.expected_source,
                "; ".join(e.citation() for e in c.evidence),
            ])
        return out.getvalue()
    if fmt in {"md", "markdown"}:
        lines = ["# Test Cases", ""]
        for c in bundle.cases:
            inferred = " *(expected: inferred — verify)*" if (
                c.expected_source == "inferred"
            ) else ""
            lines += [
                f"## {c.id} — {c.title}",
                "",
                f"- Use case: {c.use_case_id} | Type: {c.type} | Level: {c.level} "
                f"| Technique: {c.technique} | {c.box}-box | {c.execution} "
                f"| Status: {c.status}",
            ]
            for i, step in enumerate(c.steps, start=1):
                suffix = f" — input: {step.input}" if step.input else ""
                lines.append(f"{i}. {step.action}{suffix}")
            lines += [f"- Expected: {c.expected_result}{inferred}", ""]
        return "\n".join(lines)
    raise ValueError(f"Unknown export format '{fmt}'. Use csv or md.")
