#!/usr/bin/env python3
"""
ASTA M1 Recommendation Review and Exact Approval Binding

Each recommendation includes rationale/evidence/risk/prerequisites.
Approved additions bind to run, exact scope, plan revision/content hash and policy version.
Declined/pending additions never execute.
Material change invalidates approval and is audited.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from asta.capability import Capability, CapabilityRegistry
from asta.models import ProjectScope

# Import from other modules

# ==============================================================================
# Recommendation Data Structures
# ==============================================================================


class RecommendationStatus(StrEnum):
    """Status of a recommendation."""

    PENDING = "pending"  # Awaiting user review
    APPROVED = "approved"  # User approved for inclusion
    DECLINED = "declined"  # User explicitly declined
    DEFERRED = "deferred"  # Deferred to future run


class RecommendationType(StrEnum):
    """Type of recommendation."""

    ADDITIONAL_CHECK = "additional_check"  # Add a new capability/check
    SCOPE_EXPANSION = "scope_expansion"  # Expand scope to include new types
    CONFIGURATION_CHANGE = "configuration_change"  # Change configuration
    PREREQUISITE_INSTALL = "prerequisite_install"  # Install prerequisite


@dataclass
class Recommendation:
    """A recommendation for additional checks or scope changes."""

    recommendation_id: str
    type: str
    capability_id: str
    title: str
    description: str
    rationale: str  # Why this is recommended
    evidence: list[str] = field(default_factory=list)  # Evidence supporting recommendation
    risk_level: str = "low"  # low, medium, high, critical
    prerequisites: list[str] = field(default_factory=list)
    estimated_effort: str = "medium"  # low, medium, high
    test_types: list[str] = field(default_factory=list)
    status: str = "pending"
    created_at: str = field(
        default_factory=lambda: datetime.now(UTC).isoformat().replace("+00:00", "Z")
    )
    reviewed_at: str | None = None
    reviewed_by: str | None = None
    review_decision: str | None = None  # approved/declined/deferred
    project_id: str | None = None
    source_run_id: str | None = None
    source_explore_id: str | None = None
    suggested_draft_dir: str | None = None
    suggested_scope_types: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        data = {
            "recommendation_id": self.recommendation_id,
            "type": self.type,
            "capability_id": self.capability_id,
            "title": self.title,
            "description": self.description,
            "rationale": self.rationale,
            "evidence": self.evidence,
            "risk_level": self.risk_level,
            "prerequisites": self.prerequisites,
            "estimated_effort": self.estimated_effort,
            "test_types": self.test_types,
            "status": self.status,
            "created_at": self.created_at,
            "reviewed_at": self.reviewed_at,
            "reviewed_by": self.reviewed_by,
            "review_decision": self.review_decision,
        }
        if self.project_id is not None:
            data["project_id"] = self.project_id
        if self.source_run_id is not None:
            data["source_run_id"] = self.source_run_id
        if self.source_explore_id is not None:
            data["source_explore_id"] = self.source_explore_id
        if self.suggested_draft_dir is not None:
            data["suggested_draft_dir"] = self.suggested_draft_dir
        if self.suggested_scope_types:
            data["suggested_scope_types"] = list(self.suggested_scope_types)
        return data


def _dedupe_preserve_order(items: list[str]) -> list[str]:
    """Deduplicate string identifiers while keeping first-seen order."""
    return list(dict.fromkeys(items))


@dataclass
class ApprovalBinding:
    """
    Exact approval binding to run, scope, plan revision, content hash, and policy version.
    Material changes invalidate this binding.
    """

    binding_id: str
    plan_content_hash: str
    plan_revision: int
    project_name: str
    scope_types: list[str]
    risk_approval: str
    policy_version: str
    approved_checks: list[str] = field(default_factory=list)  # Capability IDs (legacy)
    excluded_checks: list[str] = field(default_factory=list)
    approved_recommendations: list[str] = field(default_factory=list)  # recommendation_ids
    declined_recommendations: list[str] = field(default_factory=list)
    deferred_recommendations: list[str] = field(default_factory=list)
    approved_at: str = field(
        default_factory=lambda: datetime.now(UTC).isoformat().replace("+00:00", "Z")
    )
    approved_by: str = ""
    valid: bool = True
    invalidation_reason: str | None = None
    invalidated_at: str | None = None
    source_path: str = ""
    execution_bindings: dict[str, Any] = field(default_factory=dict)
    check_key_bindings: dict[str, dict[str, Any]] = field(default_factory=dict)
    approved_check_keys: list[str] = field(default_factory=list)
    excluded_check_keys: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "binding_id": self.binding_id,
            "plan_content_hash": self.plan_content_hash,
            "plan_revision": self.plan_revision,
            "project_name": self.project_name,
            "scope_types": self.scope_types,
            "risk_approval": self.risk_approval,
            "policy_version": self.policy_version,
            "approved_checks": self.approved_checks,
            "excluded_checks": self.excluded_checks,
            "approved_recommendations": self.approved_recommendations,
            "declined_recommendations": self.declined_recommendations,
            "deferred_recommendations": self.deferred_recommendations,
            "approved_at": self.approved_at,
            "approved_by": self.approved_by,
            "valid": self.valid,
            "invalidation_reason": self.invalidation_reason,
            "invalidated_at": self.invalidated_at,
            "source_path": self.source_path,
            "execution_bindings": self.execution_bindings,
            "check_key_bindings": self.check_key_bindings,
            "approved_check_keys": self.approved_check_keys,
            "excluded_check_keys": self.excluded_check_keys,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ApprovalBinding:
        """Deserialize current or legacy (pre-M5a) approval bindings cleanly."""
        known_fields = set(cls.__dataclass_fields__.keys())
        filtered = {k: v for k, v in data.items() if k in known_fields}
        if "check_key_bindings" in filtered and filtered["check_key_bindings"] is None:
            filtered["check_key_bindings"] = {}
        if "approved_check_keys" in filtered and filtered["approved_check_keys"] is None:
            filtered["approved_check_keys"] = []
        if "excluded_check_keys" in filtered and filtered["excluded_check_keys"] is None:
            filtered["excluded_check_keys"] = []
        return cls(**filtered)


# ==============================================================================
# Recommendation Manager
# ==============================================================================


class RecommendationManager:
    """Manages recommendations and their review/approval lifecycle."""

    def __init__(self, capability_registry: CapabilityRegistry):
        self.capability_registry = capability_registry
        self.recommendations: dict[str, Recommendation] = {}

    def create_recommendations(
        self,
        plan_checks: list[dict],
        capability_registry: CapabilityRegistry,
        project_scope: ProjectScope,
        project_profile: dict,
    ) -> list[dict]:
        """Create recommendations from plan checks with NOT_APPLICABLE/UNSUPPORTED states."""

        def _get(obj, key, default=None):
            if isinstance(obj, dict):
                return obj.get(key, default)
            return getattr(obj, key, default)

        recommendations = []

        for check in plan_checks:
            state = _get(check, "state")
            if state not in ["not_applicable", "unsupported"]:
                continue

            cap_id = _get(check, "capability_id")
            capability = capability_registry.get(cap_id)
            if not capability:
                continue

            test_types = _get(capability, "test_types", [])
            scope_types = (
                project_scope.types
                if hasattr(project_scope, "types")
                else project_scope.get("types", [])
            )
            scope_overlap = set(test_types) & set(scope_types)
            if not scope_overlap:
                continue

            rec_id = self._generate_recommendation_id(capability.capability_id)
            reason = _get(check, "reason", "")
            evidence = _get(check, "evidence", [])

            recommendation = Recommendation(
                recommendation_id=rec_id,
                type="additional_check",
                capability_id=capability.capability_id,
                title=capability.name,
                description=capability.description,
                rationale=f"Capability {capability.name} could provide additional coverage for {', '.join(scope_overlap)} testing. Currently {state}: {reason}",
                evidence=evidence,
                risk_level=capability.risk_level,
                prerequisites=capability.prerequisites,
                estimated_effort=self._estimate_effort(capability),
                test_types=list(scope_overlap),
            )

            self.recommendations[rec_id] = recommendation
            recommendations.append(recommendation)

        return recommendations

    def _generate_recommendation_id(self, capability_id: str) -> str:
        """Generate unique recommendation ID."""
        content = f"{capability_id}{datetime.now(UTC).isoformat()}"
        return f"rec_{hashlib.sha256(content.encode()).hexdigest()[:12]}"

    def _estimate_effort(self, capability: Capability) -> str:
        """Estimate effort to enable capability."""
        missing_prereqs = len(capability.prerequisites)
        if missing_prereqs == 0:
            return "low"
        elif missing_prereqs <= 2:
            return "medium"
        else:
            return "high"

    def get_recommendation(self, recommendation_id: str) -> Recommendation | None:
        return self.recommendations.get(recommendation_id)

    def list_pending_recommendations(self) -> list[Recommendation]:
        return [r for r in self.recommendations.values() if r.status == "pending"]

    def list_pending_for_project(self, project_id: str) -> list[Recommendation]:
        return [
            r
            for r in self.recommendations.values()
            if r.status == "pending" and r.project_id == project_id
        ]

    def upsert_pending_recommendations(self, items: list[Recommendation]) -> list[Recommendation]:
        """Insert or refresh pending follow-up recommendations keyed per project+capability."""
        stored: list[Recommendation] = []
        for item in items:
            existing = next(
                (
                    r
                    for r in self.recommendations.values()
                    if r.status == "pending"
                    and r.project_id == item.project_id
                    and r.capability_id == item.capability_id
                    and r.type == item.type
                ),
                None,
            )
            if existing is not None:
                existing.rationale = item.rationale
                existing.evidence = list(item.evidence)
                existing.source_run_id = item.source_run_id
                existing.source_explore_id = item.source_explore_id
                existing.suggested_draft_dir = item.suggested_draft_dir
                existing.suggested_scope_types = list(item.suggested_scope_types)
                stored.append(existing)
            else:
                prior_decided = self.recommendations.get(item.recommendation_id)
                if prior_decided is not None and prior_decided.status != "pending":
                    # Preserve historical approved/declined decisions instead of overwriting them.
                    stored.append(prior_decided)
                else:
                    self.recommendations[item.recommendation_id] = item
                    stored.append(item)
        return stored

    def review_recommendation(
        self,
        recommendation_id: str,
        decision: str,  # approved/declined/deferred
        reviewer: str,
        reason: str = "",
    ) -> bool:
        """Record user's review decision for a recommendation."""
        rec = self.recommendations.get(recommendation_id)
        if not rec:
            return False

        decision = {
            "approve": "approved",
            "decline": "declined",
            "defer": "deferred",
        }.get(decision, decision)
        if decision not in ["approved", "declined", "deferred"]:
            return False

        rec.status = decision
        rec.reviewed_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        rec.reviewed_by = reviewer
        rec.review_decision = decision

        return True

    def get_approved_recommendations(self) -> list[Recommendation]:
        return [r for r in self.recommendations.values() if r.status == "approved"]

    def get_declined_recommendations(self) -> list[Recommendation]:
        return [r for r in self.recommendations.values() if r.status == "declined"]


