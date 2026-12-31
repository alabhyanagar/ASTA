"""Concretizer (G3 step 1): prose case + G1 index -> concrete inputs.

G2 cases carry prose inputs/expected results, not machine values. This
module derives concrete request bodies / schema kwargs from the indexed
route + schema field types and the case technique, plus an assertion
plan whose strength follows expected-result provenance:

- evidence/spec: concrete (success status, response keys/types, 4xx).
- inferred: weak only (4xx for validation, no-5xx + conditional finite
  result for numeric partitions) — never a literal result value.
- user-confirmed (``--confirm-expected``): literal value assertions
  parsed from the confirmed expected text, e.g.
  ``result == 5 for a=2, b=3, operation=add``.

Anything it cannot derive honestly is declined with a named reason
(-> AI path in step 3, or pending). No target code is imported/executed.
"""

from __future__ import annotations

import ast
import re
from typing import Any

from asta.cases.models import TestCase
from asta.codegen.models import Assertion, AssertionStrength, Concretization
from asta.understand.models import CodeIndex, IndexedFile

NUMERIC_TYPES = {"float", "int", "integer", "number", "double", "decimal", "long"}
SUPPORTED_TYPES = {"api", "unit"}
# Enum-like hints for a string field that selects an arithmetic operation.
_OPERATION_WORDS = ("add", "subtract", "multiply", "divide", "modulo", "power")
_ROUTE_RE = re.compile(r"\b(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+(/[^\s]*)")
_ASSIGN_RE = re.compile(r"\b([A-Za-z_]\w*)\s*=\s*('[^']*'|\"[^\"]*\"|[^\s,;]+)")
_EQ_RE = re.compile(
    r"\b([A-Za-z_]\w*)\s*==\s*('[^']*'|\"[^\"]*\"|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|true|false)"
)


def _decline(case: TestCase, reason: str) -> Concretization:
    return Concretization(
        case_id=case.id,
        expected_source=case.expected_source,
        assertion_strength=_strength(case),
        decline_reason=reason,
    )


def _strength(case: TestCase) -> AssertionStrength:
    if getattr(case, "expected_confirmed", False):
        return "user_confirmed"
    if case.expected_source in {"evidence", "spec"}:
        return "concrete"
    return "weak"


def _literal(raw: str) -> Any:
    raw = raw.strip().rstrip(".")
    if len(raw) >= 2 and raw[0] in "'\"" and raw[-1] == raw[0]:
        return raw[1:-1]
    if raw.lower() in {"true", "false"}:
        return raw.lower() == "true"
    try:
        return int(raw)
    except ValueError:
        pass
    try:
        return float(raw)
    except ValueError:
        return raw


def parse_confirmed_oracle(text: str) -> tuple[dict[str, Any], list[Assertion]]:
    """Parse a user-confirmed expected text into inputs + value assertions.

    ``result == 5 for a=2, b=3, operation=add`` ->
    inputs {a:2, b:3, operation:'add'}, assertions [field_eq result 5].
    ``status == 400`` / ``returns 400`` -> status_eq. Unparseable text
    yields no assertions; the caller declines rather than guessing.
    """
    inputs: dict[str, Any] = {}
    assertions: list[Assertion] = []
    eq_fields: set[str] = set()
    for field, raw in _EQ_RE.findall(text or ""):
        value = _literal(raw)
        eq_fields.add(field)
        if field in {"status", "status_code", "code"} and isinstance(value, int):
            assertions.append(Assertion(kind="status_eq", value=value))
        else:
            assertions.append(
                Assertion(kind="field_eq", field=field, value=value)
            )
    for field, raw in _ASSIGN_RE.findall(text or ""):
        if field not in eq_fields:
            inputs[field] = _literal(raw)
    if not assertions:
        m = re.search(r"\breturns?\s+(?:status\s+)?([1-5]\d\d)\b", text or "", re.I)
        if m:
            assertions.append(Assertion(kind="status_eq", value=int(m.group(1))))
    return inputs, assertions


# ---------------------------------------------------------------- index lookup


def _handler_symbol(index: CodeIndex, handler: str) -> tuple[IndexedFile, Any] | None:
    name = handler.rsplit(".", 1)[-1]
    for f in index.files:
        if f.is_test:
            continue
        for sym in f.symbols:
            if sym.name.rsplit(".", 1)[-1] == name:
                return f, sym
    return None


def _schema_by_name(index: CodeIndex, name: str) -> tuple[IndexedFile, Any] | None:
    for f in index.files:
        if f.is_test:
            continue
        for schema in f.schemas:
            if schema.name == name:
                return f, schema
    return None


