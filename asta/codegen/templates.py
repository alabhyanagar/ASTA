"""Deterministic template generators (G3 step 2): api + unit, Python.

Same case + same index => byte-identical code. api cases render pytest
+ FastAPI ``TestClient`` tests (no server, no network); unit cases call
indexed symbols / construct indexed schemas. One file per
(type, use case) under the detected test root's ``generated/`` folder,
new files only. Every test carries a header naming its case, expected
source, generator, and weak-assertion labelling where applicable.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import PurePosixPath
from typing import Any

from asta.cases.models import TestCase
from asta.codegen.models import (
    Assertion,
    Concretization,
    GeneratedFile,
    GeneratedTest,
    sha256_text,
)
from asta.understand.models import CodeIndex

_TYPE_MAP = {
    "str": "str", "string": "str", "float": "float", "double": "float",
    "decimal": "float", "number": "float", "int": "int", "integer": "int",
    "long": "int", "bool": "bool", "boolean": "bool", "list": "list",
    "dict": "dict",
}


def slugify(text: str, *, max_len: int = 48) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", (text or "").lower()).strip("_")
    slug = re.sub(r"_+", "_", slug)[:max_len].strip("_")
    return slug or "case"


def test_name_for(case: TestCase) -> str:
    label = case.title.split(":", 1)[-1] if ":" in case.title else case.title
    # Drop trailing "(Schema.field, ...)" detail from G2 numeric titles.
    label = re.sub(r"\([^)]*\)\s*$", "", label)
    return f"test_{slugify(case.id)}_{slugify(label, max_len=56)}"


def detect_test_root(index: CodeIndex | None, source_file: str | None = None) -> str:
    """Existing Python test root (dir named tests/test), else ``tests``.

    Prefers the root sharing the longest path prefix with the source
    file (PolyCalc: ``backend/tests`` for ``backend/app.py``), then the
    most common root. Deterministic tie-breaking by path.
    """
    if index is None:
        return "tests"
    candidates: Counter[str] = Counter()
    for f in index.files:
        if not f.is_test or f.language != "python":
            continue
        parts = PurePosixPath(f.path).parts
        for i, part in enumerate(parts[:-1]):
            if part.lower() in {"tests", "test"}:
                candidates["/".join(parts[: i + 1])] += 1
                break
    if not candidates:
        return "tests"
    source_parts = PurePosixPath(source_file).parts if source_file else ()

    def score(root: str) -> tuple[int, int, str]:
        root_parts = PurePosixPath(root).parts
        common = 0
        for a, b in zip(root_parts, source_parts, strict=False):
            if a != b:
                break
            common += 1
        return (common, candidates[root], root)

    return max(sorted(candidates), key=score)


def target_file_for(case: TestCase, index: CodeIndex | None,
                    source_file: str | None = None) -> str:
    root = detect_test_root(index, source_file)
    uc_label = case.title.split(":", 1)[0] if ":" in case.title else case.use_case_id
    return f"{root}/generated/test_asta_{case.type}_{slugify(uc_label)}.py"


def import_spec(
    target_file: str, source_file: str, index: CodeIndex | None
) -> tuple[str, str]:
    """Return (sys.path insert expression, dotted module) for a source file.

    Walks up while ``__init__.py`` exists in the index to find the
    package root; the insert expression is relative to the generated
    file so the test runs from any CWD (PolyCalc: ``backend/app.py``
    imported as ``app`` from ``backend/tests/generated/``).
    """
    known = {f.path for f in index.files} if index is not None else set()
    src = PurePosixPath(source_file)
    module_parts = [src.stem]
    parent = src.parent
    while str(parent) not in {".", ""} and f"{parent}/__init__.py" in known:
        module_parts.insert(0, parent.name)
        parent = parent.parent
    root_parent = parent  # dir that must be on sys.path ("." = repo root)
    target_dir = PurePosixPath(target_file).parent
    common = 0
    for a, b in zip(target_dir.parts, root_parent.parts, strict=False):
        if a != b:
            break
        common += 1
    up = len(target_dir.parts) - common
    if up == 0:
        expr = "Path(__file__).resolve().parent"
    else:
        expr = f"Path(__file__).resolve().parents[{up}]"
    for part in root_parent.parts[common:]:
        if part != ".":
            expr += f' / "{part}"'
    return expr, ".".join(module_parts)


def _literal(value: Any) -> str:
    return repr(value)


def _kwargs_literal(kwargs: dict[str, Any]) -> str:
    return ", ".join(f"{k}={_literal(v)}" for k, v in kwargs.items())


def _assertion_lines(
    assertions: list[Assertion],
    *,
    conc: Concretization,
    schema_name: str | None,
    indent: str = "    ",
) -> list[str]:
    lines: list[str] = []
    conditional = [a for a in assertions if a.conditional_on_success]
    plain = [a for a in assertions if not a.conditional_on_success]
    for assertion in plain:
        lines.extend(_one_assertion(assertion, conc, schema_name, indent))
    if conditional:
        lines.append(f"{indent}if response.status_code == 200:")
        for assertion in conditional:
            lines.extend(
                _one_assertion(assertion, conc, schema_name, indent + "    ")
            )
    return lines


def _one_assertion(
    a: Assertion, conc: Concretization, schema_name: str | None, indent: str
) -> list[str]:
    kind = a.kind
    if kind == "status_eq":
        return [f"{indent}assert response.status_code == {a.value!r}"]
    if kind == "status_success":
        return [f"{indent}assert 200 <= response.status_code < 300"]
    if kind == "status_4xx":
        return [f"{indent}assert 400 <= response.status_code < 500"]
    if kind == "status_not_5xx":
        return [f"{indent}assert response.status_code < 500"]
    if kind == "response_keys":
        fields = ", ".join(repr(f) for f in a.fields)
        return [f"{indent}assert {{{fields}}} <= set(response.json())"]
    if kind == "response_field_type":
        out = []
        for field, ftype in sorted(a.field_types.items()):
            py_type = _TYPE_MAP.get(ftype.lower())
            if py_type:
                out.append(
                    f"{indent}assert isinstance(response.json()[{field!r}], {py_type})"
                )
        return out
    if kind == "finite_field":
        return [f"{indent}assert math.isfinite(response.json()[{a.field!r}])"]
    if kind == "field_eq":
        if conc.kind == "api":
            return [
                f"{indent}assert response.json()[{a.field!r}] == {_literal(a.value)}"
            ]
        return [f"{indent}assert instance.{a.field} == {_literal(a.value)}"]
    if kind == "construct_ok":
        out = []
        for key, value in conc.kwargs.items():
            if isinstance(value, (str, int, float, bool)) or value is None:
                out.append(f"{indent}assert instance.{key} == {_literal(value)}")
        return out or [f"{indent}assert instance is not None"]
    if kind == "result_not_none":
        return [f"{indent}assert result is not None"]
    if kind == "result_eq":
        return [f"{indent}assert result == {_literal(a.value)}"]
    if kind == "result_finite":
        return [f"{indent}assert math.isfinite(result)"]
    if kind == "raises_validation":
        return []  # rendered around construction, not after it
    return [f"{indent}assert True  # unknown assertion kind: {kind}"]


def markers_for(case_type: str) -> list[str]:
    """Pytest markers for a generated file (one type per file).

    Generated tests execute through the pytest *unit* check, whose
    command filters with ``-m unit`` when the project uses markers —
    without a ``unit`` marker every generated test is deselected and
    its case reports not-executed (G3 manual-testing bug). So every
    generated file carries ``unit`` plus its own case-type marker
    (``api``, ``integration``, ...) when that differs, keeping the
    type visible to marker selection (``-m api`` still finds them).
    """
    markers = ["unit"]
    if case_type and case_type != "unit" and case_type.isidentifier():
        markers.append(case_type)
    return markers


def pytestmark_line(case_type: str) -> str:
    marks = ", ".join(f"pytest.mark.{m}" for m in markers_for(case_type))
    return f"pytestmark = [{marks}]"


def header_comment(case: TestCase, conc: Concretization, generator: str) -> str:
    weak = " — weak assertions" if conc.assertion_strength == "weak" else ""
    confirmed = (
        " — user-confirmed oracle"
        if conc.assertion_strength == "user_confirmed"
        else ""
    )
    return (
        f"# {case.id} | {case.use_case_id} | type={case.type} "
        f"technique={case.technique} | expected: {case.expected_source}"
        f"{weak}{confirmed} | generator: {generator}"
    )


def render_test_function(
    case: TestCase,
    conc: Concretization,
    *,
    test_name: str | None = None,
    generator: str = "template",
    client_name: str = "client",
    schema_name: str | None = None,
    symbol_name: str | None = None,
) -> str:
    """Render one pytest function (header comment + docstring + body)."""
    name = test_name or test_name_for(case)
    title = case.title.replace('"', "'")
    lines = [
        header_comment(case, conc, generator),
        f"def {name}():",
        f'    """{case.id}: {title}"""',
    ]
    if conc.kind == "api":
        method = (conc.method or "GET").lower()
        if conc.body is None:
            lines.append(f"    response = {client_name}.{method}({conc.path!r})")
        else:
            lines.append(
                f"    response = {client_name}.{method}({conc.path!r}, "
                f"json={_literal(conc.body)})"
            )
        lines.extend(_assertion_lines(conc.assertions, conc=conc, schema_name=None))
    elif conc.kind == "unit_schema":
        schema = schema_name or conc.schema_name or "Schema"
        if any(a.kind == "raises_validation" for a in conc.assertions):
            lines.append("    with pytest.raises(ValidationError):")
            lines.append(f"        {schema}({_kwargs_literal(conc.kwargs)})")
        else:
            lines.append(f"    instance = {schema}({_kwargs_literal(conc.kwargs)})")
            lines.extend(
                _assertion_lines(conc.assertions, conc=conc, schema_name=schema)
            )
    elif conc.kind == "unit_symbol":
        symbol = symbol_name or conc.symbol_name or "symbol"
        lines.append(f"    result = {symbol}({_kwargs_literal(conc.kwargs)})")
        lines.extend(_assertion_lines(conc.assertions, conc=conc, schema_name=None))
    else:
        raise ValueError(f"Cannot render declined concretization for {case.id}")
    return "\n".join(lines) + "\n"


def render_file(
    items: list[tuple[TestCase, Concretization, GeneratedTest]],
    index: CodeIndex | None,
) -> GeneratedFile:
    """Assemble one generated file from (case, concretization, test) items.

    Fills each test's ``code``/``content_hash`` (aliasing imports on
    collision) and returns the file with deterministic content.
    """
    if not items:
        raise ValueError("render_file needs at least one test")
    target_file = items[0][2].target_file
    ordered = sorted(items, key=lambda item: item[0].id)

    inserts: set[str] = set()
    imports: dict[str, dict[str, str]] = {}  # module -> {name: alias}
    used_names: dict[str, str] = {}  # alias -> module
    clients: dict[tuple[str, str], tuple[str, str]] = {}  # (module, app) -> (client, app alias)
    needs_math = needs_validation = needs_testclient = False

    def claim(module: str, name: str) -> str:
        alias = name
        if alias in used_names and used_names[alias] != module:
            alias = f"{slugify(module.replace('.', '_'))}_{name}"
        used_names[alias] = module
        imports.setdefault(module, {})[name] = alias
        return alias

    rendered: list[str] = []
    for case, conc, test in ordered:
        kinds = {a.kind for a in conc.assertions}
        needs_math = needs_math or bool(kinds & {"finite_field", "result_finite"})
        needs_validation = needs_validation or "raises_validation" in kinds
        client_name = "client"
        schema_alias = symbol_alias = None
        if conc.kind == "api":
            needs_testclient = True
            expr, module = import_spec(
                target_file, conc.app_module_file or conc.source_file or "", index
            )
            inserts.add(expr)
            app_alias = claim(module, conc.app_name)
            key = (module, conc.app_name)
            if key not in clients:
                suffix = "" if not clients else f"_{len(clients) + 1}"
                clients[key] = (f"client{suffix}", app_alias)
            client_name = clients[key][0]
        elif conc.kind == "unit_schema":
            expr, module = import_spec(target_file, conc.source_file or "", index)
            inserts.add(expr)
            schema_alias = claim(module, conc.schema_name or "Schema")
        elif conc.kind == "unit_symbol":
            expr, module = import_spec(target_file, conc.source_file or "", index)
            inserts.add(expr)
            symbol_alias = claim(module, conc.symbol_name or "symbol")
        code = render_test_function(
            case, conc, test_name=test.test_name, generator=test.generator,
            client_name=client_name, schema_name=schema_alias,
            symbol_name=symbol_alias,
        )
        test.code = code
        test.content_hash = sha256_text(code)
        rendered.append(code)

    case_ids = [case.id for case, _, _ in ordered]
    header = [
        '"""Generated by ASTA from approved test cases — review before merging.',
        "",
        f"Cases: {', '.join(case_ids)}",
        '"""',
        "",
    ]
    import_lines: list[str] = []
    if needs_math:
        import_lines.append("import math")
    if inserts:
        import_lines.append("import sys")
        import_lines.append("from pathlib import Path")
        import_lines.append("")
        for expr in sorted(inserts):
            import_lines.append(f"sys.path.insert(0, str({expr}))")
        import_lines.append("")
    # Always: pytestmark below references pytest.mark.* (see markers_for).
    import_lines.append("import pytest")
    from_imports: dict[str, str] = {}
    if needs_testclient:
        from_imports["fastapi.testclient"] = "TestClient"
    if needs_validation:
        from_imports["pydantic"] = "ValidationError"
    for module in imports:
        names = imports[module]
        from_imports[module] = ", ".join(
            name if alias == name else f"{name} as {alias}"
            for name, alias in sorted(names.items())
        )
    for module in sorted(from_imports):
        import_lines.append(f"from {module} import {from_imports[module]}")
    body_lines: list[str] = [pytestmark_line(ordered[0][0].type)]
    for client_var, app_alias in clients.values():
        body_lines.append(f"{client_var} = TestClient({app_alias})")
    prefix = "\n".join(header + import_lines + ([""] + body_lines if body_lines else []))
    content = (
        prefix + "\n\n\n"
        + "\n\n\n".join(block.rstrip("\n") for block in rendered) + "\n"
    )
    return GeneratedFile(
        path=target_file,
        content=content,
        hash=sha256_text(content),
        case_ids=case_ids,
    )