# ==============================================================================
# Approval Binding Manager
# ==============================================================================


class ApprovalBindingManager:
    """Manages exact approval bindings with invalidation on material changes."""

    def __init__(self):
        self.bindings: dict[str, ApprovalBinding] = {}

    def create_binding(
        self,
        plan: dict,
        project_name: str,
        scope_types: list[str],
        risk_approval: str,
        approved_checks: list[str],
        excluded_checks: list[str],
        approved_recommendations: list[str],
        declined_recommendations: list[str],
        deferred_recommendations: list[str],
        approved_by: str,
        source_path: str = "",
        execution_bindings: dict[str, Any] | None = None,
        check_key_bindings: dict[str, dict[str, Any]] | None = None,
        approved_check_keys: list[str] | None = None,
        excluded_check_keys: list[str] | None = None,
    ) -> ApprovalBinding:
        """Create an approval binding for a plan."""

        content_hash = plan.content_hash if hasattr(plan, "content_hash") else plan["content_hash"]
        plan_rev = plan.plan_revision if hasattr(plan, "plan_revision") else plan["plan_revision"]
        scope_types = plan.scope_types if hasattr(plan, "scope_types") else plan["scope_types"]
        prov = plan.provenance if hasattr(plan, "provenance") else plan["provenance"]
        policy_ver = (
            prov.policy_version if hasattr(prov, "policy_version") else prov["policy_version"]
        )

        timestamp = datetime.now(UTC).isoformat()
        binding_id = (
            f"bind_{hashlib.sha256(f'{content_hash}{timestamp}'.encode()).hexdigest()[:12]}"
        )

        binding = ApprovalBinding(
            binding_id=binding_id,
            plan_content_hash=content_hash,
            plan_revision=plan_rev,
            project_name=project_name,
            scope_types=scope_types,
            risk_approval=risk_approval,
            policy_version=policy_ver,
            approved_checks=approved_checks,
            excluded_checks=excluded_checks,
            approved_recommendations=approved_recommendations,
            declined_recommendations=declined_recommendations,
            deferred_recommendations=deferred_recommendations,
            approved_by=approved_by,
            source_path=source_path,
            execution_bindings=dict(execution_bindings or {}),
            check_key_bindings={
                k: dict(v) for k, v in (check_key_bindings or {}).items()
            },
            approved_check_keys=list(approved_check_keys or []),
            excluded_check_keys=list(excluded_check_keys or []),
        )

        self.bindings[binding_id] = binding
        return binding

    def get_binding(self, binding_id: str) -> ApprovalBinding | None:
        return self.bindings.get(binding_id)

    def get_latest_binding(self, project_name: str) -> ApprovalBinding | None:
        """Get the latest binding for a project."""

        def _get_name(b):
            return b.project_name if hasattr(b, "project_name") else b["project_name"]

        def _get_approved_at(b):
            return b.approved_at if hasattr(b, "approved_at") else b["approved_at"]

        project_bindings = [b for b in self.bindings.values() if _get_name(b) == project_name]
        if not project_bindings:
            return None
        return max(project_bindings, key=_get_approved_at)

    def get_binding_for_plan(
        self,
        project_name: str,
        plan_revision: int,
        content_hash: str | None = None,
    ) -> ApprovalBinding | None:
        """Look up the best matching binding for a specific plan revision and content hash."""

        def _val(b: Any, attr: str, default: Any = None) -> Any:
            return b.get(attr, default) if isinstance(b, dict) else getattr(b, attr, default)

        rev_bindings = [
            b
            for b in self.bindings.values()
            if _val(b, "project_name") == project_name and _val(b, "plan_revision") == plan_revision
        ]
        if not rev_bindings:
            return None

        if content_hash is not None:
            exact = [b for b in rev_bindings if _val(b, "plan_content_hash") == content_hash]
            if not exact:
                # Never substitute a binding for different plan content:
                # callers checking existence would see a stale approval.
                return None
            return max(exact, key=lambda b: (bool(_val(b, "valid", False)), str(_val(b, "approved_at", ""))))

        return max(rev_bindings, key=lambda b: (bool(_val(b, "valid", False)), str(_val(b, "approved_at", ""))))

    def validate_binding(self, binding: ApprovalBinding, plan: Any) -> tuple[bool, str]:
        """
        Validate if an approval binding is still valid for a plan.
        Returns (is_valid, reason_if_invalid).
        """
        content_hash = plan.content_hash if hasattr(plan, "content_hash") else plan["content_hash"]
        plan_rev = plan.plan_revision if hasattr(plan, "plan_revision") else plan["plan_revision"]
        scope_types = plan.scope_types if hasattr(plan, "scope_types") else plan["scope_types"]
        prov = plan.provenance if hasattr(plan, "provenance") else plan["provenance"]
        policy_ver = (
            prov.policy_version if hasattr(prov, "policy_version") else prov["policy_version"]
        )

        # Recompute the hash from the checks themselves: trusting the
        # stored content_hash field lets an edited plan file keep a
        # valid-looking approval.
        try:
            from asta.planner import PlanCheck, compute_plan_content_hash

            raw_checks = plan.checks if hasattr(plan, "checks") else plan["checks"]
            checks = [
                c if isinstance(c, PlanCheck) else PlanCheck.from_dict(c) for c in raw_checks
            ]
            recomputed = compute_plan_content_hash(checks, prov)
        except Exception:
            recomputed = None
        _is_sha = (
            isinstance(content_hash, str)
            and len(content_hash) == 64
            and all(c in "0123456789abcdef" for c in content_hash.lower())
        )
        if _is_sha and recomputed is not None and recomputed != content_hash:
            return False, "Plan content does not match its stored content hash (plan was modified after approval)"
        if _is_sha and recomputed is not None and binding.plan_content_hash != recomputed:
            return False, "Plan content hash changed since approval"

        # Check plan content hash matches
        if binding.plan_content_hash != content_hash:
            return (
                False,
                f"Plan content hash changed: {binding.plan_content_hash[:8]}... -> {content_hash[:8]}...",
            )

        # Check plan revision matches
        if binding.plan_revision != plan_rev:
            return False, f"Plan revision changed: {binding.plan_revision} -> {plan_rev}"

        # Project / risk identity must match the binding.
        plan_project = plan.project_name if hasattr(plan, "project_name") else plan.get("project_name")
        if plan_project is not None and binding.project_name != plan_project:
            return False, f"Project changed: {binding.project_name} -> {plan_project}"
        plan_risk = plan.risk_approval if hasattr(plan, "risk_approval") else plan.get("risk_approval")
        if plan_risk is not None and binding.risk_approval != plan_risk:
            return False, f"Risk approval changed: {binding.risk_approval} -> {plan_risk}"

        # Check scope types match
        if set(binding.scope_types) != set(scope_types):
            return False, f"Scope types changed: {binding.scope_types} -> {scope_types}"

        # Check policy version
        if binding.policy_version != policy_ver:
            return False, f"Policy version changed: {binding.policy_version} -> {policy_ver}"

        # Check if binding was invalidated
        if not binding.valid:
            return False, f"Binding invalidated: {binding.invalidation_reason}"

        return True, "Valid"

    def invalidate_binding(self, binding_id: str, reason: str) -> bool:
        """Invalidate a binding due to material change."""
        binding = self.bindings.get(binding_id)
        if not binding:
            return False

        binding.valid = False
        binding.invalidation_reason = reason
        binding.invalidated_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        return True

    def check_and_invalidate_on_change(
        self, binding_id: str, old_plan: dict, new_plan: dict
    ) -> tuple[bool, str]:
        """
        Check if plan change invalidates the binding.
        Returns (was_invalidated, reason).
        """
        from asta.planner import PlanChangeDetector

        binding = self.bindings.get(binding_id)
        if not binding:
            return False, "Binding not found"

        # Check for material changes
        changes = PlanChangeDetector.compare_plans(old_plan, new_plan)

        if PlanChangeDetector.is_material_change(old_plan, new_plan):
            reason = f"Material change detected: {len(changes['added'])} added, {len(changes['removed'])} removed, {len(changes['changed'])} changed"
            self.invalidate_binding(binding_id, reason)
            return True, reason

        return False, "No material change"


