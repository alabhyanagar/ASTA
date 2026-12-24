"""Task 5 tests: [visual] schema, dual-keyed ApprovalBinding, and multi-browser matrix planning."""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pytest
from click.testing import CliRunner
from pydantic import ValidationError

from asta.adapters.manifest import AdapterRegistry
from asta.api.schemas import PlanCreateRequest
from asta.capability import CapabilityRegistry
from asta.cli import cli
from asta.commands.diff import _diff_runs
from asta.inspection import inspect_project
from asta.mcp_server import AstaMCPService
from asta.models import (
    Project,
    ProjectConfig,
    ProjectCredentials,
    ProjectDependencies,
    ProjectProfile,
    ProjectScope,
    project_add_command,
)
from asta.planner import DeterministicPlanner, observe_and_propose_next_plan
from asta.recommendation import (
    ApprovalBinding,
    RecommendationReviewWorkflow,
    approve_command_impl,
)
from asta.schema import ASTA_TOML_SCHEMA, load_toml
from asta.worker.preflight import PreflightError, validate_approval_and_execution_bindings


def _base_toml_dict(visual: dict | None = None) -> dict:
    doc = {
        "schema_version": 1,
        "project": {"name": "demo", "source": "."},
        "scope": {"types": ["ui"], "risk_approval": "high"},
        "execution": {"timeout_seconds": 120, "max_workers": 2},
    }
    if visual is not None:
        doc["visual"] = visual
    return doc


def _make_playwright_project(tmp_path: Path) -> tuple[Project, Path, Path]:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    proj_dir = tmp_path / "web_app"
    proj_dir.mkdir(parents=True, exist_ok=True)
    (proj_dir / "playwright.config.ts").write_text("export default {};\n", encoding="utf-8")
    (proj_dir / "app.spec.ts").write_text("// stub\n", encoding="utf-8")
    (proj_dir / "package.json").write_text(
        json.dumps({"name": "web-app", "devDependencies": {"@playwright/test": "^1.49.0"}}),
        encoding="utf-8",
    )
    project = project_add_command(
        str(proj_dir),
        scope_types=["ui"],
        risk_approval="high",
        confirm_ownership=True,
        workspace_path=ws,
    )
    return project, proj_dir, ws


def _make_black_box_project(tmp_path: Path) -> tuple[Project, Path]:
    ws = tmp_path / "ws_bb"
    ws.mkdir(parents=True, exist_ok=True)
    project = project_add_command(
        "https://example.test",
        scope_types=["ui"],
        risk_approval="high",
        confirm_ownership=True,
        black_box=True,
        workspace_path=ws,
    )
    return project, ws


def _pw_facts(proj_dir: Path | None = None) -> list[dict]:
    if proj_dir is not None:
        return list(inspect_project(str(proj_dir)).to_dict()["facts"])
    return [
        {"category": "language", "name": "typescript", "confidence": "high", "evidence": ["package.json"]},
        {"category": "language", "name": "primary", "value": "typescript", "confidence": "high", "evidence": []},
        {"category": "framework", "name": "playwright", "confidence": "high", "evidence": ["playwright.config.ts"]},
        {"category": "tool", "name": "playwright.config.ts", "confidence": "high", "evidence": ["playwright.config.ts"]},
        {"category": "test_file", "name": "javascript test files", "value": "1", "confidence": "high", "evidence": ["app.spec.ts"]},
    ]


def _build_ui_plan(
    project: Project,
    *,
    visual_config: dict | None = None,
    plan_revision: int = 1,
    scope_types: list[str] | None = None,
    facts: list[dict] | None = None,
):
    auth = {
        "allowed_targets": ["https://example.test"],
        "authorized_risks": ["low", "medium", "high"],
        "api_execution": {
            "target_url": "https://example.test/",
            "allowed_targets": ["https://example.test"],
            "allowed_hosts": ["https://example.test"],
            "allow_private_targets": False,
            "allow_loopback_targets": False,
        },
    }
    if visual_config is not None:
        auth["visual_config"] = visual_config
    planner = DeterministicPlanner(CapabilityRegistry())
    scope = ProjectScope(types=scope_types or ["ui"], risk_approval="high")
    return planner.create_plan(
        project=project,
        inspection_facts=facts if facts is not None else _pw_facts(Path(project.source_path)),
        project_scope=scope,
        authorization_manifest=auth,
        plan_revision=plan_revision,
    )


def _sample_visual_config(**overrides) -> dict:
    cfg = {
        "browsers": ["chromium", "firefox", "webkit"],
        "viewports": [
            {"name": "mobile", "width": 390, "height": 844},
            {"name": "tablet", "width": 768, "height": 1024},
            {"name": "desktop", "width": 1280, "height": 720},
        ],
        "themes": ["light", "dark"],
        "responsive": True,
        "responsive_checks": [
            "horizontal_overflow",
            "element_overlap",
            "clipped_text",
            "contrast_low",
        ],
        "visual": True,
        "max_diff_ratio": 0.005,
        "channel_tolerance": 8,
        "fail_on_missing_baseline": False,
    }
    cfg.update(overrides)
    return cfg


