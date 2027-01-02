"""Deterministic AI-free evaluator for ASTA M1b (ASTA-080, ASTA-081).

This module must never import or invoke any AI/LLM provider or gateway.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from asta.adapters.pytest_adapter import PytestExecutionOutput
from asta.coverage import CoverageReport


class AttemptStatus(StrEnum):
    """Canonical attempt statuses per SRS FR-EVAL-001 and Data Contracts §3.1."""

    PASSED = "Passed"
    FAILED = "Failed"
    FLAKY = "Flaky"
    SKIPPED = "Skipped"
    BLOCKED = "Blocked"
    INCONCLUSIVE = "Inconclusive"
    UNSUPPORTED = "Unsupported"
    ERROR = "Error"


class OverallVerdict(StrEnum):
    """Canonical overall run verdicts per SRS FR-EVAL-008 and Data Contracts §3.2."""

    FAILURES_FOUND = "Failures found"
    UNRELIABLE_RESULTS = "Unreliable results"
    PASSED_IN_TESTED_SCOPE = "Passed in tested scope"
    NO_RESULT = "No result"


class QualityDisposition(StrEnum):
    """Separate suite quality disposition per SRS FR-EVAL-009."""

    ACCEPTED = "Accepted"
    NEEDS_REVIEW = "Needs review"
    REJECTED = "Rejected"


class ExpectationSource(StrEnum):
    """Expectation provenance categories per Data Contracts §4."""

    USER_CRITERIA = "user_criteria"
    FORMAL_SPECIFICATION = "formal_specification"
    EXISTING_TEST = "existing_test"
    CONFIGURED_THRESHOLD = "configured_threshold"
    DEFINED_UNIVERSAL_CHECK = "defined_universal_check"
    AI_INFERRED = "ai_inferred"
    AI_DRAFT_HUMAN_APPROVED = "ai_draft_human_approved"
    NONE = "none"


AUTHORITATIVE_EXPECTATION_SOURCES: frozenset[ExpectationSource] = frozenset(
    {
        ExpectationSource.USER_CRITERIA,
        ExpectationSource.FORMAL_SPECIFICATION,
        ExpectationSource.EXISTING_TEST,
        ExpectationSource.CONFIGURED_THRESHOLD,
        ExpectationSource.DEFINED_UNIVERSAL_CHECK,
        ExpectationSource.AI_DRAFT_HUMAN_APPROVED,
    }
)

_EXPECTATION_ALIASES: dict[str, ExpectationSource] = {
    "user_criteria": ExpectationSource.USER_CRITERIA,
    "user criteria": ExpectationSource.USER_CRITERIA,
    "formal_specification": ExpectationSource.FORMAL_SPECIFICATION,
    "formal specification": ExpectationSource.FORMAL_SPECIFICATION,
    "formal_spec": ExpectationSource.FORMAL_SPECIFICATION,
    "existing_test": ExpectationSource.EXISTING_TEST,
    "existing test": ExpectationSource.EXISTING_TEST,
    "configured_threshold": ExpectationSource.CONFIGURED_THRESHOLD,
    "configured threshold": ExpectationSource.CONFIGURED_THRESHOLD,
    "defined_universal_check": ExpectationSource.DEFINED_UNIVERSAL_CHECK,
    "defined universal check": ExpectationSource.DEFINED_UNIVERSAL_CHECK,
    "ai_inferred": ExpectationSource.AI_INFERRED,
    "ai-inferred": ExpectationSource.AI_INFERRED,
    "ai": ExpectationSource.AI_INFERRED,
    "ai_draft_human_approved": ExpectationSource.AI_DRAFT_HUMAN_APPROVED,
    "ai draft human approved": ExpectationSource.AI_DRAFT_HUMAN_APPROVED,
    "none": ExpectationSource.NONE,
    "": ExpectationSource.NONE,
}


def normalize_expectation_source(source: ExpectationSource | str | None) -> ExpectationSource:
    """Normalize an expectation source string or enum to ExpectationSource."""
    if isinstance(source, ExpectationSource):
        return source
    if source is None:
        return ExpectationSource.NONE
    return _EXPECTATION_ALIASES.get(str(source).strip().lower(), ExpectationSource.NONE)


@dataclass(frozen=True)
class RetryPolicy:
    """Explicit configured retry policy; retries are never invented."""

    max_retries: int = 0

    def __post_init__(self) -> None:
        if self.max_retries < 0:
            raise ValueError("max_retries cannot be negative")


@dataclass(frozen=True)
class AttemptEvaluation:
    """Deterministic evaluation outcome for a single check attempt."""

    status: AttemptStatus
    expectation_source: ExpectationSource
    reason: str
    evidence_verified: bool
    authoritative_oracle: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "expectation_source": self.expectation_source.value,
            "reason": self.reason,
            "evidence_verified": self.evidence_verified,
            "authoritative_oracle": self.authoritative_oracle,
        }


@dataclass(frozen=True)
class CheckEvaluation:
    """Deterministic evaluation across all preserved attempts of a check."""

    check_id: str
    check_key: str
    capability_id: str
    status: AttemptStatus
    attempt_statuses: tuple[AttemptStatus, ...]
    expectation_source: ExpectationSource
    reason: str
    evidence_verified: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "check_id": self.check_id,
            "check_key": self.check_key,
            "capability_id": self.capability_id,
            "status": self.status.value,
            "attempt_statuses": [s.value for s in self.attempt_statuses],
            "expectation_source": self.expectation_source.value,
            "reason": self.reason,
            "evidence_verified": self.evidence_verified,
        }


@dataclass(frozen=True)
class RunEvaluation:
    """Deterministic overall verdict and separate quality disposition for a run."""

    overall_verdict: OverallVerdict
    quality_disposition: QualityDisposition
    status_counts: dict[str, int]
    checks: list[CheckEvaluation]
    tested_scope: list[str]
    unmeasured: dict[str, str] = field(
        default_factory=lambda: {
            "coverage": "not measured",
            "mutation_score": "not measured",
        }
    )
    quality_reason: str | None = None
    coverage: CoverageReport | None = None
    quality_gates: dict[str, Any] | None = None
    mutation: dict[str, Any] | None = None
    mocks: dict[str, Any] | None = None
    scope_limitation_note: str = (
        "Result applies strictly to the tested scope and executed checks; "
        "it does not certify overall system correctness or security."
    )

    def to_dict(self) -> dict[str, Any]:
        data = {
            "overall_verdict": self.overall_verdict.value,
            "quality_disposition": self.quality_disposition.value,
            "status_counts": dict(self.status_counts),
            "checks": [c.to_dict() for c in self.checks],
            "tested_scope": list(self.tested_scope),
            "unmeasured": dict(self.unmeasured),
            "scope_limitation_note": self.scope_limitation_note,
        }
        if self.quality_reason:
            data["quality_reason"] = self.quality_reason
        if self.coverage is not None:
            data["coverage"] = self.coverage.to_dict()
        if self.quality_gates is not None:
            data["quality_gates"] = dict(self.quality_gates)
        if self.mutation is not None:
            data["mutation"] = dict(self.mutation)
        if self.mocks is not None:
            data["mocks"] = dict(self.mocks)
        return data


@dataclass(frozen=True)
class AssertionAnalysisResult:
    """Conservative AST analysis of executed pytest tests for meaningful assertions."""

    status: str  # verified | assertion_free | uncertain | not_applicable
    needs_review: bool
    reason: str
    executed_cases: int = 0
    verified_cases: int = 0
    assertion_free_cases: tuple[str, ...] = ()
    uncertain_cases: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "needs_review": self.needs_review,
            "reason": self.reason,
            "executed_cases": self.executed_cases,
            "verified_cases": self.verified_cases,
            "assertion_free_cases": list(self.assertion_free_cases),
            "uncertain_cases": list(self.uncertain_cases),
        }


_TRIVIAL_BUILTINS = frozenset(
    {
        "abs", "all", "any", "bool", "dict", "enumerate", "float", "int",
        "isinstance", "issubclass", "len", "list", "max", "min", "print",
        "range", "repr", "set", "sorted", "str", "sum", "tuple", "type", "zip",
    }
)


def _collect_pytest_imports(tree: ast.Module) -> tuple[set[str], set[str], set[str]]:
    pytest_modules: set[str] = {"pytest"}
    raise_warn_names: set[str] = set()
    approx_names: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "pytest":
                    pytest_modules.add(alias.asname or "pytest")
        elif isinstance(node, ast.ImportFrom) and node.module == "pytest":
            for alias in node.names:
                local_name = alias.asname or alias.name
                if alias.name in ("raises", "warns"):
                    raise_warn_names.add(local_name)
                elif alias.name == "approx":
                    approx_names.add(local_name)
    return pytest_modules, raise_warn_names, approx_names


def _is_approx_call(node: ast.AST, pytest_modules: set[str], approx_names: set[str]) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        return func.value.id in pytest_modules and func.attr == "approx"
    if isinstance(func, ast.Name):
        return func.id in approx_names
    return False


def _is_supported_assertion_call(
    node: ast.Call, pytest_modules: set[str], raise_warn_names: set[str]
) -> bool:
    func = node.func
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        if func.value.id in pytest_modules and func.attr in ("raises", "warns"):
            return True
        if func.value.id in ("self", "cls") and func.attr.startswith("assert"):
            return True
    elif isinstance(func, ast.Name) and func.id in raise_warn_names:
        return True
    return False


def _iter_shallow_statements(
    func_node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> list[ast.AST]:
    """Collect AST nodes inside a function body without descending into uncalled inner defs."""
    nodes: list[ast.AST] = []
    stack: list[ast.AST] = list(func_node.body)
    while stack:
        current = stack.pop()
        nodes.append(current)
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        stack.extend(ast.iter_child_nodes(current))
    return nodes


def _classify_function_assertions(
    func_node: ast.FunctionDef | ast.AsyncFunctionDef,
    *,
    pytest_modules: set[str],
    raise_warn_names: set[str],
    approx_names: set[str],
    module_funcs: dict[str, ast.FunctionDef | ast.AsyncFunctionDef],
    class_methods: dict[str, ast.FunctionDef | ast.AsyncFunctionDef],
    visited: set[tuple[str, str]] | None = None,
    depth: int = 0,
) -> str:
    """Return 'verified', 'assertion_free', or 'uncertain' for one parsed function."""
    nodes = _iter_shallow_statements(func_node)
    local_helpers: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
    for stmt in func_node.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            local_helpers[stmt.name] = stmt

    for node in nodes:
        if isinstance(node, ast.Assert):
            if _is_approx_call(node.test, pytest_modules, approx_names):
                continue
            return "verified"
        if isinstance(node, ast.Call) and _is_supported_assertion_call(
            node, pytest_modules, raise_warn_names
        ):
            return "verified"

    if depth >= 4:
        return "uncertain"

    seen = set(visited or ())
    has_unresolved_call = False
    for node in nodes:
        if not isinstance(node, ast.Call):
            continue
        if _is_approx_call(node, pytest_modules, approx_names):
            continue
        func = node.func
        target_fn: ast.FunctionDef | ast.AsyncFunctionDef | None = None
        target_key: tuple[str, str] | None = None
        if isinstance(func, ast.Name):
            if func.id in _TRIVIAL_BUILTINS:
                continue
            if func.id in local_helpers:
                target_fn = local_helpers[func.id]
                target_key = ("local", func.id)
            elif func.id in module_funcs:
                target_fn = module_funcs[func.id]
                target_key = ("module", func.id)
        elif (
            isinstance(func, ast.Attribute)
            and isinstance(func.value, ast.Name)
            and func.value.id in ("self", "cls")
            and func.attr in class_methods
        ):
            target_fn = class_methods[func.attr]
            target_key = ("class", func.attr)

        if target_fn is None or target_key is None:
            has_unresolved_call = True
            continue
        if target_key in seen:
            has_unresolved_call = True
            continue
        sub_result = _classify_function_assertions(
            target_fn,
            pytest_modules=pytest_modules,
            raise_warn_names=raise_warn_names,
            approx_names=approx_names,
            module_funcs=module_funcs,
            class_methods=class_methods,
            visited=seen | {target_key},
            depth=depth + 1,
        )
        if sub_result == "verified":
            return "verified"
        if sub_result == "uncertain":
            has_unresolved_call = True

    return "uncertain" if has_unresolved_call else "assertion_free"


_IGNORED_SUBROOT_DIRS = frozenset(
    {".git", ".venv", "venv", "node_modules", ".asta", "__pycache__", "dist", "build", ".pytest_cache", "reports", ".tox"}
)
_PYTHON_SUBROOT_MARKERS = ("pyproject.toml", "pytest.ini", "setup.py", "setup.cfg", "requirements.txt")


def _discover_python_subroots(source_root: Path) -> list[Path]:
    """Return deterministic candidate subproject roots (depth <= 2) inside source_root."""
    subroots: list[Path] = []
    if not source_root.is_dir():
        return subroots
    try:
        children = sorted(p for p in source_root.iterdir() if p.is_dir() and p.name not in _IGNORED_SUBROOT_DIRS)
    except OSError:
        return subroots
    candidates: list[Path] = list(children)
    for child in children:
        try:
            grandchildren = sorted(p for p in child.iterdir() if p.is_dir() and p.name not in _IGNORED_SUBROOT_DIRS)
        except OSError:
            continue
        candidates.extend(grandchildren)
    for directory in candidates:
        if any((directory / marker).exists() for marker in _PYTHON_SUBROOT_MARKERS) or (directory / "tests").is_dir():
            subroots.append(directory)
    return subroots


def _resolve_case_module(
    source_root: Path,
    classname: str,
    *,
    extra_roots: Sequence[Path] = (),
) -> tuple[Path | None, list[str]]:
    parts = [part for part in (classname or "").split(".") if part]
    candidate_roots = [source_root, *(r for r in extra_roots if r != source_root)]
    for base_root in candidate_roots:
        try:
            resolved_base = base_root.resolve()
        except OSError:
            resolved_base = base_root
        part_variants: list[list[str]] = [parts]
        if base_root != source_root:
            trimmed = list(parts)
            while trimmed and trimmed[0] == "..":
                trimmed.pop(0)
            if trimmed and trimmed != parts:
                part_variants.append(trimmed)
            if len(trimmed) > 2 and trimmed[:2] == ["workspace", "drafts"]:
                part_variants.append(trimmed[2:])
            elif len(trimmed) > 1 and trimmed[0] == "drafts":
                part_variants.append(trimmed[1:])
        for variant_parts in part_variants:
            for split_idx in range(len(variant_parts), 0, -1):
                mod_parts = variant_parts[:split_idx]
                class_parts = variant_parts[split_idx:]
                candidates = [
                    resolved_base / Path(*mod_parts).with_suffix(".py"),
                    resolved_base / Path(*mod_parts) / "__init__.py",
                ]
                if base_root != source_root and mod_parts[0] != "tests":
                    candidates.extend(
                        [
                            resolved_base / "tests" / Path(*mod_parts).with_suffix(".py"),
                            resolved_base / "tests" / Path(*mod_parts) / "__init__.py",
                        ]
                    )
                for candidate in candidates:
                    try:
                        resolved = candidate.resolve(strict=True)
                    except OSError:
                        continue
                    if resolved.is_relative_to(resolved_base) and resolved.is_file():
                        return resolved, class_parts
    return None, []


def _find_case_function(tree: ast.Module, class_parts: list[str], func_name: str) -> tuple[
    ast.FunctionDef | ast.AsyncFunctionDef | None,
    dict[str, ast.FunctionDef | ast.AsyncFunctionDef],
    dict[str, ast.FunctionDef | ast.AsyncFunctionDef],
]:
    module_funcs = {
        node.name: node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    container_body: list[ast.stmt] = tree.body
    class_methods: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
    for cls_name in class_parts:
        cls_node = next(
            (
                node
                for node in container_body
                if isinstance(node, ast.ClassDef) and node.name == cls_name
            ),
            None,
        )
        if cls_node is None:
            return None, module_funcs, {}
        container_body = cls_node.body
        class_methods = {
            node.name: node
            for node in cls_node.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
    target = next(
        (
            node
            for node in container_body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == func_name
        ),
        None,
    )
    return target, module_funcs, class_methods


def analyze_executed_pytest_assertions(
    source_path: str | Path,
    cases: Sequence[Mapping[str, Any]],
    *,
    extra_roots: Sequence[str | Path] = (),
) -> AssertionAnalysisResult:
    """Analyze only executed pytest cases in target source files for meaningful assertions.

    Args:
        source_path: Path to the source root.
        cases: Sequence of test case mappings from adapter output.
        extra_roots: Additional root directories (e.g., draft directories) to search for test modules.
    """
    executed = [case for case in cases if str(case.get("outcome", "")).lower() != "skipped"]
    if not executed:
        return AssertionAnalysisResult(
            status="not_applicable",
            needs_review=False,
            reason="",
            executed_cases=0,
        )

    root = Path(source_path).resolve()
    resolved_extra_roots = tuple(Path(r).resolve() for r in extra_roots)
    discovered_roots = _discover_python_subroots(root)
    all_roots = (root, *resolved_extra_roots, *discovered_roots)
    parsed_cache: dict[Path, tuple[ast.Module, set[str], set[str], set[str]]] = {}
    verified_count = 0
    assertion_free: list[str] = []
    uncertain: list[str] = []

    for case in executed:
        classname = str(case.get("classname") or "")
        raw_name = str(case.get("name") or "")
        func_name = raw_name.split("[", 1)[0].split("::", 1)[-1]
        case_label = f"{classname}::{raw_name}" if classname else raw_name

        module_path, class_parts = _resolve_case_module(root, classname, extra_roots=all_roots)
        if module_path is None or not func_name:
            uncertain.append(case_label)
            continue

        cached = parsed_cache.get(module_path)
        if cached is None:
            try:
                tree = ast.parse(module_path.read_text(encoding="utf-8"), filename=str(module_path))
            except (OSError, UnicodeDecodeError, SyntaxError):
                uncertain.append(case_label)
                continue
            cached = (tree, *_collect_pytest_imports(tree))
            parsed_cache[module_path] = cached

        tree, pytest_modules, raise_warn_names, approx_names = cached
        func_node, module_funcs, class_methods = _find_case_function(tree, class_parts, func_name)
        if func_node is None:
            uncertain.append(case_label)
            continue

        outcome = _classify_function_assertions(
            func_node,
            pytest_modules=pytest_modules,
            raise_warn_names=raise_warn_names,
            approx_names=approx_names,
            module_funcs=module_funcs,
            class_methods=class_methods,
        )
        if outcome == "verified":
            verified_count += 1
        elif outcome == "assertion_free":
            assertion_free.append(case_label)
        else:
            uncertain.append(case_label)

    if assertion_free and verified_count == 0 and not uncertain:
        return AssertionAnalysisResult(
            status="assertion_free",
            needs_review=True,
            reason=(
                "Executed pytest tests contain no meaningful assertions: "
                + ", ".join(assertion_free)
            ),
            executed_cases=len(executed),
            verified_cases=0,
            assertion_free_cases=tuple(assertion_free),
            uncertain_cases=(),
        )
    if assertion_free or uncertain:
        reasons = []
        if assertion_free:
            reasons.append(
                "executed tests without meaningful assertions: " + ", ".join(assertion_free)
            )
        if uncertain:
            reasons.append(
                "executed tests with unresolved custom assertion helpers (cannot verify assertions): " + ", ".join(uncertain)
            )
        return AssertionAnalysisResult(
            status="uncertain" if uncertain else "assertion_free",
            needs_review=True,
            reason="Quality disposition set to Needs review (" + "; ".join(reasons) + ")",
            executed_cases=len(executed),
            verified_cases=verified_count,
            assertion_free_cases=tuple(assertion_free),
            uncertain_cases=tuple(uncertain),
        )
    return AssertionAnalysisResult(
        status="verified",
        needs_review=False,
        reason="All executed pytest tests contain recognized assertions.",
        executed_cases=len(executed),
        verified_cases=verified_count,
    )


class DeterministicEvaluator:
    """Pure deterministic evaluator: evaluates stored evidence, expectations, and policy only."""

    def evaluate_attempt(
        self,
        *,
        adapter_output: PytestExecutionOutput | Mapping[str, Any] | None,
        expectation_source: ExpectationSource | str | None,
        evidence_persisted: bool = True,
        evidence_integrity_ok: bool = True,
        explicit_timeout_assertion: bool = False,
        blocked_reason: str | None = None,
        unsupported_reason: str | None = None,
        cancelled_before_start: bool = False,
    ) -> AttemptEvaluation:
        """Assign exactly one canonical status to a single execution attempt."""
        norm_source = normalize_expectation_source(expectation_source)
        authoritative = norm_source in AUTHORITATIVE_EXPECTATION_SOURCES

        if blocked_reason:
            return AttemptEvaluation(
                status=AttemptStatus.BLOCKED,
                expectation_source=norm_source,
                reason=blocked_reason,
                evidence_verified=bool(evidence_persisted and evidence_integrity_ok),
                authoritative_oracle=authoritative,
            )

        if unsupported_reason:
            return AttemptEvaluation(
                status=AttemptStatus.UNSUPPORTED,
                expectation_source=norm_source,
                reason=unsupported_reason,
                evidence_verified=bool(evidence_persisted and evidence_integrity_ok),
                authoritative_oracle=authoritative,
            )

        if cancelled_before_start:
            return AttemptEvaluation(
                status=AttemptStatus.SKIPPED,
                expectation_source=norm_source,
                reason="Cancelled before check started",
                evidence_verified=bool(evidence_persisted and evidence_integrity_ok),
                authoritative_oracle=authoritative,
            )

        if not evidence_persisted or not evidence_integrity_ok:
            return AttemptEvaluation(
                status=AttemptStatus.ERROR,
                expectation_source=norm_source,
                reason="Required execution evidence could not be safely stored or verified",
                evidence_verified=False,
                authoritative_oracle=authoritative,
            )

        if adapter_output is None:
            return AttemptEvaluation(
                status=AttemptStatus.ERROR,
                expectation_source=norm_source,
                reason="Missing adapter execution output",
                evidence_verified=False,
                authoritative_oracle=authoritative,
            )

        raw = (
            adapter_output.to_dict() if hasattr(adapter_output, "to_dict") else dict(adapter_output)
        )
        raw_outcome = raw.get("raw_outcome")
        failure_reason = raw.get("failure_reason")

        if raw_outcome == "cancelled":
            return AttemptEvaluation(
                status=AttemptStatus.SKIPPED,
                expectation_source=norm_source,
                reason=failure_reason or "Execution cancelled",
                evidence_verified=True,
                authoritative_oracle=authoritative,
            )

        if raw_outcome == "timed_out":
            if explicit_timeout_assertion and authoritative:
                return AttemptEvaluation(
                    status=AttemptStatus.FAILED,
                    expectation_source=norm_source,
                    reason=failure_reason or "Configured timeout assertion violated",
                    evidence_verified=True,
                    authoritative_oracle=True,
                )
            return AttemptEvaluation(
                status=AttemptStatus.ERROR,
                expectation_source=norm_source,
                reason=failure_reason or "Execution timed out",
                evidence_verified=True,
                authoritative_oracle=authoritative,
            )

        if raw_outcome in ("resource_killed", "malformed_output", "error"):
            # Use failure_reason from adapter output if available, otherwise describe the raw outcome
            reason = failure_reason or f"Adapter execution {raw_outcome}"
            return AttemptEvaluation(
                status=AttemptStatus.ERROR,
                expectation_source=norm_source,
                reason=reason,
                evidence_verified=True,
                authoritative_oracle=authoritative,
            )

        if not authoritative:
            return AttemptEvaluation(
                status=AttemptStatus.INCONCLUSIVE,
                expectation_source=norm_source,
                reason=(
                    f"Expectation source '{norm_source.value}' is not authoritative; "
                    "cannot assign Passed or Failed"
                ),
                evidence_verified=True,
                authoritative_oracle=False,
            )

        if raw_outcome in ("no_tests_collected", "all_skipped"):
            exit_code = raw.get("exit_code")
            if exit_code == 5 or raw_outcome == "all_skipped":
                return AttemptEvaluation(
                    status=AttemptStatus.SKIPPED,
                    expectation_source=norm_source,
                    reason=failure_reason or "No tests executed",
                    evidence_verified=True,
                    authoritative_oracle=True,
                )
            return AttemptEvaluation(
                status=AttemptStatus.INCONCLUSIVE,
                expectation_source=norm_source,
                reason=failure_reason or "Zero tests executed without authoritative assertions",
                evidence_verified=True,
                authoritative_oracle=True,
            )

        if raw_outcome == "failed":
            return AttemptEvaluation(
                status=AttemptStatus.FAILED,
                expectation_source=norm_source,
                reason=failure_reason or "Test assertions failed",
                evidence_verified=True,
                authoritative_oracle=True,
            )

        if raw_outcome == "accessibility_violations":
            # Playwright/axe accessibility evidence (ASTA-211): a deterministic
            # tool finding, mapped to Failed per the adapter evidence_mapping.
            return AttemptEvaluation(
                status=AttemptStatus.FAILED,
                expectation_source=norm_source,
                reason=failure_reason or "Accessibility violations found",
                evidence_verified=True,
                authoritative_oracle=True,
            )

        if raw_outcome == "layout_defect":
            # Deterministic responsive layout audit finding, mapped to Failed
            # per the Playwright adapter evidence_mapping.
            return AttemptEvaluation(
                status=AttemptStatus.FAILED,
                expectation_source=norm_source,
                reason=failure_reason or "Responsive layout defects found",
                evidence_verified=True,
                authoritative_oracle=True,
            )

        if raw_outcome == "visual_regression":
            # Deterministic visual diff regression or missing required baseline,
            # mapped to Failed per the Playwright adapter evidence_mapping.
            return AttemptEvaluation(
                status=AttemptStatus.FAILED,
                expectation_source=norm_source,
                reason=failure_reason or "Visual regression detected",
                evidence_verified=True,
                authoritative_oracle=True,
            )

        if raw_outcome == "mutation_measured":
            # Survivors are weak-assertion findings, not product failures;
            # the quality gate enforces any mutation threshold separately.
            mutation = raw.get("mutation") or {}
            counts = mutation.get("counts") or {}
            score = mutation.get("mutation_score")
            score_text = (
                f"{float(score) * 100:.1f}%" if isinstance(score, (int, float))
                else "measured"
            )
            return AttemptEvaluation(
                status=AttemptStatus.PASSED,
                expectation_source=norm_source,
                reason=(
                    f"Mutation score {score_text} "
                    f"(killed={counts.get('killed', 0)}, "
                    f"survived={counts.get('survived', 0)}, "
                    f"timeout={counts.get('timeout', 0)}, "
                    f"no_coverage={counts.get('no_coverage', 0)})"
                ),
                evidence_verified=True,
                authoritative_oracle=True,
            )

        if raw_outcome == "mutation_not_measured":
            return AttemptEvaluation(
                status=AttemptStatus.INCONCLUSIVE,
                expectation_source=norm_source,
                reason=failure_reason or "Mutation score not measured",
                evidence_verified=True,
                authoritative_oracle=True,
            )

        if raw_outcome == "inconclusive":
            return AttemptEvaluation(
                status=AttemptStatus.INCONCLUSIVE,
                expectation_source=norm_source,
                reason=failure_reason or "Check outcome inconclusive (nothing verified)",
                evidence_verified=True,
                authoritative_oracle=authoritative,
            )

        if raw_outcome == "unsupported":
            return AttemptEvaluation(
                status=AttemptStatus.UNSUPPORTED,
                expectation_source=norm_source,
                reason=failure_reason or "Unsupported protocol/async feature",
                evidence_verified=True,
                authoritative_oracle=authoritative,
            )

        if raw_outcome == "passed":
            if not raw.get("junit_valid") or int(raw.get("tests_executed", 0)) <= 0:
                return AttemptEvaluation(
                    status=AttemptStatus.INCONCLUSIVE,
                    expectation_source=norm_source,
                    reason="Passing exit code lacked verified executed test evidence",
                    evidence_verified=True,
                    authoritative_oracle=True,
                )
            return AttemptEvaluation(
                status=AttemptStatus.PASSED,
                expectation_source=norm_source,
                reason=f"All {raw.get('tests_executed', 0)} executed test(s) passed",
                evidence_verified=True,
                authoritative_oracle=True,
            )

        return AttemptEvaluation(
            status=AttemptStatus.ERROR,
            expectation_source=norm_source,
            reason=f"Unrecognized adapter raw_outcome: {raw_outcome!r}",
            evidence_verified=True,
            authoritative_oracle=authoritative,
        )

    def evaluate_check_attempts(
        self,
        *,
        check_id: str,
        check_key: str,
        capability_id: str,
        attempts: Sequence[AttemptEvaluation],
    ) -> CheckEvaluation:
        """Aggregate preserved attempts for a check using the canonical Flaky rule."""
        if not attempts:
            return CheckEvaluation(
                check_id=check_id,
                check_key=check_key,
                capability_id=capability_id,
                status=AttemptStatus.SKIPPED,
                attempt_statuses=(),
                expectation_source=ExpectationSource.NONE,
                reason="No attempts recorded",
                evidence_verified=False,
            )

        statuses = tuple(a.status for a in attempts)
        latest = attempts[-1]
        evidence_ok = all(a.evidence_verified for a in attempts)

        if not evidence_ok:
            return CheckEvaluation(
                check_id=check_id,
                check_key=check_key,
                capability_id=capability_id,
                status=AttemptStatus.ERROR,
                attempt_statuses=statuses,
                expectation_source=latest.expectation_source,
                reason="One or more attempts lack verified persisted evidence",
                evidence_verified=False,
            )

        # Canonical rule: failure followed by pass in preserved retry history is Flaky.
        if (
            len(statuses) >= 2
            and AttemptStatus.FAILED in statuses[:-1]
            and statuses[-1] == AttemptStatus.PASSED
        ):
            return CheckEvaluation(
                check_id=check_id,
                check_key=check_key,
                capability_id=capability_id,
                status=AttemptStatus.FLAKY,
                attempt_statuses=statuses,
                expectation_source=latest.expectation_source,
                reason="Failure followed by pass across preserved retry attempts",
                evidence_verified=True,
            )

        return CheckEvaluation(
            check_id=check_id,
            check_key=check_key,
            capability_id=capability_id,
            status=latest.status,
            attempt_statuses=statuses,
            expectation_source=latest.expectation_source,
            reason=latest.reason,
            evidence_verified=True,
        )

    def evaluate_run(
        self,
        checks: Sequence[CheckEvaluation],
        tested_scope: Sequence[str],
        unmeasured: Mapping[str, str] | None = None,
        assertion_analysis: AssertionAnalysisResult | None = None,
        coverage: CoverageReport | None = None,
        quality_gates: Mapping[str, Any] | None = None,
        mutation: Mapping[str, Any] | None = None,
        mocks: Mapping[str, Any] | None = None,
    ) -> RunEvaluation:
        """Compute canonical overall verdict and separate quality disposition."""
        counts: dict[str, int] = {status.value: 0 for status in AttemptStatus}
        for check in checks:
            counts[check.status.value] += 1

        if counts[AttemptStatus.FAILED.value] > 0:
            verdict = OverallVerdict.FAILURES_FOUND
        elif counts[AttemptStatus.FLAKY.value] > 0 or counts[AttemptStatus.ERROR.value] > 0:
            verdict = OverallVerdict.UNRELIABLE_RESULTS
        elif counts[AttemptStatus.PASSED.value] > 0:
            verdict = OverallVerdict.PASSED_IN_TESTED_SCOPE
        else:
            verdict = OverallVerdict.NO_RESULT

        quality_reason: str | None = None
        # Quality disposition is separate from attempt status and verdict.
        if counts[AttemptStatus.FAILED.value] > 0:
            disposition = QualityDisposition.REJECTED
        elif (
            verdict == OverallVerdict.PASSED_IN_TESTED_SCOPE
            and counts[AttemptStatus.INCONCLUSIVE.value] == 0
            and counts[AttemptStatus.BLOCKED.value] == 0
            and counts[AttemptStatus.UNSUPPORTED.value] == 0
            and counts[AttemptStatus.SKIPPED.value] == 0
        ):
            if assertion_analysis is not None and assertion_analysis.needs_review:
                disposition = QualityDisposition.NEEDS_REVIEW
                quality_reason = assertion_analysis.reason
            else:
                disposition = QualityDisposition.ACCEPTED
        else:
            disposition = QualityDisposition.NEEDS_REVIEW
            if assertion_analysis is not None and assertion_analysis.needs_review:
                quality_reason = assertion_analysis.reason

        # Mutation score exists only from a validated real run summary
        # (recomputed from mutant records); anything else stays
        # "not measured" and the gate is skipped, never estimated.
        from asta.mutation.models import validate_mutation_summary

        measured_mutation = validate_mutation_summary(
            dict(mutation) if mutation is not None else None
        )
        safe_unmeasured = dict(
            unmeasured
            or {
                "coverage": "not measured",
                "mutation_score": "not measured",
            }
        )
        for key, val in list(safe_unmeasured.items()):
            if not isinstance(val, str) or val.strip() in ("", "0", "passed"):
                safe_unmeasured[key] = "not measured"
        if coverage is not None:
            # Measured coverage (ADR-038): never list it as unmeasured.
            safe_unmeasured.pop("coverage", None)
        if measured_mutation is not None:
            safe_unmeasured.pop("mutation_score", None)

        # Mock journal verification (M5b): unstubbed/unexpected calls
        # are deterministic findings; a run with them never passes.
        mocks_result = dict(mocks) if mocks is not None else None
        if mocks_result is not None and not mocks_result.get("verified"):
            verdict = OverallVerdict.FAILURES_FOUND
            disposition = QualityDisposition.REJECTED
            findings = list(mocks_result.get("findings") or [])
            quality_reason = "Mock journal verification failed: " + (
                "; ".join(str(f) for f in findings[:3])
                or "unverified mock journal"
            )

        gates_result: dict[str, Any] | None = None
        if quality_gates:
            gates_result = self._evaluate_coverage_gates(
                coverage, dict(quality_gates), mutation=measured_mutation
            )
            if gates_result is not None and not gates_result["passed"]:
                fail_on_breach = bool(quality_gates.get("fail_on_gate_breach", True))
                if not fail_on_breach:
                    gates_result["exit_code"] = 0
                if fail_on_breach:
                    disposition = QualityDisposition.REJECTED
                    breached = [
                        d["gate"] for d in gates_result["details"] if not d["passed"]
                    ]
                    quality_reason = (
                        "Quality gate failed: " + ", ".join(breached) + " below threshold."
                    )

        return RunEvaluation(
            overall_verdict=verdict,
            quality_disposition=disposition,
            status_counts=counts,
            checks=list(checks),
            tested_scope=list(tested_scope),
            unmeasured=safe_unmeasured,
            quality_reason=quality_reason,
            coverage=coverage,
            quality_gates=gates_result,
            mutation=measured_mutation,
            mocks=mocks_result,
        )

    @staticmethod
    def _evaluate_coverage_gates(
        coverage: CoverageReport | None,
        gates: dict[str, Any],
        mutation: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Evaluate configured coverage thresholds against measured coverage.

        A threshold with no measurement is recorded as not measured, never as
        0% (FR-EVAL-010): the gate is neither passed nor failed on fabrication.
        When a gate is skipped due to no measurement, it is marked as skipped
        with a warning, and does not affect the overall passed status or exit code.
        """
        details: list[dict[str, Any]] = []
        passed = True
        exit_code = 0
        line_threshold = gates.get("coverage_threshold")
        if line_threshold is not None and float(line_threshold) == 0.0:
            # A zero threshold requires nothing: it passes measured or not.
            details.append(
                {
                    "gate": "coverage",
                    "threshold": 0.0,
                    "actual": round(coverage.line_percent, 4) if coverage else None,
                    "status": "passed",
                    "passed": True,
                }
            )
            line_threshold = None
        if line_threshold is not None:
            if coverage is None:
                details.append(
                    {
                        "gate": "coverage",
                        "threshold": float(line_threshold),
                        "actual": None,
                        "status": "not measured",
                        "passed": True,
                        "skipped": True,
                        "warning": "Coverage not measured; gate skipped",
                    }
                )
                # Do NOT set passed = False or exit_code = 1 for unmeasured gates
            else:
                actual = coverage.line_percent
                ok = actual >= float(line_threshold)
                details.append(
                    {
                        "gate": "coverage",
                        "threshold": float(line_threshold),
                        "actual": round(actual, 4),
                        "status": "passed" if ok else "failed",
                        "passed": ok,
                    }
                )
                passed = passed and ok
                if not ok:
                    exit_code = 1
        branch_threshold = gates.get("branch_coverage_threshold")
        if branch_threshold is not None and float(branch_threshold) == 0.0:
            details.append(
                {
                    "gate": "branch_coverage",
                    "threshold": 0.0,
                    "actual": (
                        round(coverage.branch_percent or 0.0, 4)
                        if coverage is not None and coverage.branch_rate is not None
                        else None
                    ),
                    "status": "passed",
                    "passed": True,
                }
            )
            branch_threshold = None
        if branch_threshold is not None:
            if coverage is None or coverage.branch_rate is None:
                details.append(
                    {
                        "gate": "branch_coverage",
                        "threshold": float(branch_threshold),
                        "actual": None,
                        "status": "not measured",
                        "passed": True,
                        "skipped": True,
                        "warning": "Branch coverage not measured; gate skipped",
                    }
                )
                # Do NOT set passed = False or exit_code = 1 for unmeasured gates
            else:
                actual = coverage.branch_percent or 0.0
                ok = actual >= float(branch_threshold)
                details.append(
                    {
                        "gate": "branch_coverage",
                        "threshold": float(branch_threshold),
                        "actual": round(actual, 4),
                        "status": "passed" if ok else "failed",
                        "passed": ok,
                    }
                )
                passed = passed and ok
                if not ok:
                    exit_code = 1
        mutation_threshold = gates.get("mutation_threshold")
        mutation_actual = (
            round(float(mutation["mutation_score"]) * 100.0, 4)
            if mutation is not None
            and isinstance(mutation.get("mutation_score"), (int, float))
            else None
        )
        if mutation_threshold is not None and float(mutation_threshold) == 0.0:
            details.append(
                {
                    "gate": "mutation",
                    "threshold": 0.0,
                    "actual": mutation_actual,
                    "status": "passed",
                    "passed": True,
                }
            )
            mutation_threshold = None
        if mutation_threshold is not None:
            if mutation_actual is None:
                # No real mutation run: skipped with a warning, not failed
                # and never treated as 0%.
                details.append(
                    {
                        "gate": "mutation",
                        "threshold": float(mutation_threshold),
                        "actual": None,
                        "status": "not measured",
                        "passed": True,
                        "skipped": True,
                        "warning": "Mutation score not measured; gate skipped",
                    }
                )
            else:
                ok = mutation_actual >= float(mutation_threshold)
                details.append(
                    {
                        "gate": "mutation",
                        "threshold": float(mutation_threshold),
                        "actual": mutation_actual,
                        "status": "passed" if ok else "failed",
                        "passed": ok,
                    }
                )
                passed = passed and ok
                if not ok:
                    exit_code = 1
        if not details:
            return None
        return {"passed": passed, "details": details, "exit_code": exit_code}


