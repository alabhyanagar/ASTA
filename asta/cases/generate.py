"""Deterministic test-case generators (G2 step 2).

Cases are designed from approved use cases + the G1 index (routes, schemas).
Expected results that cannot be traced to evidence/spec are flagged
``inferred`` with lowered confidence — the empty-checkout lesson: never
present a guessed expectation as fact.
"""

from __future__ import annotations

from typing import Any

from asta.cases.models import (
    MANUAL_TYPES,
    CaseStep,
    Selection,
    TestCase,
    use_case_hash,
)
from asta.cases.selection import TECHNIQUE_TYPES, box_for, level_for
from asta.understand.models import CodeIndex, Evidence, UseCase

MAX_CASES_PER_USE_CASE = 20
MAX_ERROR_GUESSING_PER_USE_CASE = 3
NUMERIC_TYPES = {"float", "int", "integer", "number", "double", "decimal", "long"}


def _routes_for(uc: UseCase, index: CodeIndex | None) -> list[tuple[Any, str]]:
    if index is None:
        return []
    ev_routes = {e.route for e in uc.evidence if e.route}
    ev_symbols = {e.symbol for e in uc.evidence if e.symbol}
    ev_files = {e.file for e in uc.evidence if e.file}
    out = []
    for f in index.files:
        if f.is_test:
            continue
        for route in f.routes:
            if ev_routes:
                matched = f"{route.method} {route.path}" in ev_routes
            elif ev_symbols:
                matched = route.handler in ev_symbols
            else:
                matched = f.path in ev_files
            if matched:
                out.append((route, f.path))
    return out


def _schemas_for(uc: UseCase, index: CodeIndex | None) -> list[tuple[Any, str]]:
    if index is None:
        return []
    ev_files = {e.file for e in uc.evidence if e.file}
    routes = _routes_for(uc, index)
    route_schema_names = {r.request_schema for r, _ in routes if r.request_schema}
    # Extractor may not set request_schema; handler signatures name it
    # (e.g. "async def calculate(req: CalcRequest)").
    handler_names = {r.handler.rsplit(".", 1)[-1] for r, _ in routes}
    signatures = [
        sym.signature
        for f in index.files
        for sym in f.symbols
        if sym.name.rsplit(".", 1)[-1] in handler_names
    ]
    for f in index.files:
        for schema in f.schemas:
            if any(schema.name in sig for sig in signatures):
                route_schema_names.add(schema.name)
    out = []
    for f in index.files:
        if f.is_test:
            continue
        for schema in f.schemas:
            if schema.name in route_schema_names:
                out.append((schema, f.path))
            elif (
                not route_schema_names
                and not any(e.route for e in uc.evidence)
                and f.path in ev_files
                and not (
                    schema.name.endswith("Response") or schema.name.endswith("Out")
                )
            ):
                out.append((schema, f.path))
    return out


def _numeric_fields(uc: UseCase, index: CodeIndex | None) -> list[tuple[str, str, str]]:
    fields = []
    for schema, path in _schemas_for(uc, index):
        for field in schema.fields:
            if str(field.get("type", "")).lower() in NUMERIC_TYPES:
                fields.append((f"{schema.name}.{field.get('name', '')}", path, schema.name))
    return fields


def _base(uc: UseCase, case_type: str, technique: str, selection: Selection,
          evidence: list[Evidence] | None = None) -> dict:
    return {
        "id": "",
        "use_case_id": uc.id,
        "type": case_type,  # type: ignore[dict-item]
        "level": level_for(case_type, selection.level),  # type: ignore[dict-item]
        "technique": technique,  # type: ignore[dict-item]
        "box": box_for(case_type),  # type: ignore[dict-item]
        "preconditions": list(uc.preconditions),
        "evidence": list(evidence) if evidence else list(uc.evidence),
        "execution": "manual" if case_type in MANUAL_TYPES else "automated",
        "project_id": uc.project_id,
        "use_case_hash": use_case_hash(uc),
    }


