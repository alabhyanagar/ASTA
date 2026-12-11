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
import re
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
from asta.models import Project, ProjectScope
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

        # Apply user scope filtering
        checks = self._apply_scope_filter(checks, project_scope)

        # Resolve non-overlapping pytest selectors and bind execution details
        checks = self._bind_execution_specs(
            project,
            checks,
            authorization_manifest,
            changed_mapping=changed_mapping,
            changed_result=changed_result,
            full_suite=full_suite,
        )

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
        )

        # Compute content hash
        content_hash = self._compute_content_hash(checks, provenance)

        # Create plan
        gen_at = (
            provenance.generated_at
            if hasattr(provenance, "generated_at")
            else provenance["generated_at"]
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
            ai_off=True,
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
        return PlanProvenance(
            generated_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            generated_by="asta-planner",
            scope_types=scope_types,
            plan_revision=plan_revision,
            evidence_sources=evidence_sources,
            policy_version="1.0",
            ai_off=True,
            changed_since_ref=changed_ref,
            changed_since_resolved=changed_resolved,
            changed_files=changed_files,
            uncertain_files=uncertain_files,
            scoping_mode=scoping_mode,
            quality_gates=dict(quality_gates) if quality_gates else None,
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
        from asta.adapters.dotnet_test_adapter import (
            DOTNET_TEST_ADAPTER_MANIFEST,
            DotNetTestAdapter,
        )
        from asta.adapters.go_test_adapter import GOTEST_ADAPTER_MANIFEST, GoTestAdapter
        from asta.adapters.httpx_adapter import HTTPX_ADAPTER_MANIFEST
        from asta.adapters.jest_adapter import JEST_ADAPTER_MANIFEST, JestAdapter
        from asta.adapters.junit_adapter import JUNIT_ADAPTER_MANIFEST, JUnitAdapter
        from asta.adapters.manifest import PYTEST_ADAPTER_MANIFEST
        from asta.adapters.playwright_adapter import PLAYWRIGHT_ADAPTER_MANIFEST, PlaywrightAdapter
        from asta.adapters.pytest_adapter import PytestAdapter
        from asta.adapters.schemathesis_adapter import SCHEMATHESIS_ADAPTER_MANIFEST
        from asta.adapters.security_adapter import (
            SECURITY_ADAPTER_MANIFEST,
            TOOL_CAPABILITY,
            SecurityAdapter,
        )

        authorization_manifest = authorization_manifest or {}
        api = authorization_manifest.get("api_execution") or {}
        sidecar_cfg = dict(api.get("sidecar") or {})
        service_sidecars = sorted(
            {
                str(s).strip().lower()
                for s in (authorization_manifest.get("service_sidecars") or [])
                if str(s).strip()
            }
        )
        source_path = Path(project.source_path)
        resolved_source = str(source_path.resolve()) if project.source_path else ""
        adapter = PytestAdapter(PYTEST_ADAPTER_MANIFEST)

        included_pytest = {
            c.capability_id: c
            for c in checks
            if c.adapter_id == "pytest_adapter" and c.state == "included"
        }

        selector_plan = self._resolve_pytest_selectors(source_path, set(included_pytest.keys()))

        # ASTA-212 --changed-since scoping helpers. Narrowing is finalized here
        # (inside execution_spec) so it is content-hash and approval bound.
        scoping_active = (
            changed_mapping is not None and changed_result is not None and not full_suite
        )
        scoping_uncertain = bool(
            scoping_active and getattr(changed_mapping, "uncertain_files", None)
        )

        def _changed_since_spec(mode: str, impacted_for_check: list[str]) -> dict[str, Any] | None:
            if changed_result is None:
                return None
            return {
                "base_ref": changed_result.base_ref,
                "resolved_ref": changed_result.resolved_ref,
                "changed_files": list(changed_result.changed_files),
                "impacted_files": sorted(impacted_for_check),
                "uncertain_files": list(getattr(changed_mapping, "uncertain_files", []) or []),
                "mode": mode,
            }

        def _exclude_unimpacted(check_obj: PlanCheck, spec: dict[str, Any] | None) -> None:
            check_obj.state = "excluded"
            check_obj.reason = (
                f"No impacted tests for changes since {changed_result.base_ref}."
            )
            check_obj.execution_spec = {"changed_since": spec} if spec else {}

        def _expand_pytest_selectors(sels: list[str], ignores: list[str]) -> set[str]:
            expanded: set[str] = set()
            for sel in sels:
                target = source_path / sel
                if target.is_dir():
                    for candidate in sorted(target.rglob("*.py")):
                        if candidate.is_file():
                            expanded.add(candidate.relative_to(source_path).as_posix())
                elif target.is_file():
                    expanded.add(Path(sel).as_posix())
            for ignore in ignores:
                target = source_path / ignore
                if target.is_dir():
                    for candidate in sorted(target.rglob("*.py")):
                        if candidate.is_file():
                            expanded.discard(candidate.relative_to(source_path).as_posix())
                else:
                    expanded.discard(Path(ignore).as_posix())
            return expanded

        timeout_ceiling = min(
            int(getattr(project.config, "timeout_seconds", 300) or 300),
            PYTEST_ADAPTER_MANIFEST.limits.timeout_seconds,
        )

        for check in checks:
            if check.adapter_id in {"httpx_adapter", "schemathesis_adapter"}:
                if check.state != "included":
                    continue
                manifest = (
                    SCHEMATHESIS_ADAPTER_MANIFEST
                    if check.adapter_id == "schemathesis_adapter"
                    else HTTPX_ADAPTER_MANIFEST
                )
                target_url = api.get("target_url")
                allowed_targets = list(api.get("allowed_targets") or [])
                if not target_url or not allowed_targets:
                    check.state = "blocked"
                    check.reason = "Blocked: API checks require an explicitly configured and approved target URL."
                    continue
                if check.adapter_id == "schemathesis_adapter" and not api.get("openapi_spec"):
                    check.state = "blocked"
                    check.reason = "Blocked: Schemathesis requires an OpenAPI specification inside the project source."
                    continue
                if (authorization_manifest.get("auth_session") or {}).get("mode") == "storage_state":
                    check.state = "blocked"
                    check.reason = (
                        "Blocked: storage_state auth sessions apply to Playwright checks; "
                        "API checks require header_token or token_exchange."
                    )
                    continue
                if check.adapter_id == "httpx_adapter" and not api.get("assertions"):
                    check.state = "not_applicable"
                    check.reason = "Not applicable: no HTTPX API assertions are configured."
                    continue

                limits_dict = {
                    "timeout_seconds": manifest.limits.timeout_seconds,
                    "cpu_cores": manifest.limits.cpu_cores,
                    "memory_mb": manifest.limits.memory_mb,
                    "disk_mb": manifest.limits.disk_mb,
                    "max_processes": manifest.limits.max_processes,
                    "output_mb": manifest.limits.output_mb,
                }
                check.target = target_url
                check.limits = dict(limits_dict)
                spec_payload: dict[str, Any] = {
                    "schema_version": "1.0",
                    "adapter_id": manifest.adapter_id,
                    "adapter_version": manifest.adapter_version,
                    "tool_name": manifest.tool_name,
                    "tool_versions": {
                        manifest.tool_name: manifest.tool_version,
                        "httpx": "0.28.1",
                        "python": manifest.supported_runtime,
                    },
                    "command_argv": [
                        "python",
                        "-m",
                        "asta.worker.api_worker",
                        "--input",
                        "/workspace/outputs/api_input.json",
                    ],
                    "source_path": resolved_source,
                    "target": target_url,
                    "target_url": target_url,
                    "openapi_spec": api.get("openapi_spec"),
                    "openapi_sha256": api.get("openapi_sha256"),
                    "assertions": (
                        api.get("assertions", []) if check.adapter_id == "httpx_adapter" else []
                    ),
                    "max_operations": api.get("max_operations", 20),
                    "credential_reference": api.get("credential_reference"),
                    "credential_settings": {
                        "header": api.get("credential_header", "Authorization"),
                        "prefix": api.get("credential_prefix", "Bearer "),
                    },
                    "network_policy": {
                        "enabled": True,
                        "allowed_targets": allowed_targets,
                        "allowed_hosts": list(api.get("allowed_hosts") or []),
                        "allow_dns": True,
                        "allow_private_targets": bool(api.get("allow_private_targets", False)),
                        "allow_loopback_targets": bool(api.get("allow_loopback_targets", False)),
                    },
                    "limits": limits_dict,
                    "expectation_source": (
                        "formal_specification"
                        if check.adapter_id == "schemathesis_adapter"
                        else "user_criteria"
                    ),
                    "evidence_requirements": ["adapter_output", "request_response_evidence"],
                }
                _auth = authorization_manifest.get("auth_session")
                if isinstance(_auth, dict) and _auth.get("mode"):
                    # Reference-only session binding (ASTA-214): hashed into
                    # the plan and exact-match approval bound; never a secret.
                    spec_payload["auth_session"] = dict(_auth)
                    if _auth.get("credential_reference"):
                        spec_payload["credential_reference"] = _auth["credential_reference"]
                    spec_payload["credential_settings"] = {
                        "header": _auth.get("header", "Authorization"),
                        "prefix": _auth.get("prefix", "Bearer "),
                    }
                if sidecar_cfg.get("enabled"):
                    spec_payload["sidecar"] = sidecar_cfg
                if service_sidecars:
                    spec_payload["service_sidecars"] = service_sidecars
                check.execution_spec = spec_payload
                continue

            if check.adapter_id == "pytest_adapter":
                if check.capability_id in selector_plan:
                    sel_info = selector_plan[check.capability_id]
                    if sel_info.get("unsupported_reason"):
                        check.state = "unsupported"
                        check.reason = sel_info["unsupported_reason"]
                        continue
                    selectors = list(sel_info["selectors"])
                    ignore_paths = list(sel_info.get("ignore_paths", []))
                else:
                    selectors = (
                        ["tests/integration"]
                        if check.capability_id == "pytest_integration"
                        else ["tests"]
                    )
                    ignore_paths = []

                if check.state != "included":
                    continue

                pytest_scoping_spec = None
                if scoping_active:
                    if scoping_uncertain:
                        pytest_scoping_spec = _changed_since_spec(
                            "uncertain_fallback", list(changed_mapping.impacted_files)
                        )
                    else:
                        expanded = _expand_pytest_selectors(selectors, ignore_paths)
                        impacted_py = sorted(
                            f
                            for f in changed_mapping.impacted_files
                            if f.endswith(".py") and f in expanded
                        )
                        if not impacted_py:
                            _exclude_unimpacted(
                                check, _changed_since_spec("impacted", impacted_py)
                            )
                            continue
                        selectors = impacted_py
                        ignore_paths = []
                        pytest_scoping_spec = _changed_since_spec("impacted", impacted_py)
                elif changed_result is not None and full_suite:
                    pytest_scoping_spec = _changed_since_spec(
                        "full_suite", list(getattr(changed_mapping, "impacted_files", []) or [])
                    )

                candidate_level = None
                if check.capability_id == "pytest_unit":
                    candidate_level = "unit"
                elif check.capability_id == "pytest_integration":
                    candidate_level = "integration"
                elif check.capability_id == "pytest_regression":
                    candidate_level = "regression"
                elif check.capability_id == "pytest_system":
                    candidate_level = "system"

                test_level = (
                    candidate_level
                    if candidate_level and self._selectors_use_marker(source_path, selectors, candidate_level)
                    else None
                )

                limits_dict = {
                    "timeout_seconds": timeout_ceiling,
                    "cpu_cores": PYTEST_ADAPTER_MANIFEST.limits.cpu_cores,
                    "memory_mb": PYTEST_ADAPTER_MANIFEST.limits.memory_mb,
                    "disk_mb": PYTEST_ADAPTER_MANIFEST.limits.disk_mb,
                    "max_processes": PYTEST_ADAPTER_MANIFEST.limits.max_processes,
                    "output_mb": PYTEST_ADAPTER_MANIFEST.limits.output_mb,
                }
                command_argv = adapter.build_command(
                    selectors=selectors,
                    ignore_paths=ignore_paths,
                    test_level=test_level,
                )
                check.limits = dict(limits_dict)
                spec_payload = {
                    "schema_version": "1.0",
                    "adapter_id": PYTEST_ADAPTER_MANIFEST.adapter_id,
                    "adapter_version": PYTEST_ADAPTER_MANIFEST.adapter_version,
                    "tool_name": PYTEST_ADAPTER_MANIFEST.tool_name,
                    "tool_versions": {
                        "pytest": PYTEST_ADAPTER_MANIFEST.tool_version,
                        "python": PYTEST_ADAPTER_MANIFEST.supported_runtime,
                    },
                    "command_argv": command_argv,
                    "selectors": selectors,
                    "ignore_paths": ignore_paths,
                    "source_path": resolved_source,
                    "target": check.target or "local",
                    "network_policy": {
                        "enabled": False,
                        "allowed_hosts": [],
                        "allow_dns": False,
                    },
                    "limits": limits_dict,
                    "expectation_source": "existing_test",
                    "evidence_requirements": [
                        "exit_code",
                        "stdout",
                        "stderr",
                        "junit_xml",
                        "pytest_version",
                    ],
                }
                if service_sidecars and check.capability_id in {"pytest_integration", "pytest_system"}:
                    spec_payload["service_sidecars"] = service_sidecars
                if sidecar_cfg.get("enabled") and check.capability_id == "pytest_system":
                    spec_payload["sidecar"] = sidecar_cfg
                if pytest_scoping_spec is not None:
                    spec_payload["changed_since"] = pytest_scoping_spec
                check.execution_spec = spec_payload
                continue

            if check.adapter_id == "security_adapter":
                if check.state != "included":
                    continue
                tool = next(
                    (t for t, cap in TOOL_CAPABILITY.items() if cap == check.capability_id),
                    None,
                )
                if tool is None:
                    check.state = "unsupported"
                    check.reason = f"No security tool bound for capability '{check.capability_id}'."
                    continue
                enabled_tools = authorization_manifest.get("security_tools")
                # None = unset (all tools); [] = explicitly none enabled.
                if enabled_tools is not None and tool not in enabled_tools:
                    check.state = "excluded"
                    check.reason = (
                        f"Security tool '{tool}' not enabled in [security].tools configuration."
                    )
                    continue
                requirement_path = "/workspace/source/requirements.txt"
                if tool == "pip-audit" and not (source_path / "requirements.txt").exists():
                    check.state = "not_applicable"
                    check.reason = (
                        "Not applicable: pip-audit requires requirements.txt in the project root."
                    )
                    continue
                if tool == "osv-scanner":
                    lockfile_names = (
                        "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "go.sum",
                        "poetry.lock", "Pipfile.lock", "Cargo.lock",
                    )
                    found_lock = any(
                        (source_path / name).exists() for name in lockfile_names
                    )
                    if not found_lock:
                        check.state = "not_applicable"
                        check.reason = (
                            "Not applicable: osv-scanner requires a supported lockfile "
                            "(package-lock.json, yarn.lock, go.sum, poetry.lock, ...)."
                        )
                        continue
                sec_adapter = SecurityAdapter(SECURITY_ADAPTER_MANIFEST)
                limits_dict = {
                    "timeout_seconds": min(
                        timeout_ceiling, SECURITY_ADAPTER_MANIFEST.limits.timeout_seconds
                    ),
                    "cpu_cores": SECURITY_ADAPTER_MANIFEST.limits.cpu_cores,
                    "memory_mb": SECURITY_ADAPTER_MANIFEST.limits.memory_mb,
                    "disk_mb": SECURITY_ADAPTER_MANIFEST.limits.disk_mb,
                    "max_processes": SECURITY_ADAPTER_MANIFEST.limits.max_processes,
                    "output_mb": SECURITY_ADAPTER_MANIFEST.limits.output_mb,
                }
                check.limits = dict(limits_dict)
                check.execution_spec = {
                    "schema_version": "1.0",
                    "adapter_id": SECURITY_ADAPTER_MANIFEST.adapter_id,
                    "adapter_version": SECURITY_ADAPTER_MANIFEST.adapter_version,
                    "tool_name": "security",
                    "tool": tool,
                    "tool_versions": {tool: SECURITY_ADAPTER_MANIFEST.tool_version},
                    "command_argv": sec_adapter.build_command(
                        tool=tool, requirement_path=requirement_path
                    ),
                    "selectors": ["."],
                    "ignore_paths": [],
                    "source_path": resolved_source,
                    "target": "local",
                    "output_path": sec_adapter.output_path_for(tool),
                    "fail_on_severity": str(
                        authorization_manifest.get("security_fail_on_severity") or "high"
                    ),
                    "network_policy": {"enabled": False, "allowed_hosts": [], "allow_dns": False},
                    "limits": limits_dict,
                    "expectation_source": "existing_test",
                    "evidence_requirements": ["exit_code", "stdout", "stderr", "scan_report"],
                }
                continue

            if check.state != "included":
                continue

            if check.adapter_id == "jest_adapter":
                pkg_rel, js_runner, js_selectors, js_ignores = self._resolve_js_selectors(
                    source_path, integration=(check.capability_id == "jest_integration")
                )
                if not js_selectors:
                    check.state = "unsupported"
                    check.reason = "No non-overlapping Jest/Vitest selectors found."
                    continue
                jest_scoping_spec = None
                if scoping_active and not scoping_uncertain:
                    def _to_pkg_rel(rel: str, _pkg_rel: str = pkg_rel) -> str | None:
                        if _pkg_rel in {"", "."}:
                            return rel
                        prefix = f"{_pkg_rel}/"
                        return rel[len(prefix) :] if rel.startswith(prefix) else None

                    impacted_js = sorted(
                        r
                        for r in (
                            _to_pkg_rel(f) for f in changed_mapping.impacted_files
                        )
                        if r is not None and r in js_selectors
                    )
                    if not impacted_js:
                        _exclude_unimpacted(check, _changed_since_spec("impacted", impacted_js))
                        continue
                    js_selectors = impacted_js
                    jest_scoping_spec = _changed_since_spec("impacted", impacted_js)
                elif scoping_active and scoping_uncertain:
                    jest_scoping_spec = _changed_since_spec(
                        "uncertain_fallback", list(changed_mapping.impacted_files)
                    )
                elif changed_result is not None and full_suite:
                    jest_scoping_spec = _changed_since_spec(
                        "full_suite", list(getattr(changed_mapping, "impacted_files", []) or [])
                    )
                js_adapter = JestAdapter(JEST_ADAPTER_MANIFEST)
                # Vitest needs a coverage provider package in the target
                # project; without one, --coverage would break the run
                # instead of reporting "not measured" (ASTA-210/I7).
                js_coverage = True
                if js_runner == "vitest":
                    js_coverage = self._js_coverage_supported(source_path, pkg_rel)
                limits_dict = {
                    "timeout_seconds": min(timeout_ceiling, JEST_ADAPTER_MANIFEST.limits.timeout_seconds),
                    "cpu_cores": JEST_ADAPTER_MANIFEST.limits.cpu_cores,
                    "memory_mb": JEST_ADAPTER_MANIFEST.limits.memory_mb,
                    "disk_mb": JEST_ADAPTER_MANIFEST.limits.disk_mb,
                    "max_processes": JEST_ADAPTER_MANIFEST.limits.max_processes,
                    "output_mb": JEST_ADAPTER_MANIFEST.limits.output_mb,
                }
                workdir = "/workspace/source" if pkg_rel in {"", "."} else f"/workspace/source/{pkg_rel}"
                check.limits = dict(limits_dict)
                spec_payload = {
                    "schema_version": "1.0",
                    "adapter_id": JEST_ADAPTER_MANIFEST.adapter_id,
                    "adapter_version": JEST_ADAPTER_MANIFEST.adapter_version,
                    "tool_name": js_runner,
                    "runner": js_runner,
                    "tool_versions": {js_runner: JEST_ADAPTER_MANIFEST.tool_version},
                    "command_argv": js_adapter.build_command(
                        selectors=js_selectors,
                        ignore_paths=js_ignores,
                        runner=js_runner,
                        coverage=js_coverage,
                    ),
                    "selectors": js_selectors,
                    "ignore_paths": js_ignores,
                    "workdir": workdir,
                    "package_dir": pkg_rel or ".",
                    "source_path": resolved_source,
                    "target": check.target or "local",
                    "network_policy": {"enabled": False, "allowed_hosts": [], "allow_dns": False},
                    "limits": limits_dict,
                    "expectation_source": "existing_test",
                    "evidence_requirements": ["exit_code", "stdout", "stderr", "junit_xml"],
                }
                if service_sidecars and check.capability_id == "jest_integration":
                    spec_payload["service_sidecars"] = service_sidecars
                if jest_scoping_spec is not None:
                    spec_payload["changed_since"] = jest_scoping_spec
                check.execution_spec = spec_payload
                continue

            if check.adapter_id == "go_test_adapter":
                go_rel = self._resolve_subproject_dir(source_path, ("go.mod",))
                go_selectors = ["./..."]
                go_scoping_spec = None
                if scoping_active and not scoping_uncertain:
                    go_dirs = sorted(
                        {
                            str(Path(f).parent.as_posix())
                            for f in changed_mapping.impacted_files
                            if f.endswith("_test.go")
                        }
                    )
                    rel_dirs = []
                    for d in go_dirs:
                        if go_rel in {"", "."}:
                            rel_dirs.append(d)
                        elif d == go_rel or d.startswith(f"{go_rel}/"):
                            rel_dirs.append(d[len(go_rel) + 1 :] if d != go_rel else ".")
                    go_selectors = sorted(
                        {"./..." if d in {".", ""} else f"./{d}/..." for d in rel_dirs}
                    )
                    if not go_selectors:
                        _exclude_unimpacted(check, _changed_since_spec("impacted", []))
                        continue
                    go_scoping_spec = _changed_since_spec("impacted", list(changed_mapping.impacted_files))
                elif scoping_active and scoping_uncertain:
                    go_scoping_spec = _changed_since_spec(
                        "uncertain_fallback", list(changed_mapping.impacted_files)
                    )
                elif changed_result is not None and full_suite:
                    go_scoping_spec = _changed_since_spec(
                        "full_suite", list(getattr(changed_mapping, "impacted_files", []) or [])
                    )
                go_adapter = GoTestAdapter(GOTEST_ADAPTER_MANIFEST)
                limits_dict = {
                    "timeout_seconds": min(timeout_ceiling, GOTEST_ADAPTER_MANIFEST.limits.timeout_seconds),
                    "cpu_cores": GOTEST_ADAPTER_MANIFEST.limits.cpu_cores,
                    "memory_mb": GOTEST_ADAPTER_MANIFEST.limits.memory_mb,
                    "disk_mb": GOTEST_ADAPTER_MANIFEST.limits.disk_mb,
                    "max_processes": GOTEST_ADAPTER_MANIFEST.limits.max_processes,
                    "output_mb": GOTEST_ADAPTER_MANIFEST.limits.output_mb,
                }
                workdir = "/workspace/source" if go_rel in {"", "."} else f"/workspace/source/{go_rel}"
                check.limits = dict(limits_dict)
                check.execution_spec = {
                    "schema_version": "1.0",
                    "adapter_id": GOTEST_ADAPTER_MANIFEST.adapter_id,
                    "adapter_version": GOTEST_ADAPTER_MANIFEST.adapter_version,
                    "tool_name": GOTEST_ADAPTER_MANIFEST.tool_name,
                    "tool_versions": {"go": GOTEST_ADAPTER_MANIFEST.tool_version},
                    "command_argv": go_adapter.build_command(selectors=go_selectors),
                    "selectors": go_selectors,
                    **({"changed_since": go_scoping_spec} if go_scoping_spec else {}),
                    "ignore_paths": [],
                    "workdir": workdir,
                    "package_dir": go_rel or ".",
                    "source_path": resolved_source,
                    "target": check.target or "local",
                    "network_policy": {"enabled": False, "allowed_hosts": [], "allow_dns": False},
                    "limits": limits_dict,
                    "expectation_source": "existing_test",
                    "evidence_requirements": ["exit_code", "stdout", "stderr"],
                }
                continue

            if check.adapter_id == "junit_adapter":
                java_rel = self._resolve_subproject_dir(
                    source_path, ("pom.xml", "build.gradle", "build.gradle.kts")
                )
                java_adapter = JUnitAdapter(JUNIT_ADAPTER_MANIFEST)
                limits_dict = {
                    "timeout_seconds": min(timeout_ceiling, JUNIT_ADAPTER_MANIFEST.limits.timeout_seconds),
                    "cpu_cores": JUNIT_ADAPTER_MANIFEST.limits.cpu_cores,
                    "memory_mb": JUNIT_ADAPTER_MANIFEST.limits.memory_mb,
                    "disk_mb": JUNIT_ADAPTER_MANIFEST.limits.disk_mb,
                    "max_processes": JUNIT_ADAPTER_MANIFEST.limits.max_processes,
                    "output_mb": JUNIT_ADAPTER_MANIFEST.limits.output_mb,
                }
                workdir = "/workspace/source" if java_rel in {"", "."} else f"/workspace/source/{java_rel}"
                check.limits = dict(limits_dict)
                check.execution_spec = {
                    "schema_version": "1.0",
                    "adapter_id": JUNIT_ADAPTER_MANIFEST.adapter_id,
                    "adapter_version": JUNIT_ADAPTER_MANIFEST.adapter_version,
                    "tool_name": JUNIT_ADAPTER_MANIFEST.tool_name,
                    "tool_versions": {"junit": JUNIT_ADAPTER_MANIFEST.tool_version},
                    "command_argv": java_adapter.build_command(selectors=["."]),
                    "selectors": ["."],
                    **(
                        {
                            "changed_since": _changed_since_spec(
                                "full_suite" if full_suite else "uncertain_fallback",
                                list(getattr(changed_mapping, "impacted_files", []) or []),
                            )
                        }
                        if changed_result is not None
                        else {}
                    ),
                    "ignore_paths": [],
                    "workdir": workdir,
                    "package_dir": java_rel or ".",
                    "source_path": resolved_source,
                    "target": check.target or "local",
                    "network_policy": {"enabled": False, "allowed_hosts": [], "allow_dns": False},
                    "limits": limits_dict,
                    "expectation_source": "existing_test",
                    "evidence_requirements": ["exit_code", "stdout", "stderr", "junit_xml"],
                }
                continue

            if check.adapter_id == "dotnet_test_adapter":
                dotnet_rel = self._resolve_subproject_dir(source_path, ("*.sln", "*.csproj"))
                dotnet_adapter = DotNetTestAdapter(DOTNET_TEST_ADAPTER_MANIFEST)
                limits_dict = {
                    "timeout_seconds": min(timeout_ceiling, DOTNET_TEST_ADAPTER_MANIFEST.limits.timeout_seconds),
                    "cpu_cores": DOTNET_TEST_ADAPTER_MANIFEST.limits.cpu_cores,
                    "memory_mb": DOTNET_TEST_ADAPTER_MANIFEST.limits.memory_mb,
                    "disk_mb": DOTNET_TEST_ADAPTER_MANIFEST.limits.disk_mb,
                    "max_processes": DOTNET_TEST_ADAPTER_MANIFEST.limits.max_processes,
                    "output_mb": DOTNET_TEST_ADAPTER_MANIFEST.limits.output_mb,
                }
                workdir = "/workspace/source" if dotnet_rel in {"", "."} else f"/workspace/source/{dotnet_rel}"
                check.limits = dict(limits_dict)
                check.execution_spec = {
                    "schema_version": "1.0",
                    "adapter_id": DOTNET_TEST_ADAPTER_MANIFEST.adapter_id,
                    "adapter_version": DOTNET_TEST_ADAPTER_MANIFEST.adapter_version,
                    "tool_name": DOTNET_TEST_ADAPTER_MANIFEST.tool_name,
                    "tool_versions": {"dotnet": DOTNET_TEST_ADAPTER_MANIFEST.tool_version},
                    "command_argv": dotnet_adapter.build_command(selectors=["."]),
                    "selectors": ["."],
                    **(
                        {
                            "changed_since": _changed_since_spec(
                                "full_suite" if full_suite else "uncertain_fallback",
                                list(getattr(changed_mapping, "impacted_files", []) or []),
                            )
                        }
                        if changed_result is not None
                        else {}
                    ),
                    "ignore_paths": [],
                    "workdir": workdir,
                    "package_dir": dotnet_rel or ".",
                    "source_path": resolved_source,
                    "target": check.target or "local",
                    "network_policy": {"enabled": False, "allowed_hosts": [], "allow_dns": False},
                    "limits": limits_dict,
                    "expectation_source": "existing_test",
                    "evidence_requirements": ["exit_code", "stdout", "stderr", "trx"],
                }
                continue

            if check.adapter_id == "playwright_adapter":
                target_url = api.get("target_url")
                allowed_targets = list(api.get("allowed_targets") or [])
                if not target_url or not allowed_targets:
                    check.state = "blocked"
                    check.reason = "Blocked: Playwright checks require --target-url or --sidecar target authorization."
                    continue
                if (authorization_manifest.get("auth_session") or {}).get("mode") in {
                    "header_token",
                    "token_exchange",
                }:
                    check.state = "blocked"
                    check.reason = (
                        "Blocked: header_token/token_exchange auth applies to API checks; "
                        "Playwright checks require storage_state sessions."
                    )
                    continue
                pw_rel = self._resolve_subproject_dir(
                    source_path, ("playwright.config.ts", "playwright.config.js", "playwright.config.mjs")
                )
                pw_selectors = ["."]
                pw_scoping_spec = None
                if scoping_active and not scoping_uncertain:
                    def _to_pw_rel(rel: str, _pw_rel: str = pw_rel) -> str | None:
                        if _pw_rel in {"", "."}:
                            return rel
                        prefix = f"{_pw_rel}/"
                        return rel[len(prefix) :] if rel.startswith(prefix) else None

                    impacted_pw = sorted(
                        r
                        for r in (_to_pw_rel(f) for f in changed_mapping.impacted_files)
                        if r is not None
                        and (".spec." in r or ".test." in r)
                        and (
                            source_path / pw_rel / r
                        ).exists()
                    )
                    if not impacted_pw:
                        _exclude_unimpacted(check, _changed_since_spec("impacted", impacted_pw))
                        continue
                    pw_selectors = impacted_pw
                    pw_scoping_spec = _changed_since_spec("impacted", impacted_pw)
                elif scoping_active and scoping_uncertain:
                    pw_scoping_spec = _changed_since_spec(
                        "uncertain_fallback", list(changed_mapping.impacted_files)
                    )
                elif changed_result is not None and full_suite:
                    pw_scoping_spec = _changed_since_spec(
                        "full_suite", list(getattr(changed_mapping, "impacted_files", []) or [])
                    )
                pw_adapter = PlaywrightAdapter(PLAYWRIGHT_ADAPTER_MANIFEST)
                _pw_shard = authorization_manifest.get("playwright_shard")
                if _pw_shard is not None:
                    from asta.adapters.manifest import ManifestValidationError

                    try:
                        pw_adapter.build_command(selectors=["."], shard=str(_pw_shard))
                    except ManifestValidationError as _shard_exc:
                        check.state = "blocked"
                        check.reason = f"Blocked: invalid Playwright shard '{_pw_shard}': {_shard_exc}"
                        continue
                limits_dict = {
                    "timeout_seconds": min(timeout_ceiling, PLAYWRIGHT_ADAPTER_MANIFEST.limits.timeout_seconds),
                    "cpu_cores": PLAYWRIGHT_ADAPTER_MANIFEST.limits.cpu_cores,
                    "memory_mb": PLAYWRIGHT_ADAPTER_MANIFEST.limits.memory_mb,
                    "disk_mb": PLAYWRIGHT_ADAPTER_MANIFEST.limits.disk_mb,
                    "max_processes": PLAYWRIGHT_ADAPTER_MANIFEST.limits.max_processes,
                    "output_mb": PLAYWRIGHT_ADAPTER_MANIFEST.limits.output_mb,
                }
                workdir = "/workspace/source" if pw_rel in {"", "."} else f"/workspace/source/{pw_rel}"
                check.target = target_url
                check.limits = dict(limits_dict)
                spec_payload = {
                    "schema_version": "1.0",
                    "adapter_id": PLAYWRIGHT_ADAPTER_MANIFEST.adapter_id,
                    "adapter_version": PLAYWRIGHT_ADAPTER_MANIFEST.adapter_version,
                    "tool_name": "playwright",
                    "tool_versions": {"playwright": PLAYWRIGHT_ADAPTER_MANIFEST.tool_version},
                    "command_argv": pw_adapter.build_command(
                        selectors=pw_selectors,
                        accessibility=(check.capability_id == "playwright_accessibility"),
                        shard=(str(_pw_shard) if _pw_shard is not None else None),
                    ),
                    "selectors": pw_selectors,
                    **({"changed_since": pw_scoping_spec} if pw_scoping_spec else {}),
                    "ignore_paths": [],
                    "workdir": workdir,
                    "package_dir": pw_rel or ".",
                    "source_path": resolved_source,
                    "target": target_url,
                    "target_url": target_url,
                    "network_policy": {
                        "enabled": True,
                        "allowed_targets": allowed_targets,
                        "allowed_hosts": list(api.get("allowed_hosts") or []),
                        "allow_dns": True,
                        "allow_private_targets": bool(api.get("allow_private_targets", False)),
                        "allow_loopback_targets": bool(api.get("allow_loopback_targets", False)),
                    },
                    "limits": limits_dict,
                    "expectation_source": "existing_test",
                    "evidence_requirements": ["exit_code", "stdout", "stderr", "junit_xml"],
                }
                _pw_auth = authorization_manifest.get("auth_session")
                if isinstance(_pw_auth, dict) and _pw_auth.get("mode"):
                    bound_auth = dict(_pw_auth)
                    if bound_auth.get("mode") == "storage_state":
                        # Fixed scratch delivery path; file itself is ephemeral
                        # and never stored as evidence (ASTA-214).
                        bound_auth["storage_state_path"] = "/workspace/outputs/storageState.json"
                    spec_payload["auth_session"] = bound_auth
                if sidecar_cfg.get("enabled"):
                    spec_payload["sidecar"] = sidecar_cfg
                if service_sidecars:
                    spec_payload["service_sidecars"] = service_sidecars
                check.execution_spec = spec_payload
                continue

        return checks

    @staticmethod
    def _resolve_subproject_dir(source_path: Path, filenames: tuple[str, ...]) -> str:
        """Return safe relative subproject directory containing the first matching manifest."""
        if not source_path.exists() or not source_path.is_dir():
            return "."
        ignore_dirs = {".git", ".venv", "venv", "node_modules", ".asta", "dist", "build"}
        for pattern in filenames:
            matches = sorted(
                m
                for m in source_path.rglob(pattern)
                if m.is_file()
                and not any(part in ignore_dirs for part in m.relative_to(source_path).parts)
            )
            if matches:
                rel_dir = matches[0].parent.relative_to(source_path).as_posix()
                return "." if rel_dir in {"", "."} else rel_dir
        return "."

    @staticmethod
    def _selectors_use_marker(source_path: Path, selectors: list[str], marker: str) -> bool:
        """Return True when selected test files actually reference `@pytest.mark.<marker>`."""
        if not source_path.exists() or not source_path.is_dir():
            return False
        pattern = re.compile(rf"\bmark\.{re.escape(marker)}\b")
        ignore_dirs = {".git", ".venv", "venv", "__pycache__", ".pytest_cache", ".ruff_cache", ".asta", "node_modules"}
        for sel in selectors:
            rel_sel = sel.split("::", 1)[0]
            target = source_path if rel_sel in {"", "."} else (source_path / rel_sel)
            if target.is_file():
                candidates = [target]
            elif target.is_dir():
                candidates = [p for p in target.rglob("*.py") if not any(part in ignore_dirs for part in p.parts)]
            else:
                candidates = []
            for file_path in candidates:
                try:
                    if pattern.search(file_path.read_text(encoding="utf-8", errors="ignore")):
                        return True
                except OSError:
                    continue
        return False

    @staticmethod
    def _resolve_js_selectors(
        source_path: Path, *, integration: bool = False
    ) -> tuple[str, str, list[str], list[str]]:
        """Resolve workdir, runner (vitest/jest), and non-overlapping JS/TS test selectors."""
        if not source_path.exists() or not source_path.is_dir():
            return ".", "jest", [], []
        ignore_dirs = {".git", ".venv", "venv", "node_modules", ".asta", "dist", "build"}
        pkg_dirs: list[Path] = []
        for pattern in ("vitest.config.ts", "vitest.config.js", "vitest.config.mts", "jest.config.js", "jest.config.ts"):
            for m in sorted(source_path.rglob(pattern)):
                if m.is_file() and not any(part in ignore_dirs for part in m.relative_to(source_path).parts):
                    if m.parent not in pkg_dirs:
                        pkg_dirs.append(m.parent)
        pkg_root = pkg_dirs[0] if pkg_dirs else source_path
        rel_pkg = pkg_root.relative_to(source_path).as_posix()
        rel_pkg = "." if rel_pkg in {"", "."} else rel_pkg

        is_vitest = any(
            (pkg_root / cfg).exists()
            for cfg in ("vitest.config.ts", "vitest.config.js", "vitest.config.mts", "vitest.config.mjs")
        )
        runner = "vitest" if is_vitest else "jest"

        patterns = ("*.test.js", "*.test.jsx", "*.test.ts", "*.test.tsx", "*.spec.js", "*.spec.ts")
        test_files = sorted(
            {
                p
                for pat in patterns
                for p in pkg_root.rglob(pat)
                if p.is_file() and not any(part in ignore_dirs for part in p.relative_to(pkg_root).parts)
            }
        )
        int_files = [
            p
            for p in test_files
            if any(part.lower() in {"integration", "integrations"} for part in p.relative_to(pkg_root).parts[:-1])
            or "integration" in p.stem.lower()
        ]
        unit_files = [p for p in test_files if p not in int_files]

        selected = int_files if integration else unit_files
        if not selected and not integration and test_files:
            selected = test_files
        selectors = sorted(p.relative_to(pkg_root).as_posix() for p in selected)
        return rel_pkg, runner, selectors, []

    @staticmethod
    def _js_coverage_supported(source_path: Path, pkg_rel: str) -> bool:
        """True when the target project declares a Vitest coverage provider."""
        pkg_dir = source_path if pkg_rel in {"", "."} else source_path / pkg_rel
        manifest_path = pkg_dir / "package.json"
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        deps: dict = {}
        for key in ("dependencies", "devDependencies"):
            section = data.get(key)
            if isinstance(section, dict):
                deps.update(section)
        return any(str(name).startswith("@vitest/coverage") for name in deps)

    @staticmethod
    def _resolve_pytest_selectors(
        source_path: Path,
        included_caps: set[str],
    ) -> dict[str, dict[str, Any]]:
        """Compute non-overlapping test selectors for unit and integration pytest checks."""
        if not included_caps:
            return {}

        if not source_path.exists() or not source_path.is_dir():
            result: dict[str, dict[str, Any]] = {}
            if "pytest_unit" in included_caps:
                result["pytest_unit"] = {"selectors": ["tests"], "ignore_paths": []}
            if "pytest_integration" in included_caps:
                result["pytest_integration"] = {
                    "selectors": ["tests/integration"],
                    "ignore_paths": [],
                }
            return result

        ignore_dirs = {
            ".git",
            ".venv",
            "venv",
            "__pycache__",
            ".pytest_cache",
            ".ruff_cache",
            ".asta",
            "node_modules",
        }
        all_tests: list[Path] = []
        for path in sorted(source_path.rglob("*.py")):
            rel = path.relative_to(source_path)
            if any(part in ignore_dirs for part in rel.parts):
                continue
            name = rel.name
            if name.startswith("test_") or name.endswith("_test.py"):
                all_tests.append(rel)

        integration_files = [
            rel
            for rel in all_tests
            if any(part.lower() == "integration" for part in rel.parts[:-1])
            or "integration" in rel.name.lower()
        ]
        unit_files = [rel for rel in all_tests if rel not in integration_files]

        unit_dir_exists = (source_path / "tests" / "unit").is_dir()
        int_dir_exists = (source_path / "tests" / "integration").is_dir()
        tests_dir_exists = (source_path / "tests").is_dir()

        def _all_under(files: list[Path], prefix: str) -> bool:
            return bool(files) and all(
                f.as_posix().startswith(prefix.rstrip("/") + "/") for f in files
            )

        result = {}
        if "pytest_unit" in included_caps and "pytest_integration" in included_caps:
            if (
                unit_dir_exists
                and _all_under(unit_files, "tests/unit")
                and int_dir_exists
                and _all_under(integration_files, "tests/integration")
            ):
                result["pytest_unit"] = {"selectors": ["tests/unit"], "ignore_paths": []}
                result["pytest_integration"] = {
                    "selectors": ["tests/integration"],
                    "ignore_paths": [],
                }
            elif (
                int_dir_exists
                and _all_under(integration_files, "tests/integration")
                and tests_dir_exists
                and _all_under(unit_files, "tests")
            ):
                result["pytest_unit"] = {
                    "selectors": ["tests"],
                    "ignore_paths": ["tests/integration"],
                }
                result["pytest_integration"] = {
                    "selectors": ["tests/integration"],
                    "ignore_paths": [],
                }
            elif unit_files and integration_files:
                result["pytest_unit"] = {
                    "selectors": sorted(f.as_posix() for f in unit_files),
                    "ignore_paths": [],
                }
                result["pytest_integration"] = {
                    "selectors": sorted(f.as_posix() for f in integration_files),
                    "ignore_paths": [],
                }
            else:
                # Cannot separate non-overlapping test sets; keep suite once to avoid duplicate execution.
                single_sel = ["tests"] if tests_dir_exists else ["."]
                result["pytest_unit"] = {"selectors": single_sel, "ignore_paths": []}
                result["pytest_integration"] = {
                    "unsupported_reason": (
                        "Cannot separate integration tests from unit suite into non-overlapping selectors; "
                        "representing the suite once under pytest_unit to prevent duplicate execution."
                    )
                }
        elif "pytest_unit" in included_caps:
            if unit_dir_exists and _all_under(unit_files, "tests/unit"):
                result["pytest_unit"] = {"selectors": ["tests/unit"], "ignore_paths": []}
            elif (
                int_dir_exists
                and _all_under(integration_files, "tests/integration")
                and tests_dir_exists
                and _all_under(unit_files, "tests")
            ):
                result["pytest_unit"] = {
                    "selectors": ["tests"],
                    "ignore_paths": ["tests/integration"],
                }
            elif unit_files and integration_files:
                result["pytest_unit"] = {
                    "selectors": sorted(f.as_posix() for f in unit_files),
                    "ignore_paths": [],
                }
            elif tests_dir_exists:
                result["pytest_unit"] = {"selectors": ["tests"], "ignore_paths": []}
            elif all_tests:
                result["pytest_unit"] = {
                    "selectors": sorted(f.as_posix() for f in all_tests),
                    "ignore_paths": [],
                }
            else:
                result["pytest_unit"] = {"selectors": ["."], "ignore_paths": []}
        elif "pytest_integration" in included_caps:
            if int_dir_exists and _all_under(integration_files, "tests/integration"):
                result["pytest_integration"] = {
                    "selectors": ["tests/integration"],
                    "ignore_paths": [],
                }
            elif integration_files:
                result["pytest_integration"] = {
                    "selectors": sorted(f.as_posix() for f in integration_files),
                    "ignore_paths": [],
                }
            else:
                result["pytest_integration"] = {
                    "unsupported_reason": "No distinct integration test selector found."
                }
        return result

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
