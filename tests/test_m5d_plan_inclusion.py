"""M5d spec-flag checks must be included in the plan (manual-test regression).

User command shape: --types api,integration,security with
--db-check/--authz-check/--load-check/--dast-check/--iac-check included
none of the M5d checks. Spec-flag opt-in is the selection.
"""
from __future__ import annotations

import pytest

from asta.capability import CapabilityRegistry
from asta.models import (
    Project,
    ProjectConfig,
    ProjectCredentials,
    ProjectDependencies,
    ProjectProfile,
    ProjectScope,
)
from asta.planner import DeterministicPlanner

M5D_CAPS = {
    "db_migration", "authz_matrix", "load_performance",
    "dast_passive", "iac_config",
}


def _project(types, risk="high"):
    return Project(
        id="proj_m5d", name="polycalc-copy", source_path="/tmp/polycalc-copy",
        created_at="2027-01-02T00:00:00Z", updated_at="2027-01-02T00:00:00Z",
        profile=ProjectProfile(
            detected_type="python", language="python",
            frameworks=["FastAPI", "pytest"], manifests=["pyproject.toml"],
            test_commands=["pytest"], confidence=0.9),
        scope=ProjectScope(types=types, risk_approval=risk),
        config=ProjectConfig(timeout_seconds=300, max_workers=1),
        credentials=ProjectCredentials(), dependencies=ProjectDependencies(),
    )


def _manifest():
    def spec(kind):
        return {"checks": [{"id": f"{kind}-1", "kind": kind}]}
    return {
        "allowed_targets": ["http://sidecar:8000"],
        "authorized_risks": [],
        "api_execution": {"sidecar": {"enabled": True, "port": 8000,
                                      "start_cmd": "uvicorn backend.m5d_fixture:app"}},
        "service_sidecars": ["postgres"],
        "m5d": {k: spec(k) for k in ("db", "authz", "load", "dast", "iac")},
    }


def _plan(types, risk="high"):
    planner = DeterministicPlanner(CapabilityRegistry())
    project = _project(types, risk)
    return planner.create_plan(
        project=project, inspection_facts=[], project_scope=project.scope,
        authorization_manifest=_manifest(), plan_revision=1,
    )


@pytest.mark.parametrize("types", [
    ["api", "integration", "security"],  # user's exact command
    ["api", "integration"],              # manual script after fix
    ["unit"],                            # spec flag alone is the selection
])
def test_m5d_spec_checks_included_regardless_of_types(types):
    plan = _plan(types)
    states = {c.capability_id: c.state for c in plan.checks
              if c.capability_id in M5D_CAPS}
    assert set(states) == M5D_CAPS
    assert all(s == "included" for s in states.values()), states


def test_load_awaiting_authorization_when_risk_not_approved():
    plan = _plan(["api", "integration"], risk="medium")
    load = next(c for c in plan.checks
                if c.capability_id == "load_performance")
    assert load.state == "awaiting_authorization"
    assert "authorization" in load.reason.lower()


def test_no_specs_still_excluded_with_opt_in_reason():
    planner = DeterministicPlanner(CapabilityRegistry())
    project = _project(["api", "integration", "security"])
    plan = planner.create_plan(
        project=project, inspection_facts=[], project_scope=project.scope,
        authorization_manifest={"allowed_targets": ["http://sidecar:8000"],
                                "authorized_risks": []},
        plan_revision=1,
    )
    for cap in M5D_CAPS:
        check = next(c for c in plan.checks if c.capability_id == cap)
        assert check.state == "excluded", (cap, check.state)
        assert "opt-in" in check.reason