# ==============================================================================
# Recommendation Review Workflow
# ==============================================================================


class RecommendationReviewWorkflow:
    """Orchestrates the recommendation review and approval binding process."""

    def __init__(self, capability_registry: CapabilityRegistry, project_path: Path):
        self.capability_registry = capability_registry
        self.project_path = project_path
        self.rec_manager = RecommendationManager(capability_registry)
        self.binding_manager = ApprovalBindingManager()

        # Load existing data from project workspace
        self._load_from_workspace()

    def _load_from_workspace(self):
        """Load recommendations and bindings from project workspace."""
        workspace = self.project_path / ".asta" / "recommendations"
        if not workspace.exists():
            return

        # Load recommendations
        recs_file = workspace / "recommendations.json"
        if recs_file.exists():
            try:
                data = json.loads(recs_file.read_text())
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                data = []
            known_fields = set(Recommendation.__dataclass_fields__.keys())
            for rec_data in data:
                if isinstance(rec_data, dict):
                    filtered = {k: v for k, v in rec_data.items() if k in known_fields}
                    rec = Recommendation(**filtered)
                    self.rec_manager.recommendations[rec.recommendation_id] = rec

        # Load bindings
        bindings_file = workspace / "approval_bindings.json"
        if bindings_file.exists():
            try:
                data = json.loads(bindings_file.read_text())
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                data = []
            for bind_data in data if isinstance(data, list) else []:
                try:
                    binding = ApprovalBinding.from_dict(bind_data)
                except (KeyError, TypeError, ValueError):
                    continue
                self.binding_manager.bindings[binding.binding_id] = binding

    def _save_to_workspace(self):
        """Save recommendations and bindings to project workspace."""
        workspace = self.project_path / ".asta" / "recommendations"
        workspace.mkdir(parents=True, exist_ok=True)

        # Save recommendations
        from asta.fs_utils import atomic_write_text

        atomic_write_text(
            workspace / "recommendations.json",
            json.dumps([r.to_dict() for r in self.rec_manager.recommendations.values()], indent=2),
        )
        atomic_write_text(
            workspace / "approval_bindings.json",
            json.dumps([b.to_dict() for b in self.binding_manager.bindings.values()], indent=2),
        )

    def generate_recommendations_for_plan(
        self, plan: Any, project_scope: ProjectScope, project_profile: dict
    ) -> list[dict]:
        """Generate recommendations for a plan."""
        checks = plan.checks if hasattr(plan, "checks") else plan["checks"]
        recommendations = self.rec_manager.create_recommendations(
            plan_checks=checks,
            capability_registry=self.capability_registry,
            project_scope=project_scope,
            project_profile=project_profile,
        )
        self._save_to_workspace()
        return recommendations

    def present_recommendations_for_review(self, plan: dict) -> list[dict]:
        """Get pending recommendations for user review."""
        pending = self.rec_manager.list_pending_recommendations()

        if not pending:
            print("No pending recommendations.")
            return []

        print(f"=== Pending Recommendations ({len(pending)}) ===")
        for i, rec in enumerate(pending, 1):
            print(f"\n{i}. {rec.title} ({rec.capability_id})")
            print(f"   Type: {rec.type}")
            print(f"   Risk: {rec.risk_level}")
            print(f"   Effort: {rec.estimated_effort}")
            print(f"   Test Types: {', '.join(rec.test_types)}")
            print(f"   Rationale: {rec.rationale}")
            if rec.prerequisites:
                print(f"   Prerequisites: {', '.join(rec.prerequisites)}")
            if rec.evidence:
                print(
                    f"   Evidence: {', '.join(rec.evidence[:3])}{'...' if len(rec.evidence) > 3 else ''}"
                )

        return pending

    def review_recommendations_interactive(self, plan: dict, reviewer: str) -> dict[str, str]:
        """Interactive recommendation review (CLI integration)."""
        pending = self.rec_manager.list_pending_recommendations()

        if not pending:
            return {}

        decisions = {}

        for rec in pending:
            print(f"\n--- Recommendation: {rec.title} ---")
            print(f"Risk: {rec.risk_level} | Effort: {rec.estimated_effort}")
            print(f"Rationale: {rec.rationale}")
            print(f"Prerequisites: {', '.join(rec.prerequisites) if rec.prerequisites else 'none'}")

            decision = input("Decision (approve/decline/defer): ").strip().lower()
            while decision not in ["approve", "decline", "defer"]:
                decision = input("Please enter 'approve', 'decline', or 'defer': ").strip().lower()

            reason = ""
            if decision == "decline":
                reason = input("Reason for declining (optional): ").strip()

            self.rec_manager.review_recommendation(
                recommendation_id=rec.recommendation_id,
                decision=decision,
                reviewer=reviewer,
                reason=reason,
            )

            decisions[rec.recommendation_id] = decision

        self._save_to_workspace()
        return decisions

    def create_approval_binding(
        self,
        plan: dict,
        project_name: str,
        scope_types: list[str],
        risk_approval: str,
        approved_checks: list[str],
        excluded_checks: list[str],
        reviewer: str,
        source_path: str = "",
        execution_bindings: dict[str, Any] | None = None,
        project_id: str | None = None,
        check_key_bindings: dict[str, dict[str, Any]] | None = None,
        approved_check_keys: list[str] | None = None,
        excluded_check_keys: list[str] | None = None,
    ) -> dict:
        """Create approval binding after recommendation review."""

        # Get recommendation decisions scoped to project when project_id is supplied
        approved_recs = [
            r
            for r in self.rec_manager.get_approved_recommendations()
            if project_id is None or r.project_id in (project_id, None)
        ]
        declined_recs = [
            r
            for r in self.rec_manager.get_declined_recommendations()
            if project_id is None or r.project_id in (project_id, None)
        ]
        deferred_recs = [
            r
            for r in self.rec_manager.recommendations.values()
            if r.status == "deferred"
            and (project_id is None or r.project_id in (project_id, None))
        ]

        # Determine approved checks (included + legacy unpromoted recommendations)
        all_approved_checks = _dedupe_preserve_order(list(approved_checks))
        for rec in approved_recs:
            cap = self.capability_registry.get(rec.capability_id)
            if (
                cap
                and cap.capability_id not in all_approved_checks
                and project_id is None
            ):
                all_approved_checks.append(f"{cap.capability_id}_recommended")

        binding = self.binding_manager.create_binding(
            plan=plan,
            project_name=project_name,
            scope_types=scope_types,
            risk_approval=risk_approval,
            approved_checks=all_approved_checks,
            excluded_checks=excluded_checks,
            approved_recommendations=[r.recommendation_id for r in approved_recs],
            declined_recommendations=[r.recommendation_id for r in declined_recs],
            deferred_recommendations=[r.recommendation_id for r in deferred_recs],
            approved_by=reviewer,
            source_path=source_path,
            execution_bindings=execution_bindings,
            check_key_bindings=check_key_bindings,
            approved_check_keys=approved_check_keys,
            excluded_check_keys=excluded_check_keys,
        )

        self._save_to_workspace()
        return binding

    def validate_existing_binding(self, plan: dict, project_name: str) -> tuple[bool, str]:
        """Validate if existing binding is still valid for current plan."""
        binding = self.binding_manager.get_latest_binding(project_name)
        if not binding:
            return False, "No existing approval binding found"

        return self.binding_manager.validate_binding(binding, plan)

    def get_audit_trail(self) -> list[dict]:
        """Get complete audit trail of recommendations and bindings."""
        trail = []

        for rec in self.rec_manager.recommendations.values():
            trail.append(
                {
                    "type": "recommendation",
                    "recommendation_id": rec.recommendation_id,
                    "title": rec.title,
                    "status": rec.status,
                    "created_at": rec.created_at,
                    "reviewed_at": rec.reviewed_at,
                    "reviewed_by": rec.reviewed_by,
                    "decision": rec.review_decision,
                }
            )

        for binding in self.binding_manager.bindings.values():
            trail.append(
                {
                    "type": "approval_binding",
                    "binding_id": binding.binding_id,
                    "plan_content_hash": binding.plan_content_hash[:12] + "...",
                    "plan_revision": binding.plan_revision,
                    "approved_at": binding.approved_at,
                    "approved_by": binding.approved_by,
                    "valid": binding.valid,
                    "invalidation_reason": binding.invalidation_reason,
                }
            )

        return sorted(trail, key=lambda x: x.get("created_at", x.get("approved_at", "")))