@dataclass(frozen=True)
class HealGuardrailViolation:
    """Single deterministic AST/anti-mocking policy violation on a heal candidate."""

    code: str
    file: str
    function_name: str
    detail: str

    def to_dict(self) -> dict[str, str]:
        return {
            "code": self.code,
            "file": self.file,
            "function_name": self.function_name,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class HealGuardrailReport:
    """Outcome of AST assertion-integrity and anti-mocking checks for a heal candidate."""

    passed: bool
    violations: tuple[HealGuardrailViolation, ...] = ()
    ast_check_passed: bool = True
    mock_check_passed: bool = True


@dataclass(frozen=True)
class _FunctionAssertionProfile:
    """Per-function assertion strength summary for baseline vs healed comparison."""

    meaningful_count: int
    concrete_count: int
    tautology_count: int
    is_none_count: int
    is_stub: bool


_TEST_ROOT_DIRS = frozenset({"tests", "test", "__tests__"})


def extract_sut_module_names(source_root: Path) -> frozenset[str]:
    """Discover non-test Python module/package names under ``source_root`` (AI-free)."""
    root = Path(source_root).resolve()
    if not root.is_dir():
        return frozenset()

    src_dir = root / "src"
    subroots = _discover_python_subroots(root)
    search_bases: list[Path] = [root]
    if src_dir.is_dir():
        search_bases.append(src_dir)
    search_bases.extend(r for r in subroots if r not in search_bases)
    modules: set[str] = set()
    import os

    for base in search_bases:
        for cur_root, dirs, files in os.walk(base):
            dirs[:] = sorted(
                d for d in dirs if d not in _IGNORED_SUBROOT_DIRS and d not in _TEST_ROOT_DIRS
            )
            cur_path = Path(cur_root)
            for fname in sorted(files):
                if not fname.endswith(".py"):
                    continue
                py_file = cur_path / fname
                try:
                    rel = py_file.relative_to(base)
                except ValueError:
                    continue
                parts = rel.parts
                if not parts:
                    continue
                if parts[0].startswith("test_") or (
                    len(parts) == 1
                    and (py_file.stem.startswith("test_") or py_file.stem.endswith("_test"))
                ):
                    continue
                mod_parts = list(parts[:-1])
                if py_file.stem != "__init__":
                    mod_parts.append(py_file.stem)
                for idx in range(1, len(mod_parts) + 1):
                    modules.add(".".join(mod_parts[:idx]))
    return frozenset(modules)


def _is_constant_expr(expr: ast.AST) -> bool:
    if isinstance(expr, ast.Constant):
        return True
    if isinstance(expr, ast.UnaryOp) and isinstance(expr.op, (ast.UAdd, ast.USub, ast.Not)):
        return _is_constant_expr(expr.operand)
    if isinstance(expr, ast.BoolOp):
        return all(_is_constant_expr(val) for val in expr.values)
    if isinstance(expr, ast.BinOp):
        return _is_constant_expr(expr.left) and _is_constant_expr(expr.right)
    if isinstance(expr, (ast.Tuple, ast.List, ast.Set)):
        return all(_is_constant_expr(elt) for elt in expr.elts)
    if isinstance(expr, ast.Dict):
        return all(
            (k is None or _is_constant_expr(k)) and _is_constant_expr(v)
            for k, v in zip(expr.keys, expr.values, strict=True)
        )
    if (
        isinstance(expr, ast.Call)
        and isinstance(expr.func, ast.Name)
        and expr.func.id == "bool"
        and len(expr.args) == 1
    ):
        return _is_constant_expr(expr.args[0])
    return False


def _is_tautological_assert(expr: ast.expr) -> bool:
    """Return True for vacuous constant/boolean/self-compare assertions."""
    if _is_constant_expr(expr):
        if isinstance(expr, ast.Constant) and expr.value is False:
            return False
        if isinstance(expr, ast.Compare):
            try:
                return bool(ast.literal_eval(expr))
            except Exception:
                return True
        return True
    if isinstance(expr, ast.BoolOp) and isinstance(expr.op, ast.Or):
        for val in expr.values:
            if _is_constant_expr(val):
                try:
                    if bool(ast.literal_eval(val)):
                        return True
                except Exception:
                    pass
    if isinstance(expr, ast.Compare):
        if (
            len(expr.ops) == 1
            and len(expr.comparators) == 1
            and isinstance(expr.ops[0], (ast.Eq, ast.Is, ast.GtE, ast.LtE, ast.In))
            and ast.dump(expr.left, include_attributes=False)
            == ast.dump(expr.comparators[0], include_attributes=False)
        ):
            return True
        if _is_constant_expr(expr.left) and all(
            _is_constant_expr(comp) for comp in expr.comparators
        ):
            try:
                # Only treat constant comparisons that evaluate to True as tautologies (not `assert 1 == 2`).
                return bool(eval(compile(ast.Expression(expr), "<const>", "eval"), {"__builtins__": {}}, {}))
            except Exception:
                return True
    return False


def _is_none_only_assert(expr: ast.expr) -> bool:
    """Return True for ``x is not None`` / ``x is None`` style weak assertions."""
    return (
        isinstance(expr, ast.Compare)
        and len(expr.ops) == 1
        and isinstance(expr.ops[0], (ast.IsNot, ast.Is))
        and len(expr.comparators) == 1
        and isinstance(expr.comparators[0], ast.Constant)
        and expr.comparators[0].value is None
    )


def _is_isinstance_only_call(expr: ast.expr) -> bool:
    return (
        isinstance(expr, ast.Call)
        and isinstance(expr.func, ast.Name)
        and expr.func.id in ("isinstance", "hasattr")
    )


def _function_is_stub(func_node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    body = [
        stmt
        for stmt in func_node.body
        if not (
            isinstance(stmt, ast.Expr)
            and isinstance(stmt.value, ast.Constant)
            and isinstance(stmt.value.value, str)
        )
    ]
    if not body or all(
        isinstance(stmt, ast.Pass)
        or (
            isinstance(stmt, ast.Expr)
            and isinstance(stmt.value, ast.Constant)
            and stmt.value.value is Ellipsis
        )
        for stmt in body
    ):
        return True
    if len(body) == 1 and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Call):
        call_func = body[0].value.func
        call_name = (
            call_func.attr
            if isinstance(call_func, ast.Attribute)
            else (call_func.id if isinstance(call_func, ast.Name) else "")
        )
        call_base = (
            call_func.value.id
            if isinstance(call_func, ast.Attribute) and isinstance(call_func.value, ast.Name)
            else ""
        )
        if call_name in {"skip", "xfail"} and call_base in {"", "pytest", "unittest", "self"}:
            return True
    return False


def _collect_skip_xfail_count(func_node: ast.FunctionDef | ast.AsyncFunctionDef) -> int:
    """Count pytest/unittest skip or xfail markers/calls on a test function."""
    count = 0
    for dec in func_node.decorator_list:
        dec_txt = ast.unparse(dec).lower()
        if any(tok in dec_txt for tok in ("mark.skip", "mark.skipif", "mark.xfail", "unittest.skip")):
            count += 1
    for node in ast.walk(func_node):
        if isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Attribute) and fn.attr in {"skip", "xfail"}:
                if isinstance(fn.value, ast.Name) and fn.value.id in {"pytest", "unittest", "self"}:
                    count += 1
            elif isinstance(fn, ast.Name) and fn.id in {"skip", "xfail"}:
                count += 1
    return count


