"""mutmut adapter (M5b step 2): Python mutation testing in the sandbox.

mutmut runs only inside the Docker worker, on a copy of the source (see
``asta.worker.mutation_worker``); the pinned version lives in the worker
image, never as a host install requirement.  This module owns the
manifest, the fixed worker argv, and the pure parsers that normalize
mutmut's ``.meta`` files / ``results`` text / ``show`` diffs into
:class:`MutantRecord` rows with statuses killed / survived / timeout /
no_coverage / error.
"""

from __future__ import annotations

import re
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
from asta.mutation.models import MUTMUT_VERSION, MutantRecord

# mutmut exit-code -> ASTA status.  Source: mutmut 3.10.0 stats.py
# status_by_exit_code.  Anything unrecognized is an error, never scored.
# "caught by type check" (37) is deliberately NOT counted as killed: the
# ASTA score is killed/(killed+survived) by tests, so it lands in error
# with the reason recorded.
EXIT_CODE_STATUS: dict[int, tuple[str, str]] = {
    0: ("survived", ""),
    1: ("killed", ""),
    3: ("killed", ""),
    5: ("no_coverage", "no tests cover this mutant"),
    33: ("no_coverage", "no tests cover this mutant"),
    36: ("timeout", "mutant timed out"),
    -24: ("timeout", "mutant timed out (CPU limit)"),
    24: ("timeout", "mutant timed out (CPU limit)"),
    152: ("timeout", "mutant timed out (CPU limit)"),
    255: ("timeout", "mutant timed out"),
    34: ("error", "mutant skipped by mutmut"),
    35: ("error", "suspicious mutmut result"),
    37: ("error", "caught by type check (not counted as killed by tests)"),
    -11: ("error", "segfault while running mutant"),
    -9: ("error", "mutant worker killed"),
    2: ("error", "mutmut run interrupted"),
}

_RESULTS_LINE_RE = re.compile(
    r"^\s*(?P<name>\S+__mutmut_\d+)\s*:\s*(?P<status>[a-z_ ]+)\s*$",
    re.IGNORECASE,
)
_STATUS_WORDS = {
    "killed": "killed",
    "survived": "survived",
    "timeout": "timeout",
    "no tests": "no_coverage",
    "no_coverage": "no_coverage",
    "suspicious": "error",
    "skipped": "error",
    "caught by type check": "error",
    "segfault": "error",
    "not checked": "error",
}


def status_for_exit_code(exit_code: int | None) -> tuple[str, str]:
    if exit_code is None:
        return "error", "mutant was not checked"
    return EXIT_CODE_STATUS.get(
        int(exit_code), ("error", f"unknown mutmut exit code {exit_code}")
    )


def parse_diff(diff: str) -> tuple[str, str]:
    """Extract (original, mutated) snippet lines from a unified diff."""
    original: list[str] = []
    mutated: list[str] = []
    for line in str(diff or "").splitlines():
        if line.startswith(("---", "+++", "@@")):
            continue
        if line.startswith("-"):
            original.append(line[1:].strip())
        elif line.startswith("+"):
            mutated.append(line[1:].strip())
    return "\n".join(original)[:500], "\n".join(mutated)[:500]


def operator_from_diff(original: str, mutated: str) -> str:
    """Best-effort deterministic operator label from the changed tokens."""
    pairs = [
        ("+", "-", "arithmetic"), ("*", "/", "arithmetic"),
        ("==", "!=", "comparison"), ("<", ">", "comparison"),
        ("<=", ">=", "comparison"), (" and ", " or ", "boolean"),
        ("True", "False", "constant"), ("1", "0", "constant"),
    ]
    for left, right, label in pairs:
        if (left in original and right in mutated) or (
            right in original and left in mutated
        ):
            return label
    if original and not mutated:
        return "statement_removal"
    return "mutmut"


def parse_meta_file(
    meta: dict[str, Any],
    *,
    file: str,
    diffs: dict[str, str] | None = None,
) -> list[MutantRecord]:
    """Normalize one mutmut ``.meta`` payload into mutant records."""
    if not isinstance(meta, dict):
        raise ValueError("mutmut .meta payload must be an object")
    exit_codes = meta.get("exit_code_by_key")
    if not isinstance(exit_codes, dict):
        raise ValueError("mutmut .meta payload missing exit_code_by_key")
    spans = meta.get("source_span_by_key") or {}
    durations = meta.get("durations_by_key") or {}
    type_errors = meta.get("type_check_error_by_key") or {}
    records: list[MutantRecord] = []
    for name in sorted(exit_codes):
        status, reason = status_for_exit_code(exit_codes.get(name))
        span = spans.get(name) or []
        line = int(span[0]) if len(span) > 0 and isinstance(span[0], int) else 0
        column = int(span[1]) if len(span) > 1 and isinstance(span[1], int) else 0
        end_line = int(span[2]) if len(span) > 2 and isinstance(span[2], int) else line
        diff = (diffs or {}).get(name, "")
        original, mutated = parse_diff(diff)
        if type_errors.get(name) and status == "error":
            reason = f"{reason}: {type_errors[name]}" if reason else str(
                type_errors[name]
            )
        duration = durations.get(name)
        records.append(MutantRecord(
            id=str(name),
            tool="mutmut",
            file=file,
            line=line,
            column=column,
            end_line=end_line,
            operator=operator_from_diff(original, mutated),
            original=original,
            mutated=mutated,
            diff=diff[:4000],
            status=status,  # type: ignore[arg-type]
            killing_test_node=None,  # mutmut does not record the killing test
            duration_seconds=(
                float(duration)
                if isinstance(duration, (int, float))
                and not isinstance(duration, bool)
                else None
            ),
            reason=reason,
        ))
    return records