def _route_has_body(route: Any, index: CodeIndex | None) -> bool:
    """True only when the route accepts a request body/schema.

    GET/HEAD routes and handlers without a request schema get no
    body-validation cases (manual-testing finding: GET /health must not
    produce 'missing required field' cases).
    """
    if str(getattr(route, "method", "")).upper() in {"GET", "HEAD"}:
        return False
    if getattr(route, "request_schema", None):
        return True
    if index is None:
        return False
    handler = str(getattr(route, "handler", "")).rsplit(".", 1)[-1]
    schema_names = {
        schema.name
        for f in index.files if not f.is_test
        for schema in f.schemas
        if not (schema.name.endswith("Response") or schema.name.endswith("Out"))
    }
    for f in index.files:
        for sym in f.symbols:
            if sym.name.rsplit(".", 1)[-1] == handler and any(
                name in sym.signature for name in schema_names
            ):
                return True
    return False


def _route_cases(uc: UseCase, index, case_type: str, technique: str,
                 selection: Selection) -> list[TestCase]:
    cases: list[TestCase] = []
    for route, path in _routes_for(uc, index):
        has_body = _route_has_body(route, index)
        ev = [Evidence(file=path, symbol=route.handler,
                       route=f"{route.method} {route.path}")]
        call = f"{route.method} {route.path}"
        if technique == "equivalence":
            cases.append(TestCase(
                **_base(uc, case_type, technique, selection, evidence=ev),
                title=f"{uc.title}: valid request succeeds",
                steps=[CaseStep(action=f"Call {call}",
                                input="valid request body" if has_body else "")],
                expected_result="Successful response for a valid request",
                expected_source="evidence", confidence="high",
            ))
            if not has_body:
                continue
            cases.append(TestCase(
                **_base(uc, case_type, technique, selection, evidence=ev),
                title=f"{uc.title}: missing required field rejected",
                steps=[CaseStep(action=f"Call {call}", input="omit a required field")],
                expected_result="Validation error response (4xx), no success result",
                expected_source="inferred", confidence="medium",
            ))
            cases.append(TestCase(
                **_base(uc, case_type, technique, selection, evidence=ev),
                title=f"{uc.title}: wrong field type rejected",
                steps=[CaseStep(action=f"Call {call}",
                                input="field with wrong type (e.g. text for number)")],
                expected_result="Validation error response (4xx), no success result",
                expected_source="inferred", confidence="medium",
            ))
        elif technique == "error_guessing" and has_body:
            cases.append(TestCase(
                **_base(uc, case_type, technique, selection, evidence=ev),
                title=f"{uc.title}: empty/malformed payload handled",
                steps=[CaseStep(action=f"Call {call}", input="empty or malformed body")],
                expected_result="Error response, server does not crash (no 5xx)",
                expected_source="inferred", confidence="low",
            ))
    return cases


def _numeric_cases(uc: UseCase, index, case_type: str, technique: str,
                   selection: Selection) -> list[TestCase]:
    fields = _numeric_fields(uc, index)
    if not fields:
        return []
    field_names = ", ".join(name for name, _, _ in fields)
    ev = [Evidence(file=path, symbol=schema) for _, path, schema in fields]
    partitions = [
        ("positive values", "positive numbers", "Correct result for positive inputs"),
        ("negative values", "negative numbers", "Correct signed result, or validation error if negatives are disallowed"),
        ("zero", "0", "Correct result at zero, or validation error if zero is disallowed"),
        ("decimal values", "decimal numbers (e.g. 1.5, 2.25)", "Correct result preserving fractional part"),
    ]
    boundaries = [
        ("zero boundary", "0", "Handled without crash; result or validation error"),
        ("very large value", "1e308", "Handled without crash; overflow reported as error, not wrong result"),
        ("very small value", "1e-308", "Handled without crash"),
        ("invalid text input", "non-numeric text", "Validation error, no result"),
    ]
    rows = partitions if technique == "equivalence" else boundaries
    return [
        TestCase(
            **_base(uc, case_type, technique, selection, evidence=ev),
            title=f"{uc.title}: {label} ({field_names})",
            steps=[CaseStep(action=f"Provide input for {uc.title}", input=value)],
            expected_result=expected,
            expected_source="inferred", confidence="medium",
        )
        for label, value, expected in rows
    ]


