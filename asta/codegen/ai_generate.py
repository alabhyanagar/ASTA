"""AI code generation (G3 step 3), opt-in, for template-declined cases.

AI output is never trusted: every block passes the draft guards
(``validate_generated_draft`` + ``validate_draft_imports`` against the
index/project symbol table), an assertion-strength cap (inferred cases
may not assert literal result values), a secret scan, and a
no-network/no-file-write check. Rejected blocks fall back to
template-or-pending with the reason named in the bundle notices;
provider failure yields a labelled deterministic bundle. AI never
decides pass/fail — generated tests are ordinary pytest.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from asta.audit import SecretRedactor
from asta.cases.models import TestCase
from asta.codegen.concretize import concretize_case
from asta.codegen.models import Concretization
from asta.codegen.templates import header_comment, import_spec, test_name_for
from asta.understand.models import CodeIndex
from asta.understand.retrieval import retrieve_context

_FORBIDDEN_IMPORTS = {
    "socket", "subprocess", "shutil", "requests", "httpx", "urllib",
    "os", "pty", "multiprocessing",
}
_FORBIDDEN_CALLS = {
    "open", "eval", "exec", "compile", "__import__", "system", "popen",
    "write_text", "write_bytes", "unlink", "rmtree", "remove", "rename",
}


class _AICodeBlock(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_id: str
    code: str


class _AICodePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    blocks: list[_AICodeBlock] = Field(default_factory=list)


def index_symbols(index: CodeIndex) -> dict[str, set[str]]:
    """Module -> top-level names, from the G1 index (no target code read)."""
    symbols: dict[str, set[str]] = {}
    for f in index.files:
        if f.is_test or f.language != "python":
            continue
        _, module = import_spec("tests/generated/test_x.py", f.path, index)
        names = symbols.setdefault(module, set())
        for sym in f.symbols:
            if "." not in sym.name:
                names.add(sym.name)
        for schema in f.schemas:
            names.add(schema.name)
        for route in f.routes:
            names.add(route.handler.rsplit(".", 1)[-1])
            # App object name from the handler decorator, e.g. app.post(...)
            for sym in f.symbols:
                if sym.name.rsplit(".", 1)[-1] == route.handler.rsplit(".", 1)[-1]:
                    for dec in sym.decorators:
                        m = re.match(r"([A-Za-z_]\w*)\.", dec)
                        if m:
                            names.add(m.group(1))
    return symbols


def _strength_errors(case: TestCase, conc: Concretization, code: str) -> list[str]:
    """Cap assertions at the case's provenance-derived strength."""
    if conc.assertion_strength == "user_confirmed":
        return []
    errors: list[str] = []
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return errors  # syntax reported by validate_generated_draft
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assert):
            continue
        for sub in ast.walk(node.test):
            if not isinstance(sub, ast.Compare):
                continue
            operands = [sub.left, *sub.comparators]
            has_literal = any(
                isinstance(o, ast.Constant)
                and o.value is not None
                and not isinstance(o.value, bool)
                for o in operands
            )
            if not has_literal or not any(
                isinstance(op, ast.Eq) for op in sub.ops
            ):
                continue
            dump = ast.dump(sub)
            if "status_code" in dump:
                if conc.assertion_strength == "weak":
                    errors.append(
                        "assertion exceeds weak (inferred) strength: literal "
                        "status_code equality; assert a status class instead"
                    )
            else:
                errors.append(
                    "assertion exceeds "
                    f"{conc.assertion_strength} strength: literal result-value "
                    "equality requires a user-confirmed oracle "
                    "(--confirm-expected)"
                )
    return errors


def _safety_errors(code: str) -> list[str]:
    errors: list[str] = []
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return errors
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] in _FORBIDDEN_IMPORTS:
                    errors.append(f"forbidden import in generated test: {alias.name}")
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module.split(".")[0] in _FORBIDDEN_IMPORTS:
                errors.append(f"forbidden import in generated test: {node.module}")
        elif isinstance(node, ast.Call):
            fn = node.func
            name = (
                fn.id if isinstance(fn, ast.Name)
                else fn.attr if isinstance(fn, ast.Attribute)
                else ""
            )
            if name in _FORBIDDEN_CALLS:
                errors.append(
                    f"forbidden call in generated test: {name} "
                    "(no network/file writes outside tmp)"
                )
    return errors


