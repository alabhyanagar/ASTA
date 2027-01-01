"""Normalized mutation-testing models (M5b).

Mutation results are deterministic evidence about test strength.  A score
exists only when a real tool run produced at least one killed or survived
mutant; timeout / no-coverage / error mutants are reported separately and
never folded into ``killed / (killed + survived)``.  Nothing in this package
decides pass/fail with AI, and nothing here touches the user's source tree.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import PurePosixPath
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from asta.understand.models import utc_now_iso

MUTATION_SCHEMA_VERSION = "1.0"
# Pinned sandbox tool versions. These are installed in the Docker worker
# images / env-prep only; the host ASTA install never requires them.
MUTMUT_VERSION = "3.10.0"
STRYKER_VERSION = "10.2.0"
DEFAULT_MAX_MUTANTS = 200
DEFAULT_TIMEOUT_SECONDS = 600
DEFAULT_PER_MUTANT_TIMEOUT_SECONDS = 60
MAX_MAX_MUTANTS = 5000
MAX_TIMEOUT_SECONDS = 3600
MAX_PER_MUTANT_TIMEOUT_SECONDS = 600

MutationTool = Literal["mutmut", "stryker"]
MutantStatus = Literal["killed", "survived", "timeout", "no_coverage", "error"]
MUTANT_STATUSES: tuple[str, ...] = (
    "killed", "survived", "timeout", "no_coverage", "error",
)
MUTATION_CAPABILITY_IDS: frozenset[str] = frozenset(
    {"mutmut_mutation", "stryker_mutation"}
)
MUTATION_ADAPTER_IDS: frozenset[str] = frozenset(
    {"mutmut_adapter", "stryker_adapter"}
)

# Directories that must never be mutation targets: VCS/tool state, virtual
# environments, dependency trees, build output, and ASTA-generated tests.
_EXCLUDED_PARTS = frozenset({
    ".git", ".asta", ".venv", "venv", "node_modules", "__pycache__",
    ".pytest_cache", ".ruff_cache", "dist", "build", "target", "coverage",
    "mutants", ".stryker-tmp", "htmlcov",
})
_TEST_NAME_RE = re.compile(
    r"(^test_.*\.py$|.*_test\.py$|conftest\.py$|"
    r".*\.(test|spec)\.[cm]?[jt]sx?$|.*_test\.go$)",
    re.IGNORECASE,
)


def is_test_path(path: str) -> bool:
    """True for test files/dirs and generated-test locations."""
    parts = [p for p in str(path).replace("\\", "/").split("/") if p]
    if any(p in {"tests", "test", "__tests__", "generated_tests"} for p in parts[:-1]):
        return True
    if "generated" in parts and any("asta" in p for p in parts):
        return True
    return bool(parts and _TEST_NAME_RE.match(parts[-1]))


def validate_relative_path(value: str, *, kind: str = "mutation path") -> str:
    """Normalize and validate one approval-bound relative path."""
    raw = str(value or "").strip().replace("\\", "/")
    if not raw or raw in {".", "./"}:
        raise ValueError(f"{kind} must be a non-empty relative path inside the project")
    if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        raise ValueError(f"{kind} must be relative, not absolute: {value!r}")
    path = PurePosixPath(raw)
    parts = path.parts
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError(f"{kind} must not contain '.' or '..' segments: {value!r}")
    if any(part in _EXCLUDED_PARTS for part in parts):
        raise ValueError(
            f"{kind} points into an excluded directory "
            f"({', '.join(sorted(_EXCLUDED_PARTS))}): {value!r}"
        )
    return path.as_posix()


def validate_target_path(value: str) -> str:
    normalized = validate_relative_path(value, kind="mutation target path")
    if is_test_path(normalized):
        raise ValueError(
            f"mutation target path must not be a test file or generated test: {value!r}"
        )
    return normalized


class MutationConfig(BaseModel):
    """Approval-bound mutation scope and caps for one plan.

    The same config object is embedded in plan provenance (hence the
    approval content hash) and copied into each mutation check's execution
    spec, so changing scope or caps after approval invalidates approval.
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    techniques: list[str] = Field(default_factory=lambda: ["mutation"])
    target_paths: list[str] = Field(default_factory=list)
    # Per-tool resolved target paths (filled by the planner when the user
    # gave no explicit paths, or filtered from explicit paths by language).
    python_target_paths: list[str] = Field(default_factory=list)
    js_target_paths: list[str] = Field(default_factory=list)
    max_mutants: int = DEFAULT_MAX_MUTANTS
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS
    per_mutant_timeout_seconds: int = DEFAULT_PER_MUTANT_TIMEOUT_SECONDS
    changed_since: str | None = None
    changed_files_only: bool = False
    discovered_target_count: int = 0
    discovery_truncated: bool = False

    @field_validator("target_paths", "python_target_paths", "js_target_paths")
    @classmethod
    def _validate_targets(cls, values: list[str]) -> list[str]:
        out: list[str] = []
        for value in values or []:
            normalized = validate_target_path(str(value))
            if normalized not in out:
                out.append(normalized)
        return sorted(out)

    @field_validator("techniques")
    @classmethod
    def _validate_techniques(cls, values: list[str]) -> list[str]:
        out: list[str] = []
        for value in values or []:
            name = str(value).strip().lower()
            if name and name not in out:
                out.append(name)
        return out

    @model_validator(mode="after")
    def _validate_caps(self) -> MutationConfig:
        if not 1 <= self.max_mutants <= MAX_MAX_MUTANTS:
            raise ValueError(
                f"max_mutants must be between 1 and {MAX_MAX_MUTANTS}, "
                f"got {self.max_mutants}"
            )
        if not 10 <= self.timeout_seconds <= MAX_TIMEOUT_SECONDS:
            raise ValueError(
                f"timeout_seconds must be between 10 and {MAX_TIMEOUT_SECONDS}, "
                f"got {self.timeout_seconds}"
            )
        if not 1 <= self.per_mutant_timeout_seconds <= MAX_PER_MUTANT_TIMEOUT_SECONDS:
            raise ValueError(
                "per_mutant_timeout_seconds must be between 1 and "
                f"{MAX_PER_MUTANT_TIMEOUT_SECONDS}, got {self.per_mutant_timeout_seconds}"
            )
        if self.per_mutant_timeout_seconds > self.timeout_seconds:
            raise ValueError(
                "per_mutant_timeout_seconds must not exceed timeout_seconds"
            )
        return self

    def targets_for(self, tool: str) -> list[str]:
        # Scope by language: an explicit Python-only scope must not pull
        # in Stryker (and vice versa).  Empty per-tool list means "none
        # for this tool", never "fall back to every target".
        if tool == "mutmut":
            pool = self.python_target_paths or self.target_paths
            return [p for p in pool if p.endswith(".py")]
        if tool == "stryker":
            pool = self.js_target_paths or self.target_paths
            return [
                p for p in pool
                if p.endswith((".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"))
            ]
        return list(self.target_paths)