def _flow_cases(uc: UseCase, case_type: str, technique: str,
                selection: Selection) -> list[TestCase]:
    cases: list[TestCase] = []
    if technique == "use_case_scenario" and uc.flows:
        cases.append(TestCase(
            **_base(uc, case_type, technique, selection),
            title=f"{uc.title}: main flow",
            steps=[CaseStep(action=flow) for flow in uc.flows],
            expected_result=uc.goal or f"{uc.title} completes successfully",
            expected_source="evidence" if uc.evidence else "inferred",
            confidence=uc.confidence if uc.confidence != "inferred" else "medium",
        ))
    if technique == "state_transition":
        for alt in uc.alternate_flows:
            cases.append(TestCase(
                **_base(uc, case_type, technique, selection),
                title=f"{uc.title}: alternate flow — {alt[:60]}",
                steps=[CaseStep(action=flow) for flow in uc.flows]
                + [CaseStep(action=alt)],
                expected_result="Alternate flow handled with a clear outcome/error",
                expected_source="inferred", confidence="medium",
            ))
        if not uc.alternate_flows and uc.flows:
            cases.append(TestCase(
                **_base(uc, case_type, technique, selection),
                title=f"{uc.title}: repeat main flow (state reuse)",
                steps=[CaseStep(action=flow) for flow in uc.flows] * 2,
                expected_result="Second run behaves like the first; no stale state",
                expected_source="inferred", confidence="low",
            ))
    if technique == "decision_table":
        cases.append(TestCase(
            **_base(uc, case_type, technique, selection),
            title=f"{uc.title}: condition combinations",
            steps=[CaseStep(action="Vary each input condition combination",
                            input="all valid/invalid condition mixes")],
            expected_result="Each combination yields its specified outcome; "
                            "invalid mixes are rejected",
            expected_source="inferred", confidence="medium",
        ))
    if technique == "error_guessing":
        text = f"{uc.title} {uc.goal}".lower()
        if any(word in text for word in ("calc", "divide", "division", "arithmetic")):
            cases.append(TestCase(
                **_base(uc, case_type, technique, selection),
                title=f"{uc.title}: division by zero",
                steps=[CaseStep(action="Divide by zero", input="operation=divide, b=0")],
                expected_result="Clear error (e.g. 'Division by zero'), no crash, no result",
                expected_source="inferred", confidence="medium",
            ))
        cases.append(TestCase(
            **_base(uc, case_type, technique, selection),
            title=f"{uc.title}: empty input",
            steps=[CaseStep(action=f"Start {uc.title}", input="empty / no input")],
            expected_result="Validation error or prompt; no crash, no wrong result",
            expected_source="inferred", confidence="low",
        ))
    return cases


def _mutation_cases(uc: UseCase, case_type: str, technique: str,
                    selection: Selection) -> list[TestCase]:
    """One strength-design case per use case.

    This designs the intent; the actual mutants/score come from a plan run
    with ``--techniques mutation``.  Expected result is inferred until the
    user confirms the oracle, so codegen cannot assert invented values.
    """
    files = sorted({e.file for e in uc.evidence if e.file})
    scope = ", ".join(files) if files else "the modules behind this use case"
    return [TestCase(
        **_base(uc, case_type, technique, selection),
        title=f"{uc.title}: mutation strength",
        steps=[
            CaseStep(
                action="Run mutation testing over " + scope,
                input="approved unit/integration tests as the killing suite",
            ),
            CaseStep(
                action="For each surviving mutant, add or strengthen an "
                       "assertion that distinguishes original from mutated behaviour",
            ),
        ],
        expected_result=(
            "Mutants in the scoped code are killed by the test suite; any "
            "survivor is reviewed as a weak-assertion finding, not assumed "
            "to be a product defect"
        ),
        expected_source="inferred", confidence="medium",
    )]


