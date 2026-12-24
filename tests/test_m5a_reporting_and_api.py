"""Tests for M5a visual diff reporting, HTML diff viewer, triage categories, and API media types."""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator, FormatChecker

from asta.api.app import create_app
from asta.api.config import ApiSettings
from asta.models import Project, project_add_command
from asta.persistence import PersistenceManager
from asta.reporting import REPORT_JSON_SCHEMA, REPORT_SCHEMA_VERSION, ReportComposer
from asta.sqlite_utils import connect_sqlite
from asta.state_machine import RunStateMachine
from asta.triage import TriageCategory, build_triage_report

_MINIMAL_PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x00IEND\xaeB`\x82"


def _seed_run_rows(
    ws: Path,
    *,
    project_id: str,
    run_id: str,
    check_id: str,
    attempt_id: str,
) -> None:
    db_path = ws / ".asta" / "asta.db"
    RunStateMachine(db_path)
    now = "2026-12-24T00:00:00Z"
    with closing(connect_sqlite(db_path)) as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO run_state_machine
            (run_id, project_id, plan_revision, content_hash, state, scope_types_json, risk_approval, created_at, updated_at)
            VALUES (?, ?, 1, 'hash_m5a', 'failed', '["ui"]', 'high', ?, ?)
            """,
            (run_id, project_id, now, now),
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO check_state_machine
            (check_id, run_id, check_key, capability_id, state)
            VALUES (?, ?, 'Check(capability=playwright_ui, browser=firefox)', 'playwright_ui', 'failed')
            """,
            (check_id, run_id),
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO attempt_state_machine
            (attempt_id, check_id, attempt_number, state)
            VALUES (?, ?, 1, 'Failed')
            """,
            (attempt_id, check_id),
        )
        conn.commit()


def _make_api_client(tmp_path: Path) -> tuple[TestClient, Path, Any]:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    app = create_app(
        ws,
        settings=ApiSettings(
            workspace_path=ws,
            jwt_secret="m" * 48,
            bootstrap_token="m5a-boot-token-123456",
            serve_static_dir=None,
        ),
    )
    return TestClient(app), ws, app.state.token_manager


def _assert_schema_strict_additional_properties(node: Any, path: str = "<root>") -> None:
    if isinstance(node, dict):
        if node.get("type") == "object" and "properties" in node:
            assert node.get("additionalProperties") is False, (
                f"{path} must keep additionalProperties: False"
            )
        for key, value in node.items():
            _assert_schema_strict_additional_properties(value, f"{path}.{key}")
    elif isinstance(node, list):
        for idx, item in enumerate(node):
            _assert_schema_strict_additional_properties(item, f"{path}[{idx}]")


def test_report_schema_visual_fields_and_backward_compat(tmp_path: Path) -> None:
    assert REPORT_SCHEMA_VERSION == "1.0.0"
    _assert_schema_strict_additional_properties(REPORT_JSON_SCHEMA)

    ws = tmp_path / "ws"
    proj_dir = tmp_path / "proj"
    proj_dir.mkdir()
    proj = project_add_command(
        str(proj_dir), scope_types=["ui"], confirm_ownership=True, workspace_path=ws
    )
    assert isinstance(proj, Project)

    # Legacy run without visual fields omits visual keys for backward compatibility.
    legacy_summary = {
        "run_id": "run_legacy_001",
        "project_id": proj.id,
        "status": "completed",
        "verdict": "Passed in tested scope",
        "quality_disposition": "Accepted",
        "scope_types": ["ui"],
        "plan_revision": 1,
        "content_hash": "a" * 64,
        "checks": [
            {
                "check_id": "chk_legacy",
                "check_key": "playwright_ui",
                "capability_id": "playwright_ui",
                "test_type": "ui",
                "status": "Passed",
                "expectation_source": "existing_test",
                "attempts": [],
            }
        ],
    }
    composer = ReportComposer(ws)
    legacy_report = composer.build_report(legacy_summary, proj.to_dict())
    assert "visual_diffs" not in legacy_report
    assert "browser" not in legacy_report["checks"][0]
    assert "viewport" not in legacy_report["checks"][0]
    assert "theme" not in legacy_report["checks"][0]
    Draft202012Validator(REPORT_JSON_SCHEMA, format_checker=FormatChecker()).validate(legacy_report)

    # Full visual run validates strictly with all new finding kinds and provenance fields.
    run_id = "run_visual_001"
    _seed_run_rows(ws, project_id=proj.id, run_id=run_id, check_id="chk_vis", attempt_id="att_vis")
    pm = PersistenceManager(ws)
    base_art = pm.artifact_manager.store_run_artifact(
        run_id, "visual_baseline", _MINIMAL_PNG, redaction_state="checked_clean"
    )
    actual_art = pm.artifact_manager.store_artifact(
        "att_vis", "screenshot", _MINIMAL_PNG, redaction_state="checked_clean"
    )
    diff_art = pm.artifact_manager.store_run_artifact(
        run_id, "visual_diff", _MINIMAL_PNG, redaction_state="checked_clean"
    )

    visual_summary = {
        "run_id": run_id,
        "project_id": proj.id,
        "status": "failed",
        "verdict": "Failures found",
        "quality_disposition": "Rejected",
        "scope_types": ["ui"],
        "plan_revision": 1,
        "content_hash": "b" * 64,
        "checks": [
            {
                "check_id": "chk_vis",
                "check_key": "Check(capability=playwright_ui, browser=firefox)",
                "capability_id": "playwright_ui",
                "test_type": "ui",
                "browser": "firefox",
                "status": "Failed",
                "reason": "Visual regression (1 snapshot(s))",
                "expectation_source": "configured_threshold",
                "attempts": [
                    {
                        "attempt_id": "att_vis",
                        "attempt_number": 1,
                        "status": "Failed",
                        "exit_code": 1,
                        "duration_seconds": 2.5,
                        "browser": "firefox",
                        "viewports": ["mobile"],
                        "themes": ["dark"],
                        "visual_diffs": [
                            {
                                "snapshot_key": "home_1234abcd",
                                "browser": "firefox",
                                "viewport": "mobile",
                                "theme": "dark",
                                "status": "failed",
                                "baseline_sha256": base_art["content_hash"],
                                "actual_sha256": actual_art["content_hash"],
                                "diff_sha256": diff_art["content_hash"],
                                "width": 390,
                                "height": 844,
                                "baseline_width": 390,
                                "baseline_height": 844,
                                "total_pixels": 329160,
                                "changed_pixels": 3292,
                                "diff_ratio": 0.01,
                                "max_diff_ratio": 0.005,
                                "channel_tolerance": 8,
                                "dimension_mismatch": False,
                                "dom_changes": ["shifted button#0 (10,20 80x40 -> 10,36 80x40)"],
                                "reason": "Visual diff ratio 0.010000 exceeded max_diff_ratio 0.005000",
                                "baseline_artifact_id": base_art["artifact_id"],
                                "actual_artifact_id": actual_art["artifact_id"],
                                "diff_artifact_id": diff_art["artifact_id"],
                            }
                        ],
                        "artifacts": {
                            "visual_baseline": base_art,
                            "screenshot": actual_art,
                            "visual_diff": diff_art,
                        },
                    }
                ],
                "findings": [
                    {
                        "title": "Horizontal overflow on /home",
                        "kind": "layout_defect",
                        "severity": "high",
                        "status": "Failed",
                        "actual": "horizontal_overflow of 24px",
                    },
                    {
                        "title": "Visual diff exceeded on home_1234abcd",
                        "kind": "visual_regression",
                        "severity": "high",
                        "status": "Failed",
                        "actual": "Visual diff exceeded threshold",
                    },
                    {
                        "title": "Low contrast button label",
                        "kind": "a11y_violation",
                        "severity": "medium",
                        "status": "Failed",
                        "rule_id": "color-contrast",
                        "actual": "axe-core color-contrast violation",
                    },
                ],
            }
        ],
    }

    report = composer.build_report(
        visual_summary, proj.to_dict(), artifact_manager=pm.artifact_manager
    )
    Draft202012Validator(REPORT_JSON_SCHEMA, format_checker=FormatChecker()).validate(report)
    assert report["checks"][0]["browser"] == "firefox"
    assert report["checks"][0]["viewport"] == "mobile"
    assert report["checks"][0]["theme"] == "dark"
    assert len(report["visual_diffs"]) == 1
    assert report["visual_diffs"][0]["snapshot_key"] == "home_1234abcd"
    assert report["visual_diffs"][0]["diff_artifact_id"] == diff_art["artifact_id"]
    kinds = {f["kind"] for f in report["findings"]}
    assert {"layout_defect", "visual_regression", "a11y_violation"} <= kinds


def test_export_html_media_visual_guards_and_csp_safe_diff_viewer(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    proj_dir = tmp_path / "proj"
    proj_dir.mkdir()
    proj = project_add_command(
        str(proj_dir), scope_types=["ui"], confirm_ownership=True, workspace_path=ws
    )
    assert isinstance(proj, Project)

    run_id = "run_vis_html_01"
    other_run_id = "run_other_99"
    _seed_run_rows(ws, project_id=proj.id, run_id=run_id, check_id="chk_vh", attempt_id="att_vh")
    _seed_run_rows(
        ws, project_id=proj.id, run_id=other_run_id, check_id="chk_o", attempt_id="att_o"
    )
    pm = PersistenceManager(ws)

    clean_base = pm.artifact_manager.store_run_artifact(
        run_id, "visual_baseline", _MINIMAL_PNG, redaction_state="checked_clean"
    )
    clean_actual = pm.artifact_manager.store_artifact(
        "att_vh", "screenshot", _MINIMAL_PNG, redaction_state="checked_clean"
    )
    clean_diff = pm.artifact_manager.store_run_artifact(
        run_id, "visual_diff", _MINIMAL_PNG, redaction_state="checked_clean"
    )
    dirty_diff = pm.artifact_manager.store_run_artifact(
        run_id, "visual_diff", b"DIRTY_SECRET_PNG", redaction_state="quarantined"
    )
    other_run_base = pm.artifact_manager.store_run_artifact(
        other_run_id, "visual_baseline", b"OTHER_RUN_PNG", redaction_state="checked_clean"
    )
    missing_meta = {"artifact_id": "art_deadbeefmissing", "artifact_type": "visual_diff"}

    xss_payload = "</script><img src=x onerror=alert(1)>"
    summary = {
        "run_id": run_id,
        "project_id": proj.id,
        "status": "failed",
        "verdict": "Failures found",
        "quality_disposition": "Rejected",
        "scope_types": ["ui"],
        "plan_revision": 1,
        "content_hash": "c" * 64,
        "checks": [
            {
                "check_id": "chk_vh",
                "check_key": "Check(capability=playwright_ui, browser=firefox)",
                "capability_id": "playwright_ui",
                "test_type": "ui",
                "browser": "firefox",
                "viewport": "mobile",
                "theme": "dark",
                "status": "Failed",
                "expectation_source": "configured_threshold",
                "attempts": [
                    {
                        "attempt_id": "att_vh",
                        "attempt_number": 1,
                        "status": "Failed",
                        "exit_code": 1,
                        "duration_seconds": 1.0,
                        "visual_diffs": [
                            {
                                "snapshot_key": f"snap_{xss_payload}",
                                "browser": "firefox",
                                "viewport": "mobile",
                                "theme": "dark",
                                "status": "failed",
                                "diff_ratio": 0.025,
                                "dimension_mismatch": True,
                                "dom_changes": [f"shifted div#0 {xss_payload}"],
                                "reason": f"Mismatch {xss_payload}",
                                "baseline_artifact_id": clean_base["artifact_id"],
                                "actual_artifact_id": clean_actual["artifact_id"],
                                "diff_artifact_id": clean_diff["artifact_id"],
                            }
                        ],
                        "artifacts": {
                            "visual_baseline": clean_base,
                            "screenshot": clean_actual,
                            "visual_diff": clean_diff,
                            "visual_diff_dirty": dirty_diff,
                            "visual_baseline_other": other_run_base,
                            "visual_diff_missing": missing_meta,
                        },
                    }
                ],
            }
        ],
    }

    generated = ReportComposer(ws).generate(summary, proj.to_dict(), report_format="all")
    by_type = {g.artifact_type: g for g in generated}
    media_dir = ws / "reports" / run_id / "media"

    # Clean, run-scoped, verified artifacts are exported.
    assert (media_dir / f"{clean_base['artifact_id']}.png").is_file()
    assert (media_dir / f"{clean_actual['artifact_id']}.png").is_file()
    assert (media_dir / f"{clean_diff['artifact_id']}.png").is_file()
    # Quarantined, cross-run, and missing-metadata artifacts are excluded.
    assert not (media_dir / f"{dirty_diff['artifact_id']}.png").exists()
    assert not (media_dir / f"{other_run_base['artifact_id']}.png").exists()
    assert not (media_dir / f"{missing_meta['artifact_id']}.png").exists()

    html_text = by_type["report_html"].path.read_text(encoding="utf-8")
    assert xss_payload not in html_text
    assert "\\u003c/script\\u003e" in html_text
    assert f"media/{clean_base['artifact_id']}.png" in html_text
    assert f"media/{clean_actual['artifact_id']}.png" in html_text
    assert f"media/{clean_diff['artifact_id']}.png" in html_text
    assert dirty_diff["artifact_id"] not in html_text.split("const mediaManifest = ")[1].split(";")[0]
    assert other_run_base["artifact_id"] not in html_text.split("const mediaManifest = ")[1].split(";")[0]
    assert missing_meta["artifact_id"] not in html_text.split("const mediaManifest = ")[1].split(";")[0]

    # Interactive Baseline / Actual / Diff viewer present with zero inline event handlers.
    assert "Baseline" in html_text and "Actual" in html_text and "Diff" in html_text
    assert "visual-diffs-section" in html_text
    assert "['screenshot', 'visual_baseline', 'visual_diff'].includes(m.artifact_type)" in html_text
    html_without_data = re.sub(
        r"const (?:checksData|mediaManifest|visualDiffsData) = .*?;",
        "",
        html_text,
        flags=re.DOTALL,
    )
    assert re.search(r"\son[a-z]+\s*=", html_without_data, flags=re.IGNORECASE) is None
    assert "http://" not in html_text and "https://" not in html_text


def test_api_visual_artifact_content_types_and_cross_project_acl(tmp_path: Path) -> None:
    client, ws, token_mgr = _make_api_client(tmp_path)
    proj_a_dir = tmp_path / "proj_a"
    proj_b_dir = tmp_path / "proj_b"
    proj_a_dir.mkdir()
    proj_b_dir.mkdir()
    proj_a = project_add_command(
        str(proj_a_dir), scope_types=["ui"], confirm_ownership=True, workspace_path=ws
    )
    proj_b = project_add_command(
        str(proj_b_dir), scope_types=["ui"], confirm_ownership=True, workspace_path=ws
    )
    assert isinstance(proj_a, Project) and isinstance(proj_b, Project)

    run_id = "run_api_vis_01"
    _seed_run_rows(ws, project_id=proj_a.id, run_id=run_id, check_id="chk_a", attempt_id="att_a")
    pm = PersistenceManager(ws)
    diff_art = pm.artifact_manager.store_run_artifact(
        run_id, "visual_diff", _MINIMAL_PNG, redaction_state="checked_clean"
    )
    base_art = pm.artifact_manager.store_run_artifact(
        run_id, "visual_baseline", _MINIMAL_PNG, redaction_state="checked_clean"
    )
    audit_bytes = json.dumps({"entries": []}).encode("utf-8")
    audit_art = pm.artifact_manager.store_run_artifact(
        run_id, "layout_audit", audit_bytes, redaction_state="checked_clean"
    )

    tokens_a = token_mgr.mint_token_pair(subject="user_a", projects=[proj_a.id], scopes=["read"])
    tokens_b = token_mgr.mint_token_pair(subject="user_b", projects=[proj_b.id], scopes=["read"])
    headers_a = {"Authorization": f"Bearer {tokens_a['access_token']}"}
    headers_b = {"Authorization": f"Bearer {tokens_b['access_token']}"}

    for art in (diff_art, base_art):
        resp = client.get(f"/api/v1/artifacts/{art['artifact_id']}", headers=headers_a)
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "image/png"
        assert "attachment" not in resp.headers.get("content-disposition", "")
        assert resp.content == _MINIMAL_PNG

    audit_resp = client.get(f"/api/v1/artifacts/{audit_art['artifact_id']}", headers=headers_a)
    assert audit_resp.status_code == 200
    assert audit_resp.headers["content-type"] == "application/json; charset=utf-8"
    assert (
        audit_resp.headers.get("content-disposition")
        == f'attachment; filename="{audit_art["artifact_id"]}.json"'
    )
    assert audit_resp.content == audit_bytes

    # /findings exposes visual_diffs even before report.json export is generated.
    runs_dir = proj_a.get_runs_dir(ws)
    runs_dir.mkdir(parents=True, exist_ok=True)
    (runs_dir / "run_1.json").write_text(
        json.dumps(
            {
                "run_id": run_id,
                "project_id": proj_a.id,
                "status": "failed",
                "verdict": "Failures found",
                "quality_disposition": "Rejected",
                "scope_types": ["ui"],
                "plan_revision": 1,
                "content_hash": "f" * 64,
                "checks": [
                    {
                        "check_id": "chk_a",
                        "check_key": "Check(capability=playwright_ui, browser=chromium)",
                        "capability_id": "playwright_ui",
                        "test_type": "ui",
                        "status": "Failed",
                        "attempts": [
                            {
                                "attempt_id": "att_a",
                                "attempt_number": 1,
                                "status": "Failed",
                                "visual_diffs": [
                                    {
                                        "snapshot_key": "home_api",
                                        "browser": "chromium",
                                        "viewport": "desktop",
                                        "theme": "light",
                                        "status": "failed",
                                        "diff_ratio": 0.1,
                                        "diff_artifact_id": diff_art["artifact_id"],
                                    }
                                ],
                            }
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    findings_resp = client.get(f"/api/v1/runs/{run_id}/findings", headers=headers_a)
    assert findings_resp.status_code == 200
    findings_body = findings_resp.json()
    assert len(findings_body["visual_diffs"]) == 1
    assert findings_body["visual_diffs"][0]["snapshot_key"] == "home_api"

    # Cross-project ACL denied with 403.
    for art in (diff_art, base_art, audit_art):
        denied = client.get(f"/api/v1/artifacts/{art['artifact_id']}", headers=headers_b)
        assert denied.status_code == 403


def test_triage_layout_defect_and_visual_regression_categories_and_no_ai() -> None:
    assert TriageCategory.LAYOUT_DEFECT == "layout_defect"
    assert TriageCategory.VISUAL_REGRESSION == "visual_regression"

    report = {
        "run_id": "run_triage_vis",
        "evidence": [],
        "checks": [],
        "findings": [
            {
                "check_id": "c1",
                "kind": "layout_defect",
                "title": "Header wraps awkwardly",
                "severity": "medium",
                "status": "Failed",
                "actual": "bad box",
            },
            {
                "check_id": "c2",
                "kind": "test_failure",
                "title": "Responsive check failed",
                "severity": "medium",
                "status": "Failed",
                "actual": "horizontal_overflow detected on mobile",
            },
            {
                "check_id": "c3",
                "kind": "test_failure",
                "title": "Nav bar defect",
                "severity": "medium",
                "status": "Failed",
                "actual": "element_overlap between CTA and footer",
            },
            {
                "check_id": "c4",
                "kind": "test_failure",
                "title": "Hero text cut off",
                "severity": "medium",
                "status": "Failed",
                "actual": "clipped_text in headline",
            },
            {
                "check_id": "c5",
                "kind": "test_failure",
                "title": "Muted button unreadable",
                "severity": "medium",
                "status": "Failed",
                "actual": "contrast_low 2.1:1",
            },
            {
                "check_id": "c6",
                "kind": "visual_regression",
                "title": "Snapshot mismatch",
                "severity": "high",
                "status": "Failed",
                "actual": "pixels changed",
            },
            {
                "check_id": "c7",
                "kind": "test_failure",
                "title": "Viewport size shifted",
                "severity": "high",
                "status": "Failed",
                "actual": "dimension_mismatch from 1280x720 to 1280x900",
            },
            {
                "check_id": "c8",
                "kind": "test_failure",
                "title": "Diff gate failed",
                "severity": "high",
                "status": "Failed",
                "actual": "visual diff exceeded threshold 0.005",
            },
            {
                "check_id": "c9",
                "kind": "test_failure",
                "title": "Baseline gate failed",
                "severity": "high",
                "status": "Failed",
                "actual": "Missing visual baseline(s) (1 snapshot(s))",
            },
            {
                "check_id": "c10",
                "kind": "test_failure",
                "title": "Baseline policy gate failed",
                "severity": "high",
                "status": "Failed",
                "actual": "Blocked by fail_on_missing_baseline=True",
            },
        ],
    }
    triage = build_triage_report(report)
    by_check = {c.check_ids[0]: c.category for c in triage.clusters}
    for cid in ("c1", "c2", "c3", "c4", "c5"):
        assert by_check[cid] == TriageCategory.LAYOUT_DEFECT, f"{cid} -> {by_check[cid]}"
    for cid in ("c6", "c7", "c8", "c9", "c10"):
        assert by_check[cid] == TriageCategory.VISUAL_REGRESSION, f"{cid} -> {by_check[cid]}"

    triage_src = Path(__file__).parents[1] / "asta" / "triage.py"
    tree = ast.parse(triage_src.read_text(encoding="utf-8"), filename=str(triage_src))
    forbidden = ("openai", "anthropic", "ollama", "llm", "langchain", "asta.ai")
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not any(f in alias.name.lower() for f in forbidden)
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not any(f in node.module.lower() for f in forbidden)


def test_triage_explicit_kind_precedence_and_enum_return_types() -> None:
    from asta.triage import _classify_item

    # Explicit typed kinds take precedence over conflicting heuristic substrings.
    report = {
        "run_id": "run_triage_precedence",
        "evidence": [],
        "checks": [],
        "findings": [
            {
                "check_id": "p_a11y",
                "kind": "a11y_violation",
                "title": "Button contrast",
                "severity": "medium",
                "status": "Failed",
                "actual": "contrast_low detected on submit button",
            },
            {
                "check_id": "p_visual",
                "kind": "visual_regression",
                "title": "Card snapshot changed",
                "severity": "high",
                "status": "Failed",
                "actual": "clipped_text in diff region",
            },
            {
                "check_id": "p_layout",
                "kind": "layout_defect",
                "title": "Overflow regression",
                "severity": "medium",
                "status": "Failed",
                "actual": "waiting for selector .nav caused horizontal overflow",
            },
        ],
    }
    triage = build_triage_report(report)
    by_check = {c.check_ids[0]: c.category for c in triage.clusters}
    assert by_check["p_a11y"] is TriageCategory.A11Y_DEFECT
    assert by_check["p_visual"] is TriageCategory.VISUAL_REGRESSION
    assert by_check["p_layout"] is TriageCategory.LAYOUT_DEFECT

    # Every branch of _classify_item returns a TriageCategory enum member.
    samples = [
        {"kind": "security_finding", "status": "Failed", "title": "eval()", "actual": "", "domain": "security"},
        {"kind": "layout_defect", "status": "Failed", "title": "wrap", "actual": "waiting for selector x", "domain": "ui"},
        {"kind": "visual_regression", "status": "Failed", "title": "diff", "actual": "clipped_text", "domain": "ui"},
        {"kind": "a11y_violation", "status": "Failed", "title": "contrast", "actual": "contrast_low", "domain": "ui"},
        {"kind": "test_failure", "status": "Failed", "title": "db", "actual": "postgres connection refused", "domain": "integration"},
        {"kind": "test_failure", "status": "Blocked", "title": "proxy", "actual": "egress proxy denied", "domain": "api"},
        {"kind": "flaky_result", "status": "Flaky", "title": "btn", "actual": "strict mode violation", "domain": "ui"},
        {"kind": "execution_error", "status": "Error", "title": "boom", "actual": "ModuleNotFoundError", "domain": "unit"},
        {"kind": "test_failure", "status": "Failed", "title": "api", "actual": "OpenAPI schema violation", "domain": "api"},
        {"kind": "test_failure", "status": "Failed", "title": "math", "actual": "AssertionError", "domain": "unit"},
        {"kind": "other", "status": "Inconclusive", "title": "mystery", "actual": "dunno", "domain": "unknown"},
    ]
    for kwargs in samples:
        cat = _classify_item(**kwargs)[0]
        assert isinstance(cat, TriageCategory), f"{kwargs} returned {type(cat)!r}: {cat!r}"


def test_report_replay_byte_identical_and_ai_free_with_visual_data(tmp_path: Path) -> None:
    script = r"""
import json
import os
import sys
import types
from pathlib import Path
from click.testing import CliRunner

class _BlockAI:
    def find_spec(self, fullname, path=None, target=None):
        if fullname in {"asta.ai.provider", "asta.ai.triage"} or fullname.startswith("asta.ai.provider."):
            raise AssertionError(f"AI module must not be imported during replay: {fullname}")
        return None

sys.meta_path.insert(0, _BlockAI())

pkg = types.ModuleType("asta.commands")
pkg.__path__ = [str(Path("asta/commands").resolve())]
sys.modules["asta.commands"] = pkg

from asta.commands.report import sta_report
from asta.models import Project
from asta.reporting import ReportComposer

ws = Path(sys.argv[1]) / "ws"
repo = Path(sys.argv[1]) / "repo"
ws.mkdir(parents=True, exist_ok=True)
repo.mkdir(parents=True, exist_ok=True)

proj_obj = Project.create(str(repo), ws, scope_types=["ui"], name="vis-replay")
summary = {
    "run_id": "run_vis_replay_01",
    "project_id": proj_obj.id,
    "project_name": proj_obj.name,
    "status": "failed",
    "verdict": "Failures found",
    "quality_disposition": "Rejected",
    "started_at": "2026-12-24T00:00:00Z",
    "completed_at": "2026-12-24T00:00:03Z",
    "plan_revision": 1,
    "content_hash": "d" * 64,
    "binding_id": "bind_vis",
    "scope_types": ["ui"],
    "source_hash_before": "e" * 64,
    "source_hash_after": "e" * 64,
    "source_unchanged": True,
    "checks": [{
        "check_id": "chk_vr",
        "check_key": "Check(capability=playwright_ui, browser=firefox)",
        "capability_id": "playwright_ui",
        "test_type": "ui",
        "browser": "firefox",
        "viewport": "mobile",
        "theme": "dark",
        "status": "Failed",
        "reason": "visual_regression detected",
        "attempts": [{
            "attempt_id": "att_vr",
            "attempt_number": 1,
            "status": "Failed",
            "exit_code": 1,
            "duration_seconds": 1.2,
            "artifacts": {},
            "visual_diffs": [{
                "snapshot_key": "home_deadbeef",
                "browser": "firefox",
                "viewport": "mobile",
                "theme": "dark",
                "status": "failed",
                "diff_ratio": 0.02,
                "dimension_mismatch": False,
                "dom_changes": ["shifted main#0 (0,0 100x100 -> 0,8 100x100)"],
            }],
        }],
    }],
}
composer = ReportComposer(ws)
g1 = {x.path.name: x.path.read_bytes() for x in composer.generate(summary, proj_obj.to_dict(), report_format="all", replay=True)}
g2 = {x.path.name: x.path.read_bytes() for x in composer.generate(summary, proj_obj.to_dict(), report_format="all", replay=True)}
assert g1["report.json"] == g2["report.json"]
assert g1["report.html"] == g2["report.html"]

runs_dir = ws / ".asta" / "projects" / proj_obj.id / "runs"
runs_dir.mkdir(parents=True, exist_ok=True)
(runs_dir / "run_1.json").write_text(json.dumps(summary), encoding="utf-8")

os.chdir(ws)
res = CliRunner().invoke(sta_report, [str(repo), "--run-id", summary["run_id"], "--replay", "--json"])
assert res.exit_code == 0, res.output
assert "asta.ai.provider" not in sys.modules
print("VISUAL_REPLAY_OK")
"""
    proc = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "VISUAL_REPLAY_OK" in proc.stdout
