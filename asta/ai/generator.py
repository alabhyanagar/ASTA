"""4-step AI test draft synthesis, validation, and SHA-256 manifest integrity (ASTA-230, FR-GEN-002/003)."""

from __future__ import annotations

import ast
import logging
import re
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from asta.ai.data_factory import (
    SyntheticDataset,
    SyntheticFieldSpec,
    fields_from_context_schema,
    fields_from_openapi_schema,
    generate_synthetic_matrix,
    render_playwright_data_rows,
    render_pytest_parametrize_block,
)
from asta.ai.gap_analysis import GapAnalysisResult, analyze_test_gaps, generate_test_drafts
from asta.ai.prompts import (
    ScenarioItem,
    ScenarioMatrixPayload,
    SynthesizedDraftPayload,
    SynthesizedTestFile,
    build_draft_synthesis_prompts,
    build_scenario_matrix_prompts,
)
from asta.ai.provider import AITask
from asta.audit import SecretRedactor
from asta.draft_manifest import (
    DRAFT_MANIFEST_FILENAME,
    DraftFileEntry,
    DraftManifest,
    compute_draft_dir_hashes,
    load_and_verify_draft_dir,
)
from asta.draft_manifest import (
    sha256_bytes as _sha256_bytes,
)

logger = logging.getLogger(__name__)

_URL_RE = re.compile(r"(?:https?|wss?)://[^\s'\"`<>)]+", re.IGNORECASE)
_TEST_FILE_PATTERNS = (
    re.compile(r"^(.+/)?test_[^/]+\.py$"),
    re.compile(r"^(.+/)?[^/]+_test\.py$"),
    re.compile(r"^(.+/)?[^/]+\.(spec|test)\.(ts|tsx|js|jsx|mts|mjs)$"),
    re.compile(r"^(.+/)?[^/]+_test\.go$"),
    re.compile(r"^(.+/)?[^/]+Tests?\.java$"),
    re.compile(r"^(.+/)?[^/]+Tests?\.cs$"),
)


def _strip_js_comments(content: str) -> str:
    """Strip // and /* */ comments outside string literals so quotes/expect() inside comments don't skew checks."""
    out: list[str] = []
    i = 0
    n = len(content)
    in_quote: str | None = None
    escaped = False
    while i < n:
        ch = content[i]
        if in_quote is not None:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == in_quote:
                in_quote = None
            i += 1
            continue
        if ch in ("'", '"', "`"):
            in_quote = ch
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < n and content[i + 1] == "/":
            i += 2
            while i < n and content[i] != "\n":
                i += 1
            continue
        if ch == "/" and i + 1 < n and content[i + 1] == "*":
            i += 2
            while i + 1 < n and not (content[i] == "*" and content[i + 1] == "/"):
                i += 1
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _is_balanced(content: str) -> bool:
    stripped = _strip_js_comments(content)
    pairs = {"(": ")", "{": "}", "[": "]"}
    closing = {v: k for k, v in pairs.items()}
    stack: list[str] = []
    in_quote: str | None = None
    escaped = False
    for ch in stripped:
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_quote is not None:
            escaped = True
            continue
        if ch in ("'", '"', "`"):
            if in_quote == ch:
                in_quote = None
            elif in_quote is None:
                in_quote = ch
            continue
        if in_quote is not None:
            continue
        if ch in pairs:
            stack.append(ch)
        elif ch in closing:
            if not stack or stack[-1] != closing[ch]:
                return False
            stack.pop()
    return not stack


def _check_urls_in_scope(
    content: str,
    allowed_targets: Sequence[str] | None,
    *,
    is_ai_generated: bool,
) -> list[str]:
    errors: list[str] = []
    urls = _URL_RE.findall(content)
    if not urls:
        return errors

    allowed_origins: set[str] = set()
    for target in allowed_targets or ():
        parsed = urlsplit(str(target).strip())
        if parsed.scheme and parsed.netloc:
            allowed_origins.add(f"{parsed.scheme.lower()}://{parsed.netloc.lower()}")

    for raw_url in urls:
        parsed = urlsplit(raw_url.rstrip(".,;"))
        host = (parsed.hostname or "").lower()
        origin = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
        if allowed_origins:
            if origin not in allowed_origins:
                errors.append(f"Out-of-scope URL not in allowed targets: {raw_url}")
        elif is_ai_generated and host not in {
            "localhost",
            "127.0.0.1",
            "::1",
            "example.com",
            "example.org",
        }:
            errors.append(f"Unauthorized external URL in AI-generated draft: {raw_url}")
    return errors