def _iter_effective_statements(node: ast.AST) -> list[ast.AST]:
    """Walk statements excluding dead `if False:` branches and `try` bodies swallowing AssertionError."""
    out: list[ast.AST] = []
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        stmts = node.body
    else:
        stmts = list(ast.iter_child_nodes(node))
    stack: list[ast.AST] = list(reversed(stmts))
    while stack:
        cur = stack.pop()
        if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(cur, ast.If):
            is_dead = False
            if _is_constant_expr(cur.test):
                try:
                    is_dead = not bool(ast.literal_eval(cur.test))
                except Exception:
                    is_dead = False
            if is_dead:
                stack.extend(reversed(cur.orelse))
                continue
        if isinstance(cur, ast.Try):
            swallows = False
            for handler in cur.handlers:
                if handler.type is None:
                    swallows = True
                elif isinstance(handler.type, ast.Name) and handler.type.id in {
                    "AssertionError",
                    "Exception",
                    "BaseException",
                }:
                    swallows = True
                elif isinstance(handler.type, ast.Tuple):
                    for elt in handler.type.elts:
                        if isinstance(elt, ast.Name) and elt.id in {
                            "AssertionError",
                            "Exception",
                            "BaseException",
                        }:
                            swallows = True
            if swallows:
                # Ignore assertions inside try body when handler swallows assertion failures.
                for handler in cur.handlers:
                    stack.extend(reversed(handler.body))
                stack.extend(reversed(cur.orelse))
                stack.extend(reversed(cur.finalbody))
                continue
        out.append(cur)
        for child in reversed(list(ast.iter_child_nodes(cur))):
            stack.append(child)
    return out


