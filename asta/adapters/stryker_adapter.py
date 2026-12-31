"""StrykerJS adapter (M5b step 4): JS/TS mutation testing in the sandbox.

Stryker runs only inside the Docker Node worker, on a copy of the source
(see ``asta.worker.stryker_worker``); pinned packages live in the worker
image / sandbox env cache, never as a host install requirement.  This
module owns the manifest, the fixed worker argv, and the pure parser
that normalizes the mutation-testing-elements JSON report into
:class:`MutantRecord` rows.

ASTA's score is always ``killed / (killed + survived)``.  Stryker's own
score counts timeout/no-coverage mutants differently, so it is never
copied into an ASTA result; counts are recomputed from mutant records.

Verification honesty: the adapter/parser/plan path is fixture-tested.
Until a live Docker run is recorded, results carry
``verified_live=False`` / ``not verified live`` (see the worker).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from asta.adapters.base import BaseAdapter
from asta.adapters.manifest import (
    AdapterManifest,
    ManifestValidationError,
    validate_manifest,
)
from asta.adapters.mutation_adapter import (
    MUTATION_OUTPUT_PATH,
    MUTATION_WORKER_ARGV,
    MutationExecutionOutput,
    mutation_output_schema,
    parse_mutation_output,
)
from asta.fs_utils import has_pruned_file
from asta.mutation.models import STRYKER_VERSION, MutantRecord

STRYKER_PACKAGES: tuple[str, ...] = (
    f"@stryker-mutator/core@{STRYKER_VERSION}",
    f"@stryker-mutator/jest-runner@{STRYKER_VERSION}",
    f"@stryker-mutator/vitest-runner@{STRYKER_VERSION}",
)

# mutation-testing-elements status -> ASTA status.  Anything not scored
# by tests (runtime/compile error, ignored, pending, unknown) is an
# error with the reason recorded, never folded into the score.
STATUS_MAP: dict[str, tuple[str, str]] = {
    "killed": ("killed", ""),
    "survived": ("survived", ""),
    "timeout": ("timeout", "mutant timed out"),
    "nocoverage": ("no_coverage", "no tests cover this mutant"),
    "runtimeerror": ("error", "runtime error while running mutant"),
    "compileerror": ("error", "compile error while running mutant"),
    "ignored": ("error", "mutant ignored by Stryker"),
    "pending": ("error", "mutant was not checked"),
}


def status_for_stryker(value: object) -> tuple[str, str]:
    key = str(value or "").strip().lower().replace("_", "").replace(" ", "")
    return STATUS_MAP.get(key, ("error", f"unknown Stryker status {value!r}"))


def _original_snippet(source: str, location: dict[str, Any]) -> str:
    """Extract the original code span from the report's embedded source."""
    if not source:
        return ""
    start = location.get("start") or {}
    end = location.get("end") or {}
    try:
        start_line = int(start.get("line") or 0)
        start_col = int(start.get("column") or 0)
        end_line = int(end.get("line") or start_line)
        end_col = int(end.get("column") or 0)
    except (TypeError, ValueError):
        return ""
    lines = source.splitlines()
    if start_line < 1 or start_line > len(lines):
        return ""
    if end_line <= start_line:
        line = lines[start_line - 1]
        snippet = line[start_col:end_col] if end_col > start_col else line[start_col:]
        return snippet.strip()[:500]
    parts = [lines[start_line - 1][start_col:]]
    for idx in range(start_line, min(end_line - 1, len(lines))):
        parts.append(lines[idx])
    if 1 <= end_line <= len(lines):
        parts.append(lines[end_line - 1][:end_col])
    return "\n".join(part.strip() for part in parts if part.strip())[:500]