class MutantRecord(BaseModel):
    """One normalized mutant, whichever tool produced it."""

    model_config = ConfigDict(extra="forbid")

    id: str
    tool: MutationTool
    file: str
    line: int = 0
    column: int = 0
    end_line: int = 0
    operator: str = ""
    original: str = ""
    mutated: str = ""
    diff: str = ""
    status: MutantStatus
    killing_test_node: str | None = None
    duration_seconds: float | None = None
    reason: str = ""
    # Step 3 survivor mapping (filled host-side after a real run).
    mapped_use_case_ids: list[str] = Field(default_factory=list)
    mapped_case_ids: list[str] = Field(default_factory=list)
    suggested_case_id: str | None = None

    @field_validator("file")
    @classmethod
    def _validate_file(cls, value: str) -> str:
        return validate_relative_path(str(value), kind="mutant file")

    def signature(self) -> str:
        """Stable identity for dedupe of suggested cases across reruns."""
        payload = {
            "tool": self.tool,
            "id": self.id,
            "file": self.file,
            "line": self.line,
            "operator": self.operator,
            "original": self.original,
            "mutated": self.mutated,
        }
        return hashlib.sha256(
            json.dumps(payload, sort_keys=True).encode()
        ).hexdigest()[:16]


class FileMutationSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file: str
    killed: int = 0
    survived: int = 0
    timeout: int = 0
    no_coverage: int = 0
    error: int = 0
    total: int = 0
    mutation_score: float | None = None


def compute_counts(mutants: list[MutantRecord]) -> dict[str, int]:
    counts = dict.fromkeys(MUTANT_STATUSES, 0)
    for mutant in mutants:
        counts[mutant.status] += 1
    counts["total"] = len(mutants)
    return counts


def compute_score(killed: int, survived: int) -> float | None:
    """killed/(killed+survived); None (not measured) without scored mutants."""
    denominator = int(killed) + int(survived)
    if denominator <= 0:
        return None
    return round(int(killed) / denominator, 6)


def summarize_files(mutants: list[MutantRecord]) -> list[FileMutationSummary]:
    by_file: dict[str, list[MutantRecord]] = {}
    for mutant in mutants:
        by_file.setdefault(mutant.file, []).append(mutant)
    summaries: list[FileMutationSummary] = []
    for file in sorted(by_file):
        counts = compute_counts(by_file[file])
        summaries.append(FileMutationSummary(
            file=file,
            killed=counts["killed"],
            survived=counts["survived"],
            timeout=counts["timeout"],
            no_coverage=counts["no_coverage"],
            error=counts["error"],
            total=counts["total"],
            mutation_score=compute_score(counts["killed"], counts["survived"]),
        ))
    return summaries