def test_visual_schema_accepts_valid_config() -> None:
    doc = _base_toml_dict(
        {
            "enabled": True,
            "browsers": ["chromium", "firefox", "webkit"],
            "viewports": ["mobile", "tablet", "desktop", "1440x900"],
            "themes": ["light", "dark"],
            "max_diff_ratio": 0.005,
            "channel_tolerance": 8,
            "fail_on_missing_baseline": False,
            "responsive_checks": [
                "horizontal_overflow",
                "element_overlap",
                "clipped_text",
                "contrast_low",
            ],
        }
    )
    jsonschema.Draft7Validator(ASTA_TOML_SCHEMA).validate(doc)


@pytest.mark.parametrize(
    "bad_visual",
    [
        {"unknown_key": True},
        {"browsers": ["safari"]},
        {"browsers": []},
        {"browsers": ["chromium", "chromium"]},
        {"viewports": []},
        {"viewports": ["widescreen"]},
        {"themes": []},
        {"themes": ["sepia"]},
        {"themes": ["light", "light"]},
        {"max_diff_ratio": 1.01},
        {"max_diff_ratio": -0.01},
        {"channel_tolerance": 256},
        {"channel_tolerance": -1},
        {"channel_tolerance": 8.5},
        {"responsive_checks": []},
        {"responsive_checks": ["bogus_defect"]},
    ],
)
def test_visual_schema_rejects_invalid_config(bad_visual: dict) -> None:
    validator = jsonschema.Draft7Validator(ASTA_TOML_SCHEMA)
    assert list(validator.iter_errors(_base_toml_dict(bad_visual)))


def test_resolve_visual_config_rejects_empty_overrides_and_empty_responsive_checks() -> None:
    from asta.planner_specs import resolve_visual_config

    assert resolve_visual_config(None) is None

    for base_cfg in (None, {"enabled": True}):
        with pytest.raises(ValueError, match="browser"):
            resolve_visual_config(base_cfg, browsers=[])
        with pytest.raises(ValueError, match="viewport"):
            resolve_visual_config(base_cfg, viewports=[])
        with pytest.raises(ValueError, match="theme"):
            resolve_visual_config(base_cfg, themes=[])

    with pytest.raises(ValueError, match="responsive_checks"):
        resolve_visual_config({"responsive_checks": []}, responsive=True)


def test_load_toml_rejects_out_of_bounds_viewport(tmp_path: Path) -> None:
    cfg_path = tmp_path / "asta.toml"
    cfg_path.write_text(
        """
schema_version = 1

[project]
name = "demo"
source = "."

[scope]
types = ["ui"]
risk_approval = "high"

[execution]
timeout_seconds = 120
max_workers = 1

[visual]
enabled = true
viewports = ["100x100"]
""".strip(),
        encoding="utf-8",
    )
    cfg, errors = load_toml(cfg_path)
    assert cfg is None
    assert errors
    assert any("viewport" in err.lower() for err in errors)


def test_default_plan_keeps_legacy_playwright_key_and_spec(tmp_path: Path) -> None:
    project, _proj_dir, _ws = _make_playwright_project(tmp_path)
    plan = _build_ui_plan(project, visual_config=None)
    included = plan.get_included_checks()
    pw_checks = [c for c in included if c.capability_id == "playwright_ui"]
    assert len(pw_checks) == 1
    assert pw_checks[0].key == "Check(test_level=ui, capability=playwright_ui)"
    assert "browser" not in pw_checks[0].execution_spec
    assert "viewports" not in pw_checks[0].execution_spec


def test_single_chromium_with_visual_keeps_legacy_key_and_binds_policy(tmp_path: Path) -> None:
    project, _proj_dir, _ws = _make_playwright_project(tmp_path)
    vcfg = _sample_visual_config(browsers=["chromium"])
    plan = _build_ui_plan(project, visual_config=vcfg)
    pw_checks = [c for c in plan.get_included_checks() if c.capability_id == "playwright_ui"]
    assert len(pw_checks) == 1
    assert pw_checks[0].key == "Check(test_level=ui, capability=playwright_ui)"
    spec = pw_checks[0].execution_spec
    assert spec["browser"] == "chromium"
    for field in (
        "browser",
        "viewports",
        "themes",
        "responsive",
        "responsive_checks",
        "visual",
        "max_diff_ratio",
        "channel_tolerance",
        "fail_on_missing_baseline",
    ):
        assert field in spec
    assert not any(arg.startswith("--viewport") for arg in spec["command_argv"])
    assert "baseline_hash" not in spec
    assert "baseline_hashes" not in spec