def validate_ai_block(
    case: TestCase,
    conc: Concretization,
    code: str,
    index: CodeIndex,
    *,
    project_path: Path | None = None,
) -> list[str]:
    """All G3 guards for one AI block; empty list means accepted."""
    from asta.ai.generator import (
        _project_python_symbols,
        validate_draft_imports,
        validate_generated_draft,
    )

    errors: list[str] = []
    redacted, findings = SecretRedactor.redact_text(code)
    if findings or redacted != code:
        errors.append("secret-shaped literal in generated code; block rejected")
    ok, _count, draft_errors = validate_generated_draft(
        "tests/generated/test_asta_ai.py", code,
        stack="python", is_ai_generated=True,
    )
    if not ok:
        errors.extend(draft_errors)
    symbols = (
        _project_python_symbols(Path(project_path))
        if project_path is not None
        else index_symbols(index)
    )
    errors.extend(validate_draft_imports(code, symbols))
    errors.extend(_strength_errors(case, conc, code))
    errors.extend(_safety_errors(code))
    if not re.search(r"^def test_\w+\(", code, re.M):
        errors.append("AI block defines no test_* function")
    return errors


def _normalize_block(case: TestCase, conc: Concretization, code: str) -> str:
    """Rename the test function to the mapped node name; add header."""
    code = code.strip("\n")
    code = re.sub(
        r"^def test_\w+\(", f"def {test_name_for(case)}(", code, count=1, flags=re.M
    )
    return header_comment(case, conc, "ai") + "\n" + code + "\n"


def generate_ai_blocks(
    cases: list[TestCase],
    index: CodeIndex,
    llm_client: Any,
    *,
    confirm_remote_cb: Any = None,
    project_path: Path | None = None,
) -> tuple[dict[str, str], list[str]]:
    """Offer template-declined approved cases to AI; validate every block.

    Returns (case_id -> accepted code block, notices). Never raises:
    provider failure returns no blocks plus a labelled fallback notice.
    """
    targets: list[tuple[TestCase, Concretization]] = []
    for case in sorted(cases, key=lambda c: c.id):
        if case.status != "approved" or case.execution == "manual" or case.stale:
            continue
        if case.type not in {"api", "unit"}:
            continue
        conc = concretize_case(case, index)
        if not conc.concretizable:
            targets.append((case, conc))
    if not targets:
        return {}, []

    from asta.ai.provider import AITask

    listing = "\n".join(
        f"- {case.id}: {case.title} [type={case.type} "
        f"technique={case.technique} expected_source={case.expected_source} "
        f"assertion_strength={conc.assertion_strength} "
        f"test_name={test_name_for(case)}]\n"
        f"  steps: {[(s.action, s.input) for s in case.steps]}\n"
        f"  expected: {case.expected_result}\n"
        f"  template declined: {conc.decline_reason}"
        for case, conc in targets
    )
    focus = " ".join(case.title for case, _ in targets)
    try:
        result = llm_client.generate_structured(
            task=AITask.CODE_GENERATION,
            system_prompt=(
                "You write pytest test code for approved test cases that "
                "deterministic templates could not concretize. One code "
                "block per case_id, defining exactly the named test "
                "function, including any imports it needs. Use only "
                "symbols/routes/schemas present in the context; never "
                "invent symbols. Assertion strength: weak (inferred) "
                "cases must assert only status classes / shape / "
                "finiteness, never literal result values or literal "
                "status codes; concrete cases may assert status/shape "
                "but not literal result values; only user_confirmed "
                "cases may assert literal values. No network, no file "
                "writes, no secrets, no server startup: use FastAPI "
                "TestClient for api cases."
            ),
            user_prompt=(
                "Write test code for these cases. Return JSON {blocks: "
                "[{case_id, code}]}.\n" + listing
            ),
            response_model=_AICodePayload,
            untrusted_context=retrieve_context(index, focus),
            confirm_remote_cb=confirm_remote_cb,
        )
    except Exception as exc:
        return {}, [
            f"AI code generation skipped ({exc}); showing deterministic "
            "bundle (fallback)."
        ]

    by_id = {case.id: (case, conc) for case, conc in targets}
    accepted: dict[str, str] = {}
    notices: list[str] = []
    for block in result.parsed.blocks:
        entry = by_id.get(block.case_id)
        if entry is None:
            notices.append(
                f"AI block for unknown/unrequested case {block.case_id} dropped."
            )
            continue
        case, conc = entry
        code = _normalize_block(case, conc, block.code)
        errors = validate_ai_block(
            case, conc, code, index, project_path=project_path
        )
        if errors:
            notices.append(
                f"AI block for {case.id} rejected ({'; '.join(errors)}); "
                "case stays pending (fallback)."
            )
            continue
        accepted[case.id] = code
    if not accepted:
        notices.append(
            "AI code generation returned no usable blocks; showing "
            "deterministic bundle (fallback)."
        )
    return accepted, notices