# ==============================================================================
# Public API
# ==============================================================================


def create_recommendation_manager(capability_registry: CapabilityRegistry) -> RecommendationManager:
    return RecommendationManager(capability_registry)


def create_approval_binding_manager() -> ApprovalBindingManager:
    return ApprovalBindingManager()


def create_recommendation_workflow(
    capability_registry: CapabilityRegistry, project_path: Path
) -> RecommendationReviewWorkflow:
    return RecommendationReviewWorkflow(capability_registry, project_path)


# ==============================================================================
# CLI Integration
# ==============================================================================


def _resolve_plan_check_exclusions(
    plan: Any,
    exclude_checks: list[str] | tuple[str, ...] | None,
) -> tuple[list[Any], str | None]:
    """Validate and resolve requested --exclude tokens against persisted plan checks."""
    tokens = [str(item).strip() for item in (exclude_checks or []) if str(item).strip()]
    if not tokens:
        return [], None

    resolved: list[Any] = []
    seen_keys: set[str] = set()
    cap_counts: dict[str, int] = {}
    for c in plan.checks:
        cap_counts[c.capability_id] = cap_counts.get(c.capability_id, 0) + 1
    available = (
        ", ".join(
            c.key if cap_counts.get(c.capability_id, 0) > 1 else c.capability_id
            for c in plan.checks
        )
        or "none"
    )

    for token in tokens:
        matches = [c for c in plan.checks if c.capability_id == token or c.key == token]
        if not matches:
            return (
                [],
                f"Unknown check ID '{token}' in --exclude. Available checks: {available}",
            )
        if len(matches) > 1:
            match_keys = ", ".join(m.key for m in matches)
            return (
                [],
                f"Ambiguous check ID '{token}' matched multiple checks in plan: {match_keys}. "
                "Specify the exact check key.",
            )
        match = matches[0]
        if match.key not in seen_keys:
            seen_keys.add(match.key)
            resolved.append(match)

    return resolved, None


