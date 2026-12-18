#!/usr/bin/env python3
"""
ASTA M1 Deterministic Planner

Creates testing plans from project evidence, capability registry, scope, and limits.
Deterministic: identical inputs produce identical plans.
No AI dependency. All decisions traceable to evidence.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from asta.ai.generator import DraftFileEntry, load_and_verify_draft_dir

# Import from other modules
from asta.capability import (
    ApplicabilityEvaluator,
    ApplicabilityResult,
    Capability,
    CapabilityRegistry,
)
from asta.models import Project, ProjectScope, validate_user_label
from asta.planner_selectors import (
    js_coverage_supported as _js_coverage_supported_fn,
)
from asta.planner_selectors import (
    resolve_js_selectors as _resolve_js_selectors_fn,
)
from asta.planner_selectors import (
    resolve_pytest_selectors as _resolve_pytest_selectors_fn,
)
from asta.planner_selectors import (
    resolve_subproject_dir as _resolve_subproject_dir_fn,
)
from asta.planner_selectors import (
    selectors_use_marker as _selectors_use_marker_fn,
)
from asta.planner_specs import bind_execution_specs as _bind_execution_specs_fn
from asta.taxonomy import TAXONOMY_REGISTRY, CanonicalCheckID, TaxonomyRegistry, TestLevel

# ==============================================================================
# Plan Data Structures
# ==============================================================================


class CheckState(StrEnum):
    """State of a check in the plan."""

    INCLUDED = "included"
    EXCLUDED = "excluded"
    BLOCKED = "blocked"
    UNSUPPORTED = "unsupported"
    NOT_APPLICABLE = "not_applicable"
    PENDING_RECOMMENDATION = "pending_recommendation"
    AWAITING_AUTHORIZATION = "awaiting_authorization"


@dataclass
class PlanCheck:
    """A check in the testing plan."""

    key: str  # Canonical check ID string
    title: str  # Human-readable title
    description: str  # What this check does
    capability_id: str  # e.g., "pytest_unit"
    test_type: str  # e.g., "unit", "api"
    domain: str | None = None  # e.g., "backend"
    protocol: str | None = None  # e.g., "https"
    technique: str | None = None  # e.g., "api_test"
    validation_intent: str | None = None  # e.g., "contract_compliance"
    state: str = "not_applicable"  # CheckState value as string
    reason: str = ""  # Why this state
    prerequisites: list[str] = field(default_factory=list)
    risk_level: str = "low"  # low, medium, high, critical
    target: str | None = None  # Target system/URL
    limits: dict[str, Any] = field(default_factory=dict)
    evidence: list[str] = field(default_factory=list)
    adapter_id: str = ""  # e.g., "pytest_adapter"
    tool_versions: dict[str, str] = field(default_factory=dict)
    execution_spec: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "key": self.key,
            "title": self.title,
            "description": self.description,
            "capability_id": self.capability_id,
            "test_type": self.test_type,
            "domain": self.domain,
            "protocol": self.protocol,
            "technique": self.technique,
            "validation_intent": self.validation_intent,
            "state": self.state,
            "reason": self.reason,
            "prerequisites": self.prerequisites,
            "risk_level": self.risk_level,
            "target": self.target,
            "limits": self.limits,
            "evidence": self.evidence,
            "adapter_id": self.adapter_id,
            "tool_versions": self.tool_versions,
            "execution_spec": self.execution_spec,
        }

    @classmethod
    def from_dict(cls, data: dict) -> PlanCheck:
        return cls(**data)


@dataclass
class PlanProvenance:
    """Provenance information for the plan."""

    generated_at: str
    generated_by: str = "asta-planner"
    scope_types: list[str] = field(default_factory=list)
    plan_revision: int = 1
    content_hash: str = ""
    ai_off: bool = True
    evidence_sources: list[str] = field(
        default_factory=list
    )  # e.g., ["inspection", "capability_registry"]
    policy_version: str = "1.0"
    changed_since_ref: str | None = None
    changed_since_resolved: str | None = None
    changed_files: list[str] = field(default_factory=list)
    uncertain_files: list[str] = field(default_factory=list)
    scoping_mode: str = "full"
    quality_gates: dict | None = None
    config_digest: str | None = None
    # M2d: AI draft integration
    draft_dir: str | None = None
    draft_bundle_sha256: str | None = None
    ai_advisory_used: bool = False

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> PlanProvenance:
        return cls(**data)


def compute_plan_content_hash(checks: list[PlanCheck], provenance: Any) -> str:
    """Compute deterministic content hash of plan including bound execution details."""
    rev = (
        provenance.plan_revision
        if hasattr(provenance, "plan_revision")
        else provenance.get("plan_revision", 1)
    )
    scopes = (
        provenance.scope_types
        if hasattr(provenance, "scope_types")
        else provenance.get("scope_types", [])
    )
    policy_ver = (
        provenance.policy_version
        if hasattr(provenance, "policy_version")
        else provenance.get("policy_version", "1.0")
    )
    def _prov(key: str, default: Any = None) -> Any:
        return provenance.get(key, default) if isinstance(provenance, dict) else getattr(provenance, key, default)

    payload = {
        "plan_revision": rev,
        "scope_types": list(scopes),
        "policy_version": policy_ver,
        "changed_since_ref": _prov("changed_since_ref"),
        "changed_since_resolved": _prov("changed_since_resolved"),
        "changed_files": sorted(_prov("changed_files", []) or []),
        "uncertain_files": sorted(_prov("uncertain_files", []) or []),
        "scoping_mode": _prov("scoping_mode", "full"),
        "quality_gates": _prov("quality_gates"),
        **({"config_digest": _prov("config_digest")} if _prov("config_digest") is not None else {}),
        **({"ai_off": _prov("ai_off", True)} if _prov("ai_off", True) is False else {}),
        **({"draft_dir": _prov("draft_dir")} if _prov("draft_dir") is not None else {}),
        **({"draft_bundle_sha256": _prov("draft_bundle_sha256")} if _prov("draft_bundle_sha256") is not None else {}),
        "checks": [
            {
                "key": c.key,
                "capability_id": c.capability_id,
                "title": c.title,
                "state": c.state,
                "risk_level": c.risk_level,
                "target": c.target,
                "adapter_id": c.adapter_id,
                "limits": c.limits,
                "tool_versions": c.tool_versions,
                "execution_spec": c.execution_spec,
            }
            for c in sorted(checks, key=lambda c: (c.key, c.capability_id))
        ],
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


@dataclass
class Plan:
    """Versioned testing plan with provenance."""

    project_name: str
    plan_revision: int
    content_hash: str
    generated_at: str
    scope_types: list[str]
    risk_approval: str
    checks: list[PlanCheck]
    provenance: dict
    ai_off: bool = True
    plan_name: str | None = None

    def recompute_content_hash(self) -> str:
        """Recompute and synchronize content_hash on the plan and provenance."""
        new_hash = compute_plan_content_hash(self.checks, self.provenance)
        self.content_hash = new_hash
        if hasattr(self.provenance, "content_hash"):
            self.provenance.content_hash = new_hash
        elif isinstance(self.provenance, dict):
            self.provenance["content_hash"] = new_hash
        return new_hash

    def to_dict(self) -> dict:
        prov = self.provenance.to_dict() if hasattr(self.provenance, "to_dict") else self.provenance
        return {
            "project_name": self.project_name,
            "plan_revision": self.plan_revision,
            "content_hash": self.content_hash,
            "generated_at": self.generated_at,
            "scope_types": self.scope_types,
            "risk_approval": self.risk_approval,
            "checks": [c.to_dict() for c in self.checks],
            "provenance": prov,
            "ai_off": self.ai_off,
            "plan_name": self.plan_name,
        }

    @classmethod
    def from_dict(cls, data: dict) -> Plan:
        provenance_data = data.get("provenance", {})
        provenance = (
            provenance_data
            if isinstance(provenance_data, PlanProvenance)
            else PlanProvenance.from_dict(provenance_data)
        )
        return cls(
            project_name=data["project_name"],
            plan_revision=data["plan_revision"],
            content_hash=data["content_hash"],
            generated_at=data["generated_at"],
            scope_types=list(data.get("scope_types", [])),
            risk_approval=data.get("risk_approval", "high"),
            checks=[
                check if isinstance(check, PlanCheck) else PlanCheck.from_dict(check)
                for check in data.get("checks", [])
            ],
            provenance=provenance,
            ai_off=data.get("ai_off", True),
            plan_name=data.get("plan_name"),
        )

    def save(self, workspace_path: Path, project_id: str) -> None:
        """Persist the plan outside the target source tree."""
        runs_dir = workspace_path / ".asta" / "projects" / project_id / "runs"
        runs_dir.mkdir(parents=True, exist_ok=True)
        plan_file = runs_dir / f"plan_{self.plan_revision}.json"
        plan_file.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")

    def get_included_checks(self) -> list[PlanCheck]:
        return [c for c in self.checks if c.state == "included"]

    def get_excluded_checks(self) -> list[PlanCheck]:
        return [c for c in self.checks if c.state == "excluded"]

    def get_blocked_checks(self) -> list[PlanCheck]:
        return [c for c in self.checks if c.state == "blocked"]

    def get_unsupported_checks(self) -> list[PlanCheck]:
        return [c for c in self.checks if c.state == "unsupported"]

    def get_not_applicable_checks(self) -> list[PlanCheck]:
        return [c for c in self.checks if c.state == "not_applicable"]

    def get_pending_recommendation_checks(self) -> list[PlanCheck]:
        return [c for c in self.checks if c.state == "pending_recommendation"]

    def get_awaiting_authorization_checks(self) -> list[PlanCheck]:
        return [c for c in self.checks if c.state == "awaiting_authorization"]


# ==============================================================================
# Planner
# ==============================================================================


class DeterministicPlanner:
    """
    Deterministic planner that creates testing plans from evidence.
    Identical inputs always produce identical plans.
    """

    def __init__(
        self, capability_registry: CapabilityRegistry, taxonomy_registry: TaxonomyRegistry = None
    ):
        self.capability_registry = capability_registry
        self.taxonomy_registry = taxonomy_registry or TAXONOMY_REGISTRY
        self.evaluator = ApplicabilityEvaluator(capability_registry)

    def create_plan(
        self,
        project: Project,
        inspection_facts: list[dict],
        project_scope: ProjectScope,
        authorization_manifest: dict,
        plan_revision: int = 1,
        previous_plan_hash: str = None,
        changed_mapping: Any = None,
        changed_result: Any = None,
        full_suite: bool = False,
        plan_name: str | None = None,
    ) -> Plan:
        """
        Create a deterministic testing plan.

        Args:
            project: Project object with profile, scope, config
            inspection_facts: List of inspection facts from static analysis
            project_scope: User-selected scope from ProjectScope
            authorization_manifest: Authorization manifest with allowed targets/risks
            plan_revision: Plan revision number
            previous_plan_hash: Hash of previous plan (for change detection)

        Returns:
            Plan object with all checks classified
        """
        # Evaluate all capabilities
        applicability_results = self.evaluator.evaluate_all_capabilities(
            inspection_facts=inspection_facts,
            project_scope=project_scope.to_dict(),
            authorization_manifest=authorization_manifest,
        )

        # Create plan checks from applicability results
        checks = self._create_plan_checks(applicability_results, project_scope)

        # Handle AI draft integration (M2d)
        draft_binding = None
        draft_by_cap: dict[str, list[DraftFileEntry]] = {}
        include_drafts = authorization_manifest.get("include_drafts")
        if include_drafts:
            draft_dir_path = Path(str(include_drafts)).resolve()
            manifest = load_and_verify_draft_dir(draft_dir_path)
            # Map draft file entries by (stack, test_type) -> capability IDs
            for entry in manifest.files:
                cap_id = self._map_draft_entry_to_capability(entry)
                if cap_id:
                    draft_by_cap.setdefault(cap_id, []).append(entry)
            draft_binding = {
                "draft_dir": str(draft_dir_path),
                "draft_file_hashes": dict(manifest.all_file_hashes),
                "draft_bundle_sha256": manifest.bundle_sha256,
                "files": [f.model_dump() for f in manifest.files],
            }
            # Store draft_binding in authorization_manifest for planner_specs
            authorization_manifest["draft_binding"] = draft_binding

        # Apply user scope filtering
        checks = self._apply_scope_filter(checks, project_scope)

        # Promote checks from not_applicable/unsupported (missing tests or config) to included
        # if draft_binding supplies validated files and scope did not exclude them
        if draft_binding:
            for check in checks:
                if check.state in ("not_applicable", "unsupported") and check.capability_id in draft_by_cap:
                    reason_l = check.reason.lower()
                    if check.state == "unsupported" and (
                        "no java" in reason_l or "no .net" in reason_l or "no go" in reason_l
                    ):
                        continue
                    check.state = "included"
                    check.reason = "Included via verified human-reviewed draft bundle"

        # Resolve non-overlapping pytest selectors and bind execution details
        checks = self._bind_execution_specs(
            project,
            checks,
            authorization_manifest,
            changed_mapping=changed_mapping,
            changed_result=changed_result,
            full_suite=full_suite,
        )

        cfg_digest = authorization_manifest.get("config_digest")
        if cfg_digest is None:
            try:
                from asta.configuration import load_project_configuration

                cfg_data = load_project_configuration(Path(project.source_path))
                if cfg_data:
                    cfg_digest = hashlib.sha256(
                        json.dumps(cfg_data, sort_keys=True, separators=(",", ":")).encode("utf-8")
                    ).hexdigest()
            except Exception:
                cfg_digest = None

        # Determine if drafts are bound
        ai_advisory_used = bool(authorization_manifest.get("ai_advisory_used", False))
        ai_off = draft_binding is None  # ai_off = False when drafts are bound

        # Generate provenance
        provenance = self._generate_provenance(
            project_name=project.name,
            plan_revision=plan_revision,
            scope_types=project_scope.types,
            risk_approval=project_scope.risk_approval,
            inspection_facts=inspection_facts,
            previous_plan_hash=previous_plan_hash,
            changed_mapping=changed_mapping,
            changed_result=changed_result,
            full_suite=full_suite,
            quality_gates=(
                dict(authorization_manifest.get("quality_gates") or {})
                or None
            ),
            config_digest=cfg_digest,
            draft_dir=draft_binding.get("draft_dir") if draft_binding else None,
            draft_bundle_sha256=draft_binding.get("draft_bundle_sha256") if draft_binding else None,
            ai_advisory_used=ai_advisory_used,
        )

        # Compute content hash
        content_hash = self._compute_content_hash(checks, provenance)

        # Create plan
        gen_at = (
            provenance.generated_at
            if hasattr(provenance, "generated_at")
            else provenance["generated_at"]
        )
        normalized_plan_name = validate_user_label(
            plan_name, kind="Plan name", disallow_digits_only=True
        )
        provenance.content_hash = content_hash
        plan = Plan(
            project_name=project.name,
            plan_revision=plan_revision,
            content_hash=content_hash,
            generated_at=gen_at,
            scope_types=project_scope.types,
            risk_approval=project_scope.risk_approval,
            checks=checks,
            provenance=provenance,
            ai_off=ai_off,
            plan_name=normalized_plan_name,
        )

        return plan

    def _create_plan_checks(
        self, applicability_results: list[ApplicabilityResult], project_scope: ProjectScope
    ) -> list[PlanCheck]:
        """Create PlanCheck objects from applicability results."""
        checks = []

        for result in applicability_results:
            capability = self.capability_registry.get(result.capability_id)
            if not capability:
                continue

            # Map applicability state to check state
            state = self._map_applicability_state(result.state)

            # Determine reason
            reason = result.reason
            if result.state == "Applicable":
                reason = "Applicable based on project evidence and scope"
            elif result.state == "Not applicable":
                reason = f"Not applicable: {result.reason}"
            elif result.state == "Unsupported":
                reason = f"Unsupported: {result.reason}"
            elif result.state == "Blocked":
                reason = f"Blocked: {result.reason}"
            elif result.state == "Awaiting authorization":
                reason = f"Awaiting authorization: {result.reason}"

            # Build canonical check ID
            canonical = self._build_canonical_check_id(capability)
            check_key = (
                str(canonical)
                if capability.capability_id
                in {"pytest_unit", "pytest_integration", "schemathesis_api", "httpx_api_assert"}
                else f"Check(test_level={canonical.test_level.value}, capability={capability.capability_id})"
            )

            check = PlanCheck(
                key=check_key,
                title=capability.name,
                description=capability.description,
                capability_id=capability.capability_id,
                test_type=capability.test_types[0] if capability.test_types else "unknown",
                domain=canonical.domain.value if canonical.domain else None,
                protocol=canonical.protocol.value if canonical.protocol else None,
                technique=canonical.technique.value if canonical.technique else None,
                validation_intent=(
                    canonical.validation_intent.value if canonical.validation_intent else None
                ),
                state=state,
                reason=reason,
                prerequisites=result.prerequisites,
                risk_level=capability.risk_level,
                target=self._get_target(capability),
                limits=capability.limits,
                evidence=result.evidence,
                adapter_id=capability.adapter_id,
                tool_versions=capability.tool_versions,
            )

            checks.append(check)

        return checks

    def _map_applicability_state(self, state: str) -> str:
        """Map applicability state to check state."""
        mapping = {
            "Applicable": "included",
            "Not applicable": "not_applicable",
            "Unsupported": "unsupported",
            "Blocked": "blocked",
            "Awaiting authorization": "awaiting_authorization",
        }
        return mapping.get(state, "not_applicable")

    def _build_canonical_check_id(self, capability: Capability) -> CanonicalCheckID:
        """Build canonical check ID from capability."""
        # Use first test type as primary
        test_level = (
            TestLevel(capability.test_types[0]) if capability.test_types else TestLevel.UNIT
        )

        return CanonicalCheckID(test_level=test_level, taxonomy_version="1.0.0")

    def _get_target(self, capability: Capability) -> str | None:
        """Get target for capability."""
        if capability.capability_id in ["schemathesis_api", "httpx_api_assert"]:
            return "authorized_api_target"  # Will be resolved at execution
        return "local"

    def _map_draft_entry_to_capability(self, entry: DraftFileEntry) -> str | None:
        """Map a draft file entry to its capability ID based on stack and test_type."""
        stack = entry.stack.lower()
        test_type = entry.test_type.lower()
        if test_type in {
            "pytest_unit",
            "pytest_integration",
            "pytest_regression",
            "pytest_system",
            "jest_unit",
            "jest_integration",
            "playwright_ui",
            "playwright_accessibility",
        }:
            return test_type
        if stack == "python":
            if test_type == "unit":
                return "pytest_unit"
            elif test_type == "integration":
                return "pytest_integration"
            elif test_type == "regression":
                return "pytest_regression"
            elif test_type == "system":
                return "pytest_system"
        elif stack in ("javascript", "typescript"):
            if test_type == "unit":
                return "jest_unit"
            elif test_type == "integration":
                return "jest_integration"
        elif stack == "playwright":
            if test_type == "ui":
                return "playwright_ui"
            elif test_type == "accessibility":
                return "playwright_accessibility"
        return None

    def _apply_scope_filter(
        self, checks: list[PlanCheck], project_scope: ProjectScope
    ) -> list[PlanCheck]:
        """Filter checks to only those within user-approved scope."""
        filtered = []
        for check in checks:
            # Check if check's test_type is in user scope
            if check.test_type in project_scope.types:
                # Within scope - keep current state
                filtered.append(check)
            else:
                # Outside user scope - mark as excluded
                check.state = "excluded"
                check.reason = (
                    f"Outside user-approved scope (types: {', '.join(project_scope.types)})"
                )
                filtered.append(check)
        return filtered

    def _generate_provenance(
        self,
        project_name: str,
        plan_revision: int,
        scope_types: list[str],
        risk_approval: str,
        inspection_facts: list[dict],
        previous_plan_hash: str = None,
        changed_mapping: Any = None,
        changed_result: Any = None,
        full_suite: bool = False,
        quality_gates: dict | None = None,
        config_digest: str | None = None,
        draft_dir: str | None = None,
        draft_bundle_sha256: str | None = None,
        ai_advisory_used: bool = False,
    ) -> PlanProvenance:
        """Generate provenance information."""
        evidence_sources = ["inspection", "capability_registry"]
        scoping_mode = "full"
        changed_ref = None
        changed_resolved = None
        changed_files: list[str] = []
        uncertain_files: list[str] = []
        if changed_result is not None:
            evidence_sources.append("git_diff")
            changed_ref = changed_result.base_ref
            changed_resolved = changed_result.resolved_ref
            changed_files = list(changed_result.changed_files)
            if changed_mapping is not None:
                uncertain_files = list(changed_mapping.uncertain_files)
            if full_suite:
                scoping_mode = "full_suite"
            elif uncertain_files:
                scoping_mode = "uncertain_fallback"
            else:
                scoping_mode = "impacted"
        elif full_suite:
            scoping_mode = "full_suite"
        if draft_dir:
            evidence_sources.append("draft_manifest")
        return PlanProvenance(
            generated_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            generated_by="asta-planner",
            scope_types=scope_types,
            plan_revision=plan_revision,
            evidence_sources=evidence_sources,
            policy_version="1.0",
            ai_off=draft_dir is None,  # ai_off = False when drafts are bound
            changed_since_ref=changed_ref,
            changed_since_resolved=changed_resolved,
            changed_files=changed_files,
            uncertain_files=uncertain_files,
            scoping_mode=scoping_mode,
            quality_gates=dict(quality_gates) if quality_gates else None,
            config_digest=config_digest,
            draft_dir=draft_dir,
            draft_bundle_sha256=draft_bundle_sha256,
            ai_advisory_used=ai_advisory_used,
        )

    def _bind_execution_specs(
        self,
        project: Project,
        checks: list[PlanCheck],
        authorization_manifest: dict[str, Any] | None = None,
        changed_mapping: Any = None,
        changed_result: Any = None,
        full_suite: bool = False,
    ) -> list[PlanCheck]:
        """Bind deterministic execution inputs to approved checks across all M2a adapters."""
        return _bind_execution_specs_fn(
            project=project,
            checks=checks,
            authorization_manifest=authorization_manifest,
            changed_mapping=changed_mapping,
            changed_result=changed_result,
            full_suite=full_suite,
        )

    @staticmethod
    def _resolve_subproject_dir(source_path: Path, filenames: tuple[str, ...]) -> str:
        """Return safe relative subproject directory containing the first matching manifest."""
        return _resolve_subproject_dir_fn(source_path, filenames)

    @staticmethod
    def _selectors_use_marker(source_path: Path, selectors: list[str], marker: str) -> bool:
        """Return True when selected test files actually reference `@pytest.mark.<marker>`."""
        return _selectors_use_marker_fn(source_path, selectors, marker)

    @staticmethod
    def _resolve_js_selectors(
        source_path: Path, *, integration: bool = False
    ) -> tuple[str, str, list[str], list[str]]:
        """Resolve workdir, runner (vitest/jest), and non-overlapping JS/TS test selectors."""
        return _resolve_js_selectors_fn(source_path, integration=integration)

    @staticmethod
    def _js_coverage_supported(source_path: Path, pkg_rel: str) -> bool:
        """True when the target project declares a Vitest coverage provider."""
        return _js_coverage_supported_fn(source_path, pkg_rel)

    @staticmethod
    def _resolve_pytest_selectors(
        source_path: Path,
        included_caps: set[str],
    ) -> dict[str, dict[str, Any]]:
        """Compute non-overlapping test selectors for unit and integration pytest checks."""
        return _resolve_pytest_selectors_fn(source_path, included_caps)

    def _compute_content_hash(self, checks: list[PlanCheck], provenance: Any) -> str:
        """Compute deterministic content hash of plan including bound execution details."""
        return compute_plan_content_hash(checks, provenance)


# ==============================================================================
# Plan Change Detection
# ==============================================================================


class PlanChangeDetector:
    """Detects changes between plan revisions."""

    @staticmethod
    def compare_plans(old_plan: Any, new_plan: Any) -> dict[str, Any]:
        """Compare two plans and return change summary."""

        def _get_checks(p):
            checks = p.checks if hasattr(p, "checks") else p["checks"]
            res = {}
            for c in checks:
                k = c.key if hasattr(c, "key") else c["key"]
                res[k] = c
            return res

        def _get_val(obj, key, default=None):
            if isinstance(obj, dict):
                return obj.get(key, default)
            return getattr(obj, key, default)

        old_checks = _get_checks(old_plan)
        new_checks = _get_checks(new_plan)

        all_keys = set(old_checks.keys()) | set(new_checks.keys())

        added = []
        removed = []
        changed = []
        unchanged = []

        for key in all_keys:
            old = old_checks.get(key)
            new = new_checks.get(key)

            if old is None:
                added.append(key)
            elif new is None:
                removed.append(key)
            elif (
                _get_val(old, "state") != _get_val(new, "state")
                or _get_val(old, "content_hash") != _get_val(new, "content_hash")
                or _get_val(old, "execution_spec", {}) != _get_val(new, "execution_spec", {})
                or _get_val(old, "limits", {}) != _get_val(new, "limits", {})
            ):
                changed.append(
                    {
                        "key": key,
                        "old_state": _get_val(old, "state"),
                        "new_state": _get_val(new, "state"),
                    }
                )
            else:
                unchanged.append(key)

        return {
            "added": added,
            "removed": removed,
            "changed": changed,
            "unchanged": unchanged,
            "total_old": len(old_checks),
            "total_new": len(new_checks),
        }

    @staticmethod
    def is_material_change(old_plan: dict, new_plan: dict) -> bool:
        """Check if plan change is material (requires re-approval)."""
        changes = PlanChangeDetector.compare_plans(old_plan, new_plan)
        # Material if any checks added, removed, or state changed
        return (
            len(changes["added"]) > 0 or len(changes["removed"]) > 0 or len(changes["changed"]) > 0
        )


# ==============================================================================
# Recommendation Engine
# ==============================================================================


class RecommendationEngine:
    """Generates evidence-backed recommendations for additional checks."""

    def __init__(self, capability_registry: CapabilityRegistry):
        self.capability_registry = capability_registry

    def generate_recommendations(
        self, applicability_results: Any, project_scope: ProjectScope, project_profile: dict
    ) -> list[dict]:
        """Generate recommendations for additional checks."""
        recommendations = []

        def _get(obj, key, default=None):
            if isinstance(obj, dict):
                return obj.get(key, default)
            return getattr(obj, key, default)

        for result in applicability_results:
            state = _get(result, "state")
            if state in ["Not applicable", "Unsupported"]:
                cap_id = _get(result, "capability_id")
                capability = self.capability_registry.get(cap_id)
                if not capability:
                    continue

                test_types = _get(capability, "test_types") or []
                scope_types = (
                    project_scope.types
                    if hasattr(project_scope, "types")
                    else project_scope.get("types", [])
                )
                scope_overlap = set(test_types) & set(scope_types)
                if not scope_overlap:
                    continue

                name = _get(capability, "name")
                risk_level = _get(capability, "risk_level")
                desc = _get(capability, "description")
                reason = _get(result, "reason")
                evidence = _get(result, "evidence")
                prereqs = _get(result, "prerequisites")

                recommendation = {
                    "capability_id": cap_id,
                    "title": name,
                    "description": desc,
                    "rationale": f"Capability {name} could provide additional coverage for {', '.join(scope_overlap)} testing. Currently {state}: {reason}",
                    "evidence": evidence,
                    "risk_level": risk_level,
                    "prerequisites": prereqs,
                    "estimated_effort": self._estimate_effort(capability),
                    "test_types": list(scope_overlap),
                    "risk": risk_level,
                }
                recommendations.append(recommendation)

        # Sort by risk level (low first) then by test type priority
        risk_order = {"low": 0, "medium": 1, "high": 2, "critical": 3}
        recommendations.sort(key=lambda r: (risk_order.get(r["risk_level"], 99), r["title"]))

        return recommendations

    def _estimate_effort(self, capability: Any) -> str:
        """Estimate effort to enable capability."""
        if isinstance(capability, dict):
            prereqs = capability.get("prerequisites", [])
        else:
            prereqs = getattr(capability, "prerequisites", [])
        missing_prereqs = len(prereqs)
        if missing_prereqs == 0:
            return "low"
        elif missing_prereqs <= 2:
            return "medium"
        else:
            return "high"


# ==============================================================================
# Public API
# ==============================================================================


def create_plan(
    project: Project,
    inspection_facts: list[dict],
    project_scope: ProjectScope,
    authorization_manifest: dict,
    plan_revision: int = 1,
    previous_plan_hash: str = None,
    changed_mapping: Any = None,
    changed_result: Any = None,
    full_suite: bool = False,
    plan_name: str | None = None,
) -> dict:
    """Main entry point for plan creation."""
    from asta.capability import CapabilityRegistry

    registry = CapabilityRegistry()
    planner = DeterministicPlanner(registry)
    return planner.create_plan(
        project=project,
        inspection_facts=inspection_facts,
        project_scope=project_scope,
        authorization_manifest=authorization_manifest,
        plan_revision=plan_revision,
        previous_plan_hash=previous_plan_hash,
        changed_mapping=changed_mapping,
        changed_result=changed_result,
        full_suite=full_suite,
        plan_name=plan_name,
    )


def generate_recommendations(
    plan: dict, project_scope: ProjectScope, project_profile: dict
) -> list[dict]:
    """Generate recommendations for a plan."""
    from asta.capability import ApplicabilityEvaluator, CapabilityRegistry

    registry = CapabilityRegistry()
    evaluator = ApplicabilityEvaluator(registry)

    # Re-evaluate to get full applicability results
    # (In production, these would be cached from plan creation)
    applicability_results = evaluator.evaluate_all_capabilities(
        inspection_facts=[],  # Would be passed in real usage
        project_scope=project_scope.to_dict(),
        authorization_manifest={},
    )

    engine = RecommendationEngine(registry)
    return engine.generate_recommendations(applicability_results, project_scope, project_profile)


# ==============================================================================
# CLI Integration
# ==============================================================================

if __name__ == "__main__":
    import sys

    if len(sys.argv) > 1 and sys.argv[1] == "test":
        # Simple test
        from asta.capability import CapabilityRegistry

        registry = CapabilityRegistry()
        print(f"Registry has {len(registry.capabilities)} capabilities")
        for cap in registry.list_all():
            print(f"  {cap.capability_id}: {cap.name} ({cap.test_types})")