def _route_schemas(
    index: CodeIndex, route: Any
) -> tuple[tuple[IndexedFile, Any] | None, tuple[IndexedFile, Any] | None]:
    """(request, response) schema for a route, from contract or handler."""
    request = _schema_by_name(index, route.request_schema) if route.request_schema else None
    response = (
        _schema_by_name(index, route.response_schema) if route.response_schema else None
    )
    found = _handler_symbol(index, route.handler)
    if found is not None:
        _, sym = found
        if request is None:
            for f in index.files:
                for schema in f.schemas:
                    if not f.is_test and re.search(
                        rf"\b{re.escape(schema.name)}\b", sym.signature
                    ) and not schema.name.endswith(("Response", "Out")):
                        request = (f, schema)
        if response is None:
            for dec in sym.decorators:
                m = re.search(r"response_model\s*=\s*([A-Za-z_]\w*)", dec)
                if m:
                    response = _schema_by_name(index, m.group(1))
        if response is None and sym.return_annotation:
            response = _schema_by_name(index, sym.return_annotation.strip())
    return request, response


def _find_route(case: TestCase, index: CodeIndex) -> tuple[IndexedFile, Any] | None:
    wanted: list[tuple[str, str]] = []
    for ev in case.evidence:
        if ev.route:
            m = _ROUTE_RE.search(ev.route)
            if m:
                wanted.append((m.group(1), m.group(2)))
    for step in case.steps:
        m = _ROUTE_RE.search(step.action)
        if m:
            wanted.append((m.group(1), m.group(2)))
    handlers = {e.symbol for e in case.evidence if e.symbol}
    schema_names = {
        e.symbol for e in case.evidence if e.symbol and _schema_by_name(index, e.symbol)
    }
    fallback: tuple[IndexedFile, Any] | None = None
    for f in index.files:
        if f.is_test or f.language != "python":
            continue
        for route in f.routes:
            if (route.method.upper(), route.path) in wanted:
                return f, route
            if route.handler in handlers and fallback is None:
                fallback = (f, route)
            if schema_names and fallback is None:
                request, _ = _route_schemas(index, route)
                if request is not None and request[1].name in schema_names:
                    fallback = (f, route)
    return fallback


def _find_schema(case: TestCase, index: CodeIndex) -> tuple[IndexedFile, Any] | None:
    for ev in case.evidence:
        if ev.symbol:
            found = _schema_by_name(index, ev.symbol)
            if found is not None and not found[1].name.endswith(("Response", "Out")):
                return found
    route_found = _find_route(case, index)
    if route_found is not None:
        request, _ = _route_schemas(index, route_found[1])
        return request
    return None


def _app_name(index: CodeIndex, route: Any) -> str:
    found = _handler_symbol(index, route.handler)
    if found is not None:
        for dec in found[1].decorators:
            m = re.match(r"([A-Za-z_]\w*)\.(?:get|post|put|patch|delete|head|options)\b", dec)
            if m:
                return m.group(1)
    return "app"


# ---------------------------------------------------------------- body building


def _field_type(field: dict) -> str:
    return str(field.get("type", "")).strip()


def _is_numeric(field: dict) -> bool:
    return _field_type(field).lower() in NUMERIC_TYPES


def _valid_value(field: dict, case: TestCase, numeric_seq: int) -> Any:
    name = str(field.get("name", ""))
    ftype = _field_type(field)
    low = ftype.lower()
    text = f"{case.title} {case.expected_result}".lower()
    if "literal" in low:
        options = re.findall(r"'([^']+)'|\"([^\"]+)\"", ftype)
        flat = [a or b for a, b in options]
        if flat:
            return flat[0]
    if low in NUMERIC_TYPES:
        base = 2 + numeric_seq  # 2, 3, 4... deterministic partition values
        return float(base) if low in {"float", "double", "decimal", "number"} else base
    if low in {"bool", "boolean"}:
        return True
    if low.startswith(("list", "array")) or "[]" in low:
        return []
    if low.startswith(("dict", "object", "map")):
        return {}
    # string-ish
    lname = name.lower()
    if "email" in lname:
        return "test@example.com"
    if lname in {"operation", "op", "action", "operator"}:
        for word in _OPERATION_WORDS:
            if word in text:
                return word
        # Arithmetic schema (operation + numeric operands): 'add' is the
        # canonical valid operation; 'test' would 400 on a valid-request
        # case. Recorded as a note on the concretization.
        return "add"
    if "name" in lname:
        return "test"
    return "test"