def _resolve_pending_recommendation_tokens(
    plan: Any,
    workflow: RecommendationReviewWorkflow,
    project_id: str,
    tokens: list[str] | tuple[str, ...] | None,
    *,
    flag_name: str,
) -> tuple[list[tuple[Any | None, Recommendation | None]], str | None]:
    """Match requested --approve-recommendation/--decline-recommendation IDs to plan checks/records."""
    cleaned = [str(item).strip() for item in (tokens or []) if str(item).strip()]
    if not cleaned:
        return [], None

    pending_checks = [c for c in plan.checks if c.state == "pending_recommendation"]
    pending_recs = workflow.rec_manager.list_pending_for_project(project_id)
    resolved: list[tuple[Any | None, Recommendation | None]] = []
    available = sorted(
        {*(c.capability_id for c in pending_checks), *(r.recommendation_id for r in pending_recs)}
    )
    avail_str = ", ".join(available) or "none"

    for token in cleaned:
        chk_matches = [c for c in pending_checks if c.capability_id == token or c.key == token]
        rec_matches = [
            r for r in pending_recs if r.recommendation_id == token or r.capability_id == token
        ]
        if not chk_matches and not rec_matches:
            return [], (
                f"Unknown pending recommendation '{token}' in {flag_name}. "
                f"Pending recommendations: {avail_str}"
            )
        chk = chk_matches[0] if chk_matches else None
        rec = rec_matches[0] if rec_matches else None
        if chk is None and rec is not None:
            chk = next((c for c in pending_checks if c.capability_id == rec.capability_id), None)
        if rec is None and chk is not None:
            rec = next((r for r in pending_recs if r.capability_id == chk.capability_id), None)
        resolved.append((chk, rec))
    return resolved, None


def approve_command(
    path: str | None = None,
    confirm_all: bool = False,
    show_plan: bool = False,
    workspace_path: Path | None = None,
    exclude_checks: list[str] | tuple[str, ...] | None = None,
    approve_recommendations: list[str] | tuple[str, ...] | None = None,
    decline_recommendations: list[str] | tuple[str, ...] | None = None,
    non_interactive: bool = False,
    quiet: bool = False,
    plan_selector: int | str | None = None,
    include_drafts: str | Path | None = None,
    actor_id: str = "cli-user",
    actor_source: str = "cli",
) -> dict[str, Any]:
    """CLI command for reviewing and approving checks."""
    import click

    if path is None:
        if non_interactive:
            return {
                "ok": False,
                "status": "invalid_usage",
                "exit_code": 2,
                "error": "Project path is required when prompting is disabled.",
                "data": {},
            }
        path = click.prompt("Project path", type=click.Path(exists=True))

    return approve_command_impl(
        path=path,
        confirm_all=confirm_all,
        show_plan=show_plan,
        workspace_path=workspace_path,
        exclude_checks=exclude_checks,
        approve_recommendations=approve_recommendations,
        decline_recommendations=decline_recommendations,
        non_interactive=non_interactive,
        quiet=quiet,
        plan_selector=plan_selector,
        include_drafts=include_drafts,
    )


