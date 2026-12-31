"""Survivor mapping + suggested test cases (M5b step 3).

A surviving mutant is evidence that the existing tests cannot tell the
original code from the mutated code.  It is a test-strength finding, not
a product defect: this module maps survivors through the G1 graph to use
cases / approved cases and appends *proposed* test cases with inferred
expected results for user review.  It never creates defects and never
approves its own suggestions.
"""

from __future__ import annotations

import re
from pathlib import Path

from asta.cases.models import (
    CaseStep,
    Selection,
    TestCase,
    TestCaseBundle,
    ensure_unique_case_ids,
    use_case_hash,
)
from asta.cases.storage import load_cases, save_cases
from asta.mutation.models import MutantRecord, MutationResult
from asta.understand.graph import build_graph
from asta.understand.models import CodeIndex, Evidence, UseCase
from asta.understand.storage import load_index, load_use_cases

_MUTMUT_NAME_RE = re.compile(r"^(?P<module>.+)\.x_(?P<func>.+)__mutmut_\d+$")


def symbol_for_mutant(mutant: MutantRecord, index: CodeIndex | None) -> str | None:
    """Best deterministic symbol for a mutant: index span, then tool id."""
    if index is not None and mutant.line:
        for indexed in index.files:
            if indexed.path != mutant.file:
                continue
            candidates = [
                sym for sym in indexed.symbols
                if sym.line_start <= mutant.line <= max(sym.line_end, sym.line_start)
            ]
            if candidates:
                candidates.sort(key=lambda s: (s.line_end - s.line_start, s.name))
                return candidates[0].name
    match = _MUTMUT_NAME_RE.match(mutant.id)
    if match:
        return match.group("func")
    return None


def map_survivor(
    mutant: MutantRecord,
    *,
    index: CodeIndex | None,
    use_cases: list[UseCase],
    cases: list[TestCase],
) -> tuple[list[str], list[str]]:
    """Map one survivor to (use_case_ids, approved_case_ids) via G1."""
    symbol = symbol_for_mutant(mutant, index)
    symbol_short = symbol.rsplit(".", 1)[-1] if symbol else None
    graph = build_graph(index) if index is not None else None
    related_files = {mutant.file}
    if graph is not None:
        # Files importing the mutated module, and callers of the symbol,
        # are where use-case evidence for this behaviour usually lives.
        related_files.update(graph.imported_by(mutant.file))
        if symbol_short:
            related_files.update(graph.callers_of(symbol_short))
            related_files.update(graph.tests_covering(symbol_short))

    def _evidence_matches(evidence: list[Evidence]) -> bool:
        for item in evidence:
            if item.file and item.file in related_files:
                if item.file == mutant.file:
                    return True
                # Related-file evidence counts only with a symbol/route
                # tie, to avoid mapping every survivor to every use case
                # that merely imports the module.
                if symbol_short and item.symbol and (
                    item.symbol == symbol or item.symbol.rsplit(".", 1)[-1] == symbol_short
                ):
                    return True
                if item.route and graph is not None and symbol:
                    for edge in graph.edges:
                        if (
                            edge.kind == "route_handler"
                            and edge.source == item.route
                            and edge.target.startswith(mutant.file + ":")
                        ):
                            return True
            if symbol_short and item.symbol and (
                item.symbol == symbol
                or item.symbol.rsplit(".", 1)[-1] == symbol_short
            ):
                return True
        return False

    mapped_use_cases = [
        uc.id for uc in use_cases
        if uc.status == "approved" and _evidence_matches(uc.evidence)
    ]
    mapped_cases = [
        case.id for case in cases
        if case.status == "approved"
        and (
            _evidence_matches(case.evidence)
            or case.use_case_id in mapped_use_cases
        )
    ]
    return sorted(mapped_use_cases), sorted(mapped_cases)


