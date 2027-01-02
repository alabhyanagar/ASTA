"""M6a manual regression: approved mobile checks must execute.

User run: plan --types unit --mobile-check specs/mobile.json included
android_mobile + ios_mobile, approve confirmed 5 checks, but run
executed only unit checks (total=3) and verdict was Passed — mobile
silently dropped by the executor scope filter (test_type system not
in selected types), and spec_selected was lost when bind_execution_specs
overwrote check.limits. Spec-flag opt-in is the selection (M5d lesson);
same latent bug covered for M5d checks.
"""
from __future__ import annotations

from pathlib import Path

from asta.adapters.manifest import AdapterRegistry
from asta.capability import CapabilityRegistry
from asta.models import Project, ProjectScope, project_add_command
from asta.planner import DeterministicPlanner
from asta.recommendation import RecommendationReviewWorkflow, approve_command_impl
from asta.worker.preflight import validate_approval_and_execution_bindings

MOBILE_MANIFEST = {
    "allowed_targets": [],
    "authorized_risks": [],
    "mobile": {
        "checks": [
            {"id": "android-main", "name": "Android main journey",
             "platform": "android", "app_id": "com.wdiodemoapp",
             "app_path": "app.apk",
             "steps": [{"action": "launch", "clear_state": True},
                       {"action": "assert_visible", "text": "Home"},
                       {"action": "screenshot", "name": "home"}]},
            {"id": "ios-main", "name": "iOS main journey",
             "platform": "ios", "app_id": "org.wdiodemoapp",
             "steps": [{"action": "launch"},
                       {"action": "assert_visible", "text": "Home"}]},
        ],
        "files": [],
    },
}


def _project(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    proj = tmp_path / "polycalc-copy"
    proj.mkdir()
    (proj / "app.apk").write_bytes(b"fake-apk")
    (proj / "pyproject.toml").write_text(
        '[project]\nname="x"\nversion="0.1.0"\n', encoding="utf-8")
    project = project_add_command(
        str(proj), scope_types=["unit"], risk_approval="high",
        confirm_ownership=True, workspace_path=ws)
    return project, proj, ws


def _validated_caps(tmp_path, manifest):
    project, proj, ws = _project(tmp_path)
    planner = DeterministicPlanner(CapabilityRegistry())
    plan = planner.create_plan(
        project=project, inspection_facts=[],
        project_scope=ProjectScope(types=["unit"], risk_approval="high"),
        authorization_manifest=manifest, plan_revision=1)
    plan.save(ws, project.id)
    project.selected_plan_revision = plan.plan_revision
    project.save(ws)
    res = approve_command_impl(
        path=str(proj), confirm_all=True, workspace_path=ws,
        non_interactive=True, quiet=True)
    assert res["ok"] is True, res
    wf = RecommendationReviewWorkflow(CapabilityRegistry(), ws)
    binding = wf.binding_manager.get_binding_for_plan(
        project.name, plan.plan_revision, plan.content_hash)
    assert binding is not None
    validated = validate_approval_and_execution_bindings(
        project=Project.load(project.id, ws), plan=plan, binding=binding,
        selected_types=["unit"], adapter_registry=AdapterRegistry())
    return plan, {c.capability_id for c in validated}


def test_mobile_checks_execute_regardless_of_types(tmp_path):
    plan, caps = _validated_caps(tmp_path, MOBILE_MANIFEST)
    included = {c.capability_id for c in plan.get_included_checks()}
    assert {"android_mobile", "ios_mobile"} <= included
    # The bug: validated (to-execute) set dropped both mobile checks.
    assert {"android_mobile", "ios_mobile"} <= caps


def test_m5d_checks_execute_regardless_of_types(tmp_path):
    checks = {
        "db": {"id": "d1", "name": "db", "kind": "db",
               "up_command": ["python", "migrate.py", "up"]},
        "authz": {"id": "a1", "name": "authz", "kind": "authz",
                  "personas": [{"name": "anon"}],
                  "resources": [{"target": "/x", "expect": {"anon": "deny"}}]},
        "load": {"id": "l1", "name": "load", "kind": "load", "users": 5},
        "dast": {"id": "s1", "name": "dast", "kind": "dast"},
        "iac": {"id": "i1", "name": "iac", "kind": "iac",
                "paths": ["Dockerfile.m5d"]},
    }
    manifest = {
        "allowed_targets": ["http://sidecar:8000"],
        "authorized_risks": [],
        "api_execution": {"sidecar": {"enabled": True, "port": 8000,
                                      "start_cmd": "uvicorn app:app"}},
        "service_sidecars": ["postgres"],
        "m5d": {k: {"checks": [v]} for k, v in checks.items()},
    }
    plan, caps = _validated_caps(tmp_path, manifest)
    m5d = {"db_migration", "authz_matrix", "load_performance",
           "dast_passive", "iac_config"}
    assert m5d <= {c.capability_id for c in plan.get_included_checks()}
    assert m5d <= caps