def parse_stryker_report(
    payload: dict[str, Any],
    *,
    package_dir: str = ".",
) -> list[MutantRecord]:
    """Normalize a mutation-testing-elements JSON report.

    File keys are package-relative in Stryker's report; they are mapped
    back to project-relative paths using ``package_dir`` so survivor
    mapping/reporting uses the same paths as the approved scope.
    """
    if not isinstance(payload, dict):
        raise ValueError("Stryker report must be an object")
    files = payload.get("files")
    if not isinstance(files, dict):
        raise ValueError("Stryker report missing files object")
    prefix = "" if package_dir in {"", "."} else package_dir.strip("/") + "/"
    records: list[MutantRecord] = []
    for file_key in sorted(files):
        entry = files[file_key]
        if not isinstance(entry, dict):
            continue
        rel_file = str(file_key).replace("\\", "/").lstrip("./")
        project_file = rel_file if rel_file.startswith(prefix) else prefix + rel_file
        source = str(entry.get("source") or "")
        for mutant in entry.get("mutants") or []:
            if not isinstance(mutant, dict):
                continue
            status, reason = status_for_stryker(mutant.get("status"))
            if mutant.get("statusReason"):
                reason = (
                    f"{reason}: {mutant['statusReason']}"
                    if reason else str(mutant["statusReason"])
                )
            location = mutant.get("location") or {}
            start = location.get("start") or {}
            end = location.get("end") or {}
            original = _original_snippet(source, location)
            mutated = str(mutant.get("replacement") or "").strip()[:500]
            diff = ""
            if original or mutated:
                diff = f"- {original}\n+ {mutated}"[:4000]
            killed_by = mutant.get("killedBy") or []
            duration = mutant.get("duration")
            records.append(MutantRecord(
                id=str(mutant.get("id") or f"{project_file}:{len(records) + 1}"),
                tool="stryker",
                file=project_file,
                line=int(start.get("line") or 0),
                column=int(start.get("column") or 0),
                end_line=int(end.get("line") or start.get("line") or 0),
                operator=str(mutant.get("mutatorName") or "stryker"),
                original=original,
                mutated=mutated,
                diff=diff,
                status=status,  # type: ignore[arg-type]
                killing_test_node=(
                    str(killed_by[0]) if killed_by else None
                ),
                duration_seconds=(
                    float(duration) / 1000.0
                    if isinstance(duration, (int, float))
                    and not isinstance(duration, bool)
                    else None
                ),
                reason=reason,
            ))
    records.sort(key=lambda m: (m.file, m.line, m.column, m.id))
    return records


def truncate_mutants(
    records: list[MutantRecord], max_mutants: int
) -> tuple[list[MutantRecord], bool]:
    """Deterministic post-run cap truncation (Stryker has no pre-run cap).

    Callers must label this honestly: ``capped``/``truncated`` with
    ``cap_enforced_before_run=False``.
    """
    ordered = sorted(records, key=lambda m: (m.file, m.line, m.column, m.id))
    if len(ordered) <= max_mutants:
        return ordered, False
    return ordered[:max_mutants], True


STRYKER_ADAPTER_MANIFEST = validate_manifest(
    {
        "adapter_id": "stryker_adapter",
        "contract_version": "1.0.0",
        "adapter_version": "1.0.0",
        "capabilities": ("stryker_mutation",),
        "taxonomy_tags": (
            ("test_levels", ("unit", "integration")),
            ("domains", ("frontend", "library")),
            ("techniques", ("mutation",)),
            ("validation_intents", ("test_strength",)),
        ),
        "applicability_signals": (
            {
                "name": "js_manifest",
                "category": "manifest",
                "required": True,
                "description": "JavaScript/TypeScript project manifest (package.json)",
            },
            {
                "name": "jest_config",
                "category": "tool",
                "required": True,
                "description": "Jest/Vitest configuration",
            },
            {
                "name": "js_test_files",
                "category": "test_file",
                "required": True,
                "description": "JavaScript/TypeScript test files detected",
            },
        ),
        "support_state": "supported",
        "risk_class": "Safe",
        "prerequisites": (
            f"@stryker-mutator/core@{STRYKER_VERSION} (sandbox image)",
            "Docker worker",
        ),
        "tool_name": "stryker",
        "tool_version": STRYKER_VERSION,
        "license": "Apache-2.0",
        "supported_os": ("linux",),
        "supported_runtime": "node>=18.0.0",
        "command_template": {
            "executable": "python",
            "base_args": MUTATION_WORKER_ARGV[1:],
            "allowed_flags": [],
            "allow_shell": False,
        },
        "input_schema": {
            "type": "object",
            "required": ["tool", "target_paths", "max_mutants", "timeout_seconds"],
            "properties": {
                "tool": {"type": "string", "const": "stryker"},
                "target_paths": {"type": "array", "items": {"type": "string"}},
                "test_paths": {"type": "array", "items": {"type": "string"}},
                "test_runner": {"type": "string", "enum": ["jest", "vitest"]},
                "package_dir": {"type": "string"},
                "max_mutants": {"type": "integer", "minimum": 1},
                "timeout_seconds": {"type": "integer", "minimum": 10},
                "per_mutant_timeout_seconds": {"type": "integer", "minimum": 1},
            },
            "additionalProperties": True,
        },
        "output_schema": mutation_output_schema("stryker_adapter", "stryker"),
        "evidence_mapping": {
            "mutation_measured": "Passed",
            "mutation_not_measured": "Inconclusive",
            "tool_error": "Error",
        },
        "limits": {
            "timeout_seconds": 600,
            "cpu_cores": 2.0,
            "memory_mb": 4096,
            "disk_mb": 2048,
            "max_processes": 192,
            "output_mb": 10,
            "junit_max_bytes": 10 * 1024 * 1024,
        },
        "unsupported_conditions": (
            "No JS/TS project manifest found",
            "No Jest/Vitest configuration found",
            "No JavaScript/TypeScript test files found",
        ),
    }
)