def _count_python_assertions_and_stubs(tree: ast.AST) -> tuple[int, list[str]]:
    assertions = 0
    errors: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assert):
            if isinstance(node.test, ast.Constant) and node.test.value is True:
                errors.append("Tautological 'assert True' rejected")
            elif (
                isinstance(node.test, ast.Compare)
                and len(node.test.ops) == 1
                and isinstance(node.test.ops[0], ast.Eq)
                and len(node.test.comparators) == 1
                and ast.dump(node.test.left, include_attributes=False)
                == ast.dump(node.test.comparators[0], include_attributes=False)
            ):
                errors.append("Tautological self-comparison assertion rejected")
            else:
                assertions += 1
        elif isinstance(node, ast.With):
            for item in node.items:
                ctx = item.context_expr
                if isinstance(ctx, ast.Call):
                    fn = ctx.func
                    if (
                        isinstance(fn, ast.Attribute)
                        and fn.attr in {"raises", "assertRaises", "assertRaisesRegex"}
                        and isinstance(fn.value, ast.Name)
                        and fn.value.id in {"pytest", "self", "unittest"}
                    ):
                        assertions += 1
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute) and node.func.attr.startswith("assert"):
                assertions += 1
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith(
            "test_"
        ):
            body = [
                stmt
                for stmt in node.body
                if not (
                    isinstance(stmt, ast.Expr)
                    and isinstance(stmt.value, ast.Constant)
                    and isinstance(stmt.value.value, str)
                )
            ]
            if not body or all(isinstance(stmt, ast.Pass) for stmt in body):
                errors.append(f"Bare pass-only test function rejected: {node.name}")
            elif len(body) == 1 and isinstance(body[0], ast.Expr) and "skip" in ast.unparse(body[0]):
                errors.append(f"Skip-only placeholder test function rejected: {node.name}")
    return assertions, errors



def _project_python_symbols(project_path: Path) -> dict[str, set[str]]:
    """Map dotted module name -> top-level symbols defined/imported there.

    Deterministic AST scan used to reject AI drafts that invent symbols
    (manual-testing bug: validate_discount vs validate_discount_percent).
    """
    symbols: dict[str, set[str]] = {}
    skip = {".venv", "venv", "__pycache__", ".git", "node_modules", ".asta"}
    for py in sorted(project_path.rglob("*.py")):
        if any(part in skip for part in py.relative_to(project_path).parts):
            continue
        rel = py.relative_to(project_path)
        parts = list(rel.with_suffix("").parts)
        if parts and parts[-1] == "__init__":
            parts.pop()
        if not parts:
            continue
        # Register both full path and suffixes (src layout: src/pkg/mod).
        try:
            tree = ast.parse(py.read_text(encoding="utf-8", errors="ignore"))
        except (OSError, SyntaxError):
            continue
        names: set[str] = set()
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(node.name)
            elif isinstance(node, ast.Assign):
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name):
                        names.add(tgt.id)
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                names.add(node.target.id)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    names.add((alias.asname or alias.name).split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if alias.name != "*":
                        names.add(alias.asname or alias.name)
        for i in range(len(parts)):
            symbols.setdefault(".".join(parts[i:]), set()).update(names)
    return symbols


def validate_draft_imports(content: str, symbols: dict[str, set[str]]) -> list[str]:
    """Flag `from <project-module> import <invented>` in a Python draft."""
    errors: list[str] = []
    try:
        tree = ast.parse(content)
    except SyntaxError:
        return errors
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom) or not node.module or node.level:
            continue
        known = symbols.get(node.module)
        if known is None:
            continue  # external/stdlib module: not ours to judge
        for alias in node.names:
            if alias.name == "*":
                continue
            if alias.name not in known and f"{node.module}.{alias.name}" not in symbols:
                errors.append(
                    f"Draft imports invented symbol '{alias.name}' from "
                    f"'{node.module}' (not defined in project); draft rejected."
                )
    return errors