def _valid_body(schema: Any, case: TestCase) -> dict[str, Any]:
    body: dict[str, Any] = {}
    seq = 0
    for field in schema.fields:
        name = str(field.get("name", ""))
        if not name:
            continue
        body[name] = _valid_value(field, case, seq)
        if _is_numeric(field):
            seq += 1
    return body


def _category(case: TestCase) -> str:
    text = " ".join(
        [case.title, case.expected_result]
        + [f"{s.action} {s.input}" for s in case.steps]
    ).lower()
    if "division by zero" in text or "divide by zero" in text:
        return "division_by_zero"
    if "omit a required field" in text or "missing required field" in text:
        return "missing_field"
    if "wrong type" in text or "wrong field type" in text:
        return "wrong_type"
    if "non-numeric" in text or "invalid text" in text:
        return "wrong_type"
    if "empty or malformed" in text or "malformed" in text:
        return "malformed"
    if "empty / no input" in text or "empty input" in text:
        return "empty"
    if "very large" in text or "1e308" in text:
        return "very_large"
    if "very small" in text or "1e-308" in text:
        return "very_small"
    if "negative" in text:
        return "negative"
    if "decimal" in text:
        return "decimal"
    if re.search(r"\bzero\b", text):
        return "zero"
    if "positive" in text:
        return "positive"
    if "valid request" in text or "main flow" in text or "main scenario" in text:
        return "valid"
    return "unknown"


_NUMERIC_PARTITIONS: dict[str, list[float]] = {
    "positive": [2.0, 3.0],
    "negative": [-2.0, -3.0],
    "zero": [0.0, 0.0],
    "decimal": [1.5, 2.25],
    "very_large": [1e308, 1e308],
    "very_small": [1e-308, 1e-308],
}


def _apply_category(
    case: TestCase, schema: Any, category: str
) -> tuple[dict[str, Any] | None, str | None]:
    """Return (body, decline_reason)."""
    if schema is None:
        return None, None  # bodyless route (e.g. GET /health)
    fields = [f for f in schema.fields if f.get("name")]
    if not fields:
        return None, f"schema {schema.name} has no indexed fields to concretize"
    body = _valid_body(schema, case)
    numeric = [str(f["name"]) for f in fields if _is_numeric(f)]
    if category in _NUMERIC_PARTITIONS:
        if not numeric:
            return None, f"case needs numeric inputs but {schema.name} has none"
        values = _NUMERIC_PARTITIONS[category]
        for i, name in enumerate(numeric):
            value = values[min(i, len(values) - 1)]
            ftype = _field_type(next(f for f in fields if f["name"] == name)).lower()
            body[name] = value if ftype in {"float", "double", "decimal", "number"} else int(value)
        return body, None
    if category == "missing_field":
        omit = numeric[0] if numeric else str(fields[0]["name"])
        body.pop(omit, None)
        return body, None
    if category == "wrong_type":
        if numeric:
            body[numeric[0]] = "not-a-number"
        else:
            body[str(fields[0]["name"])] = {"wrong": "type"}
        return body, None
    if category in {"malformed", "empty"}:
        return {}, None
    if category == "division_by_zero":
        op_field = next(
            (str(f["name"]) for f in fields
             if str(f["name"]).lower() in {"operation", "op", "action", "operator"}),
            None,
        )
        if op_field is None or len(numeric) < 1:
            return None, (
                "division-by-zero case but no operation/divisor field is "
                f"identifiable in {schema.name}"
            )
        body[op_field] = "divide"
        divisor = numeric[-1]
        for name in numeric:
            body[name] = 1.0 if name != divisor else 0.0
        return body, None
    if category == "valid":
        return body, None
    return None, (
        f"template cannot concretize technique '{case.technique}' case "
        f"'{case.title}' from its prose steps"
    )


def _step_assignments(case: TestCase) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for step in case.steps:
        for field, raw in _ASSIGN_RE.findall(step.input or ""):
            out[field] = _literal(raw)
    return out


# ---------------------------------------------------------------- assertions


