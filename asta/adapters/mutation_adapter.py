"""Shared mutation-adapter contract (M5b steps 2 and 4).

Both mutation tools run through one fixed-argv worker
(``python -m asta.worker.mutation_worker --input
/workspace/outputs/mutation_input.json``) inside the Docker sandbox, on a
copy of the source.  The worker writes a normalized ``mutation.json``;
host-side parsing re-validates it through :class:`MutationResult`, so a
malformed or score-only artifact can never become a measured score.
Survivors are test-strength findings, not product-test failures: a
measured run's raw outcome is ``mutation_measured`` and the quality gate
(not the check verdict) enforces any configured threshold.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any

from asta.audit import SecretRedactor
from asta.mutation.models import MutationResult

MUTATION_WORKER_ARGV: list[str] = [
    "python",
    "-m",
    "asta.worker.mutation_worker",
    "--input",
    "/workspace/outputs/mutation_input.json",
]
MUTATION_INPUT_PATH = "/workspace/outputs/mutation_input.json"
MUTATION_OUTPUT_PATH = "/workspace/outputs/mutation.json"


@dataclass(frozen=True)
class MutationExecutionOutput:
    """Schema-validated raw evidence returned by a mutation adapter."""

    adapter_id: str
    adapter_version: str
    tool_name: str
    tool_version: str
    exit_code: int
    duration_seconds: float
    raw_outcome: str
    tests_total: int
    tests_executed: int
    passed_count: int
    failed_count: int
    error_count: int
    skipped_count: int
    junit_valid: bool
    failure_reason: str | None = None
    cases: list[dict[str, Any]] = field(default_factory=list)
    artifact_refs: dict[str, Any] = field(default_factory=dict)
    mutation: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def mutation_output_schema(adapter_id: str, tool_name: str) -> dict[str, Any]:
    return {
        "type": "object",
        "required": [
            "adapter_id", "adapter_version", "tool_name", "tool_version",
            "exit_code", "duration_seconds", "raw_outcome", "tests_total",
            "tests_executed", "passed_count", "failed_count", "error_count",
            "skipped_count", "junit_valid", "cases", "artifact_refs", "mutation",
        ],
        "properties": {
            "adapter_id": {"type": "string", "const": adapter_id},
            "adapter_version": {"type": "string"},
            "tool_name": {"type": "string", "const": tool_name},
            "tool_version": {"type": "string"},
            "exit_code": {"type": "integer"},
            "duration_seconds": {"type": "number", "minimum": 0},
            "raw_outcome": {"type": "string"},
            "tests_total": {"type": "integer", "minimum": 0},
            "tests_executed": {"type": "integer", "minimum": 0},
            "passed_count": {"type": "integer", "minimum": 0},
            "failed_count": {"type": "integer", "minimum": 0},
            "error_count": {"type": "integer", "minimum": 0},
            "skipped_count": {"type": "integer", "minimum": 0},
            "junit_valid": {"type": "boolean"},
            "failure_reason": {"type": ["string", "null"]},
            "cases": {"type": "array"},
            "artifact_refs": {"type": "object"},
            "mutation": {"type": ["object", "null"]},
        },
        "additionalProperties": False,
    }


def _redact_result(result: MutationResult, extra_canaries: tuple) -> MutationResult:
    """Redact secrets from mutant snippets/diffs before storage."""
    for mutant in result.mutants:
        for attr in ("original", "mutated", "diff", "reason"):
            value = getattr(mutant, attr)
            if value:
                redacted, _ = SecretRedactor.redact_text(
                    str(value), extra_canaries=extra_canaries
                )
                setattr(mutant, attr, redacted[:4000])
    if result.error:
        redacted, _ = SecretRedactor.redact_text(
            result.error, extra_canaries=extra_canaries
        )
        result.error = redacted[:2000]
    return result


def parse_mutation_output(
    *,
    adapter_id: str,
    adapter_version: str,
    tool_name: str,
    tool_version: str,
    exit_code: int,
    duration_seconds: float,
    mutation_json_bytes: bytes | None,
    timed_out: bool = False,
    killed: bool = False,
    cancelled: bool = False,
    artifact_refs: dict[str, Any] | None = None,
    extra_canaries: tuple = (),
) -> MutationExecutionOutput:
    """Normalize the worker's mutation.json into adapter evidence.

    Deterministic outcomes:
    - ``mutation_measured``: scored mutants exist (score recomputed here).
    - ``mutation_not_measured``: tool ran, no killed/survived mutants.
    - ``malformed_output``: missing/invalid artifact or fatal tool exit
      without a structured error result.  Never a fabricated score.
    """
    refs = dict(artifact_refs or {})
    duration = max(0.0, float(duration_seconds))

    def _base(raw_outcome: str, **kwargs: Any) -> MutationExecutionOutput:
        defaults: dict[str, Any] = {
            "adapter_id": adapter_id,
            "adapter_version": adapter_version,
            "tool_name": tool_name,
            "tool_version": tool_version,
            "exit_code": exit_code,
            "duration_seconds": duration,
            "raw_outcome": raw_outcome,
            "tests_total": 0,
            "tests_executed": 0,
            "passed_count": 0,
            "failed_count": 0,
            "error_count": 0,
            "skipped_count": 0,
            "junit_valid": False,
            "failure_reason": None,
            "cases": [],
            "artifact_refs": refs,
            "mutation": None,
        }
        defaults.update(kwargs)
        return MutationExecutionOutput(**defaults)

    if cancelled or timed_out or killed:
        outcome = (
            "cancelled" if cancelled else "timed_out" if timed_out
            else "resource_killed"
        )
        # A partial mutation.json from a timed-out run is not trusted as a
        # score: the cap was hit, so the mutant set is incomplete.
        return _base(
            outcome,
            failure_reason=(
                f"{tool_name} mutation run {outcome.replace('_', ' ')}; "
                "mutation score not measured"
            ),
        )
    if mutation_json_bytes is None:
        return _base(
            "malformed_output",
            error_count=1,
            failure_reason=(
                f"Required mutation report is missing (exit_code={exit_code}); "
                "mutation score not measured"
            ),
        )
    try:
        payload = json.loads(mutation_json_bytes.decode("utf-8"))
        result = MutationResult.model_validate(payload)
    except Exception as exc:
        return _base(
            "malformed_output",
            error_count=1,
            failure_reason=(
                f"Mutation report could not be parsed: {exc}; "
                "mutation score not measured"
            ),
        )
    if result.tool != tool_name:
        return _base(
            "malformed_output",
            error_count=1,
            failure_reason=(
                f"Mutation report tool {result.tool!r} does not match "
                f"approved tool {tool_name!r}; mutation score not measured"
            ),
        )
    result = _redact_result(result, extra_canaries)
    counts = result.counts
    if result.error and not result.measured:
        return _base(
            "error",
            error_count=1,
            tests_total=counts["total"],
            failure_reason=result.error,
            mutation=result.model_dump(),
        )
    if exit_code != 0 and not result.measured:
        return _base(
            "error",
            error_count=1,
            tests_total=counts["total"],
            failure_reason=(
                f"{tool_name} failed to run cleanly (exit_code={exit_code}); "
                "mutation score not measured"
            ),
            mutation=result.model_dump(),
        )
    if result.measured:
        assert result.mutation_score is not None
        return _base(
            "mutation_measured",
            tests_total=counts["total"],
            tests_executed=counts["killed"] + counts["survived"],
            passed_count=counts["killed"],
            failed_count=0,
            skipped_count=counts["timeout"] + counts["no_coverage"],
            error_count=counts["error"],
            failure_reason=None,
            cases=[m.model_dump() for m in result.survivors],
            mutation=result.model_dump(),
        )
    return _base(
        "mutation_not_measured",
        tests_total=counts["total"],
        tests_executed=0,
        skipped_count=counts["timeout"] + counts["no_coverage"],
        error_count=counts["error"],
        failure_reason=(
            f"{tool_name} produced no killed/survived mutants "
            f"(timeout={counts['timeout']}, no_coverage={counts['no_coverage']}, "
            f"error={counts['error']}); mutation score not measured"
        ),
        mutation=result.model_dump(),
    )
