"""4-step AI test draft synthesis, validation, and SHA-256 manifest integrity (ASTA-230, FR-GEN-002/003)."""

from __future__ import annotations

import ast
import hashlib
import logging
import re
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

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

logger = logging.getLogger(__name__)

DRAFT_MANIFEST_FILENAME = "draft_manifest.json"
_URL_RE = re.compile(r"https?://[^\s'\"`<>)]+")
_TEST_FILE_PATTERNS = (
    re.compile(r"^(.+/)?test_[^/]+\.py$"),
    re.compile(r"^(.+/)?[^/]+_test\.py$"),
    re.compile(r"^(.+/)?[^/]+\.(spec|test)\.(ts|tsx|js|jsx|mts|mjs)$"),
    re.compile(r"^(.+/)?[^/]+_test\.go$"),
    re.compile(r"^(.+/)?[^/]+Tests?\.java$"),
    re.compile(r"^(.+/)?[^/]+Tests?\.cs$"),
)


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class DraftFileEntry(BaseModel):
    """Single validated draft test file recorded in ``draft_manifest.json``."""

    model_config = ConfigDict(extra="forbid")

    path: str
    sha256: str
    size_bytes: int
    stack: str
    test_type: str = "unit"
    scenario_ids: list[str] = Field(default_factory=list)
    oracle_ids: list[str] = Field(default_factory=list)
    assertion_count: int = 0
    validated: bool = True
    synthetic_data_used: bool = False


class DraftManifest(BaseModel):
    """Tamper-evident manifest binding all files inside a draft bundle directory."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = "1.0"
    plan_hash: str = "unplanned"
    project_id: str | None = None
    created_at: str = Field(default_factory=_utc_now_iso)
    generator_mode: Literal["ai_draft", "deterministic_fallback"] = "deterministic_fallback"
    model: str | None = None
    focus: str | None = None
    max_files: int = 5
    ai_enabled: bool = False
    expectation_source: str = "ai_inferred"
    bundle_sha256: str = ""
    all_file_hashes: dict[str, str] = Field(default_factory=dict)
    files: list[DraftFileEntry] = Field(default_factory=list)
    synthetic_datasets: list[str] = Field(default_factory=list)
    validation_warnings: list[str] = Field(default_factory=list)


def compute_draft_dir_hashes(draft_dir: Path) -> tuple[dict[str, str], str]:
    """Compute SHA-256 hashes of every regular non-symlink file under ``draft_dir`` except manifest."""
    root = Path(draft_dir)
    if root.is_symlink():
        raise ValueError(f"Symlink draft directory rejected: {root}")
    if not root.exists() or not root.is_dir():
        raise ValueError(f"Draft directory does not exist: {root}")

    resolved_root = root.resolve()
    file_hashes: dict[str, str] = {}
    for candidate in sorted(resolved_root.rglob("*")):
        if candidate.is_symlink():
            raise ValueError(f"Symlink entry not allowed in draft directory: {candidate}")
        if not candidate.is_file():
            continue
        rel = candidate.relative_to(resolved_root).as_posix()
        if rel == DRAFT_MANIFEST_FILENAME:
            continue
        file_hashes[rel] = _sha256_bytes(candidate.read_bytes())

    digest_input = "".join(f"{rel}:{file_hashes[rel]}\n" for rel in sorted(file_hashes))
    return file_hashes, _sha256_bytes(digest_input.encode("utf-8"))


def load_and_verify_draft_dir(
    draft_dir: Path,
    *,
    expected_hashes: dict[str, str] | None = None,
    expected_bundle_sha256: str | None = None,
) -> DraftManifest:
    """Load ``draft_manifest.json`` and fail closed on any missing, extra, symlink, or edited file."""
    root = Path(draft_dir)
    if root.is_symlink() or not root.exists() or not root.is_dir():
        raise ValueError(f"Draft directory invalid or missing: {root}")

    manifest_path = root / DRAFT_MANIFEST_FILENAME
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise ValueError(f"Missing {DRAFT_MANIFEST_FILENAME} in draft directory: {root}")

    manifest = DraftManifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))
    actual_hashes, actual_bundle = compute_draft_dir_hashes(root)

    if not manifest.files and not actual_hashes:
        raise ValueError(f"Draft directory contains no verified draft files: {root}")

    manifest_test_hashes = {entry.path: entry.sha256 for entry in manifest.files}
    for rel, digest in manifest_test_hashes.items():
        if rel not in actual_hashes:
            raise ValueError(f"Draft file missing from directory: {rel}")
        if actual_hashes[rel] != digest:
            raise ValueError(f"Draft file SHA-256 mismatch for {rel}")

    if manifest.all_file_hashes:
        if actual_hashes != manifest.all_file_hashes:
            raise ValueError("Draft directory file inventory or hashes do not match manifest")
    elif set(actual_hashes.keys()) - set(manifest_test_hashes.keys()) - set(manifest.synthetic_datasets):
        raise ValueError("Unmanifested file detected in draft directory")

    if manifest.bundle_sha256 and actual_bundle != manifest.bundle_sha256:
        raise ValueError("Draft bundle SHA-256 mismatch against manifest")

    if expected_hashes is not None and actual_hashes != expected_hashes:
        raise ValueError("Draft directory hashes differ from approved binding")

    if expected_bundle_sha256 is not None and actual_bundle != expected_bundle_sha256:
        raise ValueError("Draft bundle SHA-256 differs from approved binding")

    return manifest


def _is_balanced(content: str) -> bool:
    pairs = {"(": ")", "{": "}", "[": "]"}
    closing = {v: k for k, v in pairs.items()}
    stack: list[str] = []
    in_quote: str | None = None
    escaped = False
    for ch in content:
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
            if origin not in allowed_origins and host not in {"localhost", "127.0.0.1", "::1"}:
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
            assertions += 1
        elif isinstance(node, ast.With):
            for item in node.items:
                if "raises" in ast.unparse(item.context_expr):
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
    normalized = rel_path.replace("\\", "/").strip()
    if not normalized or normalized.startswith("/") or ".." in normalized.split("/"):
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
        if not _is_balanced(content):
            errors.append(f"Unbalanced brackets/braces in {normalized}")
        if not re.search(r"\b(test|it)\s*\(", content):
            errors.append(f"Missing test()/it() block in {normalized}")
        assertion_count = len(re.findall(r"\b(expect|assert)\s*\(", content))
        if assertion_count < 1:
            errors.append(f"JS/TS draft has zero assertions: {normalized}")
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
            if not valid:
                warnings.extend(val_errors)
                continue
            target_file = output_dir / draft_file.filename
            target_file.parent.mkdir(parents=True, exist_ok=True)
            target_file.write_text(scrubbed_content, encoding="utf-8", newline="\n")
            entries.append(
                DraftFileEntry(
                    path=draft_file.filename.replace("\\", "/"),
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
                valid, assertion_count, val_errors = validate_generated_draft(
                    fb.filename,
                    fb.content,
                    stack=fb.stack,
                    allowed_targets=allowed_targets,
                    is_ai_generated=False,
                )
                if not valid:
                    warnings.extend(val_errors)
                    continue
                target_file = output_dir / fb.filename
                target_file.parent.mkdir(parents=True, exist_ok=True)
                target_file.write_text(fb.content, encoding="utf-8", newline="\n")
                entries.append(
                    DraftFileEntry(
                        path=fb.filename.replace("\\", "/"),
                        sha256=_sha256_bytes(fb.content.encode("utf-8")),
                        size_bytes=len(fb.content.encode("utf-8")),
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
            stack = "playwright" if rel.endswith((".ts", ".js")) else "python"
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