def _api_assertions(
    case: TestCase,
    category: str,
    response_schema: Any | None,
    oracle_assertions: list[Assertion],
) -> list[Assertion]:
    strength = _strength(case)
    if oracle_assertions:
        return oracle_assertions
    resp_fields = (
        [str(f["name"]) for f in response_schema.fields if f.get("name")]
        if response_schema is not None
        else []
    )
    resp_types = (
        {str(f["name"]): _field_type(f) for f in response_schema.fields if f.get("name")}
        if response_schema is not None
        else {}
    )
    numeric_resp = next(
        (n for n, t in resp_types.items() if t.lower() in NUMERIC_TYPES), None
    )
    if category in {"missing_field", "wrong_type", "malformed", "empty"}:
        # Framework validation rejecting a bad body is derivable even when
        # the expected result itself is inferred.
        return [Assertion(kind="status_4xx")]
    if category == "valid" and strength == "concrete":
        out = [Assertion(kind="status_success")]
        if resp_fields:
            out.append(Assertion(kind="response_keys", fields=resp_fields))
            out.append(
                Assertion(kind="response_field_type", field_types=resp_types)
            )
        if numeric_resp:
            out.append(Assertion(kind="finite_field", field=numeric_resp))
        return out
    # Inferred numeric/error partitions and inferred valid: weak only.
    out = [Assertion(kind="status_not_5xx")]
    if numeric_resp:
        out.append(
            Assertion(
                kind="finite_field", field=numeric_resp, conditional_on_success=True
            )
        )
    if resp_fields and category == "valid":
        out.append(
            Assertion(
                kind="response_keys", fields=resp_fields, conditional_on_success=True
            )
        )
    return out


# ---------------------------------------------------------------- entry points


def concretize_case(case: TestCase, index: CodeIndex | None) -> Concretization:
    """Concretize one approved case, or decline with a named reason."""
    if case.execution == "manual":
        return _decline(case, "manual case stays a checklist item; no code generated")
    if case.status != "approved":
        return _decline(case, f"case status is '{case.status}', not approved")
    if case.stale:
        return _decline(case, "case is stale (use case changed); re-review first")
    if case.type not in SUPPORTED_TYPES:
        return _decline(
            case,
            f"codegen stack not yet supported for type '{case.type}' "
            "(G3 v1: api + unit, Python)",
        )
    if index is None:
        return _decline(case, "no code index; run 'asta understand' first")

    oracle_inputs: dict[str, Any] = {}
    oracle_assertions: list[Assertion] = []
    if getattr(case, "expected_confirmed", False):
        oracle_inputs, oracle_assertions = parse_confirmed_oracle(
            case.expected_result
        )
        if not oracle_assertions:
            return _decline(
                case,
                "user-confirmed expected result is not machine-parseable; "
                "use e.g. 'result == 5 for a=2, b=3, operation=add'",
            )

    category = _category(case)
    if case.type == "api":
        return _concretize_api(case, index, category, oracle_inputs, oracle_assertions)
    return _concretize_unit(case, index, category, oracle_inputs, oracle_assertions)


def _concretize_api(
    case: TestCase,
    index: CodeIndex,
    category: str,
    oracle_inputs: dict[str, Any],
    oracle_assertions: list[Assertion],
) -> Concretization:
    found = _find_route(case, index)
    if found is None:
        return _decline(
            case, "no indexed Python route matches this case's evidence/steps"
        )
    route_file, route = found
    if route.framework not in {"fastapi", "flask"}:
        return _decline(
            case, f"codegen stack not yet supported: {route.framework}"
        )
    request, response = _route_schemas(index, route)
    method = route.method.upper()
    if method in {"GET", "HEAD"}:
        if category not in {"valid", "unknown"} and not oracle_assertions:
            return _decline(
                case, f"{method} {route.path} has no request body to concretize"
            )
        body = None
        category = "valid"
    else:
        if request is None:
            return _decline(
                case,
                f"no request schema indexed for {method} {route.path}; "
                "cannot build a concrete body",
            )
        body, reason = _apply_category(case, request[1], category)
        if reason:
            return _decline(case, reason)
        assert body is not None
        for field, value in _step_assignments(case).items():
            if field in body:
                body[field] = value
        for field, value in oracle_inputs.items():
            if field in body:
                body[field] = value
    notes: list[str] = []
    if body and body.get("operation") == "add":
        notes.append("operation hint resolved to 'add' (arithmetic schema)")
    return Concretization(
        case_id=case.id,
        kind="api",
        assertion_strength=_strength(case),
        expected_source=case.expected_source,
        method=method,
        path=route.path,
        body=body,
        app_module_file=route_file.path,
        app_name=_app_name(index, route),
        schema_name=request[1].name if request else None,
        schema_kind=request[1].kind if request else None,
        source_file=route_file.path,
        assertions=_api_assertions(
            case, category, response[1] if response else None, oracle_assertions
        ),
        notes=notes,
    )