class StrykerAdapter(BaseAdapter):
    """JS/TS mutation testing via pinned StrykerJS in the Docker worker."""

    def __init__(self, manifest: AdapterManifest = STRYKER_ADAPTER_MANIFEST) -> None:
        self._manifest = manifest

    @property
    def manifest(self) -> AdapterManifest:
        return self._manifest

    @staticmethod
    def output_path() -> str:
        return MUTATION_OUTPUT_PATH

    def is_applicable(self, signals: dict[str, Any]) -> bool:
        return bool(
            signals.get("js_manifest")
            and signals.get("jest_config")
            and signals.get("js_test_files")
        )

    def detect(self, project_path: Path) -> bool:
        return project_path.is_dir() and has_pruned_file(
            project_path,
            ("*.test.js", "*.test.ts", "*.test.jsx", "*.test.tsx",
             "*.spec.js", "*.spec.ts"),
        )

    def build_input(
        self,
        selectors: list[str] | None = None,
        ignore_paths: list[str] | None = None,
        marker: str | None = None,
        flags: list[str] | None = None,
        test_level: str | None = None,
        *,
        target_paths: list[str] | None = None,
        max_mutants: int = 200,
        timeout_seconds: int = 600,
        per_mutant_timeout_seconds: int = 60,
        test_runner: str = "vitest",
        package_dir: str = ".",
    ) -> dict[str, Any]:
        if not target_paths:
            raise ManifestValidationError(
                "stryker adapter requires at least one mutation target path"
            )
        if test_runner not in {"jest", "vitest"}:
            raise ManifestValidationError(
                f"stryker test_runner must be jest or vitest, got {test_runner!r}"
            )
        return {
            "tool": "stryker",
            "target_paths": list(target_paths),
            "test_paths": list(selectors or []),
            "test_runner": test_runner,
            "package_dir": package_dir,
            "max_mutants": int(max_mutants),
            "timeout_seconds": int(timeout_seconds),
            "per_mutant_timeout_seconds": int(per_mutant_timeout_seconds),
        }

    def build_command(
        self,
        selectors: list[str] | None = None,
        ignore_paths: list[str] | None = None,
        marker: str | None = None,
        flags: list[str] | None = None,
        test_level: str | None = None,
    ) -> list[str]:
        return list(MUTATION_WORKER_ARGV)

    def parse_output(
        self,
        *,
        exit_code: int,
        duration_seconds: float,
        stdout: str = "",
        stderr: str = "",
        junit_xml_bytes: bytes | None = None,
        mutation_json_bytes: bytes | None = None,
        timed_out: bool = False,
        killed: bool = False,
        cancelled: bool = False,
        worker_meta_bytes: bytes | None = None,
        artifact_refs: dict[str, Any] | None = None,
        extra_canaries: tuple = (),
    ) -> MutationExecutionOutput:
        return parse_mutation_output(
            adapter_id=self.manifest.adapter_id,
            adapter_version=self.manifest.adapter_version,
            tool_name="stryker",
            tool_version=STRYKER_VERSION,
            exit_code=exit_code,
            duration_seconds=duration_seconds,
            mutation_json_bytes=mutation_json_bytes,
            timed_out=timed_out,
            killed=killed,
            cancelled=cancelled,
            artifact_refs=artifact_refs,
            extra_canaries=extra_canaries,
        )
