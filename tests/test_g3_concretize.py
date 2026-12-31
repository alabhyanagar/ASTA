"""G3 step 1: codegen models/storage/concretizer + --confirm-expected."""

from __future__ import annotations

import pytest

from asta.cases.models import CaseStep, TestCase, TestCaseBundle
from asta.cases.service import set_case_status
from asta.cases.storage import save_cases
from asta.codegen.concretize import concretize_case, parse_confirmed_oracle
from asta.codegen.models import CodegenBundle, GeneratedFile, GeneratedTest
from asta.codegen.storage import load_codegen, save_codegen
from asta.context_extractor import RouteContract, SchemaContract, SymbolSignature
from asta.understand.models import CodeIndex, Evidence, IndexedFile


def _index() -> CodeIndex:
    return CodeIndex(
        project_id="proj_1", index_hash="idx1",
        files=[
            IndexedFile(
                path="backend/app.py", language="python",
                symbols=[
                    SymbolSignature(
                        name="health", kind="async_function",
                        signature="async def health()",
                        decorators=["app.get('/health')"],
                        line_start=1, line_end=2),
                    SymbolSignature(
                        name="calculate", kind="async_function",
                        signature="async def calculate(req: CalcRequest)",
                        decorators=["app.post('/calc', response_model=CalcResponse)"],
                        line_start=3, line_end=4),
                ],
                routes=[
                    RouteContract(method="GET", path="/health", handler="health",
                                  framework="fastapi", source_file="backend/app.py"),
                    RouteContract(method="POST", path="/calc", handler="calculate",
                                  framework="fastapi", source_file="backend/app.py"),
                ],
                schemas=[
                    SchemaContract(
                        name="CalcRequest", kind="pydantic",
                        source_file="backend/app.py",
                        fields=[{"name": "operation", "type": "str"},
                                {"name": "a", "type": "float"},
                                {"name": "b", "type": "float"}]),
                    SchemaContract(
                        name="CalcResponse", kind="pydantic",
                        source_file="backend/app.py",
                        fields=[{"name": "result", "type": "float"},
                                {"name": "operation", "type": "str"}]),
                ],
            ),
            IndexedFile(
                path="backend/tests/unit/test_calc.py", language="python",
                is_test=True, test_names=["test_add"]),
        ],
    )


def _case(**overrides) -> TestCase:  # type: ignore[no-untyped-def]
    base = {
        "id": "TC-001", "use_case_id": "UC-002",
        "title": "Perform Calculation: positive values (CalcRequest.a, CalcRequest.b)",
        "type": "api", "level": "integration", "technique": "equivalence",
        "steps": [CaseStep(action="Provide input for Perform Calculation",
                           input="positive numbers")],
        "expected_result": "Correct result for positive inputs",
        "expected_source": "inferred", "status": "approved",
        "evidence": [Evidence(file="backend/app.py", symbol="CalcRequest")],
    }
    base.update(overrides)
    return TestCase(**base)  # type: ignore[arg-type]


def test_positive_partition_api_weak_only() -> None:
    result = concretize_case(_case(), _index())
    assert result.concretizable and result.kind == "api"
    assert result.method == "POST" and result.path == "/calc"
    assert result.body == {"operation": "add", "a": 2.0, "b": 3.0}
    assert result.assertion_strength == "weak"
    kinds = [a.kind for a in result.assertions]
    assert "status_not_5xx" in kinds and "finite_field" in kinds
    # Inferred must never assert a literal result value.
    assert "field_eq" not in kinds and "status_eq" not in kinds


@pytest.mark.parametrize(
    ("title", "step_input", "expected_body"),
    [
        ("Perform Calculation: negative values", "negative numbers",
         {"operation": "add", "a": -2.0, "b": -3.0}),
        ("Perform Calculation: zero", "0",
         {"operation": "add", "a": 0.0, "b": 0.0}),
        ("Perform Calculation: decimal values", "decimal numbers (e.g. 1.5, 2.25)",
         {"operation": "add", "a": 1.5, "b": 2.25}),
        ("Perform Calculation: very large value", "1e308",
         {"operation": "add", "a": 1e308, "b": 1e308}),
        ("Perform Calculation: very small value", "1e-308",
         {"operation": "add", "a": 1e-308, "b": 1e-308}),
        ("Perform Calculation: invalid text input", "non-numeric text",
         {"operation": "add", "a": "not-a-number", "b": 3.0}),
    ],
)
def test_numeric_partitions_and_boundaries(title, step_input, expected_body) -> None:  # type: ignore[no-untyped-def]
    case = _case(title=title, steps=[CaseStep(action="Provide input", input=step_input)])
    result = concretize_case(case, _index())
    assert result.concretizable, result.decline_reason
    assert result.body == expected_body
    assert all(a.kind != "field_eq" for a in result.assertions)