def _concretize_unit(
    case: TestCase,
    index: CodeIndex,
    category: str,
    oracle_inputs: dict[str, Any],
    oracle_assertions: list[Assertion],
) -> Concretization:
    schema_found = _find_schema(case, index)
    if schema_found is not None:
        schema_file, schema = schema_found
        body, reason = _apply_category(case, schema, category)
        if reason:
            return _decline(case, reason)
        assert body is not None
        for field, value in oracle_inputs.items():
            if field in body:
                body[field] = value
        if category in {"missing_field", "wrong_type", "malformed", "empty"}:
            if schema.kind != "pydantic":
                return _decline(
                    case,
                    f"schema {schema.name} is {schema.kind}, not pydantic; "
                    "validation behaviour is not derivable",
                )
            assertions = oracle_assertions or [Assertion(kind="raises_validation")]
            # A confirmed status oracle makes no sense at unit level.
            if oracle_assertions and all(
                a.kind == "status_eq" for a in oracle_assertions
            ):
                return _decline(
                    case, "confirmed oracle asserts an HTTP status for a unit case"
                )
        elif oracle_assertions:
            # field_eq on a schema attribute.
            assertions = oracle_assertions
        else:
            assertions = [Assertion(kind="construct_ok")]
        return Concretization(
            case_id=case.id,
            kind="unit_schema",
            assertion_strength=_strength(case),
            expected_source=case.expected_source,
            schema_name=schema.name,
            schema_kind=schema.kind,
            source_file=schema_file.path,
            kwargs=body,
            assertions=assertions,
        )
    # Pure symbol call: evidence names a non-handler function.
    for ev in case.evidence:
        if not ev.symbol:
            continue
        found = _handler_symbol(index, ev.symbol)
        if found is None:
            continue
        sym_file, sym = found
        if sym.kind not in {"function", "async_function"}:
            continue
        if sym.kind == "async_function":
            return _decline(case, f"symbol {sym.name} is async; template declines")
        kwargs = _symbol_kwargs(case, sym, category, oracle_inputs)
        if kwargs is None:
            return _decline(
                case, f"cannot derive concrete arguments for symbol {sym.name}"
            )
        assertions = oracle_assertions or [Assertion(kind="result_not_none")]
        if oracle_assertions:
            assertions = [
                Assertion(kind="result_eq", value=a.value)
                if a.kind == "field_eq"
                else a
                for a in oracle_assertions
                if a.kind != "status_eq"
            ]
            if not assertions:
                return _decline(
                    case, "confirmed oracle asserts an HTTP status for a unit case"
                )
        return Concretization(
            case_id=case.id,
            kind="unit_symbol",
            assertion_strength=_strength(case),
            expected_source=case.expected_source,
            symbol_name=sym.name.rsplit(".", 1)[-1],
            source_file=sym_file.path,
            kwargs=kwargs,
            assertions=assertions,
        )
    return _decline(
        case,
        "no indexed schema or callable symbol is evidenced for this unit case",
    )


def _symbol_kwargs(
    case: TestCase, sym: Any, category: str, oracle_inputs: dict[str, Any]
) -> dict[str, Any] | None:
    """Derive kwargs from a signature like ``def add(a: float, b: float)``."""
    sig = sym.signature
    m = re.search(r"\((.*)\)\s*$", sig)
    if not m:
        return None
    params_src = m.group(1).strip()
    if not params_src:
        return {}
    try:
        tree = ast.parse(f"def _f({params_src}): pass")
    except SyntaxError:
        return None
    fn = tree.body[0]
    assert isinstance(fn, ast.FunctionDef)
    args = fn.args
    defaults = [None] * (len(args.args) - len(args.defaults)) + list(args.defaults)
    kwargs: dict[str, Any] = {}
    numeric_names: list[str] = []
    for arg, default in zip(args.args, defaults, strict=True):
        if arg.arg in {"self", "cls"}:
            continue
        annotation = ast.unparse(arg.annotation) if arg.annotation else ""
        field = {"name": arg.arg, "type": annotation}
        if annotation and annotation.lower() not in (
            NUMERIC_TYPES | {"str", "string", "bool", "boolean"}
        ):
            return None  # complex parameter type: not derivable
        if default is not None and arg.arg not in oracle_inputs:
            continue  # let the default apply
        kwargs[arg.arg] = _valid_value(field, case, len(numeric_names))
        if annotation.lower() in NUMERIC_TYPES:
            numeric_names.append(arg.arg)
    if category in _NUMERIC_PARTITIONS and numeric_names:
        values = _NUMERIC_PARTITIONS[category]
        for i, name in enumerate(numeric_names):
            kwargs[name] = values[min(i, len(values) - 1)]
    elif category not in {"valid", "unknown", "positive"} and category in {
        "missing_field", "wrong_type", "malformed", "empty", "division_by_zero",
    }:
        return None
    for key, value in oracle_inputs.items():
        if key in kwargs:
            kwargs[key] = value
    return kwargs
