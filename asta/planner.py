#!/usr/bin/env python3
"""
ASTA M1 Deterministic Planner

Creates testing plans from project evidence, capability registry, scope, and limits.
Deterministic: identical inputs produce identical plans.
No AI dependency. All decisions traceable to evidence.
"""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

# Import from other modules
from asta.capability import (
    ApplicabilityEvaluator,
    ApplicabilityResult,
    Capability,
    CapabilityRegistry,
)
from asta.draft_manifest import DraftFileEntry, load_and_verify_draft_dir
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
    # G2: approved test-case plan payload (hash-bound when present)
    test_cases: dict | None = None
    # M5b: mutation scope/caps payload (hash-bound when opted in)
    mutation: dict | None = None
    # M5b: approved mock stubs + expectations (hash-bound when opted in)
    mocks: dict | None = None
    # M5c: approved protocol/async spec payloads (hash-bound when opted in)
    protocol: dict | None = None
    async_checks: dict | None = None
    # M5d: approved db/authz/load/dast/iac spec payloads (hash-bound)
    m5d: dict | None = None
    # M6a: approved mobile spec payload (hash-bound when opted in)
    mobile: dict | None = None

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
        **({"ai_advisory_used": True} if _prov("ai_advisory_used", False) else {}),
        **({"draft_dir": _prov("draft_dir")} if _prov("draft_dir") is not None else {}),
        **({"draft_bundle_sha256": _prov("draft_bundle_sha256")} if _prov("draft_bundle_sha256") is not None else {}),
        **({"test_cases": _prov("test_cases")} if _prov("test_cases") is not None else {}),
        **({"mutation": _prov("mutation")} if _prov("mutation") is not None else {}),
        **({"mocks": _prov("mocks")} if _prov("mocks") is not None else {}),
        **({"protocol": _prov("protocol")} if _prov("protocol") is not None else {}),
        **({"async_checks": _prov("async_checks")} if _prov("async_checks") is not None else {}),
        **({"mobile": _prov("mobile")} if _prov("mobile") is not None else {}),
        "checks": [
            {
                "key": c.key,
                "capability_id": c.capability_id,
                "title": c.title,
                "description": c.description,
                "test_type": c.test_type,
                "domain": c.domain,
                "protocol": c.protocol,
                "technique": c.technique,
                "validation_intent": c.validation_intent,
                "state": c.state,
                "reason": c.reason,
                "prerequisites": list(c.prerequisites),
                "risk_level": c.risk_level,
                "target": c.target,
                "evidence": list(c.evidence),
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
        from asta.fs_utils import atomic_write_text, validate_safe_id

        validate_safe_id(project_id, kind="project ID")
        if not isinstance(self.plan_revision, int) or self.plan_revision < 1:
            raise ValueError(f"Unsafe plan revision: {self.plan_revision!r}")
        runs_dir = workspace_path / ".asta" / "projects" / project_id / "runs"
        runs_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_text(
            runs_dir / f"plan_{self.plan_revision}.json",
            json.dumps(self.to_dict(), indent=2),
        )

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
        # Risk approval in scope authorizes high/critical checks up to
        # that level (e.g. bounded load with --risk-approval high);
        # without it they stay awaiting_authorization, never included.
        _risk_rank = {"low": 0, "medium": 1, "high": 2, "critical": 3}
        _approved_rank = _risk_rank.get(
            str(project_scope.risk_approval or "low").lower(), 0
        )
        authorization_manifest = {
            **authorization_manifest,
            "authorized_risks": sorted(
                set(authorization_manifest.get("authorized_risks") or [])
                | {r for r, rank in _risk_rank.items() if rank <= _approved_rank}
            ),
        }

        # Evaluate all capabilities
        applicability_results = self.evaluator.evaluate_all_capabilities(
            inspection_facts=inspection_facts,
            project_scope=project_scope.to_dict(),
            authorization_manifest=authorization_manifest,
        )

        # Create plan checks from applicability results
        checks = self._create_plan_checks(applicability_results, project_scope)

        # M5b: mutation is opt-in. Resolve scope/caps now (approval-bound
        # via provenance + execution specs) and gate the checks before the
        # scope filter so integration-only plans keep the mutation check.
        from asta.mutation.scope import resolve_mutation_config

        mutation_config = resolve_mutation_config(
            source_path=Path(project.source_path),
            authorization_manifest=authorization_manifest,
            changed_files=(
                list(changed_result.changed_files) if changed_result else None
            ),
            changed_since=(
                changed_result.base_ref if changed_result else None
            ),
            full_suite=full_suite,
        )
        checks = self._apply_mutation_opt_in(
            checks, project_scope, mutation_config
        )
        checks = self._apply_protocol_async_opt_in(
            checks, project_scope, authorization_manifest
        )
        checks = self._apply_m5d_opt_in(
            checks, project_scope, authorization_manifest
        )
        checks = self._apply_mobile_opt_in(
            checks, project_scope, authorization_manifest
        )
        if mutation_config is not None:
            # Bind the resolved config for spec binding/provenance without
            # mutating the caller's manifest.
            authorization_manifest = {
                **authorization_manifest,
                "mutation": mutation_config.model_dump(),
            }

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

        # Apply user scope filtering
        checks = self._apply_scope_filter(checks, project_scope)

        # Promote checks from not_applicable/unsupported (missing tests or config) to included
        # if draft_binding supplies validated files and scope did not exclude them
        if draft_binding:
            for check in checks:
                if check.state in ("not_applicable", "unsupported") and check.capability_id in draft_by_cap:
                    if check.state == "unsupported":
                        # Only promote unsupported checks whose capability actually matches a draft
                        # and is not blocked by missing toolchain/runtime prerequisites.
                        if any(
                            tag in check.capability_id
                            for tag in ("junit_", "dotnet_", "go_")
                        ):
                            continue
                    check.state = "included"
                    check.reason = "Included via verified human-reviewed draft bundle"

        # G3: applied generated tests are pytest files; promote the
        # pytest unit check when scope includes it but signals missed it.
        _gen = (authorization_manifest.get("test_cases") or {}).get("generated") or {}
        if any(
            isinstance(g, dict) and g.get("status") == "applied"
            for g in _gen.values()
        ):
            for check in checks:
                if (
                    check.capability_id == "pytest_unit"
                    and check.state in ("not_applicable", "unsupported")
                ):
                    check.state = "included"
                    check.reason = (
                        "Included via applied ASTA generated tests "
                        "(codegen write-back)"
                    )

        spec_manifest = (
            {**authorization_manifest, "draft_binding": draft_binding}
            if draft_binding
            else authorization_manifest
        )

        # Expand Playwright checks into per-browser matrix entries when requested.
        checks = self._expand_playwright_browsers(checks, spec_manifest)

        # Resolve non-overlapping pytest selectors and bind execution details without mutating caller dict.
        checks = self._bind_execution_specs(
            project,
            checks,
            spec_manifest,
            changed_mapping=changed_mapping,
            changed_result=changed_result,
            full_suite=full_suite,
        )
        # M5b mocks: bind approved stubs to integration/API checks only.
        mocks_manifest = authorization_manifest.get("mocks")
        if mocks_manifest:
            from asta.mocks.config import (
                MOCK_ELIGIBLE_CAPABILITIES,
                MockPlanConfig,
            )

            mock_config = MockPlanConfig.model_validate(mocks_manifest)
            bound = 0
            for check in checks:
                if (
                    check.state == "included"
                    and check.capability_id in MOCK_ELIGIBLE_CAPABILITIES
                ):
                    spec = dict(check.execution_spec or {})
                    spec["requires_mocks"] = list(mock_config.requires_mocks)
                    spec["mocks"] = mock_config.model_dump()
                    # Egress disabled: checks reach mocks only on the
                    # internal sandbox network (shared network wins in
                    # the Docker sandbox; no external route exists).
                    network = dict(spec.get("network_policy") or {})
                    network["egress_disabled"] = True
                    spec["network_policy"] = network
                    check.execution_spec = spec
                    bound += 1
            if not bound:
                raise ValueError(
                    "--requires-mocks needs an included integration/API "
                    "check (pytest_integration, pytest_system, "
                    "jest_integration, httpx_api_assert, schemathesis_api); "
                    "none is included in this plan scope. Add "
                    "--types integration or --types api."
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
            except Exception as exc:
                # An invalid asta.toml must not silently produce a plan
                # indistinguishable from no-config (approval would not
                # be invalidated by later config changes).
                raise ValueError(
                    f"Cannot load project configuration for plan creation: {exc}"
                ) from exc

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
            test_cases=authorization_manifest.get("test_cases"),
            mutation=(
                mutation_config.model_dump() if mutation_config is not None else None
            ),
            mocks=authorization_manifest.get("mocks"),
            protocol=authorization_manifest.get("protocol"),
            async_checks=authorization_manifest.get("async_checks"),
            m5d=authorization_manifest.get("m5d"),
            mobile=authorization_manifest.get("mobile"),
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
            if test_type in ("unit", "acceptance", "requirement_oracle"):
                return "pytest_unit"
            elif test_type == "integration":
                return "pytest_integration"
            elif test_type == "regression":
                return "pytest_regression"
            elif test_type == "system":
                return "pytest_system"
        elif stack in ("javascript", "typescript"):
            if test_type in ("unit", "acceptance", "requirement_oracle"):
                return "jest_unit"
            elif test_type == "integration":
                return "jest_integration"
        elif stack == "playwright":
            if test_type in ("ui", "acceptance", "requirement_oracle"):
                return "playwright_ui"
            elif test_type == "accessibility":
                return "playwright_accessibility"
        return None

    @staticmethod
    def _apply_mutation_opt_in(
        checks: list[PlanCheck],
        project_scope: ProjectScope,
        mutation_config: Any,
    ) -> list[PlanCheck]:
        """Gate mutation checks on explicit opt-in (M5b).

        Without ``--techniques mutation`` (or an approved mutation case)
        the checks are excluded with the opt-in named — never silently
        run, never silently absent.  With opt-in, the check adopts a
        selected unit/integration type and keeps its capability state so
        unsupported stacks stay reasoned.
        """
        from asta.mutation.models import MUTATION_CAPABILITY_IDS

        selected = [t for t in ("unit", "integration") if t in project_scope.types]
        for check in checks:
            if check.capability_id not in MUTATION_CAPABILITY_IDS:
                continue
            check.technique = "mutation"
            if mutation_config is None:
                check.state = "excluded"
                check.reason = (
                    "Mutation testing is opt-in: re-plan with "
                    "--techniques mutation to measure test strength "
                    "(mutation score stays not measured until then)"
                )
                continue
            if not selected:
                if project_scope.types:
                    check.test_type = project_scope.types[0]
                check.state = "excluded"
                check.reason = (
                    "Mutation technique is valid for unit/integration only; "
                    f"selected types: {', '.join(project_scope.types) or 'none'}"
                )
                continue
            check.test_type = selected[0]
            tool = "mutmut" if check.capability_id == "mutmut_mutation" else "stryker"
            targets = mutation_config.targets_for(tool)
            if check.state == "included" and not targets:
                check.state = "not_applicable"
                if mutation_config.changed_files_only:
                    check.reason = (
                        "Not applicable: no changed "
                        f"{'Python' if tool == 'mutmut' else 'JS/TS'} source "
                        "files in mutation scope for --changed-since"
                    )
                else:
                    check.reason = (
                        "Not applicable: no "
                        f"{'Python' if tool == 'mutmut' else 'JS/TS'} source "
                        "files in mutation scope (see --mutation-paths)"
                    )
            elif check.state == "included":
                check.reason = (
                    "Included via --techniques mutation; scope/caps bound "
                    "in plan provenance (max "
                    f"{mutation_config.max_mutants} mutants, "
                    f"{mutation_config.timeout_seconds}s)"
                )
                check.limits = {
                    **check.limits,
                    "timeout_seconds": mutation_config.timeout_seconds,
                    "max_mutants": mutation_config.max_mutants,
                }
        return checks

    @staticmethod
    def _apply_protocol_async_opt_in(
        checks: list[PlanCheck],
        project_scope: ProjectScope,
        authorization_manifest: dict,
    ) -> list[PlanCheck]:
        """Gate M5c checks on approved spec files (opt-in, reasoned).

        Without --protocol-check/--async-check specs the checks are
        excluded with the opt-in named — never silently run or passed.
        With specs, each capability adopts a selected valid type and
        keeps its state so missing targets stay blocked with a reason.
        """
        from asta.protocols.models import (
            ASYNC_CAPABILITY_ID,
            PROTOCOL_CAPABILITY_IDS,
        )

        protocol_payload = authorization_manifest.get("protocol") or {}
        async_payload = authorization_manifest.get("async_checks") or {}
        by_protocol: dict[str, list[dict]] = {}
        for spec in protocol_payload.get("checks") or []:
            by_protocol.setdefault(str(spec.get("protocol")), []).append(spec)
        cap_to_protocol = {v: k for k, v in PROTOCOL_CAPABILITY_IDS.items()}
        for check in checks:
            if check.capability_id in cap_to_protocol:
                proto = cap_to_protocol[check.capability_id]
                specs = by_protocol.get(proto) or []
                check.technique = "protocol"
                check.protocol = proto
                selected = [
                    t for t in ("api", "integration", "system")
                    if t in project_scope.types
                ]
                if not specs:
                    check.state = "excluded"
                    check.reason = (
                        f"{proto} checks are opt-in: re-plan with "
                        "--protocol-check <spec-file> containing approved "
                        f"{proto} checks (not measured until then)"
                    )
                elif not selected:
                    check.state = "excluded"
                    check.reason = (
                        "Technique 'protocol' is valid for "
                        "api/integration/system only; selected types: "
                        f"{', '.join(project_scope.types) or 'none'}"
                    )
                else:
                    check.test_type = selected[0]
                    if check.state == "included":
                        check.reason = (
                            f"Included via --protocol-check ({len(specs)} "
                            f"approved {proto} check(s); specs/targets/caps/"
                            "timeouts/credential refs bound in plan hash)"
                        )
            elif check.capability_id == ASYNC_CAPABILITY_ID:
                specs = async_payload.get("checks") or []
                check.technique = "async"
                selected = [
                    t for t in ("integration", "system")
                    if t in project_scope.types
                ]
                if not specs:
                    check.state = "excluded"
                    check.reason = (
                        "Async verification is opt-in: re-plan with "
                        "--async-check <spec-file> containing approved "
                        "trigger/outcome checks (not measured until then)"
                    )
                elif not selected:
                    check.state = "excluded"
                    check.reason = (
                        "Technique 'async' is valid for integration/system "
                        f"only; selected types: "
                        f"{', '.join(project_scope.types) or 'none'}"
                    )
                else:
                    check.test_type = selected[0]
                    if check.state == "included":
                        check.reason = (
                            f"Included via --async-check ({len(specs)} "
                            "approved async check(s); trigger/outcome/caps/"
                            "timeouts bound in plan hash)"
                        )
        return checks


    @staticmethod
    def _apply_m5d_opt_in(checks, project_scope, authorization_manifest):
        """Gate M5d checks on approved spec files (opt-in, reasoned)."""
        from asta.m5d.models import CAPABILITY_KIND, KIND_TECHNIQUE, KIND_TYPES
        payload = authorization_manifest.get("m5d") or {}
        for check in checks:
            kind = CAPABILITY_KIND.get(check.capability_id)
            if not kind:
                continue
            check.technique = KIND_TECHNIQUE[kind]
            specs = ((payload.get(kind) or {}).get("checks") or [])
            # IaC may be enabled by flag payload {"iac": {"enabled": true}}
            iac_enabled = kind == "iac" and bool((payload.get("iac") or {}).get("enabled"))
            selected = [t for t in KIND_TYPES[kind] if t in project_scope.types]
            flag = {"db":"--db-check","authz":"--authz-check","load":"--load-check",
                    "dast":"--dast-check","zap":"--dast-check (zap kind)","iac":"--iac"}[kind]
            if not specs and not iac_enabled:
                check.state = "excluded"
                check.reason = (f"{kind} checks are opt-in: re-plan with {flag} "
                    f"<spec-file> containing approved {kind} checks (not measured until then)")
            else:
                # Spec-flag opt-in IS the selection: approved spec checks
                # are included regardless of --types (adopting a valid
                # type), never silently dropped by the scope filter.
                # High-risk kinds without risk approval stay visibly
                # awaiting_authorization instead of included.
                check.test_type = selected[0] if selected else KIND_TYPES[kind][0]
                check.limits = {**check.limits, "spec_selected": True}
                if check.state != "awaiting_authorization":
                    check.state = "included"
                n = len(specs) if specs else 1
                risk = " HIGH RISK load/active-security gate;" if kind in {"load","zap"} else ""
                included_reason = (
                    f"Included via {flag} ({n} approved {kind} check(s);{risk} "
                    "specs/targets/caps/thresholds/credential refs bound in plan hash; sandbox-only)"
                )
                check.reason = (
                    included_reason if check.state == "included"
                    else f"{included_reason} Awaiting authorization: {check.reason}"
                )
        return checks

    @staticmethod
    def _apply_mobile_opt_in(checks, project_scope, authorization_manifest):
        """Gate M6a mobile checks on approved spec files (opt-in, reasoned).

        Spec-flag opt-in IS the selection (M5d lesson): approved mobile
        checks are included regardless of --types, adopting a valid type,
        never silently dropped by the scope filter.
        """
        from asta.mobile.models import (
            CAPABILITY_PLATFORM,
            MOBILE_TYPES,
            ios_host_gate,
        )

        payload = authorization_manifest.get("mobile") or {}
        all_specs = payload.get("checks") or []
        for check in checks:
            platform = CAPABILITY_PLATFORM.get(check.capability_id)
            if not platform:
                continue
            check.technique = "mobile_test"
            check.domain = "mobile"
            specs = [s for s in all_specs if s.get("platform") == platform]
            selected = [t for t in MOBILE_TYPES if t in project_scope.types]
            if not specs:
                check.state = "excluded"
                check.reason = (
                    f"{platform} mobile checks are opt-in: re-plan with "
                    f"--mobile-check <spec-file> containing approved "
                    f"{platform} checks (not measured until then)")
            else:
                check.test_type = selected[0] if selected else MOBILE_TYPES[0]
                check.limits = {**check.limits, "spec_selected": True}
                if check.state != "awaiting_authorization":
                    check.state = "included"
                gate = (f" iOS host gate: {ios_host_gate()}."
                        if platform == "ios"
                        else " Emulator-only; never a host/personal device.")
                check.reason = (
                    f"Included via --mobile-check ({len(specs)} approved "
                    f"{platform} check(s); specs/app hash/caps/credential "
                    f"refs bound in plan hash).{gate}")
        return checks

    def _apply_scope_filter(
        self, checks: list[PlanCheck], project_scope: ProjectScope
    ) -> list[PlanCheck]:
        """Filter checks to only those within user-approved scope."""
        filtered = []
        for check in checks:
            # Spec-flag opt-in checks were explicitly selected by the
            # user; already-excluded checks keep their specific reason
            # (e.g. opt-in) instead of a generic scope message.
            if (
                check.test_type in project_scope.types
                or check.limits.get("spec_selected")
                or check.state == "excluded"
            ):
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
        test_cases: dict | None = None,
        mutation: dict | None = None,
        mocks: dict | None = None,
        protocol: dict | None = None,
        async_checks: dict | None = None,
        m5d: dict | None = None,
        mobile: dict | None = None,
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
            test_cases=test_cases,
            mutation=mutation,
            mocks=mocks,
            protocol=protocol,
            async_checks=async_checks,
            m5d=m5d,
            mobile=mobile,
        )

    @staticmethod
    def _expand_playwright_browsers(
        checks: list[PlanCheck],
        authorization_manifest: dict[str, Any] | None,
    ) -> list[PlanCheck]:
        """Emit distinct per-browser PlanChecks when non-default or multi-browser matrix is requested."""
        from asta.planner_specs import extract_browser_from_check_key

        visual_cfg = (authorization_manifest or {}).get("visual_config")
        if not visual_cfg:
            return checks
        browsers = list(visual_cfg.get("browsers") or ["chromium"])
        if browsers == ["chromium"]:
            return checks
        expanded: list[PlanCheck] = []
        for check in checks:
            if (
                check.adapter_id != "playwright_adapter"
                or check.state != "included"
                or extract_browser_from_check_key(check.key) is not None
            ):
                expanded.append(check)
                continue
            for browser in browsers:
                clone = copy.deepcopy(check)
                clone.key = (
                    f"Check(test_level={check.test_type}, "
                    f"capability={check.capability_id}, browser={browser})"
                )
                clone.title = f"{check.title} ({browser})"
                expanded.append(clone)
        return expanded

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


def collect_run_and_explore_observations(
    workspace_path: Path,
    project: Project,
    *,
    from_run_id: str | None = None,
) -> dict[str, Any]:
    """Collect deterministic Observe inputs from completed runs, explorations, crawls, and oracles."""
    from asta.adapters.playwright_crawler import load_page_contexts
    from asta.ai.explorer import load_latest_exploration_report
    from asta.oracle_extractor import load_project_oracles

    ws = Path(workspace_path)
    project_runs = [r for r in Project.get_runs(ws) if r.get("project_id") == project.id]
    selected_run: dict[str, Any] | None = None
    if from_run_id:
        for r in reversed(project_runs):
            if r.get("run_id") == from_run_id or r.get("run_name") == from_run_id:
                selected_run = r
                break
        if selected_run is None:
            raise ValueError(f"Run '{from_run_id}' not found for project '{project.name}'.")
    elif project_runs:
        selected_run = project_runs[-1]

    failed_checks: list[dict[str, str]] = []
    endpoint_errors: list[dict[str, Any]] = []
    not_run_checks: list[dict[str, str]] = []
    if selected_run is not None:
        for chk in selected_run.get("checks") or []:
            if not isinstance(chk, dict):
                continue
            status = str(chk.get("status") or "")
            cap_id = str(chk.get("capability_id") or chk.get("check_id") or "")
            reason = str(chk.get("reason") or "")
            if status in ("Failed", "Error", "Blocked"):
                failed_checks.append(
                    {"capability_id": cap_id, "status": status, "reason": reason[:240]}
                )
            elif status in ("Unsupported", "Not applicable", "Skipped"):
                not_run_checks.append({"capability_id": cap_id, "status": status, "reason": reason[:240]})
            if "5xx" in reason.lower() or " 500" in reason or " 502" in reason or " 503" in reason:
                endpoint_errors.append(
                    {"source": f"run:{selected_run.get('run_id')}", "status": 500, "detail": reason[:240]}
                )

    latest_explore = load_latest_exploration_report(ws, project.id)
    explore_findings: list[dict[str, Any]] = []
    discovered_routes: list[str] = []
    explore_draft_dir: str | None = None
    if latest_explore is not None:
        discovered_routes.extend(latest_explore.discovered_routes or latest_explore.visited_urls)
        explore_draft_dir = latest_explore.draft_dir
        for f in latest_explore.findings:
            explore_findings.append(f.model_dump())
            if f.category == "http_5xx":
                endpoint_errors.append(
                    {
                        "source": f"explore:{latest_explore.explore_id}",
                        "url": f.url,
                        "status": f.status_code or 500,
                        "detail": f.detail,
                    }
                )

    pages = load_page_contexts(ws, project.id)
    for page in pages:
        for route in [page.url, *(page.routes_discovered or [])]:
            if route not in discovered_routes:
                discovered_routes.append(route)

    oracle_bundle = load_project_oracles(ws, project.id)
    return {
        "run_id": selected_run.get("run_id") if selected_run else None,
        "run_verdict": selected_run.get("verdict") if selected_run else None,
        "failed_checks": failed_checks,
        "not_run_checks": not_run_checks,
        "endpoint_errors": endpoint_errors,
        "explore_id": latest_explore.explore_id if latest_explore else None,
        "explore_findings": explore_findings,
        "explore_draft_dir": explore_draft_dir,
        "discovered_routes": discovered_routes[:40],
        "crawl_pages_count": len(pages),
        "oracles_count": len(oracle_bundle.oracles) if oracle_bundle else 0,
    }


def observe_and_propose_next_plan(
    *,
    workspace_path: Path,
    project: Project,
    inspection_facts: list[dict[str, Any]],
    project_scope: ProjectScope,
    authorization_manifest: dict[str, Any],
    plan_revision: int = 1,
    previous_plan_hash: str | None = None,
    plan_name: str | None = None,
    from_run_id: str | None = None,
    llm_client: Any = None,
    ai_enabled: bool = False,
    confirm_remote_cb: Any = None,
) -> tuple[Plan, list[dict[str, Any]], dict[str, Any]]:
    """Observe prior run/exploration evidence and propose Pending follow-up checks on a new Plan.

    Follow-up proposals strictly enter as ``pending_recommendation`` checks with
    empty ``execution_spec`` and persisted ``Recommendation(status="pending")`` rows.
    They never auto-promote to ``included`` or execute without explicit user approval.
    """
    from asta.ai.prompts import FollowUpProposalPayload, build_followup_plan_prompts
    from asta.capability import CapabilityRegistry
    from asta.recommendation import Recommendation, RecommendationReviewWorkflow

    ws = Path(workspace_path)
    observations = collect_run_and_explore_observations(ws, project, from_run_id=from_run_id)
    registry = CapabilityRegistry()
    planner = DeterministicPlanner(registry)
    plan = planner.create_plan(
        project=project,
        inspection_facts=inspection_facts,
        project_scope=project_scope,
        authorization_manifest=authorization_manifest,
        plan_revision=plan_revision,
        previous_plan_hash=previous_plan_hash,
        plan_name=plan_name,
    )

    candidate_specs: dict[str, dict[str, Any]] = {}

    def _propose(
        cap_id: str,
        *,
        rationale: str,
        evidence: list[str],
        draft_dir: str | None = None,
    ) -> None:
        cap = registry.get(cap_id)
        if cap is None:
            return
        entry = candidate_specs.setdefault(
            cap_id,
            {
                "capability_id": cap_id,
                "title": cap.name,
                "description": cap.description,
                "risk_level": cap.risk_level,
                "prerequisites": list(cap.prerequisites),
                "test_types": list(cap.test_types),
                "rationales": [],
                "evidence": [],
                "suggested_draft_dir": draft_dir,
            },
        )
        if rationale not in entry["rationales"]:
            entry["rationales"].append(rationale)
        for ev in evidence:
            if ev and ev not in entry["evidence"]:
                entry["evidence"].append(ev)
        if draft_dir and not entry.get("suggested_draft_dir"):
            entry["suggested_draft_dir"] = draft_dir

    run_id = observations.get("run_id")
    explore_id = observations.get("explore_id")
    explore_draft_dir = observations.get("explore_draft_dir")
    endpoint_errors = observations.get("endpoint_errors") or []
    explore_findings = observations.get("explore_findings") or []
    failed_checks = observations.get("failed_checks") or []
    discovered_routes = observations.get("discovered_routes") or []

    if endpoint_errors:
        ev_refs = [
            f"{e.get('source', 'obs')}:{e.get('url', '')} ({e.get('status', 500)})"
            for e in endpoint_errors[:5]
        ]
        _propose(
            "schemathesis_api",
            rationale="Observed 5xx endpoint error(s); run OpenAPI/API contract fuzzing against affected endpoint.",
            evidence=ev_refs,
        )
        _propose(
            "httpx_api_assert",
            rationale="Observed 5xx endpoint error(s); add targeted HTTP endpoint regression assertions.",
            evidence=ev_refs,
        )

    a11y_findings = [f for f in explore_findings if f.get("category") == "a11y_violation"]
    if a11y_findings:
        _propose(
            "playwright_accessibility",
            rationale=f"Exploration recorded {len(a11y_findings)} accessibility violation(s); follow up with WCAG axe-core checks.",
            evidence=[
                f"{explore_id}:{f.get('finding_id')}:{f.get('url')}" for f in a11y_findings[:5]
            ],
            draft_dir=explore_draft_dir,
        )

    ui_findings = [
        f
        for f in explore_findings
        if f.get("category")
        in (
            "console_error",
            "page_error",
            "http_4xx",
            "http_5xx",
            "broken_asset",
            "layout_overflow",
            "element_overlap",
            "clipped_text",
            "contrast_low",
            "nav_error",
        )
    ]
    if ui_findings or explore_draft_dir or (discovered_routes and "playwright_ui" not in [c.capability_id for c in plan.get_included_checks()]):
        ev_list = [f"{explore_id}:{f.get('finding_id')}:{f.get('url')}" for f in ui_findings[:4]]
        if not ev_list and discovered_routes:
            ev_list = [f"route:{u}" for u in discovered_routes[:4]]
        if explore_draft_dir:
            ev_list.append(f"draft_dir:{explore_draft_dir}")
        _propose(
            "playwright_ui",
            rationale="Exploratory findings/discovered routes or candidate Playwright drafts await approval.",
            evidence=ev_list,
            draft_dir=explore_draft_dir,
        )

    for fc in failed_checks:
        cid = str(fc.get("capability_id") or "")
        if cid in ("pytest_unit", "schemathesis_api", "httpx_api_assert"):
            _propose(
                "pytest_integration",
                rationale=f"Prior check '{cid}' reported {fc.get('status')}; propose integration follow-up.",
                evidence=[f"{run_id}:{cid}:{fc.get('reason', '')[:120]}"],
            )
            break
        if cid == "jest_unit":
            _propose(
                "jest_integration",
                rationale=f"Prior check '{cid}' reported {fc.get('status')}; propose JS integration follow-up.",
                evidence=[f"{run_id}:{cid}:{fc.get('reason', '')[:120]}"],
            )
            break

    # Check if AI adds grounded follow-up rationale (advisory only, constrained to registry)
    if ai_enabled and llm_client is not None:
        from asta.ai.provider import AITask

        prompt_spec = build_followup_plan_prompts(
            observations=observations,
            candidate_capabilities=sorted(registry.capabilities.keys()),
        )
        try:
            ai_res = llm_client.generate_structured(
                task=AITask.PLAN_RECOMMEND,
                system_prompt=prompt_spec.system_prompt,
                user_prompt=prompt_spec.user_prompt,
                response_model=FollowUpProposalPayload,
                untrusted_context=prompt_spec.untrusted_context,
                confirm_remote_cb=confirm_remote_cb,
            )
            if isinstance(ai_res.parsed, FollowUpProposalPayload):
                for prop in ai_res.parsed.proposals:
                    if registry.get(prop.capability_id):
                        _propose(
                            prop.capability_id,
                            rationale=f"AI follow-up advisory: {prop.rationale}",
                            evidence=[
                                *( [f"run:{run_id}"] if run_id else [] ),
                                *( [f"explore:{explore_id}"] if explore_id else [] ),
                            ],
                        )
        except Exception as exc:
            import logging

            logging.getLogger(__name__).warning(
                "AI follow-up proposal skipped (%s); keeping deterministic recommendations.", exc
            )

    existing_by_cap = {c.capability_id: c for c in plan.checks}
    workflow = RecommendationReviewWorkflow(registry, ws)
    pending_records: list[Recommendation] = []
    proposed_payloads: list[dict[str, Any]] = []

    for cap_id, item in sorted(candidate_specs.items()):
        existing_chk = existing_by_cap.get(cap_id)
        if existing_chk is not None and existing_chk.state == CheckState.INCLUDED.value:
            continue
        rationale_text = " ".join(item["rationales"])
        ev_list = list(item["evidence"])
        rec_seed = f"{project.id}:{cap_id}:{run_id or ''}:{explore_id or ''}"
        rec_id = f"rec_{hashlib.sha256(rec_seed.encode('utf-8')).hexdigest()[:12]}"
        rec = Recommendation(
            recommendation_id=rec_id,
            type="additional_check",
            capability_id=cap_id,
            title=item["title"],
            description=item["description"],
            rationale=rationale_text,
            evidence=ev_list,
            risk_level=item["risk_level"],
            prerequisites=item["prerequisites"],
            estimated_effort="medium",
            test_types=item["test_types"],
            status="pending",
            project_id=project.id,
            source_run_id=run_id,
            source_explore_id=explore_id,
            suggested_draft_dir=item.get("suggested_draft_dir"),
            suggested_scope_types=item["test_types"],
        )
        pending_records.append(rec)

        if existing_chk is not None:
            existing_chk.state = CheckState.PENDING_RECOMMENDATION.value
            existing_chk.reason = f"Pending recommendation ({rec_id}): {rationale_text}"
            existing_chk.evidence = ev_list
            existing_chk.execution_spec = {}
        else:
            cap_obj = registry.get(cap_id)
            assert cap_obj is not None
            canonical = planner._build_canonical_check_id(cap_obj)
            plan.checks.append(
                PlanCheck(
                    key=f"Check(test_level={canonical.test_level.value}, capability={cap_id})",
                    title=cap_obj.name,
                    description=cap_obj.description,
                    capability_id=cap_id,
                    test_type=cap_obj.test_types[0] if cap_obj.test_types else "unknown",
                    domain=canonical.domain.value if canonical.domain else None,
                    protocol=canonical.protocol.value if canonical.protocol else None,
                    technique=canonical.technique.value if canonical.technique else None,
                    validation_intent=canonical.validation_intent.value if canonical.validation_intent else None,
                    state=CheckState.PENDING_RECOMMENDATION.value,
                    reason=f"Pending recommendation ({rec_id}): {rationale_text}",
                    prerequisites=list(cap_obj.prerequisites),
                    risk_level=cap_obj.risk_level,
                    target=planner._get_target(cap_obj),
                    limits=dict(cap_obj.limits),
                    evidence=ev_list,
                    adapter_id=cap_obj.adapter_id,
                    tool_versions=dict(cap_obj.tool_versions),
                    execution_spec={},
                )
            )

    if pending_records:
        persisted = workflow.rec_manager.upsert_pending_recommendations(pending_records)
        workflow._save_to_workspace()
        proposed_payloads = [r.to_dict() for r in persisted]

    plan.recompute_content_hash()
    return plan, proposed_payloads, observations


# ==============================================================================
# Public API
# ==============================================================================


def create_plan(
    project: Project,
    inspection_facts: list[dict],
    project_scope: ProjectScope,
    authorization_manifest: dict,
    plan_revision: int = 1,
    previous_plan_hash: str | None = None,
    changed_mapping: Any = None,
    changed_result: Any = None,
    full_suite: bool = False,
    plan_name: str | None = None,
) -> Plan:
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