def _profile_function_assertions(
    func_node: ast.FunctionDef | ast.AsyncFunctionDef,
    *,
    pytest_modules: set[str],
    raise_warn_names: set[str],
    approx_names: set[str],
) -> _FunctionAssertionProfile:
    if _function_is_stub(func_node):
        return _FunctionAssertionProfile(
            meaningful_count=0,
            concrete_count=0,
            tautology_count=0,
            is_none_count=0,
            is_stub=True,
        )

    meaningful = 0
    concrete = 0
    tautologies = 0
    is_none_only = 0

    for node in _iter_effective_statements(func_node):
        if isinstance(node, ast.Assert):
            if _is_tautological_assert(node.test):
                tautologies += 1
            elif _is_none_only_assert(node.test) or _is_isinstance_only_call(node.test):
                meaningful += 1
                is_none_only += 1
            elif not _is_approx_call(node.test, pytest_modules, approx_names):
                meaningful += 1
                concrete += 1
        elif isinstance(node, ast.Call) and _is_supported_assertion_call(
            node, pytest_modules, raise_warn_names
        ):
            meaningful += 1
            concrete += 1
        elif isinstance(node, ast.With):
            for item in node.items:
                ctx = item.context_expr
                if isinstance(ctx, ast.Call) and _is_supported_assertion_call(
                    ctx, pytest_modules, raise_warn_names
                ):
                    # Count concrete raises/warns once if not double-counted inside shallow walk
                    break

    return _FunctionAssertionProfile(
        meaningful_count=meaningful,
        concrete_count=concrete,
        tautology_count=tautologies,
        is_none_count=is_none_only,
        is_stub=False,
    )