def test_single_non_default_browser_includes_browser_in_key(tmp_path: Path) -> None:
    project, _proj_dir, _ws = _make_playwright_project(tmp_path)
    vcfg = _sample_visual_config(browsers=["firefox"])
    plan = _build_ui_plan(project, visual_config=vcfg)
    pw_checks = [c for c in plan.get_included_checks() if c.capability_id == "playwright_ui"]
    assert len(pw_checks) == 1
    assert pw_checks[0].key == "Check(test_level=ui, capability=playwright_ui, browser=firefox)"
    assert pw_checks[0].execution_spec["browser"] == "firefox"


def test_matrix_plan_approve_and_preflight_three_browsers(tmp_path: Path) -> None:
    project, proj_dir, ws = _make_playwright_project(tmp_path)
    vcfg = _sample_visual_config()
    plan = _build_ui_plan(project, visual_config=vcfg)
    plan.save(ws, project.id)
    project.selected_plan_revision = plan.plan_revision
    project.save(ws)

    pw_checks = [c for c in plan.get_included_checks() if c.capability_id == "playwright_ui"]
    assert len(pw_checks) == 3
    keys = [c.key for c in pw_checks]
    assert keys == [
        "Check(test_level=ui, capability=playwright_ui, browser=chromium)",
        "Check(test_level=ui, capability=playwright_ui, browser=firefox)",
        "Check(test_level=ui, capability=playwright_ui, browser=webkit)",
    ]
    assert [c.execution_spec["browser"] for c in pw_checks] == [
        "chromium",
        "firefox",
        "webkit",
    ]
    for c in pw_checks:
        assert not any("--viewport" in str(arg) for arg in c.execution_spec["command_argv"])
    assert len(plan.content_hash) == 64

    # Policy change changes plan content_hash
    plan_tighter = _build_ui_plan(
        project, visual_config=_sample_visual_config(max_diff_ratio=0.001)
    )
    assert plan_tighter.content_hash != plan.content_hash

    res = approve_command_impl(
        path=str(proj_dir),
        confirm_all=True,
        workspace_path=ws,
        non_interactive=True,
        quiet=True,
    )
    assert res["ok"] is True

    reloaded_project = Project.load(project.id, ws)
    assert reloaded_project is not None
    assert reloaded_project.checks_included.count("playwright_ui") == 1

    wf = RecommendationReviewWorkflow(CapabilityRegistry(), ws)
    binding = wf.binding_manager.get_binding_for_plan(
        reloaded_project.name, plan.plan_revision, plan.content_hash
    )
    assert binding is not None
    assert binding.approved_checks.count("playwright_ui") == 1
    assert binding.approved_check_keys == keys
    assert set(binding.check_key_bindings.keys()) == set(keys)

    validated = validate_approval_and_execution_bindings(
        project=reloaded_project,
        plan=plan,
        binding=binding,
        selected_types=["ui"],
        adapter_registry=AdapterRegistry(),
    )
    assert [c.key for c in validated] == keys


def test_tampering_one_browser_max_diff_ratio_fails_preflight(tmp_path: Path) -> None:
    project, proj_dir, ws = _make_playwright_project(tmp_path)
    plan = _build_ui_plan(project, visual_config=_sample_visual_config())
    plan.save(ws, project.id)
    project.selected_plan_revision = plan.plan_revision
    project.save(ws)

    assert approve_command_impl(
        path=str(proj_dir), confirm_all=True, workspace_path=ws, non_interactive=True, quiet=True
    )["ok"]

    wf = RecommendationReviewWorkflow(CapabilityRegistry(), ws)
    binding = wf.binding_manager.get_binding_for_plan(
        project.name, plan.plan_revision, plan.content_hash
    )
    assert binding is not None

    # Tamper only firefox's max_diff_ratio
    ff = next(c for c in plan.get_included_checks() if c.execution_spec.get("browser") == "firefox")
    ff.execution_spec["max_diff_ratio"] = 0.99

    with pytest.raises(PreflightError, match="firefox|execution specification"):
        validate_approval_and_execution_bindings(
            project=project,
            plan=plan,
            binding=binding,
            selected_types=["ui"],
            adapter_registry=AdapterRegistry(),
        )


