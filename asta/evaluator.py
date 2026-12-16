"""Deterministic AI-free evaluator for ASTA M1b (ASTA-080, ASTA-081).

This module must never import or invoke any AI/LLM provider or gateway.
"""

from __future__ import annotations

import ast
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
    NONE = "none"


AUTHORITATIVE_EXPECTATION_SOURCES: frozenset[ExpectationSource] = frozenset(
    {
        ExpectationSource.USER_CRITERIA,
        ExpectationSource.FORMAL_SPECIFICATION,
        ExpectationSource.EXISTING_TEST,
        ExpectationSource.CONFIGURED_THRESHOLD,
        ExpectationSource.DEFINED_UNIVERSAL_CHECK,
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

        if target_fn is None:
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
        for split_idx in range(len(parts), 0, -1):
            mod_parts = parts[:split_idx]
            class_parts = parts[split_idx:]
            for candidate in (
                base_root / Path(*mod_parts).with_suffix(".py"),
                base_root / Path(*mod_parts) / "__init__.py",
            ):
                try:
                    resolved = candidate.resolve(strict=True)
                except OSError:
                    continue
                if resolved.is_relative_to(source_root) and resolved.is_file():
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
) -> AssertionAnalysisResult:
    """Analyze only executed pytest cases in target source files for meaningful assertions."""
    executed = [case for case in cases if str(case.get("outcome", "")).lower() != "skipped"]
    if not executed:
        return AssertionAnalysisResult(
            status="not_applicable",
            needs_review=False,
            reason="",
            executed_cases=0,
        )

    root = Path(source_path).resolve()
    extra_roots = _discover_python_subroots(root)
    parsed_cache: dict[Path, tuple[ast.Module, set[str], set[str], set[str]]] = {}
    verified_count = 0
    assertion_free: list[str] = []
    uncertain: list[str] = []

    for case in executed:
        classname = str(case.get("classname") or "")
        raw_name = str(case.get("name") or "")
        func_name = raw_name.split("[", 1)[0].split("::", 1)[-1]
        case_label = f"{classname}::{raw_name}" if classname else raw_name

        module_path, class_parts = _resolve_case_module(root, classname, extra_roots=extra_roots)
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

        gates_result: dict[str, Any] | None = None
        if quality_gates:
            gates_result = self._evaluate_coverage_gates(coverage, dict(quality_gates))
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
        )

    @staticmethod
    def _evaluate_coverage_gates(
        coverage: CoverageReport | None, gates: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Evaluate configured coverage thresholds against measured coverage.

        A threshold with no measurement is recorded as not measured, never as
        0% (FR-EVAL-010): the gate is neither passed nor failed on fabrication.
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
                        "passed": False,
                    }
                )
                passed = False
                exit_code = 1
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
                        round(coverage.branch_percent, 4)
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
                        "passed": False,
                    }
                )
                passed = False
                exit_code = 1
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
        if mutation_threshold is not None and float(mutation_threshold) == 0.0:
            details.append(
                {
                    "gate": "mutation",
                    "threshold": 0.0,
                    "actual": None,
                    "status": "passed",
                    "passed": True,
                }
            )
            mutation_threshold = None
        if mutation_threshold is not None:
            # Mutation scoring is not measured until M5b; a configured
            # nonzero threshold must fail closed, never silently pass.
            details.append(
                {
                    "gate": "mutation",
                    "threshold": float(mutation_threshold),
                    "actual": None,
                    "status": "not measured",
                    "passed": False,
                }
            )
            passed = False
            exit_code = 1
        if not details:
            return None
        return {"passed": passed, "details": details, "exit_code": exit_code}

    def evaluate_quality_gates(
        self,
        run_eval: RunEvaluation,
        coverage_threshold: float | None = None,
        mutation_threshold: float | None = None,
        coverage_data: dict[str, float] | None = None,
        mutation_data: dict[str, float] | None = None,
    ) -> dict[str, Any]:
        """
        Evaluate quality gates based on coverage and mutation scores.

        Args:
            run_eval: RunEvaluation from evaluate_run
            coverage_threshold: Minimum required coverage percentage (0-100)
            mutation_threshold: Minimum required mutation score (0-100)
            coverage_data: Per-module coverage data {module: coverage_percent}
            mutation_data: Per-module mutation score data {module: mutation_score}

        Returns:
            Dict with gate results: passed, details, exit_code
        """
        results = {
            "passed": True,
            "details": [],
            "exit_code": 0,
        }

        # Coverage gate
        if coverage_threshold is not None:
            overall_coverage = 0.0
            if coverage_data:
                # Weight by lines of code if available, otherwise simple average
                total = sum(coverage_data.values())
                count = len(coverage_data)
                overall_coverage = total / count if count > 0 else 0.0
            elif getattr(run_eval, "coverage", None) is not None:
                overall_coverage = run_eval.coverage.line_percent
            else:
                # Try to get from unmeasured
                cov_str = run_eval.unmeasured.get("coverage", "0")
                try:
                    overall_coverage = float(cov_str) * 100 if float(cov_str) <= 1 else float(cov_str)
                except (ValueError, TypeError):
                    overall_coverage = 0.0

            passed = overall_coverage >= coverage_threshold
            results["passed"] = results["passed"] and passed
            results["details"].append({
                "gate": "coverage",
                "threshold": coverage_threshold,
                "actual": overall_coverage,
                "passed": passed,
            })
            if not passed:
                results["exit_code"] = 1

        # Mutation gate
        if mutation_threshold is not None:
            overall_mutation = 0.0
            if mutation_data:
                total = sum(mutation_data.values())
                count = len(mutation_data)
                overall_mutation = total / count if count > 0 else 0.0
            else:
                # Try to get from unmeasured
                mut_str = run_eval.unmeasured.get("mutation_score", "0")
                try:
                    overall_mutation = float(mut_str) * 100 if float(mut_str) <= 1 else float(mut_str)
                except (ValueError, TypeError):
                    overall_mutation = 0.0

            passed = overall_mutation >= mutation_threshold
            results["passed"] = results["passed"] and passed
            results["details"].append({
                "gate": "mutation",
                "threshold": mutation_threshold,
                "actual": overall_mutation,
                "passed": passed,
            })
            if not passed:
                results["exit_code"] = 1

        return results