def _suggested_case(
    mutant: MutantRecord,
    *,
    use_case: UseCase | None,
    project_id: str,
    test_type: str,
) -> TestCase:
    location = f"{mutant.file}:{mutant.line}" if mutant.line else mutant.file
    change = (
        f"'{mutant.original}' -> '{mutant.mutated}'"
        if mutant.original or mutant.mutated
        else mutant.id
    )
    title = (
        f"Kill surviving mutant at {location}: {change}"[:180]
    )
    steps = [
        CaseStep(
            action=(
                f"Exercise the behaviour at {location} with an input that "
                "distinguishes the original code from the mutant"
            ),
            input=change,
        ),
        CaseStep(
            action="Assert the exact original outcome (not only that the "
                   "call succeeds)",
        ),
    ]
    if mutant.mapped_case_ids:
        steps.append(CaseStep(
            action="Strengthen or extend approved case(s): "
                   + ", ".join(mutant.mapped_case_ids)
        ))
    evidence = [
        Evidence(
            file=mutant.file,
            line_start=mutant.line or None,
            line_end=mutant.end_line or mutant.line or None,
            note=(
                f"Surviving {mutant.tool} mutant {mutant.id} "
                f"({mutant.operator}): {change}. Diff: "
                + (mutant.diff[:500] if mutant.diff else "not recorded")
            ),
        )
    ]
    return TestCase(
        id="",
        use_case_id=use_case.id if use_case else "UC-UNMAPPED",
        title=title,
        type=test_type,  # type: ignore[arg-type]
        level=test_type,  # type: ignore[arg-type]
        technique="mutation",
        box="white" if test_type == "unit" else "grey",
        preconditions=(
            list(use_case.preconditions) if use_case else
            ["No approved use case mapped to this mutant yet; "
             "confirm the intended behaviour before approving"]
        ),
        steps=steps,
        expected_result=(
            "The original behaviour at "
            f"{location} is observed exactly; the mutated behaviour "
            f"({change}) would fail this assertion. Confirm the concrete "
            "expected value before approval."
        ),
        expected_source="inferred",
        expected_confirmed=False,
        execution="automated",
        evidence=evidence,
        confidence="medium" if use_case else "low",
        status="proposed",
        project_id=project_id,
        use_case_hash=use_case_hash(use_case) if use_case else "",
    )


def suggest_cases_for_survivors(
    workspace_path: Path,
    project_id: str,
    results: list[MutationResult],
    *,
    test_type: str = "unit",
) -> list[str]:
    """Append proposed cases for survivors; return suggested case ids.

    Dedupe is by mutant signature embedded in the case title/evidence, so
    rerunning the same mutation scope does not duplicate suggestions.
    Existing cases (including user review state) are preserved.  No
    defects are created here, ever.
    """
    survivors = [m for result in results for m in result.survivors]
    if not survivors:
        return []
    index = load_index(workspace_path, project_id)
    uc_bundle = load_use_cases(workspace_path, project_id)
    use_cases = list(uc_bundle.use_cases) if uc_bundle else []
    bundle = load_cases(workspace_path, project_id) or TestCaseBundle(
        project_id=project_id,
        selection=Selection(types=[test_type], techniques=["mutation"]),
    )
    existing_signatures: set[str] = set()
    for case in bundle.cases:
        if case.technique != "mutation":
            continue
        for item in case.evidence:
            note = item.note or ""
            match = re.search(r"mutant (\S+) \(", note)
            if match:
                existing_signatures.add(match.group(1))
        existing_signatures.add(case.title)

    suggested_ids: list[str] = []
    new_cases: list[TestCase] = []
    use_case_by_id = {uc.id: uc for uc in use_cases}
    for result in results:
        for mutant in result.survivors:
            mapped_uc, mapped_cases = map_survivor(
                mutant, index=index, use_cases=use_cases, cases=bundle.cases
            )
            mutant.mapped_use_case_ids = mapped_uc
            mutant.mapped_case_ids = mapped_cases
            if mutant.id in existing_signatures:
                existing = next(
                    (
                        case for case in bundle.cases
                        if case.technique == "mutation"
                        and any(
                            f"mutant {mutant.id} (" in (item.note or "")
                            for item in case.evidence
                        )
                    ),
                    None,
                )
                if existing is not None:
                    mutant.suggested_case_id = existing.id
                    if existing.id not in suggested_ids:
                        suggested_ids.append(existing.id)
                continue
            use_case = (
                use_case_by_id.get(mapped_uc[0]) if mapped_uc else None
            )
            case = _suggested_case(
                mutant, use_case=use_case, project_id=project_id,
                test_type=test_type if test_type in {"unit", "integration"} else "unit",
            )
            new_cases.append(case)
            existing_signatures.add(mutant.id)
    if new_cases:
        bundle.cases.extend(new_cases)
        ensure_unique_case_ids(bundle.cases)
        # Link mutants to their (now numbered) suggested cases by title.
        by_title = {case.title: case.id for case in new_cases}
        for result in results:
            for mutant in result.survivors:
                if mutant.suggested_case_id:
                    continue
                for title, case_id in by_title.items():
                    if mutant.file in title and (
                        not mutant.original or mutant.original in title
                    ):
                        mutant.suggested_case_id = case_id
                        break
        if bundle.selection is None or not bundle.selection.techniques:
            bundle.selection = Selection(
                types=[test_type], techniques=["mutation"]
            )
        elif "mutation" not in bundle.selection.techniques:
            bundle.selection.techniques.append("mutation")
        save_cases(workspace_path, project_id, bundle)
    for result in results:
        ids = sorted({
            m.suggested_case_id for m in result.survivors if m.suggested_case_id
        })
        result.suggested_case_ids = ids
        suggested_ids.extend(i for i in ids if i not in suggested_ids)
    return sorted(suggested_ids)