def render_ai_file(
    items: list[tuple[TestCase, Concretization, GeneratedTest]],
) -> GeneratedFile:
    """Assemble validated AI blocks into their own file.

    AI tests live beside template files as ``test_asta_<type>_<slug>_ai.py``
    so hoisting their imports never disturbs template files. Imports and
    ``sys.path`` inserts are hoisted (deduped, sorted) above the test
    functions; each test's ``code`` keeps its original block for hashing.
    """
    if not items:
        raise ValueError("render_ai_file needs at least one test")
    ordered = sorted(items, key=lambda item: item[0].id)
    target_file = ordered[0][2].target_file
    hoisted: set[str] = set()
    bodies: list[str] = []
    for _case, _conc, test in ordered:
        body_lines: list[str] = []
        for line in test.code.splitlines():
            stripped = line.strip()
            if line[:1] not in {" ", "\t"} and (
                stripped.startswith(("import ", "from "))
                or stripped.startswith("sys.path.insert(")
            ):
                hoisted.add(stripped)
            else:
                body_lines.append(line)
        bodies.append("\n".join(body_lines).strip("\n"))
    case_ids = [case.id for case, _, _ in ordered]
    header = (
        '"""Generated by ASTA (AI) from approved test cases — '
        "review before merging.\n\n"
        f"Cases: {', '.join(case_ids)}\n"
        '"""\n'
    )
    # Same marker rule as template files: without `unit`, the pytest
    # unit check's `-m unit` filter deselects AI-generated tests too.
    hoisted.add("import pytest")
    parts = [header]
    parts.append(
        "\n".join(sorted(hoisted))
        + "\n\n"
        + pytestmark_line(ordered[0][0].type)
        + "\n"
    )
    content = "\n".join(parts) + "\n" + "\n\n\n".join(bodies) + "\n"
    return GeneratedFile(
        path=target_file,
        content=content,
        hash=sha256_text(content),
        case_ids=case_ids,
    )
