"""Deterministic AI-free evaluator for ASTA M1b (ASTA-080, ASTA-081).

This module must never import or invoke any AI/LLM provider or gateway.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from asta.adapters.pytest_adapter import PytestExecutionOutput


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
    scope_limitation_note: str = (
        "Result applies strictly to the tested scope and executed checks; "
        "it does not certify overall system correctness or security."
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "overall_verdict": self.overall_verdict.value,
            "quality_disposition": self.quality_disposition.value,
            "status_counts": dict(self.status_counts),
            "checks": [c.to_dict() for c in self.checks],
            "tested_scope": list(self.tested_scope),
            "unmeasured": dict(self.unmeasured),
            "scope_limitation_note": self.scope_limitation_note,
        }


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
            return AttemptEvaluation(
                status=AttemptStatus.ERROR,
                expectation_source=norm_source,
                reason=failure_reason or f"Adapter returned {raw_outcome}",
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
            disposition = QualityDisposition.ACCEPTED
        else:
            disposition = QualityDisposition.NEEDS_REVIEW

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

        return RunEvaluation(
            overall_verdict=verdict,
            quality_disposition=disposition,
            status_counts=counts,
            checks=list(checks),
            tested_scope=list(tested_scope),
            unmeasured=safe_unmeasured,
        )
