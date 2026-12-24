"""Tests for M5a Task 6: cross-browser black-box worker & host-side visual/layout integration."""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import subprocess
from pathlib import Path

import jsonschema
import pytest
from click.testing import CliRunner
from PIL import Image

from asta.adapters.playwright_adapter import (
    PLAYWRIGHT_ADAPTER_MANIFEST,
    PlaywrightExecutionOutput,
)
from asta.cli import cli
from asta.commands.run import _generate_failure_bundle
from asta.evaluator import AttemptStatus, DeterministicEvaluator, ExpectationSource
from asta.models import (
    Project,
    ProjectConfig,
    ProjectCredentials,
    ProjectDependencies,
    ProjectProfile,
    ProjectScope,
    ProjectType,
)
from asta.persistence import PersistenceManager
from asta.planner import Plan, PlanCheck
from asta.recommendation import ApprovalBinding
from asta.visual_diff import make_snapshot_key
from asta.worker.black_box_web_worker import (
    _NODE_BLACKBOX_AUDIT_SCRIPT,
    stage_black_box_web_inputs,
)
from asta.worker.layout_audit import (
    DEFAULT_THEMES,
    RESPONSIVE_DEFECT_KINDS,
    build_layout_audit_snippet,
)
from asta.worker.result_parser import RunExecutionSummary
from asta.worker.runner import WorkerRunner
from asta.worker.sandbox import ExecutionResult