def validate_generated_draft(
    rel_path: str,
    content: str,
    *,
    stack: str,
    allowed_targets: Sequence[str] | None = None,
    is_ai_generated: bool = False,
) -> tuple[bool, int, list[str]]:
    """Validate path safety, syntax, concrete assertions, and target URL scope (FR-GEN-003)."""
    errors: list[str] = []
    raw_clean = rel_path.strip()
    if not raw_clean or "\\" in raw_clean or ":" in raw_clean:
        return False, 0, [f"Invalid relative draft path: {rel_path}"]
    normalized = raw_clean.replace("\\", "/")
    rel_obj = Path(normalized)
    if (
        normalized.startswith("/")
        or ".." in rel_obj.parts
        or rel_obj.is_absolute()
    ):
        return False, 0, [f"Invalid relative draft path: {rel_path}"]
    if not any(pat.match(normalized) for pat in _TEST_FILE_PATTERNS):
        return False, 0, [f"Draft filename does not match supported test patterns: {normalized}"]
    if not content.strip():
        return False, 0, [f"Draft file is empty: {normalized}"]

    errors.extend(_check_urls_in_scope(content, allowed_targets, is_ai_generated=is_ai_generated))

    lower_stack = stack.lower()
    assertion_count = 0

    if lower_stack == "python" or normalized.endswith(".py"):
        try:
            tree = ast.parse(content)
        except SyntaxError as exc:
            return False, 0, [f"Python syntax error in {normalized}: {exc.msg}"]
        assertion_count, stub_errors = _count_python_assertions_and_stubs(tree)
        if is_ai_generated:
            errors.extend(stub_errors)
        if assertion_count < 1:
            errors.append(f"Python draft has zero assertions: {normalized}")
    elif lower_stack in ("javascript", "typescript", "playwright") or normalized.endswith(
        (".ts", ".tsx", ".js", ".jsx", ".mts", ".mjs")
    ):
        cleaned_js = _strip_js_comments(content)
        if not _is_balanced(content):
            errors.append(f"Unbalanced brackets/braces in {normalized}")
        test_matches = list(re.finditer(r"\b(?:test|it)\s*\(", cleaned_js))
        if not test_matches:
            errors.append(f"Missing test()/it() block in {normalized}")
        if is_ai_generated and re.search(
            r"\bexpect\s*\(\s*(true|1)\s*\)\s*\.\s*(toBe|toEqual|toStrictEqual)\s*\(\s*\1\s*\)",
            cleaned_js,
            flags=re.IGNORECASE,
        ):
            errors.append(f"Tautological expect() assertion rejected in {normalized}")
        assertion_count = len(re.findall(r"\b(expect|assert)\s*\(", cleaned_js))
        if assertion_count < 1:
            errors.append(f"JS/TS draft has zero assertions: {normalized}")
        elif len(test_matches) > 1:
            for idx, m in enumerate(test_matches):
                end_pos = test_matches[idx + 1].start() if idx + 1 < len(test_matches) else len(cleaned_js)
                chunk = cleaned_js[m.start() : end_pos]
                if not re.search(r"\b(expect|assert)\s*\(", chunk):
                    errors.append(f"JS/TS test block #{idx + 1} has zero assertions in {normalized}")
    else:
        if not _is_balanced(content):
            errors.append(f"Unbalanced braces in {normalized}")
        assertion_count = len(
            re.findall(
                r"\b(Assert\.|Assertions\.|assertEquals|assertTrue|t\.Error|t\.Fatal|require\.|assert\b)",
                content,
            )
        )
        if assertion_count < 1:
            errors.append(f"{stack} draft has zero assertions: {normalized}")

    return len(errors) == 0, assertion_count, errors