@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("browser", "safari"),
        ("viewports", [{"name": "tiny", "width": 50, "height": 50}]),
        ("viewports", []),
        ("themes", ["sepia"]),
        ("themes", []),
        ("max_diff_ratio", 1.5),
        ("channel_tolerance", 300),
        ("responsive_checks", ["invalid_check"]),
    ],
)
def test_preflight_validates_visual_fields_even_when_bound(
    tmp_path: Path, field: str, bad_value: object
) -> None:
    project, proj_dir, ws = _make_playwright_project(tmp_path)
    plan = _build_ui_plan(project, visual_config=_sample_visual_config(browsers=["chromium"]))
    chk = next(c for c in plan.get_included_checks() if c.capability_id == "playwright_ui")
    chk.execution_spec[field] = bad_value
    plan.recompute_content_hash()
    plan.save(ws, project.id)
    project.selected_plan_revision = plan.plan_revision
    project.save(ws)

    assert approve_command_impl(
        path=str(proj_dir), confirm_all=True, workspace_path=ws, non_interactive=True, quiet=True
    )["ok"]
    wf = RecommendationReviewWorkflow(CapabilityRegistry(), ws)
    binding = wf.binding_manager.get_binding_for_plan(
        project.name, plan.plan_revision, plan.content_hash
    )
    with pytest.raises(PreflightError):
        validate_approval_and_execution_bindings(
            project=project,
            plan=plan,
            binding=binding,
            selected_types=["ui"],
            adapter_registry=AdapterRegistry(),
        )


def test_partial_approval_excludes_only_firefox_check_key(tmp_path: Path) -> None:
    project, proj_dir, ws = _make_playwright_project(tmp_path)
    plan = _build_ui_plan(project, visual_config=_sample_visual_config())
    plan.save(ws, project.id)
    project.selected_plan_revision = plan.plan_revision
    project.save(ws)

    firefox_key = "Check(test_level=ui, capability=playwright_ui, browser=firefox)"
    chromium_key = "Check(test_level=ui, capability=playwright_ui, browser=chromium)"
    webkit_key = "Check(test_level=ui, capability=playwright_ui, browser=webkit)"

    # Ambiguous capability_id exclusion must be rejected
    ambig = approve_command_impl(
        path=str(proj_dir),
        confirm_all=True,
        workspace_path=ws,
        exclude_checks=["playwright_ui"],
        non_interactive=True,
        quiet=True,
    )
    assert ambig["ok"] is False

    res = approve_command_impl(
        path=str(proj_dir),
        confirm_all=True,
        workspace_path=ws,
        exclude_checks=[firefox_key],
        non_interactive=True,
        quiet=True,
    )
    assert res["ok"] is True

    reloaded_plan = project.get_current_plan(ws)
    assert reloaded_plan is not None
    wf = RecommendationReviewWorkflow(CapabilityRegistry(), ws)
    binding = wf.binding_manager.get_binding_for_plan(
        project.name, reloaded_plan.plan_revision, reloaded_plan.content_hash
    )
    assert binding is not None
    assert binding.approved_check_keys == [chromium_key, webkit_key]
    assert firefox_key in binding.excluded_check_keys
    assert "playwright_ui" not in binding.excluded_checks
    assert "playwright_ui" in binding.approved_checks

    validated = validate_approval_and_execution_bindings(
        project=project,
        plan=reloaded_plan,
        binding=binding,
        selected_types=["ui"],
        adapter_registry=AdapterRegistry(),
    )
    assert [c.key for c in validated] == [chromium_key, webkit_key]

    # If firefox is re-added as included without re-approval, preflight blocks it
    ff_check = next(c for c in reloaded_plan.checks if c.key == firefox_key)
    ff_check.state = "included"
    with pytest.raises(PreflightError, match="excluded"):
        validate_approval_and_execution_bindings(
            project=project,
            plan=reloaded_plan,
            binding=binding,
            selected_types=["ui"],
            adapter_registry=AdapterRegistry(),
        )


def test_partial_approval_excludes_multiple_browser_keys(tmp_path: Path) -> None:
    project, proj_dir, ws = _make_playwright_project(tmp_path)
    plan = _build_ui_plan(project, visual_config=_sample_visual_config())
    plan.save(ws, project.id)
    project.selected_plan_revision = plan.plan_revision
    project.save(ws)

    firefox_key = "Check(test_level=ui, capability=playwright_ui, browser=firefox)"
    webkit_key = "Check(test_level=ui, capability=playwright_ui, browser=webkit)"
    chromium_key = "Check(test_level=ui, capability=playwright_ui, browser=chromium)"

    res = approve_command_impl(
        path=str(proj_dir),
        confirm_all=True,
        workspace_path=ws,
        exclude_checks=[firefox_key, webkit_key],
        non_interactive=True,
        quiet=True,
    )
    assert res["ok"] is True
    reloaded_plan = project.get_current_plan(ws)
    assert reloaded_plan is not None
    assert [c.key for c in reloaded_plan.get_included_checks()] == [chromium_key]