def _png_bytes(color: tuple[int, int, int, int], size: tuple[int, int] = (24, 16)) -> bytes:
    img = Image.new("RGBA", size, color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_project(
    *,
    project_id: str,
    name: str,
    source_path: Path,
    intake_mode: str = "black_box",
) -> Project:
    return Project(
        id=project_id,
        name=name,
        source_path=str(source_path),
        created_at="2026-01-01T00:00:00Z",
        updated_at="2026-01-01T00:00:00Z",
        profile=ProjectProfile(detected_type=ProjectType.PYTHON, language="python"),
        scope=ProjectScope(),
        config=ProjectConfig(timeout_seconds=120),
        credentials=ProjectCredentials(),
        dependencies=ProjectDependencies(),
        intake_mode=intake_mode,
    )


def _seed_run_attempt(
    pm: PersistenceManager,
    *,
    project_id: str,
    run_id: str,
    check_id: str,
    attempt_id: str,
    capability_id: str = "playwright_ui",
) -> None:
    from asta.state_machine import RunStateMachine

    sm = RunStateMachine(pm.db_path)
    sm.start_run(
        run_id=run_id,
        project_id=project_id,
        plan_revision=1,
        content_hash="a" * 64,
        scope_types=["ui"],
        risk_approval="low",
        checks=[{"check_id": check_id, "check_key": f"Check({capability_id})", "capability_id": capability_id}],
    )
    sm.engine.create_attempt(attempt_id, check_id, 1, "worker-test")


def _sample_pw_output(**overrides: object) -> PlaywrightExecutionOutput:
    defaults: dict[str, object] = {
        "adapter_id": "playwright_adapter",
        "adapter_version": "1.0.0",
        "tool_name": "playwright",
        "tool_version": "1.50.0",
        "exit_code": 0,
        "duration_seconds": 0.5,
        "raw_outcome": "passed",
        "tests_total": 1,
        "tests_executed": 1,
        "passed_count": 1,
        "failed_count": 0,
        "error_count": 0,
        "skipped_count": 0,
        "junit_valid": True,
        "failure_reason": None,
        "cases": [{"classname": "black_box_web", "name": "route_health", "outcome": "passed", "time_seconds": 0.5}],
        "artifact_refs": {},
    }
    defaults.update(overrides)
    return PlaywrightExecutionOutput(**defaults)  # type: ignore[arg-type]


def test_stage_black_box_web_inputs_includes_visual_matrix_and_snapshot_keys(tmp_path: Path) -> None:
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    urls = ["http://127.0.0.1:3000/", "http://127.0.0.1:3000/settings?tab=ui"]
    custom_vps = [{"name": "mobile", "width": 390, "height": 844}, {"name": "desktop", "width": 1280, "height": 720}]
    spec = {
        "target_url": urls[0],
        "black_box_urls": urls,
        "browser": "firefox",
        "viewports": custom_vps,
        "themes": ["dark"],
        "responsive": True,
        "responsive_checks": ["horizontal_overflow", "clipped_text"],
        "visual": True,
        "accessibility": False,
        "limits": {"timeout_seconds": 90},
        "network_policy": {"allow_loopback_targets": True},
    }

    stage_black_box_web_inputs(
        scratch_dir=scratch,
        workspace_path=tmp_path,
        project_id="proj_m5a_t6",
        spec=spec,
    )

    cfg = json.loads((scratch / "blackbox_input.json").read_text(encoding="utf-8"))
    assert cfg["browser"] == "firefox"
    assert cfg["viewports"] == custom_vps
    assert cfg["themes"] == ["dark"]
    assert cfg["responsive"] is True
    assert cfg["responsive_checks"] == ["horizontal_overflow", "clipped_text"]
    assert cfg["visual"] is True
    assert cfg["snapshot_keys"] == {u: make_snapshot_key(u) for u in urls}

    # Defaults are populated cleanly when visual fields are omitted.
    scratch_def = tmp_path / "scratch_default"
    scratch_def.mkdir()
    stage_black_box_web_inputs(
        scratch_dir=scratch_def,
        workspace_path=tmp_path,
        project_id="proj_m5a_t6",
        spec={"target_url": urls[0]},
    )
    cfg_def = json.loads((scratch_def / "blackbox_input.json").read_text(encoding="utf-8"))
    assert cfg_def["browser"] == "chromium"
    assert [vp["name"] for vp in cfg_def["viewports"]] == ["mobile", "tablet", "desktop"]
    assert cfg_def["themes"] == list(DEFAULT_THEMES)
    assert cfg_def["responsive"] is False
    assert cfg_def["responsive_checks"] == list(RESPONSIVE_DEFECT_KINDS)
    assert cfg_def["visual"] is False
    assert cfg_def["snapshot_keys"] == {urls[0]: make_snapshot_key(urls[0])}


def test_node_blackbox_script_syntax_injection_and_engine_isolation(tmp_path: Path) -> None:
    snippet = build_layout_audit_snippet()
    assert snippet in _NODE_BLACKBOX_AUDIT_SCRIPT
    # Ensure layout audit JS is injected from the shared helper and not duplicated.
    assert _NODE_BLACKBOX_AUDIT_SCRIPT.count("const runAstaLayoutAuditFn =") == 1
    assert "playwright_browsers" not in _NODE_BLACKBOX_AUDIT_SCRIPT or "mergeWorkerMeta" in _NODE_BLACKBOX_AUDIT_SCRIPT
    assert "firefoxUserPrefs" in _NODE_BLACKBOX_AUDIT_SCRIPT
    assert "network.proxy.allow_hijacking_localhost" in _NODE_BLACKBOX_AUDIT_SCRIPT
    assert "network.proxy.no_proxies_on" in _NODE_BLACKBOX_AUDIT_SCRIPT
    assert "--disable-dev-shm-usage" in _NODE_BLACKBOX_AUDIT_SCRIPT
    assert "--proxy-bypass-list=<-loopback>" in _NODE_BLACKBOX_AUDIT_SCRIPT
    assert "browser_engine" in _NODE_BLACKBOX_AUDIT_SCRIPT
    assert "browser_version" in _NODE_BLACKBOX_AUDIT_SCRIPT
    assert "mergeWorkerMeta" in _NODE_BLACKBOX_AUDIT_SCRIPT
    assert "layout_audit.json" in _NODE_BLACKBOX_AUDIT_SCRIPT
    assert "visual__" in _NODE_BLACKBOX_AUDIT_SCRIPT

    node_bin = shutil.which("node")
    if node_bin is None:
        pytest.skip("node is not installed in this environment")

    script_file = tmp_path / "asta_blackbox_audit.mjs"
    script_file.write_text(_NODE_BLACKBOX_AUDIT_SCRIPT, encoding="utf-8")
    syntax = subprocess.run([node_bin, "--check", str(script_file)], capture_output=True, text=True)
    assert syntax.returncode == 0, syntax.stderr

    # Verify helper functions directly in Node without launching a browser.
    probe_src = _NODE_BLACKBOX_AUDIT_SCRIPT.replace(
        "\nmain().catch((err) => {",
        "\nexport { resolveBrowserName, buildEngineLaunchOptions, buildSpecLaunchOptions, mergeWorkerMeta, makeFallbackSpecUrlConfig };\nasync function _unusedMain() {\n",
    )
    # Remove the trailing `});` of main().catch cleanly by truncating from marker.
    marker = "export { resolveBrowserName, buildEngineLaunchOptions, buildSpecLaunchOptions, mergeWorkerMeta, makeFallbackSpecUrlConfig };"
    probe_src = probe_src.split(marker, 1)[0] + marker + "\n"
    probe_module = tmp_path / "probe_worker.mjs"
    probe_module.write_text(probe_src, encoding="utf-8")

    meta_file = tmp_path / "worker_meta.json"
    meta_file.write_text(json.dumps({"playwright_browsers": ["chromium-1148", "firefox-1466"]}), encoding="utf-8")

    runner_js = f"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import {{ resolveBrowserName, buildEngineLaunchOptions, buildSpecLaunchOptions, mergeWorkerMeta }} from {json.dumps(probe_module.as_uri())};

assert.equal(resolveBrowserName(undefined), 'chromium');
assert.equal(resolveBrowserName('Firefox'), 'firefox');
assert.equal(resolveBrowserName('webkit'), 'webkit');
assert.throws(() => resolveBrowserName('edge'), /Unsupported browser/);

const chrProxy = buildEngineLaunchOptions('chromium', 'http://proxy:8888');
assert.deepEqual(chrProxy.args, ['--disable-dev-shm-usage', '--proxy-bypass-list=<-loopback>']);
assert.deepEqual(chrProxy.proxy, {{ server: 'http://proxy:8888' }});
assert.equal(chrProxy.firefoxUserPrefs, undefined);

const chrNoProxy = buildEngineLaunchOptions('chromium', null);
assert.deepEqual(chrNoProxy.args, ['--disable-dev-shm-usage']);
assert.equal(chrNoProxy.proxy, undefined);

const ffProxy = buildEngineLaunchOptions('firefox', 'http://proxy:8888');
assert.equal('args' in ffProxy, false);
assert.deepEqual(ffProxy.firefoxUserPrefs, {{
  'network.proxy.allow_hijacking_localhost': true,
  'network.proxy.no_proxies_on': '',
}});
assert.deepEqual(ffProxy.proxy, {{ server: 'http://proxy:8888' }});

const ffNoProxy = buildEngineLaunchOptions('firefox', null);
assert.equal('args' in ffNoProxy, false);
assert.equal('firefoxUserPrefs' in ffNoProxy, false);

const wkProxy = buildEngineLaunchOptions('webkit', 'http://proxy:8888');
assert.equal('args' in wkProxy, false);
assert.equal('firefoxUserPrefs' in wkProxy, false);
assert.deepEqual(wkProxy.proxy, {{ server: 'http://proxy:8888' }});

assert.equal('args' in buildSpecLaunchOptions('firefox', 'http://proxy:8888'), false);
assert.equal('args' in buildSpecLaunchOptions('webkit', 'http://proxy:8888'), false);
assert.deepEqual(buildSpecLaunchOptions('chromium', 'http://proxy:8888').args, ['--disable-dev-shm-usage', '--proxy-bypass-list=<-loopback>']);

mergeWorkerMeta({json.dumps(str(meta_file))}, {{ playwright_version: '1.50.0', browser_engine: 'firefox', browser_version: '132.0' }});
const merged = JSON.parse(fs.readFileSync({json.dumps(str(meta_file))}, 'utf8'));
assert.deepEqual(merged.playwright_browsers, ['chromium-1148', 'firefox-1466']);
assert.equal(merged.playwright_version, '1.50.0');
assert.equal(merged.browser_engine, 'firefox');
assert.equal(merged.browser_version, '132.0');
console.log('OK');
"""
    probe_res = subprocess.run([node_bin, "--input-type=module", "-e", runner_js], capture_output=True, text=True)
    assert probe_res.returncode == 0, f"{probe_res.stdout}\n{probe_res.stderr}"
    assert "OK" in probe_res.stdout


def test_playwright_manifest_and_evaluator_outcomes() -> None:
    evidence_map = PLAYWRIGHT_ADAPTER_MANIFEST.evidence_mapping
    assert evidence_map["layout_defect"] == "Failed"
    assert evidence_map["visual_regression"] == "Failed"
    assert PLAYWRIGHT_ADAPTER_MANIFEST.output_schema["additionalProperties"] is False

    out = _sample_pw_output(
        raw_outcome="visual_regression",
        failure_reason="Visual diff exceeded threshold",
        layout_defects=[{"kind": "horizontal_overflow", "selector": "div.wide"}],
        visual_diffs=[{"snapshot_key": "home_12345678", "status": "failed", "diff_ratio": 0.25}],
    )
    jsonschema.validate(instance=out.to_dict(), schema=PLAYWRIGHT_ADAPTER_MANIFEST.output_schema)

    evaluator = DeterministicEvaluator()
    for raw_outcome in ("layout_defect", "visual_regression"):
        ev_univ = evaluator.evaluate_attempt(
            adapter_output=_sample_pw_output(raw_outcome=raw_outcome, failure_reason=f"{raw_outcome} detail"),
            expectation_source=ExpectationSource.DEFINED_UNIVERSAL_CHECK,
        )
        assert ev_univ.status == AttemptStatus.FAILED
        assert ev_univ.authoritative_oracle is True

        ev_thresh = evaluator.evaluate_attempt(
            adapter_output=_sample_pw_output(raw_outcome=raw_outcome, failure_reason=f"{raw_outcome} detail"),
            expectation_source=ExpectationSource.CONFIGURED_THRESHOLD,
        )
        assert ev_thresh.status == AttemptStatus.FAILED

        ev_ai = evaluator.evaluate_attempt(
            adapter_output=_sample_pw_output(raw_outcome=raw_outcome, failure_reason=f"{raw_outcome} detail"),
            expectation_source=ExpectationSource.AI_INFERRED,
        )
        assert ev_ai.status == AttemptStatus.INCONCLUSIVE
        assert ev_ai.authoritative_oracle is False


def test_host_visual_diff_matrix_cases_and_baseline_approve_roundtrip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from asta.worker.runner import evaluate_playwright_visual_and_layout

    ws = tmp_path / "ws"
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    pm = PersistenceManager(ws)
    proj = _make_project(project_id="proj_vis", name="vis-proj", source_path=repo)
    proj.save(ws)
    pm.sync_project_record(proj)

    url = "http://127.0.0.1:3000/"
    snap_key = make_snapshot_key(url)
    filename = f"visual__{snap_key}__chromium__desktop__light.png"
    base_png = _png_bytes((20, 40, 200, 255))
    mod_png = _png_bytes((220, 30, 30, 255))
    fp_base = [{"tag": "h1", "role": "", "x": 10, "y": 10, "w": 100, "h": 30}]
    fp_actual = [{"tag": "h1", "role": "", "x": 30, "y": 10, "w": 100, "h": 30}]

    layout_json = json.dumps(
        {
            "browser": "chromium",
            "browser_version": "131.0",
            "responsive": False,
            "visual": True,
            "entries": [
                {
                    "url": url,
                    "snapshot_key": snap_key,
                    "browser": "chromium",
                    "viewport": "desktop",
                    "width": 1280,
                    "height": 720,
                    "theme": "light",
                    "filename": filename,
                    "dom_fingerprint": fp_actual,
                    "defects": [],
                }
            ],
        }
    ).encode("utf-8")

    # Case 1: no_baseline with fail_on_missing_baseline=False preserves passed verdict.
    _seed_run_attempt(pm, project_id=proj.id, run_id="run_nobase_ok", check_id="chk_1", attempt_id="att_1")
    art_1 = pm.artifact_manager.store_artifact("att_1", "screenshot", base_png, redaction_state="checked_clean")
    refs_1: dict[str, object] = {"screenshot": dict(art_1)}
    res_1 = evaluate_playwright_visual_and_layout(
        persistence=pm,
        run_id="run_nobase_ok",
        project_id=proj.id,
        spec={"visual": True, "browser": "chromium", "fail_on_missing_baseline": False, "max_diff_ratio": 0.005, "channel_tolerance": 8},
        layout_audit_bytes=layout_json,
        visual_artifacts_by_filename={filename: {"ref_key": "screenshot", "artifact": art_1}},
        quarantined_filenames=set(),
        artifact_refs=refs_1,  # type: ignore[arg-type]
    )
    assert res_1.visual_status == "no_baseline"
    assert res_1.raw_outcome_override is None
    assert len(res_1.visual_candidates) == 1
    assert res_1.visual_candidates[0]["snapshot_key"] == snap_key
    assert refs_1["screenshot"]["snapshot_key"] == snap_key  # type: ignore[index]
    assert refs_1["screenshot"]["redaction_state"] == "checked_clean"  # type: ignore[index]

    # Case 2: no_baseline with fail_on_missing_baseline=True fails with visual_regression.
    res_2 = evaluate_playwright_visual_and_layout(
        persistence=pm,
        run_id="run_nobase_ok",
        project_id=proj.id,
        spec={"visual": True, "browser": "chromium", "fail_on_missing_baseline": True},
        layout_audit_bytes=layout_json,
        visual_artifacts_by_filename={filename: {"ref_key": "screenshot", "artifact": art_1}},
        quarantined_filenames=set(),
        artifact_refs={"screenshot": dict(art_1)},
    )
    assert res_2.visual_status == "no_baseline"
    assert res_2.raw_outcome_override == "visual_regression"

    # Seed approved baseline matching base_png.
    pm.upsert_visual_baseline(
        project_id=proj.id,
        snapshot_key=snap_key,
        browser="chromium",
        viewport="desktop",
        theme="light",
        content_hash=art_1["content_hash"],
        artifact_id=art_1["artifact_id"],
        dom_fingerprint=fp_base,
        source_run_id="run_nobase_ok",
    )

    # Case 3: Matching baseline passes with changed_pixels == 0.
    _seed_run_attempt(pm, project_id=proj.id, run_id="run_match", check_id="chk_2", attempt_id="att_2")
    art_2 = pm.artifact_manager.store_artifact("att_2", "screenshot", base_png, redaction_state="checked_clean")
    refs_2: dict[str, object] = {"screenshot": dict(art_2)}
    res_3 = evaluate_playwright_visual_and_layout(
        persistence=pm,
        run_id="run_match",
        project_id=proj.id,
        spec={"visual": True, "browser": "chromium", "max_diff_ratio": 0.005, "channel_tolerance": 8},
        layout_audit_bytes=layout_json,
        visual_artifacts_by_filename={filename: {"ref_key": "screenshot", "artifact": art_2}},
        quarantined_filenames=set(),
        artifact_refs=refs_2,  # type: ignore[arg-type]
    )
    assert res_3.visual_status == "passed"
    assert res_3.raw_outcome_override is None
    assert res_3.visual_diffs[0]["changed_pixels"] == 0
    assert res_3.visual_diffs[0]["diff_artifact_id"] is None
    assert res_3.visual_diffs[0]["baseline_artifact_id"] is not None

    # Case 4: Modified PNG fails with visual_regression, stores diff & run-scoped baseline copy.
    _seed_run_attempt(pm, project_id=proj.id, run_id="run_diff", check_id="chk_3", attempt_id="att_3")
    art_3 = pm.artifact_manager.store_artifact("att_3", "screenshot", mod_png, redaction_state="checked_clean")
    refs_3: dict[str, object] = {"screenshot": dict(art_3)}
    res_4 = evaluate_playwright_visual_and_layout(
        persistence=pm,
        run_id="run_diff",
        project_id=proj.id,
        spec={"visual": True, "browser": "chromium", "max_diff_ratio": 0.005, "channel_tolerance": 8},
        layout_audit_bytes=layout_json,
        visual_artifacts_by_filename={filename: {"ref_key": "screenshot", "artifact": art_3}},
        quarantined_filenames=set(),
        artifact_refs=refs_3,  # type: ignore[arg-type]
    )
    assert res_4.visual_status == "failed"
    assert res_4.raw_outcome_override == "visual_regression"
    diff_entry = res_4.visual_diffs[0]
    assert diff_entry["diff_ratio"] > 0.5
    assert diff_entry["dom_changes"]
    base_art_meta = pm.artifact_manager.get_artifact_metadata(diff_entry["baseline_artifact_id"])
    assert base_art_meta is not None
    assert base_art_meta["run_id"] == "run_diff"
    assert base_art_meta["artifact_type"] == "visual_baseline"
    diff_art_meta = pm.artifact_manager.get_artifact_metadata(diff_entry["diff_artifact_id"])
    assert diff_art_meta is not None
    assert diff_art_meta["run_id"] == "run_diff"
    assert diff_art_meta["artifact_type"] == "visual_diff"
    assert "visual_baseline" in refs_3
    assert "visual_diff" in refs_3

    # End-to-end check: `asta baseline approve --run-id run_diff --all` promotes the NEW screenshot,
    # NOT the copied old visual_baseline artifact stored in attempt.artifacts.
    runs_dir = proj.get_runs_dir(ws)
    runs_dir.mkdir(parents=True, exist_ok=True)
    run_summary = {
        "run_id": "run_diff",
        "project_id": proj.id,
        "status": "failed",
        "verdict": "Failures found",
        "quality_disposition": "Accepted",
        "started_at": "2026-12-24T00:00:00Z",
        "completed_at": "2026-12-24T00:01:00Z",
        "checks": [
            {
                "check_id": "chk_3",
                "check_key": "Check(playwright_ui)",
                "capability_id": "playwright_ui",
                "test_type": "ui",
                "status": "Failed",
                "attempts": [
                    {
                        "attempt_id": "att_3",
                        "attempt_number": 1,
                        "status": "Failed",
                        "browser": "chromium",
                        "visual_diffs": res_4.visual_diffs,
                        "visual_candidates": res_4.visual_candidates,
                        "artifacts": refs_3,
                    }
                ],
            }
        ],
    }
    (runs_dir / "run_1.json").write_text(json.dumps(run_summary), encoding="utf-8")
    monkeypatch.chdir(ws)
    cli_res = CliRunner().invoke(
        cli, ["baseline", "approve", str(repo), "--run-id", "run_diff", "--all", "--json"]
    )
    assert cli_res.exit_code == 0, cli_res.output
    updated_bl = pm.get_visual_baseline(proj.id, snap_key, "chromium", "desktop", "light")
    assert updated_bl is not None
    assert updated_bl["content_hash"] == hashlib.sha256(mod_png).hexdigest()

    # Case 5: Canary-quarantined actual PNG fails closed (status == "error").
    res_5 = evaluate_playwright_visual_and_layout(
        persistence=pm,
        run_id="run_diff",
        project_id=proj.id,
        spec={"visual": True, "browser": "chromium"},
        layout_audit_bytes=layout_json,
        visual_artifacts_by_filename={},
        quarantined_filenames={filename},
        artifact_refs={},
    )
    assert res_5.visual_status == "error"
    assert res_5.raw_outcome_override == "error"
    assert res_5.visual_diffs[0]["status"] == "error"
    assert "quarantined" in (res_5.visual_diffs[0]["reason"] or "").lower()

    # Case 6: Missing/corrupt by_hash baseline fails closed (status == "error").
    bl_hash = updated_bl["content_hash"]
    bl_blob_path = pm.artifacts_dir / "by_hash" / bl_hash[:2] / bl_hash[2:4] / bl_hash
    bl_blob_path.write_bytes(b"corrupted-png-bytes")
    res_6 = evaluate_playwright_visual_and_layout(
        persistence=pm,
        run_id="run_diff",
        project_id=proj.id,
        spec={"visual": True, "browser": "chromium"},
        layout_audit_bytes=layout_json,
        visual_artifacts_by_filename={filename: {"ref_key": "screenshot", "artifact": art_3}},
        quarantined_filenames=set(),
        artifact_refs={"screenshot": dict(art_3)},
    )
    assert res_6.visual_status == "error"
    assert res_6.raw_outcome_override == "error"
    assert res_6.visual_diffs[0]["status"] == "error"


def test_host_layout_defects_override_passed_and_failure_bundle_filters(tmp_path: Path) -> None:
    from asta.worker.runner import evaluate_playwright_visual_and_layout

    ws = tmp_path / "ws"
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    pm = PersistenceManager(ws)
    proj = _make_project(project_id="proj_lay", name="lay-proj", source_path=repo)
    layout_json = json.dumps(
        {
            "browser": "chromium",
            "responsive": True,
            "visual": False,
            "entries": [
                {
                    "url": "http://127.0.0.1:3000/",
                    "snapshot_key": "root_12345678",
                    "browser": "chromium",
                    "viewport": "mobile",
                    "theme": "light",
                    "filename": None,
                    "dom_fingerprint": [],
                    "defects": [
                        {
                            "kind": "horizontal_overflow",
                            "severity": "medium",
                            "selector": "div.banner",
                            "detail": "Horizontal overflow",
                        }
                    ],
                }
            ],
        }
    ).encode("utf-8")

    res = evaluate_playwright_visual_and_layout(
        persistence=pm,
        run_id="run_lay",
        project_id=proj.id,
        spec={"responsive": True, "visual": False, "browser": "chromium"},
        layout_audit_bytes=layout_json,
        visual_artifacts_by_filename={},
        quarantined_filenames=set(),
        artifact_refs={},
    )
    assert res.raw_outcome_override == "layout_defect"
    assert len(res.layout_defects) == 1
    assert "horizontal_overflow" in (res.reason_override or "")

    # Verify _generate_failure_bundle retains visual_diff, visual_baseline, and layout_audit keys.
    summary = RunExecutionSummary(
        run_id="run_bundle",
        project_id=proj.id,
        project_name=proj.name,
        plan_revision=1,
        content_hash="b" * 64,
        binding_id="bind_1",
        status="failed",
        verdict="Failures found",
        quality_disposition="Accepted",
        started_at="2026-12-24T00:00:00Z",
        completed_at="2026-12-24T00:01:00Z",
        scope_types=["ui"],
        checks_total=1,
        passed_count=0,
        failed_count=1,
        flaky_count=0,
        skipped_count=0,
        blocked_count=0,
        unsupported_count=0,
        inconclusive_count=0,
        error_count=0,
        source_hash_before="c" * 64,
        source_hash_after="c" * 64,
        source_unchanged=True,
        worker_started=True,
        cleanup={"cleanup_ok": True},
        unmeasured={"coverage": "not measured", "mutation_score": "not measured"},
        checks=[
            {
                "check_key": "Check(playwright_ui)",
                "capability_id": "playwright_ui",
                "test_type": "ui",
                "status": "Failed",
                "reason": "Visual regression",
                "attempts": [
                    {
                        "exit_code": 0,
                        "duration_seconds": 0.4,
                        "reason": "Visual regression",
                        "artifacts": {
                            "stdout": {"artifact_id": "a1"},
                            "screenshot": {"artifact_id": "a2"},
                            "visual_diff": {"artifact_id": "a3"},
                            "visual_baseline": {"artifact_id": "a4"},
                            "layout_audit": {"artifact_id": "a5"},
                            "unrelated": {"artifact_id": "a6"},
                        },
                    }
                ],
            }
        ],
    )
    _generate_failure_bundle(pm, summary, proj, ws)
    bundle = json.loads((ws / "reports" / "run_bundle" / "failure_bundle.json").read_text(encoding="utf-8"))
    pw_arts = bundle["failures"][0]["pw_artifacts"]
    assert set(pw_arts) == {"screenshot", "visual_diff", "visual_baseline", "layout_audit"}


def test_runner_repo_playwright_env_vars_and_excluded_checks_matrix(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    (repo / "playwright.config.ts").write_text("export default {};\n", encoding="utf-8")
    pm = PersistenceManager(ws)
    proj = _make_project(project_id="proj_env", name="env-proj", source_path=repo, intake_mode="local")
    proj.save(ws)
    pm.sync_project_record(proj)

    captured_envs: list[dict[str, str]] = []

    class _FakeSandbox:
        def __init__(self, **_kwargs: object) -> None:
            self.scratch_dir = tmp_path / "sb_scratch"
            self.scratch_dir.mkdir(exist_ok=True)
            self.last_cleanup_report = {"cleanup_ok": True}

        def prepare(self, request: object) -> None:
            captured_envs.append(dict(getattr(request, "env", {})))

        def execute(self, request: object) -> ExecutionResult:
            return ExecutionResult(
                exit_code=0,
                stdout="",
                stderr="",
                timed_out=False,
                killed=False,
                cancelled=False,
                duration_seconds=0.1,
                resource_usage={},
                artifacts=["junit.xml"],
            )

        def read_output_file(self, relative_path: str, max_bytes: int = 1024 * 1024) -> bytes | None:
            if relative_path == "junit.xml":
                return b'<?xml version="1.0"?><testsuites><testsuite name="s" tests="1" failures="0" errors="0" skipped="0" time="0.1"><testcase classname="c" name="t" time="0.1"/></testsuite></testsuites>'
            raise ValueError("not found")

        def cleanup(self) -> None:
            return None

    wr = WorkerRunner(ws, sandbox_factory=_FakeSandbox)  # type: ignore[arg-type]
    _seed_run_attempt(pm, project_id=proj.id, run_id="run_env_1", check_id="chk_env_1", attempt_id="att_env_1")

    check_with_matrix = PlanCheck(
        key="Check(domain=ui, test_level=ui, browser=firefox)",
        title="UI Firefox",
        description="Run UI on firefox",
        capability_id="playwright_ui",
        adapter_id="playwright_adapter",
        test_type="ui",
        state="included",
        execution_spec={
            "adapter_id": "playwright_adapter",
            "command_argv": ["npx", "playwright", "test", "."],
            "workdir": "/workspace/source",
            "expectation_source": "existing_test",
            "network_policy": {"enabled": True, "allowed_hosts": ["127.0.0.1"]},
            "limits": {"timeout_seconds": 60, "cpu_cores": 1.0, "memory_mb": 512, "disk_mb": 256, "max_processes": 50, "output_mb": 5},
            "browser": "firefox",
            "viewports": [{"name": "mobile", "width": 390, "height": 844}],
            "themes": ["dark"],
            "responsive": True,
        },
    )
    wr._execute_single_attempt(
        run_id="run_env_1",
        worker_id="worker-test",
        check_id="chk_env_1",
        attempt_num=1,
        plan_check=check_with_matrix,
        source_path=repo,
        image_prov={"image": "asta-worker-playwright:1.1"},
        explicit_timeout_assertion=False,
        cancel_check=lambda: False,
        project_id=proj.id,
    )
    assert captured_envs[-1]["ASTA_BROWSER"] == "firefox"
    assert json.loads(captured_envs[-1]["ASTA_VIEWPORTS"]) == [{"name": "mobile", "width": 390, "height": 844}]
    assert json.loads(captured_envs[-1]["ASTA_THEMES"]) == ["dark"]
    assert captured_envs[-1]["ASTA_RESPONSIVE"] == "true"

    # Legacy repo-mode Playwright check without visual keys does not inject ASTA_* vars.
    _seed_run_attempt(pm, project_id=proj.id, run_id="run_env_2", check_id="chk_env_2", attempt_id="att_env_2")
    check_legacy = PlanCheck(
        key="Check(domain=ui, test_level=ui)",
        title="UI legacy",
        description="Run legacy UI",
        capability_id="playwright_ui",
        adapter_id="playwright_adapter",
        test_type="ui",
        state="included",
        execution_spec={
            "adapter_id": "playwright_adapter",
            "command_argv": ["npx", "playwright", "test", "."],
            "workdir": "/workspace/source",
            "expectation_source": "existing_test",
            "network_policy": {"enabled": True, "allowed_hosts": ["127.0.0.1"]},
            "limits": {"timeout_seconds": 60, "cpu_cores": 1.0, "memory_mb": 512, "disk_mb": 256, "max_processes": 50, "output_mb": 5},
        },
    )
    wr._execute_single_attempt(
        run_id="run_env_2",
        worker_id="worker-test",
        check_id="chk_env_2",
        attempt_num=1,
        plan_check=check_legacy,
        source_path=repo,
        image_prov={"image": "asta-worker-playwright:1.1"},
        explicit_timeout_assertion=False,
        cancel_check=lambda: False,
        project_id=proj.id,
    )
    for var in ("ASTA_BROWSER", "ASTA_VIEWPORTS", "ASTA_THEMES", "ASTA_RESPONSIVE"):
        assert var not in captured_envs[-1]

    # Excluded checks ledger: when chromium is included and firefox is excluded,
    # summary.excluded_checks must NOT list "playwright_ui" — only the excluded key.
    # A capability with no included check (pytest_integration) still lists its capability_id.
    ff_key = "Check(domain=ui, test_level=ui, browser=firefox)"
    plan = Plan(
        project_name=proj.name,
        plan_revision=1,
        content_hash="d" * 64,
        generated_at="2026-12-24T00:00:00Z",
        scope_types=["ui"],
        risk_approval="low",
        provenance={},
        checks=[
            PlanCheck(
                key="Check(domain=ui, test_level=ui, browser=chromium)",
                title="UI Chromium",
                description="Chromium",
                capability_id="playwright_ui",
                adapter_id="playwright_adapter",
                test_type="ui",
                state="included",
            ),
            PlanCheck(
                key=ff_key,
                title="UI Firefox",
                description="Firefox",
                capability_id="playwright_ui",
                adapter_id="playwright_adapter",
                test_type="ui",
                state="excluded",
            ),
            PlanCheck(
                key="Check(domain=backend, test_level=integration)",
                title="Pytest integration",
                description="Integration",
                capability_id="pytest_integration",
                adapter_id="pytest_adapter",
                test_type="integration",
                state="excluded",
            ),
        ],
    )
    binding = ApprovalBinding(
        binding_id="bind_matrix",
        plan_content_hash="d" * 64,
        plan_revision=1,
        project_name=proj.name,
        scope_types=["ui"],
        risk_approval="low",
        policy_version="1.0.0",
        approved_checks=["playwright_ui"],
        excluded_checks=[],
        approved_recommendations=[],
        declined_recommendations=[],
        deferred_recommendations=[],
        approved_by="tester",
        approved_at="2026-12-24T00:00:00Z",
    )
    _seed_run_attempt(pm, project_id=proj.id, run_id="run_excl_1", check_id="chk_excl_1", attempt_id="att_excl_1")
    wr.state_machine.start_worker("run_excl_1", "worker-excl")
    wr.state_machine.start_checks("run_excl_1", "worker-excl")
    summary = wr._finalize_execution_summary(
        run_id="run_excl_1",
        worker_id="worker-excl",
        project=proj,
        plan=plan,
        binding=binding,
        selected_types=["ui"],
        source_path=repo,
        source_hash_before="e" * 64,
        source_hash_after="e" * 64,
        started_at="2026-12-24T00:00:00Z",
        check_evaluations=[],
        check_details=[],
        cleanup_reports=[{"cleanup_ok": True}],
        cancelled=False,
    )
    assert "playwright_ui" not in summary.excluded_checks
    assert ff_key in summary.excluded_checks
    assert "pytest_integration" in summary.excluded_checks


def test_runner_blackbox_canary_quarantine_and_responsive_outcome(tmp_path: Path) -> None:
    ws = tmp_path / "ws_bb"
    repo = tmp_path / "repo_bb"
    repo.mkdir(parents=True)
    pm = PersistenceManager(ws)
    proj = _make_project(project_id="proj_bb_vis", name="bb-vis", source_path=repo, intake_mode="black_box")
    proj.save(ws)
    pm.sync_project_record(proj)

    url = "http://127.0.0.1:3000/"
    snap_key = make_snapshot_key(url)
    vis_name = f"visual__{snap_key}__chromium__mobile__light.png"
    canary = "CANARY_SECRET_SESSION_987654"
    quarantined_png = _png_bytes((10, 20, 30, 255)) + canary.encode("utf-8")
    clean_png = _png_bytes((10, 20, 30, 255))

    def _make_sandbox(png_payload: bytes, junit_xml: bytes, layout_payload: dict[str, object]):
        class _FakeBbSandbox:
            def __init__(self, **_kwargs: object) -> None:
                self.scratch_dir = tmp_path / f"sb_{hashlib.sha256(png_payload + junit_xml).hexdigest()[:8]}"
                self.scratch_dir.mkdir(exist_ok=True)
                self.last_cleanup_report = {"cleanup_ok": True}

            def prepare(self, request: object) -> None:
                return None

            def execute(self, request: object) -> ExecutionResult:
                return ExecutionResult(
                    exit_code=1 if b"<failure" in junit_xml else 0,
                    stdout="",
                    stderr="",
                    timed_out=False,
                    killed=False,
                    cancelled=False,
                    duration_seconds=0.2,
                    resource_usage={},
                    artifacts=[
                        "junit.xml",
                        "worker_meta.json",
                        f"pw_artifacts/{vis_name}",
                        "pw_artifacts/layout_audit.json",
                    ],
                )

            def read_output_file(self, relative_path: str, max_bytes: int = 1024 * 1024) -> bytes | None:
                if relative_path == "junit.xml":
                    return junit_xml
                if relative_path == "worker_meta.json":
                    return json.dumps(
                        {
                            "playwright_version": "1.50.0",
                            "browser_engine": "chromium",
                            "browser_version": "131.0",
                            "playwright_browsers": ["chromium-1148"],
                        }
                    ).encode("utf-8")
                if relative_path == "pw_artifacts/layout_audit.json":
                    return json.dumps(layout_payload).encode("utf-8")
                if relative_path == f"pw_artifacts/{vis_name}":
                    return png_payload
                raise ValueError(relative_path)

            def cleanup(self) -> None:
                return None

        return _FakeBbSandbox

    pass_junit = (
        b'<?xml version="1.0"?><testsuites><testsuite name="s" tests="1" failures="0" '
        b'errors="0" skipped="0" time="0.2"><testcase classname="black_box_web" '
        b'name="route_health_and_dom [http://127.0.0.1:3000/]" time="0.2"/></testsuite></testsuites>'
    )
    layout_clean = {
        "browser": "chromium",
        "responsive": False,
        "visual": True,
        "entries": [
            {
                "url": url,
                "snapshot_key": snap_key,
                "browser": "chromium",
                "viewport": "mobile",
                "width": 390,
                "height": 844,
                "theme": "light",
                "filename": vis_name,
                "dom_fingerprint": [{"tag": "h1", "role": "", "x": 0, "y": 0, "w": 100, "h": 20}],
                "defects": [],
            }
        ],
    }

    wr_q = WorkerRunner(ws, sandbox_factory=_make_sandbox(quarantined_png, pass_junit, layout_clean))  # type: ignore[arg-type]
    _seed_run_attempt(pm, project_id=proj.id, run_id="run_q_1", check_id="chk_q_1", attempt_id="att_q_1")
    check_vis = PlanCheck(
        key="Check(domain=ui, test_level=ui, browser=chromium)",
        title="BB Visual",
        description="Black-box visual",
        capability_id="playwright_ui",
        adapter_id="playwright_adapter",
        test_type="ui",
        state="included",
        execution_spec={
            "adapter_id": "playwright_adapter",
            "execution_mode": "black_box_web",
            "command_argv": ["node", "/workspace/outputs/asta_blackbox_audit.mjs"],
            "workdir": "/workspace/outputs",
            "target_url": url,
            "black_box_urls": [url],
            "browser": "chromium",
            "viewports": [{"name": "mobile", "width": 390, "height": 844}],
            "themes": ["light"],
            "responsive": False,
            "visual": True,
            "expectation_source": "defined_universal_check",
            "network_policy": {"enabled": True, "allowed_hosts": ["127.0.0.1"], "allow_loopback_targets": True},
            "limits": {"timeout_seconds": 60, "cpu_cores": 1.0, "memory_mb": 512, "disk_mb": 256, "max_processes": 50, "output_mb": 5},
        },
    )
    ev_q, rec_q, _ = wr_q._execute_single_attempt(
        run_id="run_q_1",
        worker_id="worker-q",
        check_id="chk_q_1",
        attempt_num=1,
        plan_check=check_vis,
        source_path=repo,
        image_prov={"image": "asta-worker-playwright:1.1"},
        explicit_timeout_assertion=False,
        cancel_check=lambda: False,
        project_id=proj.id,
        credential=canary,
    )
    assert ev_q.status == AttemptStatus.ERROR
    assert rec_q["visual_status"] == "error"
    assert rec_q["visual_diffs"][0]["status"] == "error"
    assert "screenshot" not in rec_q["artifacts"]
    assert rec_q["adapter_output"]["raw_outcome"] == "error"

    # Responsive-only JUnit failure promotes cleanly to layout_defect while emitting visual_candidates.
    resp_junit = (
        b'<?xml version="1.0"?><testsuites><testsuite name="s" tests="1" failures="1" '
        b'errors="0" skipped="0" time="0.2"><testcase classname="black_box_responsive" '
        b'name="responsive_layout [http://127.0.0.1:3000/] (mobile, light)" time="0.2">'
        b'<failure message="Responsive layout defects: horizontal_overflow (div.wide)">'
        b'Responsive layout defects: horizontal_overflow (div.wide)</failure>'
        b'</testcase></testsuite></testsuites>'
    )
    layout_defect = {
        "browser": "chromium",
        "responsive": True,
        "visual": True,
        "entries": [
            {
                "url": url,
                "snapshot_key": snap_key,
                "browser": "chromium",
                "viewport": "mobile",
                "width": 390,
                "height": 844,
                "theme": "light",
                "filename": vis_name,
                "dom_fingerprint": [{"tag": "h1", "role": "", "x": 0, "y": 0, "w": 100, "h": 20}],
                "defects": [{"kind": "horizontal_overflow", "selector": "div.wide"}],
            }
        ],
    }
    wr_r = WorkerRunner(ws, sandbox_factory=_make_sandbox(clean_png, resp_junit, layout_defect))  # type: ignore[arg-type]
    _seed_run_attempt(pm, project_id=proj.id, run_id="run_r_1", check_id="chk_r_1", attempt_id="att_r_1")
    check_resp = PlanCheck(
        **{
            **check_vis.__dict__,
            "execution_spec": {**check_vis.execution_spec, "responsive": True},
        }
    )
    ev_r, rec_r, _ = wr_r._execute_single_attempt(
        run_id="run_r_1",
        worker_id="worker-r",
        check_id="chk_r_1",
        attempt_num=1,
        plan_check=check_resp,
        source_path=repo,
        image_prov={"image": "asta-worker-playwright:1.1"},
        explicit_timeout_assertion=False,
        cancel_check=lambda: False,
        project_id=proj.id,
    )
    assert ev_r.status == AttemptStatus.FAILED
    assert rec_r["adapter_output"]["raw_outcome"] == "layout_defect"
    assert rec_r["browser"] == "chromium"
    assert rec_r["visual_status"] == "no_baseline"
    assert len(rec_r["visual_candidates"]) == 1
    assert len(rec_r["layout_defects"]) == 1
    assert rec_r["artifacts"]["screenshot"]["snapshot_key"] == snap_key


def test_runner_quarantined_png_overrides_accessibility_violations_to_error(tmp_path: Path) -> None:
    ws = tmp_path / "ws_a11y_q"
    repo = tmp_path / "repo_a11y_q"
    repo.mkdir(parents=True)
    pm = PersistenceManager(ws)
    proj = _make_project(
        project_id="proj_a11y_q",
        name="a11y-q",
        source_path=repo,
        intake_mode="black_box",
    )
    proj.save(ws)
    pm.sync_project_record(proj)

    url = "http://127.0.0.1:3000/"
    snap_key = make_snapshot_key(url)
    vis_name = f"visual__{snap_key}__chromium__mobile__light.png"
    canary = "CANARY_A11Y_SECRET_112233"
    quarantined_png = _png_bytes((10, 20, 30, 255)) + canary.encode("utf-8")
    pass_junit = (
        b'<?xml version="1.0"?><testsuites><testsuite name="s" tests="1" failures="0" '
        b'errors="0" skipped="0" time="0.2"><testcase classname="black_box_web" '
        b'name="route_health_and_dom [http://127.0.0.1:3000/]" time="0.2"/></testsuite></testsuites>'
    )
    axe_payload = {
        "violations": [
            {
                "id": "color-contrast",
                "impact": "serious",
                "description": "Low contrast text",
                "nodes": [{"target": ["p.muted"]}],
            }
        ]
    }
    layout_payload = {
        "browser": "chromium",
        "responsive": False,
        "visual": True,
        "entries": [
            {
                "url": url,
                "snapshot_key": snap_key,
                "browser": "chromium",
                "viewport": "mobile",
                "width": 390,
                "height": 844,
                "theme": "light",
                "filename": vis_name,
                "dom_fingerprint": [],
                "defects": [],
            }
        ],
    }

    class _FakeA11ySandbox:
        def __init__(self, **_kwargs: object) -> None:
            self.scratch_dir = tmp_path / "sb_a11y_q"
            self.scratch_dir.mkdir(exist_ok=True)
            self.last_cleanup_report = {"cleanup_ok": True}

        def prepare(self, request: object) -> None:
            return None

        def execute(self, request: object) -> ExecutionResult:
            return ExecutionResult(
                exit_code=0,
                stdout="",
                stderr="",
                timed_out=False,
                killed=False,
                cancelled=False,
                duration_seconds=0.2,
                resource_usage={},
                artifacts=[
                    "junit.xml",
                    "worker_meta.json",
                    "pw_artifacts/axe_results.json",
                    f"pw_artifacts/{vis_name}",
                    "pw_artifacts/layout_audit.json",
                ],
            )

        def read_output_file(self, relative_path: str, max_bytes: int = 1024 * 1024) -> bytes | None:
            if relative_path == "junit.xml":
                return pass_junit
            if relative_path == "worker_meta.json":
                return json.dumps({"playwright_version": "1.50.0"}).encode("utf-8")
            if relative_path == "pw_artifacts/axe_results.json":
                return json.dumps(axe_payload).encode("utf-8")
            if relative_path == "pw_artifacts/layout_audit.json":
                return json.dumps(layout_payload).encode("utf-8")
            if relative_path == f"pw_artifacts/{vis_name}":
                return quarantined_png
            raise ValueError(relative_path)

        def cleanup(self) -> None:
            return None

    wr = WorkerRunner(ws, sandbox_factory=_FakeA11ySandbox)  # type: ignore[arg-type]
    _seed_run_attempt(
        pm,
        project_id=proj.id,
        run_id="run_a11y_q_1",
        check_id="chk_a11y_q_1",
        attempt_id="att_a11y_q_1",
        capability_id="playwright_accessibility",
    )
    check_a11y_vis = PlanCheck(
        key="Check(domain=accessibility, test_level=accessibility, browser=chromium)",
        title="BB A11y Visual",
        description="Black-box accessibility and visual check",
        capability_id="playwright_accessibility",
        adapter_id="playwright_adapter",
        test_type="accessibility",
        state="included",
        execution_spec={
            "adapter_id": "playwright_adapter",
            "execution_mode": "black_box_web",
            "command_argv": ["node", "/workspace/outputs/asta_blackbox_audit.mjs"],
            "workdir": "/workspace/outputs",
            "target_url": url,
            "black_box_urls": [url],
            "accessibility": True,
            "browser": "chromium",
            "viewports": [{"name": "mobile", "width": 390, "height": 844}],
            "themes": ["light"],
            "responsive": False,
            "visual": True,
            "expectation_source": "defined_universal_check",
            "network_policy": {
                "enabled": True,
                "allowed_hosts": ["127.0.0.1"],
                "allow_loopback_targets": True,
            },
            "limits": {
                "timeout_seconds": 60,
                "cpu_cores": 1.0,
                "memory_mb": 512,
                "disk_mb": 256,
                "max_processes": 50,
                "output_mb": 5,
            },
        },
    )
    ev, rec, _ = wr._execute_single_attempt(
        run_id="run_a11y_q_1",
        worker_id="worker-a11y-q",
        check_id="chk_a11y_q_1",
        attempt_num=1,
        plan_check=check_a11y_vis,
        source_path=repo,
        image_prov={"image": "asta-worker-playwright:1.1"},
        explicit_timeout_assertion=False,
        cancel_check=lambda: False,
        project_id=proj.id,
        credential=canary,
    )
    assert ev.status == AttemptStatus.ERROR
    assert rec["adapter_output"]["raw_outcome"] == "error"
    assert rec["adapter_output"]["accessibility_violations"] == 1
    assert rec["visual_status"] == "error"
    assert rec["visual_diffs"][0]["status"] == "error"
    assert "screenshot" not in rec["artifacts"]


def test_runner_ignores_nested_pw_artifacts_and_surfaces_visual_fail_with_junit_fail(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "ws_nested"
    repo = tmp_path / "repo_nested"
    repo.mkdir(parents=True)
    pm = PersistenceManager(ws)
    proj = _make_project(
        project_id="proj_nested",
        name="nested-proj",
        source_path=repo,
        intake_mode="black_box",
    )
    proj.save(ws)
    pm.sync_project_record(proj)

    url = "http://127.0.0.1:3000/"
    snap_key = make_snapshot_key(url)
    vis_name = f"visual__{snap_key}__chromium__mobile__light.png"
    base_png = _png_bytes((20, 40, 200, 255))
    actual_png = _png_bytes((220, 30, 30, 255))
    nested_evil_png = _png_bytes((20, 40, 200, 255))  # would falsely match baseline if shadowing!

    _seed_run_attempt(
        pm,
        project_id=proj.id,
        run_id="run_seed_nested",
        check_id="chk_seed_nested",
        attempt_id="att_seed_nested",
    )
    base_art = pm.artifact_manager.store_artifact(
        "att_seed_nested", "screenshot", base_png, redaction_state="checked_clean"
    )
    pm.upsert_visual_baseline(
        project_id=proj.id,
        snapshot_key=snap_key,
        browser="chromium",
        viewport="mobile",
        theme="light",
        content_hash=base_art["content_hash"],
        artifact_id=base_art["artifact_id"],
        source_run_id="run_seed_nested",
    )

    real_layout_payload = {
        "browser": "chromium",
        "responsive": True,
        "visual": True,
        "entries": [
            {
                "url": url,
                "snapshot_key": snap_key,
                "browser": "chromium",
                "viewport": "mobile",
                "width": 390,
                "height": 844,
                "theme": "light",
                "filename": vis_name,
                "dom_fingerprint": [],
                "defects": [],
            }
        ],
    }
    nested_layout_payload = {
        "browser": "chromium",
        "responsive": True,
        "visual": True,
        "entries": [],
    }
    junit_with_non_responsive_failure = (
        b'<?xml version="1.0"?><testsuites><testsuite name="s" tests="1" failures="1" '
        b'errors="0" skipped="0" time="0.2"><testcase classname="black_box_web" '
        b'name="route_health_and_dom [http://127.0.0.1:3000/]" time="0.2">'
        b'<failure message="HTTP 500">boom</failure></testcase></testsuite></testsuites>'
    )

    class _FakeNestedSandbox:
        def __init__(self, **_kwargs: object) -> None:
            self.scratch_dir = tmp_path / "sb_nested"
            self.scratch_dir.mkdir(exist_ok=True)
            self.last_cleanup_report = {"cleanup_ok": True}

        def prepare(self, request: object) -> None:
            return None

        def execute(self, request: object) -> ExecutionResult:
            return ExecutionResult(
                exit_code=1,
                stdout="",
                stderr="",
                timed_out=False,
                killed=False,
                cancelled=False,
                duration_seconds=0.2,
                resource_usage={},
                artifacts=[
                    "junit.xml",
                    "worker_meta.json",
                    "pw_artifacts/layout_audit.json",
                    "pw_artifacts/sub/layout_audit.json",
                    f"pw_artifacts/{vis_name}",
                    f"pw_artifacts/z/{vis_name}",
                ],
            )

        def read_output_file(self, relative_path: str, max_bytes: int = 1024 * 1024) -> bytes | None:
            if relative_path == "junit.xml":
                return junit_with_non_responsive_failure
            if relative_path == "worker_meta.json":
                return json.dumps({"playwright_version": "1.50.0"}).encode("utf-8")
            if relative_path == "pw_artifacts/layout_audit.json":
                return json.dumps(real_layout_payload).encode("utf-8")
            if relative_path == "pw_artifacts/sub/layout_audit.json":
                return json.dumps(nested_layout_payload).encode("utf-8")
            if relative_path == f"pw_artifacts/{vis_name}":
                return actual_png
            if relative_path == f"pw_artifacts/z/{vis_name}":
                return nested_evil_png
            raise ValueError(relative_path)

        def cleanup(self) -> None:
            return None

    wr = WorkerRunner(ws, sandbox_factory=_FakeNestedSandbox)  # type: ignore[arg-type]
    _seed_run_attempt(
        pm,
        project_id=proj.id,
        run_id="run_nested_1",
        check_id="chk_nested_1",
        attempt_id="att_nested_1",
    )
    check_nested = PlanCheck(
        key="Check(domain=ui, test_level=ui, browser=chromium)",
        title="BB Nested Test",
        description="Check direct-child path enforcement and failure reason surfacing",
        capability_id="playwright_ui",
        adapter_id="playwright_adapter",
        test_type="ui",
        state="included",
        execution_spec={
            "adapter_id": "playwright_adapter",
            "execution_mode": "black_box_web",
            "command_argv": ["node", "/workspace/outputs/asta_blackbox_audit.mjs"],
            "workdir": "/workspace/outputs",
            "target_url": url,
            "black_box_urls": [url],
            "browser": "chromium",
            "viewports": [{"name": "mobile", "width": 390, "height": 844}],
            "themes": ["light"],
            "responsive": True,
            "visual": True,
            "max_diff_ratio": 0.005,
            "channel_tolerance": 8,
            "expectation_source": "configured_threshold",
            "network_policy": {
                "enabled": True,
                "allowed_hosts": ["127.0.0.1"],
                "allow_loopback_targets": True,
            },
            "limits": {
                "timeout_seconds": 60,
                "cpu_cores": 1.0,
                "memory_mb": 512,
                "disk_mb": 256,
                "max_processes": 50,
                "output_mb": 5,
            },
        },
    )
    ev, rec, _ = wr._execute_single_attempt(
        run_id="run_nested_1",
        worker_id="worker-nested",
        check_id="chk_nested_1",
        attempt_num=1,
        plan_check=check_nested,
        source_path=repo,
        image_prov={"image": "asta-worker-playwright:1.1"},
        explicit_timeout_assertion=False,
        cancel_check=lambda: False,
        project_id=proj.id,
    )
    assert ev.status == AttemptStatus.FAILED
    # Direct-child layout_audit.json and direct-child visual PNG were used (not nested shadows).
    assert rec["visual_status"] == "failed"
    assert rec["visual_diffs"][0]["status"] == "failed"
    assert rec["visual_diffs"][0]["diff_ratio"] > 0.5
    # Visual regression details are preserved alongside JUnit failure reason.
    reason = rec["adapter_output"]["failure_reason"]
    assert "visual regression:" in reason.lower()
    assert "1 test failure(s) reported" in reason
    # Nested layout_audit.json must not have been stored as a second layout_audit artifact.
    assert "layout_audit_2" not in rec["artifacts"]