def test_route_cases_missing_wrong_type_malformed() -> None:
    ev = [Evidence(file="backend/app.py", symbol="calculate", route="POST /calc")]
    missing = _case(
        title="Perform Calculation: missing required field rejected",
        steps=[CaseStep(action="Call POST /calc", input="omit a required field")],
        expected_result="Validation error response (4xx), no success result",
        evidence=ev)
    result = concretize_case(missing, _index())
    assert result.body == {"operation": "add", "b": 3.0}
    assert [a.kind for a in result.assertions] == ["status_4xx"]

    wrong = _case(
        title="Perform Calculation: wrong field type rejected",
        steps=[CaseStep(action="Call POST /calc",
                        input="field with wrong type (e.g. text for number)")],
        expected_result="Validation error response (4xx), no success result",
        evidence=ev)
    result = concretize_case(wrong, _index())
    assert result.body["a"] == "not-a-number"  # type: ignore[index]
    assert [a.kind for a in result.assertions] == ["status_4xx"]

    malformed = _case(
        title="Perform Calculation: empty/malformed payload handled",
        technique="error_guessing",
        steps=[CaseStep(action="Call POST /calc", input="empty or malformed body")],
        expected_result="Error response, server does not crash (no 5xx)",
        evidence=ev)
    result = concretize_case(malformed, _index())
    assert result.body == {}
    assert [a.kind for a in result.assertions] == ["status_4xx"]


def test_valid_request_evidence_is_concrete_with_shape() -> None:
    case = _case(
        title="Perform Calculation: valid request succeeds",
        steps=[CaseStep(action="Call POST /calc", input="valid request body")],
        expected_result="Successful response for a valid request",
        expected_source="evidence",
        evidence=[Evidence(file="backend/app.py", symbol="calculate",
                           route="POST /calc")])
    result = concretize_case(case, _index())
    assert result.assertion_strength == "concrete"
    assert result.body == {"operation": "add", "a": 2.0, "b": 3.0}
    kinds = [a.kind for a in result.assertions]
    assert kinds[0] == "status_success"
    assert "response_keys" in kinds and "finite_field" in kinds
    keys = next(a for a in result.assertions if a.kind == "response_keys")
    assert keys.fields == ["result", "operation"]


def test_get_no_body() -> None:
    case = _case(
        title="Check Health: valid request succeeds",
        steps=[CaseStep(action="Call GET /health", input="")],
        expected_result="Successful response for a valid request",
        expected_source="evidence",
        evidence=[Evidence(file="backend/app.py", symbol="health",
                           route="GET /health")])
    result = concretize_case(case, _index())
    assert result.concretizable and result.body is None
    assert result.method == "GET" and result.path == "/health"


def test_division_by_zero() -> None:
    case = _case(
        title="Perform Calculation: division by zero", technique="error_guessing",
        steps=[CaseStep(action="Divide by zero", input="operation=divide, b=0")],
        expected_result="Clear error (e.g. 'Division by zero'), no crash, no result")
    result = concretize_case(case, _index())
    assert result.concretizable, result.decline_reason
    assert result.body == {"operation": "divide", "a": 1.0, "b": 0.0}
    assert result.assertion_strength == "weak"
    assert all(a.kind != "field_eq" for a in result.assertions)


def test_unit_schema_cases() -> None:
    positive = _case(type="unit", level="unit")
    result = concretize_case(positive, _index())
    assert result.kind == "unit_schema" and result.schema_name == "CalcRequest"
    assert result.kwargs == {"operation": "add", "a": 2.0, "b": 3.0}
    assert [a.kind for a in result.assertions] == ["construct_ok"]

    missing = _case(
        type="unit", level="unit",
        title="Perform Calculation: missing required field rejected",
        steps=[CaseStep(action="Call POST /calc", input="omit a required field")],
        expected_result="Validation error response (4xx), no success result")
    result = concretize_case(missing, _index())
    assert result.kind == "unit_schema"
    assert [a.kind for a in result.assertions] == ["raises_validation"]