def parse_results_text(text: str) -> dict[str, str]:
    """Parse ``mutmut results --all true`` lines into name -> ASTA status."""
    out: dict[str, str] = {}
    for line in str(text or "").splitlines():
        match = _RESULTS_LINE_RE.match(line)
        if not match:
            continue
        word = match.group("status").strip().lower()
        out[match.group("name")] = _STATUS_WORDS.get(word, "error")
    return out


def select_mutants(names: list[str], max_mutants: int) -> tuple[list[str], bool]:
    """Deterministic cap selection: sorted names, first ``max_mutants``."""
    ordered = sorted(dict.fromkeys(names))
    if len(ordered) <= max_mutants:
        return ordered, False
    return ordered[:max_mutants], True


MUTMUT_ADAPTER_MANIFEST = validate_manifest(
    {
        "adapter_id": "mutmut_adapter",
        "contract_version": "1.0.0",
        "adapter_version": "1.0.0",
        "capabilities": ("mutmut_mutation",),
        "taxonomy_tags": (
            ("test_levels", ("unit", "integration")),
            ("domains", ("backend",)),
            ("techniques", ("mutation",)),
            ("validation_intents", ("test_strength",)),
        ),
        "applicability_signals": (
            {
                "name": "python_manifest",
                "category": "manifest",
                "required": True,
                "description": "Python project manifest",
            },
            {
                "name": "pytest_config",
                "category": "tool",
                "required": True,
                "description": "pytest configuration",
            },
            {
                "name": "test_files",
                "category": "test_file",
                "required": True,
                "description": "Python test files detected",
            },
        ),
        "support_state": "supported",
        "risk_class": "Safe",
        "prerequisites": (f"mutmut=={MUTMUT_VERSION} (sandbox image)",),
        "tool_name": "mutmut",
        "tool_version": MUTMUT_VERSION,
        "license": "MIT",
        "supported_os": ("linux",),
        "supported_runtime": "python>=3.12",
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
                "tool": {"type": "string", "const": "mutmut"},
                "target_paths": {"type": "array", "items": {"type": "string"}},
                "test_paths": {"type": "array", "items": {"type": "string"}},
                "max_mutants": {"type": "integer", "minimum": 1},
                "timeout_seconds": {"type": "integer", "minimum": 10},
                "per_mutant_timeout_seconds": {"type": "integer", "minimum": 1},
            },
            "additionalProperties": True,
        },
        "output_schema": mutation_output_schema("mutmut_adapter", "mutmut"),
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
            "No Python project manifest found",
            "No pytest configuration found",
            "No test files found",
        ),
    }
)


class MutmutAdapter(BaseAdapter):
    """Python mutation testing via pinned mutmut in the Docker worker."""

    def __init__(self, manifest: AdapterManifest = MUTMUT_ADAPTER_MANIFEST) -> None:
        self._manifest = manifest

    @property
    def manifest(self) -> AdapterManifest:
        return self._manifest

    @staticmethod
    def output_path() -> str:
        return MUTATION_OUTPUT_PATH

    def is_applicable(self, signals: dict[str, Any]) -> bool:
        return bool(
            signals.get("python_manifest")
            and signals.get("pytest_config")
            and signals.get("test_files")
        )

    def detect(self, project_path: Path) -> bool:
        return project_path.is_dir() and has_pruned_file(
            project_path, ("test_*.py", "*_test.py")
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
    ) -> dict[str, Any]:
        if not target_paths:
            raise ManifestValidationError(
                "mutmut adapter requires at least one mutation target path"
            )
        return {
            "tool": "mutmut",
            "target_paths": list(target_paths),
            "test_paths": list(selectors or []),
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
            tool_name="mutmut",
            tool_version=MUTMUT_VERSION,
            exit_code=exit_code,
            duration_seconds=duration_seconds,
            mutation_json_bytes=mutation_json_bytes,
            timed_out=timed_out,
            killed=killed,
            cancelled=cancelled,
            artifact_refs=artifact_refs,
            extra_canaries=extra_canaries,
        )