def test_legacy_approval_binding_json_deserializes_and_passes_preflight(tmp_path: Path) -> None:
    project, _proj_dir, ws = _make_playwright_project(tmp_path)
    plan = _build_ui_plan(project, visual_config=None)
    chk = next(c for c in plan.get_included_checks() if c.capability_id == "playwright_ui")

    legacy_dict = {
        "binding_id": "bind_legacy1234",
        "plan_content_hash": plan.content_hash,
        "plan_revision": plan.plan_revision,
        "project_name": project.name,
        "scope_types": list(plan.scope_types),
        "risk_approval": plan.risk_approval,
        "policy_version": "1.0",
        "approved_checks": ["playwright_ui"],
        "excluded_checks": [],
        "approved_recommendations": [],
        "declined_recommendations": [],
        "deferred_recommendations": [],
        "approved_at": "2026-01-01T00:00:00Z",
        "approved_by": "legacy-user",
        "valid": True,
        "invalidation_reason": None,
        "invalidated_at": None,
        "source_path": str(Path(project.source_path).resolve()),
        "execution_bindings": {"playwright_ui": dict(chk.execution_spec)},
    }
    rec_dir = ws / ".asta" / "recommendations"
    rec_dir.mkdir(parents=True, exist_ok=True)
    (rec_dir / "approval_bindings.json").write_text(json.dumps([legacy_dict]), encoding="utf-8")

    # Direct from_dict
    direct = ApprovalBinding.from_dict(legacy_dict)
    assert direct.check_key_bindings == {}
    assert direct.approved_check_keys == []
    assert direct.excluded_check_keys == []

    # Workspace loader + preflight fallback
    wf = RecommendationReviewWorkflow(CapabilityRegistry(), ws)
    loaded = wf.binding_manager.get_binding("bind_legacy1234")
    assert loaded is not None
    validated = validate_approval_and_execution_bindings(
        project=project,
        plan=plan,
        binding=loaded,
        selected_types=["ui"],
        adapter_registry=AdapterRegistry(),
    )
    assert [c.key for c in validated] == ["Check(test_level=ui, capability=playwright_ui)"]


def test_diff_runs_preserves_all_three_browser_check_keys() -> None:
    run_a = {
        "run_id": "run_a",
        "run_name": "base",
        "checks": [
            {
                "check_key": "Check(test_level=ui, capability=playwright_ui, browser=chromium)",
                "test_type": "ui",
                "status": "Passed",
                "attempts": [{"duration_seconds": 1.0}],
            },
            {
                "check_key": "Check(test_level=ui, capability=playwright_ui, browser=firefox)",
                "test_type": "ui",
                "status": "Passed",
                "attempts": [{"duration_seconds": 1.2}],
            },
            {
                "check_key": "Check(test_level=ui, capability=playwright_ui, browser=webkit)",
                "test_type": "ui",
                "status": "Failed",
                "attempts": [{"duration_seconds": 1.5}],
            },
        ],
    }
    run_b = {
        "run_id": "run_b",
        "run_name": "cand",
        "checks": [
            {
                "check_key": "Check(test_level=ui, capability=playwright_ui, browser=chromium)",
                "test_type": "ui",
                "status": "Passed",
                "attempts": [{"duration_seconds": 1.0}],
            },
            {
                "check_key": "Check(test_level=ui, capability=playwright_ui, browser=firefox)",
                "test_type": "ui",
                "status": "Failed",
                "reason": "visual diff exceeded",
                "attempts": [{"duration_seconds": 1.3}],
            },
            {
                "check_key": "Check(test_level=ui, capability=playwright_ui, browser=webkit)",
                "test_type": "ui",
                "status": "Passed",
                "attempts": [{"duration_seconds": 1.4}],
            },
        ],
    }
    diff = _diff_runs(run_a, run_b)
    assert [r["check_key"] for r in diff["regressions"]] == [
        "Check(test_level=ui, capability=playwright_ui, browser=firefox)"
    ]
    assert [f["check_key"] for f in diff["fixes"]] == [
        "Check(test_level=ui, capability=playwright_ui, browser=webkit)"
    ]
    assert diff["new_tests"] == []
    assert diff["removed_tests"] == []