def approve_command_impl(
    path: str,
    confirm_all: bool = False,
    show_plan: bool = False,
    workspace_path: Path | None = None,
    exclude_checks: list[str] | tuple[str, ...] | None = None,
    approve_recommendations: list[str] | tuple[str, ...] | None = None,
    decline_recommendations: list[str] | tuple[str, ...] | None = None,
    non_interactive: bool = False,
    quiet: bool = False,
    plan_selector: int | str | None = None,
    include_drafts: str | Path | None = None,
    actor_id: str = "cli-user",
    actor_source: str = "cli",
) -> dict[str, Any]:
    """Review and approve checks; high-risk checks await separate authorization."""
    import click

    from asta.draft_manifest import load_and_verify_draft_dir
    from asta.models import Project, resolve_workspace_path
    from asta.persistence import PersistenceManager

    def _say(message: str) -> None:
        if not quiet:
            click.echo(message)

    ws_path = workspace_path if workspace_path is not None else resolve_workspace_path()
    try:
        resolved_path = str(Path(path).resolve())
    except (OSError, ValueError):
        resolved_path = str(path)

    project = Project.load(path, ws_path) or Project.load(resolved_path, ws_path)
    if not project:
        msg = "Project not found. Run 'asta project add' first."
        _say(msg)
        return {
            "ok": False,
            "status": "not_found",
            "exit_code": 2,
            "error": msg,
            "data": {"project_path": resolved_path},
        }

    if getattr(project, "status", "active") == "archived":
        msg = f"Project '{project.name}' is archived and read-only. Update status to active before approving."
        _say(msg)
        return {
            "ok": False,
            "status": "blocked",
            "exit_code": 2,
            "error": msg,
            "data": {
                "project_id": project.id,
                "project_name": project.name,
                "project_status": "archived",
            },
        }

    plan = project.get_plan(ws_path, plan_selector)
    if plan is None:
        if plan_selector is not None:
            msg = f"Plan '{plan_selector}' not found for project '{project.name}'. Use 'asta plan --list' to inspect plans."
        else:
            msg = (
                "No saved plan found. Run 'asta plan <path> --types unit,integration' before approval."
            )
        _say(msg)
        return {
            "ok": False,
            "status": "not_found",
            "exit_code": 2,
            "error": msg,
            "data": {"project_id": project.id, "project_name": project.name},
        }
    if plan_selector is None and list(plan.scope_types) != list(project.scope.types):
        msg = "The saved plan scope is stale. Regenerate it with 'asta plan' before approval."
        _say(msg)
        return {
            "ok": False,
            "status": "stale_plan",
            "exit_code": 2,
            "error": msg,
            "data": {
                "project_id": project.id,
                "project_name": project.name,
                "plan_revision": plan.plan_revision,
            },
        }

    # M2d: Verify draft bundle if present in plan or passed via CLI
    provenance = plan.provenance if hasattr(plan, "provenance") else plan.get("provenance", {})
    plan_draft_dir = provenance.get("draft_dir") if isinstance(provenance, dict) else getattr(provenance, "draft_dir", None)
    plan_draft_bundle_sha256 = provenance.get("draft_bundle_sha256") if isinstance(provenance, dict) else getattr(provenance, "draft_bundle_sha256", None)

    # If CLI include_drafts is provided, it must match the plan's draft_dir
    if include_drafts is not None:
        resolved_req = str(Path(str(include_drafts)).resolve())
        if not plan_draft_dir or resolved_req != plan_draft_dir:
            msg = f"Draft directory mismatch: CLI provided {resolved_req} but plan was generated with {plan_draft_dir}"
            _say(msg)
            return {
                "ok": False,
                "status": "draft_mismatch",
                "exit_code": 2,
                "error": msg,
                "data": {"project_id": project.id, "project_name": project.name},
            }
        # Re-verify the draft directory against the plan's bundle SHA-256
        try:
            load_and_verify_draft_dir(Path(resolved_req), expected_bundle_sha256=plan_draft_bundle_sha256)
        except (ValueError, OSError) as exc:
            msg = f"Draft bundle verification failed: {exc}"
            _say(msg)
            return {
                "ok": False,
                "status": "tampered_drafts",
                "exit_code": 2,
                "error": msg,
                "data": {"project_id": project.id, "project_name": project.name},
            }
    elif plan_draft_dir:
        # Even without CLI flag, re-verify drafts if plan has them
        try:
            load_and_verify_draft_dir(Path(plan_draft_dir), expected_bundle_sha256=plan_draft_bundle_sha256)
        except (ValueError, OSError) as exc:
            msg = f"Draft bundle verification failed (plan has draft_dir): {exc}"
            _say(msg)
            return {
                "ok": False,
                "status": "tampered_drafts",
                "exit_code": 2,
                "error": msg,
                "data": {"project_id": project.id, "project_name": project.name},
            }

    old_hash = plan.content_hash
    excluded_targets, exclusion_err = _resolve_plan_check_exclusions(plan, exclude_checks)
    if exclusion_err:
        _say(exclusion_err)
        return {
            "ok": False,
            "status": "invalid_usage",
            "exit_code": 2,
            "error": exclusion_err,
            "data": {"project_id": project.id, "project_name": project.name},
        }

    from asta.planner_specs import extract_browser_from_check_key

    prev_visual_cfg: dict[str, Any] | None = None
    prev_browsers: list[str] = []
    for prev_chk in plan.checks:
        prev_spec = getattr(prev_chk, "execution_spec", None) or {}
        browser_val = prev_spec.get("browser") or extract_browser_from_check_key(prev_chk.key)
        if browser_val and str(browser_val) not in prev_browsers:
            prev_browsers.append(str(browser_val))
        if prev_visual_cfg is None and any(
            k in prev_spec
            for k in ("viewports", "themes", "responsive", "visual", "max_diff_ratio")
        ):
            prev_visual_cfg = {
                k: prev_spec[k]
                for k in (
                    "viewports",
                    "themes",
                    "responsive",
                    "responsive_checks",
                    "visual",
                    "max_diff_ratio",
                    "channel_tolerance",
                    "fail_on_missing_baseline",
                )
                if k in prev_spec
            }

    cap_counts: dict[str, int] = {}
    for chk in plan.checks:
        cap_counts[chk.capability_id] = cap_counts.get(chk.capability_id, 0) + 1
    newly_excluded_ids: list[str] = []
    for target_check in excluded_targets:
        if target_check.state != "excluded":
            newly_excluded_ids.append(
                target_check.key
                if cap_counts.get(target_check.capability_id, 0) > 1
                else target_check.capability_id
            )
            target_check.state = "excluded"
            target_check.reason = "Excluded by user during approval"
            target_check.execution_spec = {}

    registry = CapabilityRegistry()
    workflow = RecommendationReviewWorkflow(registry, ws_path)
    promoted_rec_ids: list[str] = []
    declined_rec_ids: list[str] = []
    promoted_cap_ids: list[str] = []

    if approve_recommendations or decline_recommendations:
        if show_plan:
            msg = "--approve-recommendation/--decline-recommendation cannot be combined with --show-plan."
            _say(msg)
            return {
                "ok": False,
                "status": "invalid_usage",
                "exit_code": 2,
                "error": msg,
                "data": {"project_id": project.id, "project_name": project.name},
            }
        approved_pairs, app_err = _resolve_pending_recommendation_tokens(
            plan,
            workflow,
            project.id,
            approve_recommendations,
            flag_name="--approve-recommendation",
        )
        if app_err:
            _say(app_err)
            return {
                "ok": False,
                "status": "invalid_usage",
                "exit_code": 2,
                "error": app_err,
                "data": {"project_id": project.id, "project_name": project.name},
            }
        declined_pairs, dec_err = _resolve_pending_recommendation_tokens(
            plan,
            workflow,
            project.id,
            decline_recommendations,
            flag_name="--decline-recommendation",
        )
        if dec_err:
            _say(dec_err)
            return {
                "ok": False,
                "status": "invalid_usage",
                "exit_code": 2,
                "error": dec_err,
                "data": {"project_id": project.id, "project_name": project.name},
            }

        risk_order = {"low": 0, "medium": 1, "high": 2, "critical": 3}
        approved_risk_rank = risk_order.get(str(plan.risk_approval or "low").lower(), 0)
        needs_rebind = False
        draft_override: Path | None = None

        for chk, rec in approved_pairs:
            if rec is not None:
                workflow.rec_manager.review_recommendation(
                    rec.recommendation_id, "approved", reviewer=actor_id
                )
                promoted_rec_ids.append(rec.recommendation_id)
                if rec.suggested_draft_dir and draft_override is None and not plan_draft_dir:
                    if include_drafts:
                        cand_dir = Path(rec.suggested_draft_dir).resolve()
                        if cand_dir == Path(include_drafts).resolve() and cand_dir.is_dir():
                            draft_override = cand_dir
            if chk is not None:
                chk_rank = risk_order.get(str(chk.risk_level or "low").lower(), 0)
                if chk_rank > approved_risk_rank:
                    chk.state = "awaiting_authorization"
                    chk.reason = (
                        f"Awaiting authorization: risk '{chk.risk_level}' exceeds approved risk_approval '{plan.risk_approval}'"
                    )
                    chk.execution_spec = {}
                else:
                    chk.state = "included"
                    chk.reason = "Promoted from pending recommendation via explicit human approval"
                    for tt in getattr(chk, "test_type", "").split(","):
                        if tt and tt not in plan.scope_types:
                            plan.scope_types.append(tt)
                            if hasattr(plan.provenance, "scope_types"):
                                plan.provenance.scope_types = list(plan.scope_types)
                    promoted_cap_ids.append(chk.capability_id)
                    needs_rebind = True

        for chk, rec in declined_pairs:
            if rec is not None:
                workflow.rec_manager.review_recommendation(
                    rec.recommendation_id, "declined", reviewer=actor_id
                )
                declined_rec_ids.append(rec.recommendation_id)
            if chk is not None and chk.state == "pending_recommendation":
                chk.state = "excluded"
                chk.reason = "Follow-up recommendation declined by user"
                chk.execution_spec = {}

        if needs_rebind:
            from asta.adapters.playwright_crawler import prepare_black_box_plan_inputs
            from asta.commands.plan import _resolve_api_plan_inputs, _resolve_auth_plan_inputs
            from asta.configuration import load_project_configuration
            from asta.planner import DeterministicPlanner

            cfg_data = load_project_configuration(Path(project.source_path)) or {}
            existing_target = getattr(project, "target_url", None)
            existing_service_sidecars: list[str] = []
            existing_sidecar: dict[str, Any] | None = None
            existing_pw_shard: str | None = None
            for prev_chk in plan.checks:
                prev_spec = getattr(prev_chk, "execution_spec", None) or {}
                if not existing_target and prev_spec.get("target_url"):
                    existing_target = str(prev_spec["target_url"])
                if not existing_service_sidecars and prev_spec.get("service_sidecars"):
                    existing_service_sidecars = list(prev_spec["service_sidecars"])
                if existing_sidecar is None and isinstance(prev_spec.get("sidecar"), dict):
                    existing_sidecar = dict(prev_spec["sidecar"])
                if existing_pw_shard is None and prev_spec.get("playwright_shard"):
                    existing_pw_shard = str(prev_spec["playwright_shard"])

            rebind_visual_cfg: dict[str, Any] | None = None
            if prev_visual_cfg is not None:
                rebind_visual_cfg = {
                    **prev_visual_cfg,
                    "browsers": prev_browsers or ["chromium"],
                }
            # Never invent visual config from current asta.toml at approve
            # time: the approver must bind only what the reviewed plan
            # contained. New [visual] config applies to the next plan.

            api_exec, _ = _resolve_api_plan_inputs(
                Path(project.source_path),
                cfg_data.get("api") or {},
                existing_target,
                None,
                project_runs_dir=project.get_runs_dir(ws_path),
                black_box_mode=(getattr(project, "intake_mode", "local") == "black_box"),
            )
            _, bb_execution_cfg = prepare_black_box_plan_inputs(
                ws_path, project, api_exec.get("target_url")
            )
            oracles_dir = ws_path / ".asta" / "projects" / project.id / "context" / "oracles.json"
            has_req_oracles = oracles_dir.is_file()
            prov = plan.provenance
            prev_full_suite = bool(
                prov.get("scoping_mode", "full") == "full"
                if isinstance(prov, dict)
                else getattr(prov, "scoping_mode", "full") == "full"
            )
            rebind_manifest: dict[str, Any] = {
                "allowed_targets": api_exec["allowed_targets"],
                "authorized_risks": [],
                "api_assertions": api_exec["assertions"],
                "api_execution": api_exec,
                "black_box_execution": bb_execution_cfg,
                "security_tools": (cfg_data.get("security") or {}).get("tools"),
                "security_fail_on_severity": (cfg_data.get("security") or {}).get(
                    "fail_on_severity", "high"
                ),
                "auth_session": _resolve_auth_plan_inputs(
                    cfg_data.get("auth") or {}, cfg_data.get("api") or {}
                ),
                "quality_gates": cfg_data.get("quality_gates") or {},
                "has_requirement_oracles": has_req_oracles,
                **(
                    {"service_sidecars": existing_service_sidecars}
                    if existing_service_sidecars
                    else {}
                ),
                **({"sidecar": existing_sidecar} if existing_sidecar is not None else {}),
                **({"playwright_shard": existing_pw_shard} if existing_pw_shard else {}),
                **({"visual_config": rebind_visual_cfg} if rebind_visual_cfg is not None else {}),
            }
            active_draft = Path(plan_draft_dir) if plan_draft_dir else draft_override
            if active_draft is not None:
                try:
                    expected_sha = (
                        plan_draft_bundle_sha256
                        if plan_draft_dir and active_draft == Path(plan_draft_dir)
                        else None
                    )
                    dm = load_and_verify_draft_dir(
                        active_draft, expected_bundle_sha256=expected_sha
                    )
                    rebind_manifest["draft_binding"] = {
                        "draft_dir": str(active_draft.resolve()),
                        "draft_file_hashes": dict(dm.all_file_hashes),
                        "draft_bundle_sha256": dm.bundle_sha256,
                        "files": [f.model_dump() for f in dm.files],
                    }
                    if hasattr(plan.provenance, "draft_dir"):
                        plan.provenance.draft_dir = str(active_draft.resolve())
                        plan.provenance.draft_bundle_sha256 = dm.bundle_sha256
                        plan.provenance.ai_off = False
                    plan.ai_off = False
                except (ValueError, OSError) as exc:
                    msg = f"Promoted recommendation draft bundle failed verification: {exc}"
                    _say(msg)
                    return {
                        "ok": False,
                        "status": "tampered_drafts",
                        "exit_code": 2,
                        "error": msg,
                        "data": {"project_id": project.id, "project_name": project.name},
                    }
            planner_inst = DeterministicPlanner(registry)
            plan.checks = planner_inst._expand_playwright_browsers(plan.checks, rebind_manifest)
            plan.checks = planner_inst._bind_execution_specs(
                project, plan.checks, rebind_manifest, full_suite=prev_full_suite
            )

    new_hash = (
        plan.recompute_content_hash()
        if (newly_excluded_ids or promoted_cap_ids or declined_rec_ids or promoted_rec_ids)
        else plan.content_hash
    )

    included = plan.get_included_checks()
    awaiting_auth = plan.get_awaiting_authorization_checks()
    excluded = plan.get_excluded_checks()
    blocked = plan.get_blocked_checks()
    unsupported = plan.get_unsupported_checks()
    pending_recs = [c for c in plan.checks if c.state == "pending_recommendation"]

    _say("--- Approval Review Plan ---")
    _say(f"Project: {plan.project_name}")
    _say(f"Plan Revision: {plan.plan_revision}")
    if getattr(plan, "plan_name", None):
        _say(f"Plan Name: {plan.plan_name}")
    _say(f"Content Hash: {plan.content_hash[:12]}...")
    _say(f"Scope Types: {', '.join(plan.scope_types)}")
    _say(f"Risk Approval: {plan.risk_approval}")
    _say(f"Execution: deterministic (AI never decides pass/fail); AI drafts bound: {not plan.ai_off}")
    # Check for draft bundle info
    draft_bundle_info = None
    for check in included:
        spec = getattr(check, "execution_spec", None) or {}
        if spec.get("draft_dir"):
            draft_bundle_info = {
                "draft_dir": spec.get("draft_dir"),
                "draft_bundle_sha256": spec.get("draft_bundle_sha256"),
            }
            break
    if draft_bundle_info:
        sha_prefix = draft_bundle_info["draft_bundle_sha256"][:12] if draft_bundle_info["draft_bundle_sha256"] else "unknown"
        _say(f"AI Draft Bundle: {draft_bundle_info['draft_dir']} (sha256={sha_prefix}..., expectation_source=ai_draft_human_approved)")
    _say(f"Included checks: {len(included)}")
    for check in included:
        _say(f"  [INCLUDED] {check.key}: {check.title} (risk={check.risk_level})")
        if getattr(check, "execution_spec", None):
            spec = check.execution_spec
            _say(
                f"    Adapter: {spec.get('adapter_id')}@{spec.get('adapter_version')} | "
                f"Selectors: {', '.join(spec.get('selectors', []))}"
            )
            _say(f"    Command: {' '.join(spec.get('command_argv', []))}")
            _say(
                f"    Network: disabled={not spec.get('network_policy', {}).get('enabled', False)} | "
                f"Limits: timeout={spec.get('limits', {}).get('timeout_seconds')}s, "
                f"memory={spec.get('limits', {}).get('memory_mb')}MB | "
                f"Oracle: {spec.get('expectation_source')}"
            )

    if awaiting_auth:
        _say(f"Awaiting separate authorization: {len(awaiting_auth)}")
        for check in awaiting_auth:
            _say(f"  [AWAITING AUTHORIZATION] {check.key}: {check.title} ({check.reason})")

    if excluded:
        _say(f"Excluded checks: {len(excluded)}")
        for check in excluded:
            _say(f"  [EXCLUDED] {check.capability_id} ({check.key}): {check.reason}")
    if blocked:
        _say(f"Blocked checks: {len(blocked)}")
    if unsupported:
        _say(f"Unsupported checks: {len(unsupported)}")
    if pending_recs:
        _say(f"Pending follow-up recommendations (not included until approved): {len(pending_recs)}")
        for check in pending_recs:
            _say(f"  [PENDING RECOMMENDATION] {check.capability_id}: {check.title} ({check.reason})")

    approved_caps = _dedupe_preserve_order([c.capability_id for c in included])
    approved_caps_set = set(approved_caps)
    excluded_caps = _dedupe_preserve_order(
        [c.capability_id for c in excluded if c.capability_id not in approved_caps_set]
    )
    approved_check_keys = _dedupe_preserve_order([c.key for c in included])
    approved_check_keys_set = set(approved_check_keys)
    excluded_check_keys = _dedupe_preserve_order(
        [c.key for c in excluded if c.key not in approved_check_keys_set]
    )

    base_data = {
        "project_id": project.id,
        "project_name": project.name,
        "plan_revision": plan.plan_revision,
        "plan_name": getattr(plan, "plan_name", None),
        "content_hash": new_hash,
        "previous_plan_hash": old_hash,
        "scope_types": list(plan.scope_types),
        "included_checks": approved_caps,
        "excluded_checks": excluded_caps,
        "approved_check_keys": approved_check_keys,
        "excluded_check_keys": excluded_check_keys,
        "newly_excluded_checks": list(newly_excluded_ids),
        "pending_recommendations": [c.capability_id for c in pending_recs],
        "approved_recommendations": list(promoted_rec_ids),
        "declined_recommendations": list(declined_rec_ids),
        "awaiting_authorization_checks": [c.capability_id for c in awaiting_auth],
        "blocked_checks": [c.capability_id for c in blocked],
        "unsupported_checks": [c.capability_id for c in unsupported],
    }

    if show_plan:
        _say("Plan shown without prompting for approval (--show-plan).")
        return {
            "ok": True,
            "status": "shown",
            "exit_code": 0,
            "data": {**base_data, "persisted": False},
        }

    if not included:
        msg = "No included checks to approve. Select a supported scope and regenerate the plan."
        _say(msg)
        return {
            "ok": False,
            "status": "no_included_checks",
            "exit_code": 2,
            "error": msg,
            "data": base_data,
        }

    if confirm_all:
        approved = True
    elif non_interactive:
        msg = "Approval confirmation required: pass --confirm-all when running non-interactively."
        _say(msg)
        return {
            "ok": False,
            "status": "confirmation_required",
            "exit_code": 2,
            "error": msg,
            "data": base_data,
        }
    else:
        approved = click.confirm(
            f"Approve {len(included)} included check(s)?",
            default=False,
        )

    if not approved:
        msg = "Approval declined; no approval binding recorded."
        _say(msg)
        return {
            "ok": False,
            "status": "declined",
            "exit_code": 2,
            "error": msg,
            "data": base_data,
        }

    if newly_excluded_ids or promoted_cap_ids or declined_rec_ids or promoted_rec_ids:
        for existing_binding in workflow.binding_manager.bindings.values():
            if (
                existing_binding.project_name == project.name
                and existing_binding.plan_revision == plan.plan_revision
                and existing_binding.valid
                and existing_binding.plan_content_hash != new_hash
            ):
                workflow.binding_manager.invalidate_binding(
                    existing_binding.binding_id,
                    f"Plan content hash changed due to approval review ({old_hash[:12]}... -> {new_hash[:12]}...)",
                )
        workflow._save_to_workspace()
        plan.save(ws_path, project.id)

    execution_bindings: dict[str, Any] = {}
    for c in included:
        if getattr(c, "execution_spec", None):
            execution_bindings.setdefault(c.capability_id, dict(c.execution_spec))
    from collections import Counter

    check_key_counts = Counter(
        c.key for c in included if getattr(c, "execution_spec", None)
    )
    check_key_bindings: dict[str, dict[str, Any]] = {}
    for c in included:
        if getattr(c, "execution_spec", None):
            binding_key = (
                f"{c.key}::{c.capability_id}" if check_key_counts[c.key] > 1 else c.key
            )
            check_key_bindings[binding_key] = dict(c.execution_spec)
    binding = workflow.create_approval_binding(
        plan=plan,
        project_name=project.name,
        scope_types=plan.scope_types,
        risk_approval=plan.risk_approval,
        approved_checks=approved_caps,
        excluded_checks=excluded_caps,
        reviewer=actor_id,
        source_path=str(Path(project.source_path).resolve()),
        execution_bindings=execution_bindings,
        project_id=project.id,
        check_key_bindings=check_key_bindings,
        approved_check_keys=approved_check_keys,
        excluded_check_keys=excluded_check_keys,
    )

    current_plan = project.get_current_plan(ws_path)
    if current_plan is None or current_plan.plan_revision == plan.plan_revision:
        project.checks_included = list(approved_caps)
        project.checks_excluded = list(excluded_caps)
        project.checks_blocked = _dedupe_preserve_order([c.capability_id for c in blocked])
        project.checks_unsupported = _dedupe_preserve_order([c.capability_id for c in unsupported])
        project.checks_awaiting_authorization = _dedupe_preserve_order(
            [c.capability_id for c in awaiting_auth]
        )
        if promoted_cap_ids:
            project.scope.types = list(plan.scope_types)
        project.save(ws_path)
        PersistenceManager(ws_path).sync_project_record(project)

    from asta.audit import AuditActorType, AuditEventType, AuditFacade, AuditSeverity

    audit = AuditFacade(ws_path / ".asta" / "asta.db")
    if newly_excluded_ids:
        audit.logger.log_event(
            event_type=AuditEventType.SCOPE_MODIFIED,
            severity=AuditSeverity.INFO,
            actor_type=AuditActorType.USER,
            actor_id=actor_id,
            actor_source=actor_source,
            entity_type="plan",
            entity_id=f"{project.id}:{plan.plan_revision}",
            action="exclude_checks",
            reason="User excluded check(s) during approval.",
            metadata={
                "excluded_checks": newly_excluded_ids,
                "all_excluded_checks": list(excluded_caps),
                "all_excluded_check_keys": list(excluded_check_keys),
                "previous_plan_hash": old_hash,
                "new_plan_hash": new_hash,
            },
        )
    audit.plan_approved(
        actor_id=actor_id,
        actor_source=actor_source,
        plan_id=f"{project.id}:{plan.plan_revision}",
        plan_hash=plan.content_hash,
        approved_checks=list(approved_caps),
        approved_recommendations=promoted_rec_ids,
        excluded_checks=list(excluded_caps),
        reason="User approved the exact persisted plan revision.",
    )

    _say(f"Approved {len(binding.approved_check_keys or binding.approved_checks)} check(s) (binding: {binding.binding_id})")
    if awaiting_auth:
        _say(f"  {len(awaiting_auth)} high-risk check(s) still await separate authorization.")

    return {
        "ok": True,
        "status": "approved",
        "exit_code": 0,
        "data": {
            **base_data,
            "binding_id": binding.binding_id,
            "approved_checks": list(binding.approved_checks),
            "persisted": True,
        },
    }


# ==============================================================================
# CLI Integration
# ==============================================================================

if __name__ == "__main__":
    import sys
    from pathlib import Path

    if len(sys.argv) > 1 and sys.argv[1] == "test":
        from asta.capability import CapabilityRegistry

        registry = CapabilityRegistry()
        manager = RecommendationManager(registry)
        print(f"RecommendationManager created with {len(registry.capabilities)} capabilities")