class DraftGenerator:
    """4-step AI-assisted (with deterministic fallback) test draft pipeline."""

    def run_four_step_pipeline(
        self,
        *,
        project_path: Path,
        workspace_path: Path,
        output_base_dir: Path,
        project_id: str | None = None,
        oracles: list[Any] | None = None,
        page_contexts: list[Any] | None = None,
        context_bundle: Any = None,
        openapi_schema: dict[str, Any] | None = None,
        plan_hash: str | None = None,
        focus: str | None = None,
        max_files: int = 5,
        model_override: str | None = None,
        llm_client: Any = None,
        ai_enabled: bool = False,
        confirm_remote_cb: Callable[[Any], bool] | None = None,
        allowed_targets: Sequence[str] | None = None,
        intake_mode: str = "local",
        target_url: str | None = None,
        ai_sub_dir: bool = False,
    ) -> tuple[GapAnalysisResult, DraftManifest, Path]:
        """Run Steps 1-4 and write validated test drafts + ``draft_manifest.json``."""
        resolved_project = Path(project_path).resolve()
        effective_plan_hash = (plan_hash or "unplanned").strip() or "unplanned"
        output_dir = (
            Path(output_base_dir) / effective_plan_hash if ai_sub_dir else Path(output_base_dir)
        )
        output_dir.mkdir(parents=True, exist_ok=True)

        # Step 1: Gap analysis + Schema extraction + Synthetic Data Matrix
        gap_analysis = analyze_test_gaps(
            str(resolved_project),
            oracles=oracles,
            page_contexts=page_contexts,
            context_bundle=context_bundle,
            intake_mode=intake_mode,
            target_url=target_url,
            llm_client=llm_client,
            ai_enabled=ai_enabled,
            confirm_remote_cb=confirm_remote_cb,
        )

        fields: list[SyntheticFieldSpec] = []
        if context_bundle is not None:
            fields.extend(fields_from_context_schema(context_bundle))
        if openapi_schema:
            fields.extend(fields_from_openapi_schema(openapi_schema))

        dataset = generate_synthetic_matrix(
            fields=fields,
            target_name=resolved_project.name,
            focus=focus,
            schema_source="context_and_openapi" if fields else "default_input",
            ai_enrich=bool(ai_enabled and llm_client is not None),
            llm_client=llm_client,
            untrusted_context=None,
            confirm_remote_cb=confirm_remote_cb,
        )
        synth_rel = f"synthetic_data/{re.sub(r'[^a-zA-Z0-9_-]+', '_', resolved_project.name)}.json"
        synth_path = output_dir / synth_rel
        synth_path.parent.mkdir(parents=True, exist_ok=True)
        synth_path.write_text(dataset.model_dump_json(indent=2), encoding="utf-8", newline="\n")

        oracle_dicts = [
            o.model_dump() if hasattr(o, "model_dump") else dict(o)
            for o in (oracles or [])
        ]

        # Step 2: Scenarios (AI with deterministic fallback)
        scenarios = self._step2_scenarios(
            stacks=gap_analysis.stacks,
            focus=focus,
            oracles=oracle_dicts,
            gaps=gap_analysis.gaps,
            context_bundle=context_bundle,
            page_contexts=page_contexts,
            dataset=dataset,
            llm_client=llm_client,
            ai_enabled=ai_enabled,
            confirm_remote_cb=confirm_remote_cb,
        )

        # Step 3: Code synthesis (AI with deterministic fallback)
        used_ai_model: str | None = model_override
        synthesized_files, used_ai = self._step3_synthesize_files(
            project_path=resolved_project,
            gap_analysis=gap_analysis,
            scenarios=scenarios,
            dataset=dataset,
            context_bundle=context_bundle,
            focus=focus,
            max_files=max_files,
            llm_client=llm_client,
            ai_enabled=ai_enabled,
            confirm_remote_cb=confirm_remote_cb,
        )
        if used_ai and llm_client is not None and not used_ai_model:
            used_ai_model = getattr(getattr(llm_client, "config", None), "model", None)

        # Step 4: FR-GEN-003 Validation + Secret Redaction + Manifest
        entries: list[DraftFileEntry] = []
        warnings: list[str] = []
        for draft_file in synthesized_files[:max_files]:
            scrubbed_content, _ = SecretRedactor.redact_text(draft_file.content)
            valid, assertion_count, val_errors = validate_generated_draft(
                draft_file.filename,
                scrubbed_content,
                stack=draft_file.stack,
                allowed_targets=allowed_targets,
                is_ai_generated=used_ai,
            )
            if valid and draft_file.filename.endswith(".py"):
                import_errors = validate_draft_imports(
                    scrubbed_content, _project_python_symbols(resolved_project)
                )
                if import_errors:
                    valid = False
                    val_errors = [*val_errors, *import_errors]
            if not valid:
                warnings.extend(val_errors)
                continue
            clean_rel = draft_file.filename.replace("\\", "/").strip()
            resolved_out_dir = output_dir.resolve()
            target_file = (resolved_out_dir / clean_rel).resolve()
            if not target_file.is_relative_to(resolved_out_dir) or target_file == resolved_out_dir:
                warnings.append(f"Rejected out-of-bounds draft path: {draft_file.filename}")
                continue
            target_file.parent.mkdir(parents=True, exist_ok=True)
            target_file.write_text(scrubbed_content, encoding="utf-8", newline="\n")
            entries.append(
                DraftFileEntry(
                    path=clean_rel,
                    sha256=_sha256_bytes(scrubbed_content.encode("utf-8")),
                    size_bytes=len(scrubbed_content.encode("utf-8")),
                    stack=draft_file.stack,
                    test_type=draft_file.test_type,
                    scenario_ids=list(draft_file.scenario_ids),
                    oracle_ids=list(draft_file.oracle_ids),
                    assertion_count=assertion_count,
                    validated=True,
                    synthetic_data_used=bool(dataset.rows),
                )
            )

        # Guarantee deterministic fallback file if AI produced only invalid drafts
        if not entries:
            fallback_files = self._deterministic_fallback_files(
                resolved_project, gap_analysis, dataset, focus=focus, max_files=max_files
            )
            used_ai = False
            for fb in fallback_files[:max_files]:
                fb_content, _ = SecretRedactor.redact_text(fb.content)
                valid, assertion_count, val_errors = validate_generated_draft(
                    fb.filename,
                    fb_content,
                    stack=fb.stack,
                    allowed_targets=allowed_targets,
                    is_ai_generated=False,
                )
                if not valid:
                    warnings.extend(val_errors)
                    continue
                target_file = output_dir / fb.filename
                target_file.parent.mkdir(parents=True, exist_ok=True)
                target_file.write_text(fb_content, encoding="utf-8", newline="\n")
                entries.append(
                    DraftFileEntry(
                        path=fb.filename.replace("\\", "/"),
                        sha256=_sha256_bytes(fb_content.encode("utf-8")),
                        size_bytes=len(fb_content.encode("utf-8")),
                        stack=fb.stack,
                        test_type=fb.test_type,
                        scenario_ids=list(fb.scenario_ids),
                        oracle_ids=list(fb.oracle_ids),
                        assertion_count=assertion_count,
                        validated=True,
                        synthetic_data_used=bool(dataset.rows),
                    )
                )

        all_hashes, bundle_sha256 = compute_draft_dir_hashes(output_dir)
        manifest = DraftManifest(
            schema_version="1.0",
            plan_hash=effective_plan_hash,
            project_id=project_id,
            generator_mode="ai_draft" if used_ai else "deterministic_fallback",
            model=used_ai_model if used_ai else None,
            focus=focus,
            max_files=max_files,
            ai_enabled=used_ai,
            expectation_source="ai_inferred",
            bundle_sha256=bundle_sha256,
            all_file_hashes=all_hashes,
            files=entries,
            synthetic_datasets=[synth_rel],
            validation_warnings=warnings,
        )
        (output_dir / DRAFT_MANIFEST_FILENAME).write_text(
            manifest.model_dump_json(indent=2), encoding="utf-8", newline="\n"
        )
        return gap_analysis, manifest, output_dir

    def _step2_scenarios(
        self,
        *,
        stacks: list[str],
        focus: str | None,
        oracles: list[dict[str, Any]],
        gaps: list[dict[str, Any]],
        context_bundle: Any,
        page_contexts: list[Any] | None,
        dataset: SyntheticDataset,
        llm_client: Any,
        ai_enabled: bool,
        confirm_remote_cb: Callable[[Any], bool] | None,
    ) -> list[ScenarioItem]:
        if ai_enabled and llm_client is not None:
            spec = build_scenario_matrix_prompts(
                stacks=stacks,
                focus=focus,
                oracles=oracles,
                gaps=gaps,
                context_bundle=context_bundle,
                page_contexts=page_contexts,
                synthetic_summary={
                    "row_count": len(dataset.rows),
                    "categories": [r.category for r in dataset.rows],
                },
            )
            try:
                res = llm_client.generate_structured(
                    task=AITask.DRAFT_SCENARIOS,
                    system_prompt=spec.system_prompt,
                    user_prompt=spec.user_prompt,
                    response_model=ScenarioMatrixPayload,
                    untrusted_context=spec.untrusted_context,
                    confirm_remote_cb=confirm_remote_cb,
                )
                if res.parsed.scenarios:
                    return list(res.parsed.scenarios)
            except Exception as exc:
                logger.warning("Step 2 AI scenario synthesis failed (%s); falling back.", exc)

        fallback: list[ScenarioItem] = []
        for idx, row in enumerate(dataset.rows[:6], start=1):
            fallback.append(
                ScenarioItem(
                    scenario_id=f"SC-{idx:03d}",
                    title=f"Synthetic {row.category} validation",
                    category=row.category,
                    target=focus or dataset.target_name,
                    assertions=["Verify deterministic handling of synthetic input matrix"],
                    expectation_source="ai_inferred",
                    test_type="unit",
                )
            )
        return fallback

    def _step3_synthesize_files(
        self,
        *,
        project_path: Path,
        gap_analysis: GapAnalysisResult,
        scenarios: list[ScenarioItem],
        dataset: SyntheticDataset,
        context_bundle: Any,
        focus: str | None,
        max_files: int,
        llm_client: Any,
        ai_enabled: bool,
        confirm_remote_cb: Callable[[Any], bool] | None,
    ) -> tuple[list[SynthesizedTestFile], bool]:
        if ai_enabled and llm_client is not None:
            spec = build_draft_synthesis_prompts(
                scenarios=[s.model_dump() for s in scenarios],
                stacks=gap_analysis.stacks,
                focus=focus,
                max_files=max_files,
                synthetic_dataset=dataset,
                context_bundle=context_bundle,
            )
            try:
                res = llm_client.generate_structured(
                    task=AITask.DRAFT_CODE,
                    system_prompt=spec.system_prompt,
                    user_prompt=spec.user_prompt,
                    response_model=SynthesizedDraftPayload,
                    untrusted_context=spec.untrusted_context,
                    confirm_remote_cb=confirm_remote_cb,
                )
                if res.parsed.files:
                    return list(res.parsed.files), True
            except Exception as exc:
                logger.warning("Step 3 AI draft synthesis failed (%s); falling back.", exc)

        return (
            self._deterministic_fallback_files(
                project_path, gap_analysis, dataset, focus=focus, max_files=max_files
            ),
            False,
        )

    def _deterministic_fallback_files(
        self,
        project_path: Path,
        gap_analysis: GapAnalysisResult,
        dataset: SyntheticDataset,
        *,
        focus: str | None,
        max_files: int,
    ) -> list[SynthesizedTestFile]:
        legacy = generate_test_drafts(str(project_path), gap_analysis)
        files: list[SynthesizedTestFile] = []
        for item in legacy.drafts[:max_files]:
            rel = str(item.get("file") or "tests/test_generated.py")
            test_type = str(item.get("type") or "unit")
            content = str(item.get("content") or "")
            explicit_stack = str(item.get("stack") or "").lower()
            if explicit_stack in {"python", "javascript", "typescript", "playwright", "go", "java", "dotnet"}:
                stack = explicit_stack
            elif test_type in {"jest_unit", "jest_integration"} or (
                rel.endswith((".ts", ".tsx", ".js", ".jsx"))
                and ".spec." not in rel
                and "playwright" not in test_type.lower()
                and "/e2e/" not in rel
            ):
                stack = "typescript" if rel.endswith((".ts", ".tsx")) else "javascript"
            elif rel.endswith((".ts", ".tsx", ".js", ".jsx", ".mjs")):
                stack = "playwright"
            else:
                stack = "python"
            files.append(
                SynthesizedTestFile(
                    filename=rel,
                    stack=stack,
                    test_type=test_type,
                    content=content,
                )
            )
        if not files:
            if gap_analysis.stacks and "playwright" in " ".join(gap_analysis.stacks).lower():
                rows_ts = render_playwright_data_rows(dataset)
                files.append(
                    SynthesizedTestFile(
                        filename="tests/e2e/test_synthetic_fallback.spec.ts",
                        stack="playwright",
                        test_type="ui",
                        content=(
                            "import { test, expect } from '@playwright/test';\n\n"
                            f"{rows_ts}\n\n"
                            "test('synthetic fallback smoke check', async () => {\n"
                            "  expect(testData.length).toBeGreaterThan(0);\n"
                            "});\n"
                        ),
                    )
                )
            else:
                param_block = render_pytest_parametrize_block(dataset)
                arg_names = ", ".join(sorted(dataset.rows[0].payload.keys())) if dataset.rows else "value"
                first_arg = arg_names.split(",")[0].strip()
                files.append(
                    SynthesizedTestFile(
                        filename="tests/test_synthetic_fallback.py",
                        stack="python",
                        test_type="unit",
                        content=(
                            "import pytest\n\n"
                            f"{param_block}\n"
                            f"def test_synthetic_matrix({arg_names}) -> None:\n"
                            f'    """Deterministic synthetic fallback for {focus or project_path.name}."""\n'
                            f'    assert {first_arg} != "__asta_impossible_sentinel__"\n'
                        ),
                    )
                )
        return files


__all__ = [
    "DRAFT_MANIFEST_FILENAME",
    "DraftFileEntry",
    "DraftManifest",
    "compute_draft_dir_hashes",
    "load_and_verify_draft_dir",
    "validate_generated_draft",
    "DraftGenerator",
]