def test_declines_with_reasons() -> None:
    idx = _index()
    assert "manual" in (concretize_case(
        _case(execution="manual", type="exploratory"), idx).decline_reason or "")
    assert "not approved" in (concretize_case(
        _case(status="proposed"), idx).decline_reason or "")
    assert "stale" in (concretize_case(
        _case(stale=True), idx).decline_reason or "")
    assert "not yet supported" in (concretize_case(
        _case(type="ui"), idx).decline_reason or "")
    assert "no code index" in (concretize_case(_case(), None).decline_reason or "")
    decision = _case(
        title="Perform Calculation: condition combinations",
        technique="decision_table",
        steps=[CaseStep(action="Vary each input condition combination",
                        input="all valid/invalid condition mixes")],
        expected_result="Each combination yields its specified outcome")
    assert concretize_case(decision, idx).decline_reason


def test_parse_confirmed_oracle() -> None:
    inputs, assertions = parse_confirmed_oracle(
        "result == 5 for a=2, b=3, operation=add")
    assert inputs == {"a": 2, "b": 3, "operation": "add"}
    assert [(a.kind, a.field, a.value) for a in assertions] == [
        ("field_eq", "result", 5)]
    _, assertions = parse_confirmed_oracle("returns 400")
    assert [(a.kind, a.value) for a in assertions] == [("status_eq", 400)]
    assert parse_confirmed_oracle("it works nicely") == ({}, [])


def test_user_confirmed_oracle_unlocks_concrete() -> None:
    case = _case(
        expected_result="result == 5 for a=2, b=3, operation=add",
        expected_source="spec", expected_confirmed=True)
    result = concretize_case(case, _index())
    assert result.assertion_strength == "user_confirmed"
    assert result.body == {"operation": "add", "a": 2, "b": 3}
    assert [(a.kind, a.field, a.value) for a in result.assertions] == [
        ("field_eq", "result", 5)]

    unparseable = _case(expected_result="works nicely",
                        expected_source="spec", expected_confirmed=True)
    declined = concretize_case(unparseable, _index())
    assert declined.decline_reason and "not machine-parseable" in declined.decline_reason


def test_confirm_expected_service_and_storage_roundtrip(tmp_path) -> None:  # type: ignore[no-untyped-def]
    save_cases(tmp_path, "proj_1", TestCaseBundle(
        project_id="proj_1", cases=[_case(status="approved")]))
    bundle = set_case_status(
        tmp_path, "proj_1", "TC-001", "edited",
        expected_result="result == 5 for a=2, b=3, operation=add",
        confirm_expected=True)
    case = bundle.cases[0]
    assert case.expected_confirmed is True
    assert case.expected_source == "spec"
    # Editing without confirming clears a previous confirmation.
    bundle = set_case_status(
        tmp_path, "proj_1", "TC-001", "edited", expected_result="result == 6")
    assert bundle.cases[0].expected_confirmed is False


def test_codegen_storage_roundtrip(tmp_path) -> None:  # type: ignore[no-untyped-def]
    bundle = CodegenBundle(
        project_id="proj_1", index_hash="idx1",
        tests=[GeneratedTest(
            case_id="TC-001", target_file="backend/tests/generated/test_asta_api_x.py",
            test_name="test_tc_001_x", content_hash="abc")],
        files=[GeneratedFile(
            path="backend/tests/generated/test_asta_api_x.py",
            content="# generated\n", hash="def", case_ids=["TC-001"])])
    save_codegen(tmp_path, "proj_1", bundle)
    loaded = load_codegen(tmp_path, "proj_1")
    assert loaded is not None
    assert loaded.tests[0].node_id.endswith("::test_tc_001_x")
    assert loaded.content_hash() == bundle.content_hash()
    written = (tmp_path / ".asta/projects/proj_1/codegen/files/backend/tests"
               "/generated/test_asta_api_x.py")
    assert written.read_text() == "# generated\n"
    # Review status does not change the approval-bound hash.
    loaded.tests[0].status = "approved"
    assert loaded.content_hash() == bundle.content_hash()