class MutationResult(BaseModel):
    """Normalized result of one real mutation-tool run (one check)."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = MUTATION_SCHEMA_VERSION
    run_id: str = ""
    project_id: str | None = None
    capability_id: str = ""
    check_key: str = ""
    tool: MutationTool
    tool_version: str = ""
    config: MutationConfig = Field(default_factory=MutationConfig)
    target_paths: list[str] = Field(default_factory=list)
    test_paths: list[str] = Field(default_factory=list)
    mutants: list[MutantRecord] = Field(default_factory=list)
    counts: dict[str, int] = Field(default_factory=dict)
    total_generated: int = 0
    selected_count: int = 0
    capped: bool = False
    truncated: bool = False
    cap_enforced_before_run: bool = False
    mutation_score: float | None = None
    measured: bool = False
    per_file: list[FileMutationSummary] = Field(default_factory=list)
    suggested_case_ids: list[str] = Field(default_factory=list)
    # Honest verification labelling: fixture/parser-verified tooling that
    # has not run live in the sandbox says so instead of implying it did.
    verified_live: bool = False
    verification_label: str = "not verified live"
    notes: list[str] = Field(default_factory=list)
    error: str = ""
    generated_at: str = Field(default_factory=utc_now_iso)

    @model_validator(mode="after")
    def _derive(self) -> MutationResult:
        # Deterministic ordering regardless of tool output order.
        self.mutants = sorted(
            self.mutants, key=lambda m: (m.file, m.line, m.column, m.id)
        )
        self.counts = compute_counts(self.mutants)
        if not self.selected_count:
            self.selected_count = len(self.mutants)
        if not self.total_generated:
            self.total_generated = self.selected_count
        self.mutation_score = compute_score(
            self.counts["killed"], self.counts["survived"]
        )
        self.measured = self.mutation_score is not None
        self.per_file = summarize_files(self.mutants)
        return self

    @property
    def survivors(self) -> list[MutantRecord]:
        return [m for m in self.mutants if m.status == "survived"]

    def score_label(self) -> str:
        if not self.measured or self.mutation_score is None:
            return "not measured"
        return f"{self.mutation_score * 100:.1f}%"


class MutationBundle(BaseModel):
    """All stored mutation results for one project."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = MUTATION_SCHEMA_VERSION
    project_id: str | None = None
    results: list[MutationResult] = Field(default_factory=list)
    generated_at: str = Field(default_factory=utc_now_iso)

    def upsert(self, result: MutationResult) -> None:
        """Replace the same run+capability result; keep others (history)."""
        key = (result.run_id, result.capability_id, result.tool)
        self.results = [
            r for r in self.results
            if (r.run_id, r.capability_id, r.tool) != key
        ]
        self.results.append(result)
        self.results.sort(key=lambda r: (r.generated_at, r.run_id, r.capability_id))
        self.generated_at = utc_now_iso()


def aggregate_results(results: list[MutationResult]) -> dict | None:
    """Combine per-check results into the run-level mutation summary.

    Returns None when no result carries scored mutants, so callers keep
    reporting ``not measured`` instead of inventing a score.
    """
    usable = [r for r in results if r is not None]
    if not usable:
        return None
    mutants: list[MutantRecord] = []
    for result in usable:
        mutants.extend(result.mutants)
    counts = compute_counts(mutants)
    score = compute_score(counts["killed"], counts["survived"])
    if score is None and not any(r.error for r in usable):
        # A run happened but nothing was scored: still surface the counts
        # and reasons, with measured=False / score None.
        pass
    return {
        "schema_version": MUTATION_SCHEMA_VERSION,
        "measured": score is not None,
        "mutation_score": score,
        "counts": counts,
        "per_file": [s.model_dump() for s in summarize_files(mutants)],
        "results": [r.model_dump() for r in usable],
        "survivors": [m.model_dump() for m in mutants if m.status == "survived"],
        "suggested_case_ids": sorted({
            case_id for r in usable for case_id in r.suggested_case_ids
        }),
        "tools": sorted({r.tool for r in usable}),
        "verified_live": all(r.verified_live for r in usable),
        "verification_labels": sorted({r.verification_label for r in usable}),
    }


def validate_mutation_summary(value: object) -> dict | None:
    """Re-validate a stored run mutation summary; never trust a bare score.

    Returns the recomputed aggregate, or None when the stored value is
    absent/malformed or carries no scored mutants from a real result.
    """
    if not isinstance(value, dict):
        return None
    raw_results = value.get("results")
    if not isinstance(raw_results, list) or not raw_results:
        return None
    try:
        results = [MutationResult.model_validate(r) for r in raw_results]
    except Exception:
        return None
    aggregate = aggregate_results(results)
    if aggregate is None or not aggregate["measured"]:
        return None
    return aggregate