@pytest.mark.parametrize(
    "category",
    ["layout_overflow", "element_overlap", "clipped_text", "contrast_low"],
)
def test_observe_propose_recognizes_responsive_ui_findings(
    tmp_path: Path, category: str
) -> None:
    ws = tmp_path / "ws_obs"
    proj_dir = tmp_path / "proj_obs"
    proj_dir.mkdir(parents=True)
    ws.mkdir(parents=True)
    project = Project(
        id="proj_obs123",
        name="obs-proj",
        source_path=str(proj_dir),
        created_at="2026-12-01T00:00:00Z",
        updated_at="2026-12-01T00:00:00Z",
        profile=ProjectProfile(
            detected_type="python",
            language="python",
            frameworks=[],
            manifests=[],
            test_commands=[],
            confidence=0.9,
        ),
        scope=ProjectScope(types=["unit"], risk_approval="high"),
        config=ProjectConfig(timeout_seconds=120, max_workers=1),
        credentials=ProjectCredentials(),
        dependencies=ProjectDependencies(),
    )
    explore_dir = ws / ".asta" / "projects" / project.id / "explorations"
    explore_dir.mkdir(parents=True, exist_ok=True)
    report_payload = {
        "explore_id": "explore_001",
        "project_id": project.id,
        "target_url": "https://example.test",
        "origin": "https://example.test",
        "outcome": "completed",
        "max_steps": 5,
        "steps_executed": 1,
        "visited_urls": [],
        "discovered_routes": [],
        "explored_at": "2026-12-01T00:01:00Z",
        "findings": [
            {
                "finding_id": "f_1",
                "category": category,
                "severity": "medium",
                "url": "https://example.test/",
                "detail": f"Detected {category}",
            }
        ],
    }
    (explore_dir / "explore_001.json").write_text(json.dumps(report_payload), encoding="utf-8")

    _plan, proposed, _obs = observe_and_propose_next_plan(
        workspace_path=ws,
        project=project,
        inspection_facts=[],
        project_scope=project.scope,
        authorization_manifest={"allowed_targets": []},
    )
    assert any(p["capability_id"] == "playwright_ui" for p in proposed)


def test_api_plan_create_request_accepts_visual_fields_and_rejects_extra() -> None:
    req = PlanCreateRequest(
        scope_types=["ui"],
        browsers=["chromium", "firefox"],
        viewports=["mobile", "1440x900"],
        themes=["light", "dark"],
        responsive=True,
        visual=True,
        visual_threshold=0.01,
    )
    assert req.browsers == ["chromium", "firefox"]
    assert req.visual_threshold == 0.01

    with pytest.raises(ValidationError):
        PlanCreateRequest(scope_types=["ui"], unknown_visual_key=True)  # type: ignore[call-arg]

    with pytest.raises(ValidationError):
        PlanCreateRequest(scope_types=["ui"], visual_threshold=1.5)


def test_cli_and_mcp_matrix_planning_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, ws = _make_black_box_project(tmp_path)
    monkeypatch.chdir(ws)

    runner = CliRunner()
    cli_res = runner.invoke(
        cli,
        [
            "plan",
            project.target_url or "https://example.test",
            "--types",
            "ui",
            "--browsers",
            "chromium,firefox,webkit",
            "--viewports",
            "mobile,1440x900",
            "--themes",
            "light,dark",
            "--responsive",
            "--visual",
            "--visual-threshold",
            "0.01",
            "--json",
        ],
    )
    assert cli_res.exit_code == 0, cli_res.output
    cli_plan = project.get_current_plan(ws)
    assert cli_plan is not None
    pw_checks = [c for c in cli_plan.get_included_checks() if c.capability_id == "playwright_ui"]
    assert [c.execution_spec["browser"] for c in pw_checks] == [
        "chromium",
        "firefox",
        "webkit",
    ]
    assert pw_checks[0].execution_spec["execution_mode"] == "black_box_web"
    assert pw_checks[0].execution_spec["max_diff_ratio"] == 0.01
    assert pw_checks[0].execution_spec["responsive"] is True
    assert pw_checks[0].execution_spec["visual"] is True
    assert [vp["name"] for vp in pw_checks[0].execution_spec["viewports"]] == [
        "mobile",
        "1440x900",
    ]

    mcp_res = AstaMCPService(ws).plan(
        project.id,
        scope_types=["ui"],
        browsers=["chromium", "webkit"],
        viewports=["desktop"],
        themes=["dark"],
        responsive=True,
        visual=True,
        visual_threshold=0.02,
    )
    assert mcp_res["ok"] is True
    mcp_plan = project.get_current_plan(ws)
    assert mcp_plan is not None
    mcp_pw = [c for c in mcp_plan.get_included_checks() if c.capability_id == "playwright_ui"]
    assert [c.execution_spec["browser"] for c in mcp_pw] == ["chromium", "webkit"]
    assert mcp_pw[0].execution_spec["themes"] == ["dark"]
    assert mcp_pw[0].execution_spec["max_diff_ratio"] == 0.02