def _manual_cases(uc: UseCase, case_type: str, technique: str,
                  selection: Selection) -> list[TestCase]:
    prompts = {
        "exploratory": "Explore freely around this use case; note surprises, "
                       "confusing states, and defects",
        "usability": "Complete the use case as a first-time user; note unclear "
                     "labels, steps, and feedback",
        "acceptance": "Verify the use case meets the business need end to end",
    }
    return [TestCase(
        **_base(uc, case_type, technique, selection),
        title=f"{uc.title}: {case_type} checklist",
        steps=[CaseStep(action=prompts.get(case_type, prompts["acceptance"]))]
        + [CaseStep(action=flow) for flow in uc.flows],
        expected_result="Tester judgement: behaviour matches the use-case goal; "
                        "record pass/fail with notes (manual)",
        expected_source="evidence" if uc.evidence else "inferred",
        confidence="medium",
    )]


def generate_cases(
    use_cases: list[UseCase],
    selection: Selection,
    *,
    index: CodeIndex | None = None,
) -> tuple[list[TestCase], int, int]:
    """Generate cases from approved use cases only.

    Returns (cases, duplicates_skipped, capped).
    """
    approved = [uc for uc in use_cases if uc.status == "approved"]
    if not approved:
        raise ValueError(
            "No approved use cases. Run 'asta understand <project>' and approve "
            "use cases with 'asta usecases <project> --approve-all' first."
        )
    all_cases: list[TestCase] = []
    duplicates = 0
    capped = 0
    seen: set[str] = set()
    for uc in approved:
        uc_cases: list[TestCase] = []
        error_guessing = 0
        for case_type in selection.types:
            for technique in selection.techniques:
                if case_type not in TECHNIQUE_TYPES.get(technique, frozenset()):
                    continue
                produced: list[TestCase] = []
                if case_type in MANUAL_TYPES:
                    produced = _manual_cases(uc, case_type, technique, selection)
                else:
                    if technique in {"equivalence", "boundary"}:
                        produced += _numeric_cases(uc, index, case_type, technique, selection)
                        produced += _route_cases(uc, index, case_type, technique, selection)
                    elif technique == "mutation":
                        produced += _mutation_cases(uc, case_type, technique, selection)
                    elif technique == "error_guessing":
                        produced += _route_cases(uc, index, case_type, technique, selection)
                        produced += _flow_cases(uc, case_type, technique, selection)
                    else:
                        produced += _flow_cases(uc, case_type, technique, selection)
                    if not produced and technique == "use_case_scenario":
                        produced = _flow_cases(uc, case_type, technique, selection) or [
                            TestCase(
                                **_base(uc, case_type, technique, selection),
                                title=f"{uc.title}: main scenario",
                                steps=[CaseStep(action=uc.goal or uc.title)],
                                expected_result=uc.goal or "Use case completes",
                                expected_source="evidence" if uc.evidence else "inferred",
                                confidence="medium",
                            )
                        ]
                for case in produced:
                    if case.technique == "error_guessing":
                        if error_guessing >= MAX_ERROR_GUESSING_PER_USE_CASE:
                            capped += 1
                            continue
                        error_guessing += 1
                    sig = case.signature()
                    if sig in seen:
                        duplicates += 1
                        continue
                    seen.add(sig)
                    uc_cases.append(case)
        if len(uc_cases) > MAX_CASES_PER_USE_CASE:
            capped += len(uc_cases) - MAX_CASES_PER_USE_CASE
            uc_cases = uc_cases[:MAX_CASES_PER_USE_CASE]
        all_cases.extend(uc_cases)
    for seq, case in enumerate(all_cases, start=1):
        case.id = f"TC-{seq:03d}"
    return all_cases, duplicates, capped