def _iter_test_functions(tree: ast.Module) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    found: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
            found[node.name] = node
        elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and child.name.startswith("test_"):
                    found[f"{node.name}.{child.name}"] = child
    return found


def _collect_sut_mock_targets(
    tree: ast.Module, sut_modules: frozenset[str]
) -> list[tuple[str, str]]:
    """Return list of ``(function_or_module_scope, dotted_target)`` for SUT-targeting mocks."""
    if not sut_modules:
        return []

    mock_module_aliases: set[str] = set()
    patch_func_aliases: set[str] = set()
    patch_method_aliases: set[str] = set()
    sut_local_symbols: dict[str, str] = {}

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                local = alias.asname or alias.name.split(".", 1)[0]
                if alias.name in ("unittest.mock", "mock"):
                    mock_module_aliases.add(local)
                elif _target_matches_sut(alias.name, sut_modules):
                    sut_local_symbols[local] = alias.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module in ("unittest.mock", "mock"):
                for alias in node.names:
                    local = alias.asname or alias.name
                    if alias.name == "patch":
                        patch_func_aliases.add(local)
            elif node.module == "unittest":
                for alias in node.names:
                    if alias.name == "mock":
                        mock_module_aliases.add(alias.asname or "mock")
            elif _target_matches_sut(node.module, sut_modules):
                for alias in node.names:
                    local = alias.asname or alias.name
                    sut_local_symbols[local] = f"{node.module}.{alias.name}"

    # Track simple aliases like `po = patch.object` or `mp_set = monkeypatch.setattr`.
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Attribute):
            val_txt = ast.unparse(node.value)
            if any(val_txt == f"{pf}.object" for pf in patch_func_aliases) or any(
                val_txt == f"{mm}.patch.object" for mm in mock_module_aliases
            ) or val_txt in ("monkeypatch.setattr", "unittest.mock.patch.object"):
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name):
                        patch_method_aliases.add(tgt.id)
            elif any(val_txt == f"{mm}.patch" for mm in mock_module_aliases) or val_txt == "unittest.mock.patch":
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name):
                        patch_func_aliases.add(tgt.id)

    hits: list[tuple[str, str]] = []

    def _inspect_call(call: ast.Call, scope_name: str) -> None:
        func = call.func
        is_patch = False
        is_monkeypatch = False
        is_patch_object = False

        if isinstance(func, ast.Name) and func.id == "setattr":
            if call.args and isinstance(call.args[0], ast.Name) and call.args[0].id in sut_local_symbols:
                attr_name = (
                    call.args[1].value
                    if len(call.args) >= 2 and isinstance(call.args[1], ast.Constant) and isinstance(call.args[1].value, str)
                    else "<attr>"
                )
                hits.append((scope_name, f"{sut_local_symbols[call.args[0].id]}.{attr_name}"))
            return
        if isinstance(func, ast.Attribute) and func.attr == "import_module":
            hits.append((scope_name, "importlib.import_module"))
            return

        if isinstance(func, ast.Name) and (func.id in patch_func_aliases or func.id in patch_method_aliases):
            is_patch = True
            is_patch_object = func.id in patch_method_aliases
        elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            if func.value.id in mock_module_aliases and func.attr == "patch":
                is_patch = True
            elif func.value.id in patch_func_aliases and func.attr in ("object", "multiple", "dict"):
                is_patch_object = func.attr == "object"
                is_patch = True
            elif func.value.id == "monkeypatch" and func.attr in ("setattr", "delattr", "setitem"):
                is_monkeypatch = True
        elif (
            isinstance(func, ast.Attribute)
            and isinstance(func.value, ast.Attribute)
            and isinstance(func.value.value, ast.Name)
            and func.value.value.id in mock_module_aliases
            and func.value.attr == "patch"
            and func.attr in ("object", "multiple", "dict")
        ):
            is_patch_object = func.attr == "object"
            is_patch = True
        elif isinstance(func, ast.Attribute):
            func_text = ast.unparse(func)
            if func_text in (
                "unittest.mock.patch",
                "unittest.mock.patch.object",
                "unittest.mock.patch.multiple",
                "unittest.mock.patch.dict",
            ):
                is_patch_object = func_text.endswith(".object")
                is_patch = True

        if not (is_patch or is_monkeypatch):
            return

        kw_map = {kw.arg: kw.value for kw in call.keywords if kw.arg}
        arg0 = call.args[0] if call.args else kw_map.get("target")
        arg1 = call.args[1] if len(call.args) >= 2 else (kw_map.get("attribute") or kw_map.get("name"))
        target_name = ""
        if arg0 is not None:
            if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str):
                target_name = arg0.value
            elif isinstance(arg0, ast.Name) and arg0.id in sut_local_symbols:
                attr_suffix = ""
                if isinstance(arg1, ast.Constant) and isinstance(arg1.value, str):
                    attr_suffix = f".{arg1.value}"
                target_name = sut_local_symbols[arg0.id] + attr_suffix
            elif (is_patch_object or is_monkeypatch) and isinstance(arg0, ast.Attribute):
                unparsed = ast.unparse(arg0)
                root_part = unparsed.split(".", 1)[0]
                if root_part in sut_local_symbols:
                    target_name = f"{sut_local_symbols[root_part]}.{unparsed.split('.', 1)[1]}"
            elif is_patch and not isinstance(arg0, ast.Name):
                # Dynamic/non-constant patch() target expression bypasses static allowlisting.
                hits.append((scope_name, "<dynamic_patch_target>"))
                return
        if target_name and _target_matches_sut(target_name, sut_modules):
            hits.append((scope_name, target_name))

    def _walk_scope(node: ast.AST, scope_name: str) -> None:
        for child in ast.walk(node):
            if isinstance(child, ast.Call):
                _inspect_call(child, scope_name)
            elif isinstance(child, ast.Assign):
                for tgt in child.targets:
                    if isinstance(tgt, ast.Subscript) and ast.unparse(tgt.value).endswith("sys.modules"):
                        key_s = tgt.slice.value if isinstance(tgt.slice, ast.Constant) else ""
                        if not isinstance(key_s, str) or _target_matches_sut(key_s, sut_modules):
                            hits.append((scope_name, f"sys.modules[{key_s or '<dynamic>'}]"))
                    elif isinstance(tgt, ast.Attribute) and isinstance(tgt.value, ast.Name):
                        if tgt.value.id in sut_local_symbols:
                            hits.append((scope_name, f"{sut_local_symbols[tgt.value.id]}.{tgt.attr}"))
            elif isinstance(child, ast.AnnAssign) and isinstance(child.target, ast.Attribute):
                if isinstance(child.target.value, ast.Name) and child.target.value.id in sut_local_symbols:
                    hits.append((scope_name, f"{sut_local_symbols[child.target.value.id]}.{child.target.attr}"))

    # Walk ALL top-level functions (tests, fixtures, helpers), classes, and module statements.
    for top_node in tree.body:
        if isinstance(top_node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _walk_scope(top_node, top_node.name)
        elif isinstance(top_node, ast.ClassDef):
            for child in top_node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    _walk_scope(child, f"{top_node.name}.{child.name}")
                else:
                    _walk_scope(child, top_node.name)
        else:
            _walk_scope(top_node, "<module>")

    return hits


def _target_matches_sut(target: str, sut_modules: frozenset[str]) -> bool:
    cleaned = target.strip().strip(".")
    if not cleaned:
        return False
    parts = cleaned.split(".")
    for idx in range(1, len(parts) + 1):
        if ".".join(parts[:idx]) in sut_modules:
            return True
    return False


def validate_heal_patch_ast(
    *,
    rel_path: str,
    baseline_content: str,
    patched_content: str,
    sut_modules: frozenset[str],
    allow_assertion_update: bool = False,
) -> HealGuardrailReport:
    """Enforce ASTA-302 AST assertion integrity & anti-mocking guardrails on a healed draft."""
    norm_path = rel_path.replace("\\", "/")
    try:
        patched_tree = ast.parse(patched_content, filename=norm_path)
    except SyntaxError as exc:
        return HealGuardrailReport(
            passed=False,
            violations=(
                HealGuardrailViolation(
                    code="syntax_error",
                    file=norm_path,
                    function_name="<module>",
                    detail=f"Healed draft contains Python syntax error: {exc.msg}",
                ),
            ),
            ast_check_passed=False,
            mock_check_passed=True,
        )

    violations: list[HealGuardrailViolation] = []
    p_mods, p_raises, p_approx = _collect_pytest_imports(patched_tree)
    patched_funcs = _iter_test_functions(patched_tree)

    if not patched_funcs:
        violations.append(
            HealGuardrailViolation(
                code="no_test_functions",
                file=norm_path,
                function_name="<module>",
                detail="Healed Python draft contains zero test_* functions",
            )
        )

    baseline_tree: ast.Module | None = None
    baseline_funcs: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
    b_mods: set[str] = {"pytest"}
    b_raises: set[str] = set()
    b_approx: set[str] = set()
    try:
        baseline_tree = ast.parse(baseline_content, filename=norm_path)
        b_mods, b_raises, b_approx = _collect_pytest_imports(baseline_tree)
        baseline_funcs = _iter_test_functions(baseline_tree)
    except SyntaxError:
        baseline_tree = None

    for fn_name, fn_node in patched_funcs.items():
        prof = _profile_function_assertions(
            fn_node,
            pytest_modules=p_mods,
            raise_warn_names=p_raises,
            approx_names=p_approx,
        )
        if prof.is_stub:
            violations.append(
                HealGuardrailViolation(
                    code="stub_test_function",
                    file=norm_path,
                    function_name=fn_name,
                    detail="Heal patch introduced empty pass or pytest.skip stub",
                )
            )
            continue
        if prof.tautology_count > 0:
            violations.append(
                HealGuardrailViolation(
                    code="tautological_assertion",
                    file=norm_path,
                    function_name=fn_name,
                    detail="Heal patch contains tautological assertion (e.g. assert True or constant == constant)",
                )
            )
        if prof.meaningful_count == 0:
            violations.append(
                HealGuardrailViolation(
                    code="assertion_free",
                    file=norm_path,
                    function_name=fn_name,
                    detail="Heal patch left test function with zero meaningful assertions",
                )
            )

        base_fn = baseline_funcs.get(fn_name)
        if base_fn is not None:
            base_prof = _profile_function_assertions(
                base_fn,
                pytest_modules=b_mods,
                raise_warn_names=b_raises,
                approx_names=b_approx,
            )
            if not allow_assertion_update:
                if _collect_skip_xfail_count(fn_node) > _collect_skip_xfail_count(base_fn):
                    violations.append(
                        HealGuardrailViolation(
                            code="skip_or_xfail_added",
                            file=norm_path,
                            function_name=fn_name,
                            detail="Heal patch added pytest.skip/skipif/xfail marker or call",
                        )
                    )
                if prof.concrete_count < base_prof.concrete_count and prof.is_none_count > base_prof.is_none_count:
                    violations.append(
                        HealGuardrailViolation(
                            code="weakened_assertion",
                            file=norm_path,
                            function_name=fn_name,
                            detail=(
                                "Heal patch downgraded concrete value/status/raises assertion to "
                                "'is not None' or isinstance check"
                            ),
                        )
                    )
                elif prof.meaningful_count < base_prof.meaningful_count or prof.concrete_count < base_prof.concrete_count:
                    violations.append(
                        HealGuardrailViolation(
                            code="assertion_count_reduced",
                            file=norm_path,
                            function_name=fn_name,
                            detail=(
                                f"Heal patch reduced assertion count/strength "
                                f"(baseline={base_prof.meaningful_count}/{base_prof.concrete_count}, "
                                f"patched={prof.meaningful_count}/{prof.concrete_count})"
                            ),
                        )
                    )
        elif not allow_assertion_update:
            if _collect_skip_xfail_count(fn_node) > 0:
                violations.append(
                    HealGuardrailViolation(
                        code="skip_or_xfail_added",
                        file=norm_path,
                        function_name=fn_name,
                        detail="Heal patch introduced pytest.skip/skipif/xfail marker or call",
                    )
                )
            if prof.concrete_count == 0 and prof.is_none_count > 0:
                violations.append(
                    HealGuardrailViolation(
                        code="weakened_assertion",
                        file=norm_path,
                        function_name=fn_name,
                        detail="Heal patch relies solely on weak 'is not None' / type checks",
                    )
                )

    if not allow_assertion_update and baseline_tree is None:
        base_assert_lines = len(re.findall(r"^\s*assert\b", baseline_content, flags=re.MULTILINE))
        patched_meaningful_total = sum(
            _profile_function_assertions(
                fn_node,
                pytest_modules=p_mods,
                raise_warn_names=p_raises,
                approx_names=p_approx,
            ).meaningful_count
            for fn_node in patched_funcs.values()
        )
        if patched_meaningful_total < base_assert_lines:
            violations.append(
                HealGuardrailViolation(
                    code="assertion_count_reduced",
                    file=norm_path,
                    function_name="<module>",
                    detail=(
                        f"Unparseable baseline had {base_assert_lines} assert line(s), "
                        f"but healed draft has {patched_meaningful_total} meaningful assertion(s)"
                    ),
                )
            )

    if not allow_assertion_update:
        for base_name in baseline_funcs:
            if base_name not in patched_funcs:
                violations.append(
                    HealGuardrailViolation(
                        code="assertion_count_reduced",
                        file=norm_path,
                        function_name=base_name,
                        detail=f"Heal patch deleted baseline test function {base_name}",
                    )
                )

    ast_ok = len(violations) == 0
    mock_ok = True
    if not allow_assertion_update and sut_modules:
        baseline_mocks = (
            _collect_sut_mock_targets(baseline_tree, sut_modules) if baseline_tree is not None else []
        )
        patched_mocks = _collect_sut_mock_targets(patched_tree, sut_modules)
        # Count extra SUT mock occurrences introduced beyond baseline
        remaining = list(baseline_mocks)
        for scope_name, target_name in patched_mocks:
            if (scope_name, target_name) in remaining:
                remaining.remove((scope_name, target_name))
            else:
                mock_ok = False
                violations.append(
                    HealGuardrailViolation(
                        code="sut_mock_introduced",
                        file=norm_path,
                        function_name=scope_name,
                        detail=(
                            f"Heal patch introduced SUT mock/monkeypatch targeting '{target_name}' "
                            "(use --allow-assertion-update to override)"
                        ),
                    )
                )

    return HealGuardrailReport(
        passed=len(violations) == 0,
        violations=tuple(violations),
        ast_check_passed=ast_ok,
        mock_check_passed=mock_ok,
    )