def test_jest_adapter_spec_has_no_visual_fields_in_mixed_project(tmp_path: Path) -> None:
    ws = tmp_path / "ws_mix"
    ws.mkdir(parents=True, exist_ok=True)
    proj_dir = tmp_path / "mixed_app"
    (proj_dir / "tests").mkdir(parents=True, exist_ok=True)
    (proj_dir / "package.json").write_text(
        json.dumps(
            {
                "name": "mixed-app",
                "scripts": {"test": "jest"},
                "devDependencies": {"jest": "^29.0.0", "@playwright/test": "^1.49.0"},
            }
        ),
        encoding="utf-8",
    )
    (proj_dir / "tests" / "sum.test.js").write_text("test('ok', () => expect(1).toBe(1));\n", encoding="utf-8")
    (proj_dir / "playwright.config.ts").write_text("export default {};\n", encoding="utf-8")
    (proj_dir / "app.spec.ts").write_text("// stub\n", encoding="utf-8")

    project = project_add_command(
        str(proj_dir),
        scope_types=["unit", "ui"],
        risk_approval="high",
        confirm_ownership=True,
        workspace_path=ws,
    )
    plan = _build_ui_plan(
        project,
        visual_config=_sample_visual_config(),
        scope_types=["unit", "ui"],
    )
    included = plan.get_included_checks()
    jest_checks = [c for c in included if c.adapter_id == "jest_adapter"]
    assert jest_checks, "Expected at least one included jest_adapter check"
    visual_fields = (
        "browser",
        "viewports",
        "themes",
        "responsive",
        "responsive_checks",
        "visual",
        "max_diff_ratio",
        "channel_tolerance",
        "fail_on_missing_baseline",
    )
    for jc in jest_checks:
        for field in visual_fields:
            assert field not in jc.execution_spec, f"Unexpected visual field {field!r} on {jc.capability_id}"

    pw_checks = [c for c in included if c.capability_id == "playwright_ui"]
    assert [c.execution_spec["browser"] for c in pw_checks] == ["chromium", "firefox", "webkit"]
    for pc in pw_checks:
        for field in visual_fields:
            assert field in pc.execution_spec


def test_approve_rebind_expands_promoted_playwright_rec_and_preserves_excluded_browser(
    tmp_path: Path,
) -> None:
    from asta.planner import PlanCheck
    from asta.recommendation import Recommendation

    project, proj_dir, ws = _make_playwright_project(tmp_path)
    plan = _build_ui_plan(project, visual_config=_sample_visual_config())

    # Replace any existing playwright_accessibility check with a single unexpanded pending recommendation
    plan.checks = [c for c in plan.checks if c.capability_id != "playwright_accessibility"]
    plan.checks.append(
        PlanCheck(
            key="Check(test_level=accessibility, capability=playwright_accessibility)",
            title="Accessibility Testing (Playwright + axe-core)",
            description="Execute Playwright accessibility checks against authorized/sidecar targets",
            capability_id="playwright_accessibility",
            test_type="accessibility",
            state="pending_recommendation",
            reason="Pending recommendation (rec_a11y_001): Prior exploration found a11y issues",
            risk_level="low",
            target="https://example.test/",
            adapter_id="playwright_adapter",
            execution_spec={},
        )
    )
    plan.recompute_content_hash()
    plan.save(ws, project.id)
    project.selected_plan_revision = plan.plan_revision
    project.save(ws)

    wf = RecommendationReviewWorkflow(CapabilityRegistry(), ws)
    wf.rec_manager.upsert_pending_recommendations(
        [
            Recommendation(
                recommendation_id="rec_a11y_001",
                type="additional_check",
                capability_id="playwright_accessibility",
                title="Accessibility Testing (Playwright + axe-core)",
                description="Execute Playwright accessibility checks",
                rationale="Prior exploration found a11y issues",
                risk_level="low",
                test_types=["accessibility"],
                status="pending",
                project_id=project.id,
            )
        ]
    )
    wf._save_to_workspace()

    firefox_ui_key = "Check(test_level=ui, capability=playwright_ui, browser=firefox)"
    chromium_ui_key = "Check(test_level=ui, capability=playwright_ui, browser=chromium)"
    webkit_ui_key = "Check(test_level=ui, capability=playwright_ui, browser=webkit)"

    res = approve_command_impl(
        path=str(proj_dir),
        confirm_all=True,
        workspace_path=ws,
        exclude_checks=[firefox_ui_key],
        approve_recommendations=["playwright_accessibility"],
        non_interactive=True,
        quiet=True,
    )
    assert res["ok"] is True, res

    reloaded_plan = project.get_current_plan(ws)
    assert reloaded_plan is not None
    included = reloaded_plan.get_included_checks()
    ui_included = [c for c in included if c.capability_id == "playwright_ui"]
    a11y_included = [c for c in included if c.capability_id == "playwright_accessibility"]
    assert [c.key for c in ui_included] == [chromium_ui_key, webkit_ui_key]
    assert [c.key for c in a11y_included] == [
        "Check(test_level=accessibility, capability=playwright_accessibility, browser=chromium)",
        "Check(test_level=accessibility, capability=playwright_accessibility, browser=firefox)",
        "Check(test_level=accessibility, capability=playwright_accessibility, browser=webkit)",
    ]
    assert [c.execution_spec["browser"] for c in a11y_included] == [
        "chromium",
        "firefox",
        "webkit",
    ]
    ff_ui = next(c for c in reloaded_plan.checks if c.key == firefox_ui_key)
    assert ff_ui.state == "excluded"
    assert ff_ui.execution_spec == {}

    reloaded_wf = RecommendationReviewWorkflow(CapabilityRegistry(), ws)
    binding = reloaded_wf.binding_manager.get_binding_for_plan(
        project.name, reloaded_plan.plan_revision, reloaded_plan.content_hash
    )
    assert binding is not None
    assert firefox_ui_key in binding.excluded_check_keys
    for c in a11y_included:
        assert c.key in binding.approved_check_keys
        assert binding.check_key_bindings[c.key] == c.execution_spec

    reloaded_project = Project.load(project.id, ws)
    assert reloaded_project is not None
    validated = validate_approval_and_execution_bindings(
        project=reloaded_project,
        plan=reloaded_plan,
        binding=binding,
        selected_types=["ui", "accessibility"],
        adapter_registry=AdapterRegistry(),
    )
    assert len(validated) == 5


def test_shared_check_key_api_bindings_do_not_collide_in_preflight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """schemathesis_api and httpx_api_assert share Check(test_level=api) and must bind distinctly."""
    source = tmp_path / "api_proj"
    ws = tmp_path / "ws_api"
    source.mkdir()
    ws.mkdir()
    (source / "openapi.yaml").write_text(
        "openapi: 3.0.3\ninfo:\n  title: Demo\n  version: 1.0.0\n"
        "paths:\n  /ping:\n    get:\n      responses:\n        '200':\n          description: ok\n",
        encoding="utf-8",
    )
    (source / "asta.toml").write_text(
        'schema_version = 1\n\n[project]\nname = "api-demo"\nsource = "."\n\n'
        '[scope]\ntypes = ["api"]\nrisk_approval = "high"\n\n'
        '[execution]\ntimeout_seconds = 60\nmax_workers = 1\n\n'
        '[api]\nallow_private_targets = true\nopenapi_spec = "openapi.yaml"\n'
        'assertions = [{ id = "ping-ok", path = "/ping", expected_status = 200 }]\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(ws)
    cli_runner = CliRunner()
    assert (
        cli_runner.invoke(
            cli, ["project", "add", str(source), "--types", "api", "--confirm-ownership"]
        ).exit_code
        == 0
    )
    assert cli_runner.invoke(cli, ["inspect", str(source)]).exit_code == 0
    plan_cli = cli_runner.invoke(
        cli,
        ["plan", str(source), "--target-url", "http://127.0.0.1:8000", "--openapi-spec", "openapi.yaml"],
    )
    assert plan_cli.exit_code == 0, plan_cli.output

    project = Project.load(str(source), ws)
    assert project is not None
    plan = project.get_current_plan(ws)
    assert plan is not None
    api_checks = [c for c in plan.get_included_checks() if c.key == "Check(test_level=api)"]
    assert {c.capability_id for c in api_checks} == {"schemathesis_api", "httpx_api_assert"}

    res = approve_command_impl(
        path=str(source),
        confirm_all=True,
        show_plan=False,
        workspace_path=ws,
        exclude_checks=[],
        approve_recommendations=[],
        decline_recommendations=[],
        non_interactive=True,
        quiet=True,
    )
    assert res["ok"] is True

    wf = RecommendationReviewWorkflow(CapabilityRegistry(), ws)
    binding = wf.binding_manager.get_binding_for_plan(
        project.name, plan.plan_revision, plan.content_hash
    )
    assert binding is not None
    assert "Check(test_level=api)::schemathesis_api" in binding.check_key_bindings
    assert "Check(test_level=api)::httpx_api_assert" in binding.check_key_bindings

    validated = validate_approval_and_execution_bindings(
        project=Project.load(project.id, ws),  # type: ignore[arg-type]
        plan=plan,
        binding=binding,
        selected_types=["api"],
        adapter_registry=AdapterRegistry(),
    )
    assert {c.capability_id for c in validated} == {"schemathesis_api", "httpx_api_assert"}

    # Tampering with either shared-key check spec must fail preflight.
    tampered = next(c for c in plan.get_included_checks() if c.capability_id == "schemathesis_api")
    tampered.execution_spec["timeout_seconds"] = 999
    with pytest.raises(PreflightError, match="does not match execution specification"):
        validate_approval_and_execution_bindings(
            project=Project.load(project.id, ws),  # type: ignore[arg-type]
            plan=plan,
            binding=binding,
            selected_types=["api"],
            adapter_registry=AdapterRegistry(),
        )


