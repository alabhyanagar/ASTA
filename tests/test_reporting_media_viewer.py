"""Tests for offline Playwright media & interactive trace timeline in report.html (M4b)."""

from __future__ import annotations

import io
import json
import zipfile
from contextlib import closing
from pathlib import Path

import jsonschema

from asta.models import Project, project_add_command
from asta.persistence import PersistenceManager
from asta.reporting import REPORT_JSON_SCHEMA, ReportComposer, ReportError
from asta.sqlite_utils import connect_sqlite
from asta.state_machine import RunStateMachine


def _make_trace_zip(action_selector: str, console_text: str) -> bytes:
    buf = io.BytesIO()
    lines = [
        {"type": "before", "callId": "c1", "apiName": "locator.click", "params": {"selector": action_selector}, "startTime": 1.0},
        {"type": "after", "callId": "c1", "endTime": 12.0},
        {"type": "console", "messageType": "error", "text": console_text, "time": 5.0},
    ]
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("trace.trace", "\n".join(json.dumps(x) for x in lines))
    return buf.getvalue()


def test_report_html_embeds_offline_media_and_escapes_trace_xss(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    proj_dir = tmp_path / "proj"
    proj_dir.mkdir()
    proj = project_add_command(str(proj_dir), scope_types=["ui"], confirm_ownership=True, workspace_path=ws)
    assert isinstance(proj, Project)

    db_path = ws / ".asta" / "asta.db"
    RunStateMachine(db_path)
    run_id = "run_media0000001"
    with closing(connect_sqlite(db_path)) as conn:
        conn.execute(
            """
            INSERT INTO run_state_machine
            (run_id, project_id, plan_revision, content_hash, state, scope_types_json, risk_approval, created_at, updated_at)
            VALUES (?, ?, 1, 'h1', 'failed', '["ui"]', 'high', '2026-12-23T00:00:00Z', '2026-12-23T00:00:00Z')
            """,
            (run_id, proj.id),
        )
        conn.execute(
            """
            INSERT INTO check_state_machine
            (check_id, run_id, check_key, capability_id, state)
            VALUES ('chk_ui', ?, 'Check(test_level=ui)', 'playwright_ui', 'failed')
            """,
            (run_id,),
        )
        conn.execute(
            """
            INSERT INTO attempt_state_machine
            (attempt_id, check_id, attempt_number, state)
            VALUES ('att_ui', 'chk_ui', 1, 'Failed')
            """
        )
        conn.commit()

    pm = PersistenceManager(ws)
    png_art = pm.artifact_manager.store_artifact("att_ui", "screenshot", b"\x89PNG\r\n\x1a\nOK", redaction_state="checked_clean")
    vid_art = pm.artifact_manager.store_artifact("att_ui", "video", b"WEBM_DATA", redaction_state="checked_clean")
    xss_payload = "</script><img src=x onerror=alert(1)>"
    trc_art = pm.artifact_manager.store_artifact(
        "att_ui", "trace", _make_trace_zip(xss_payload, f"Boom {xss_payload}"), redaction_state="checked_clean"
    )
    dirty_art = pm.artifact_manager.store_artifact("att_ui", "screenshot", b"SECRET_IMG", redaction_state="quarantined")
    unknown_art = {"artifact_id": "art_unknown_missing_meta", "artifact_type": "screenshot"}

    summary = {
        "run_id": run_id,
        "project_id": proj.id,
        "status": "failed",
        "overall_verdict": "Failures found",
        "quality_disposition": "Rejected",
        "scope_types": ["ui"],
        "plan_revision": 1,
        "content_hash": "h1",
        "started_at": "2026-12-23T00:00:00Z",
        "completed_at": "2026-12-23T00:00:10Z",
        "checks": [
            {
                "check_id": "chk_ui",
                "check_key": "Check(test_level=ui)",
                "capability_id": "playwright_ui",
                "test_type": "ui",
                "status": "Failed",
                "expectation_source": "user_criteria",
                "attempts": [
                    {
                        "attempt_id": "att_ui",
                        "attempt_number": 1,
                        "status": "Failed",
                        "exit_code": 1,
                        "duration_seconds": 5,
                        "artifacts": {
                            "screenshot": png_art,
                            "video": vid_art,
                            "trace": trc_art,
                            "screenshot_2": dirty_art,
                            "screenshot_unknown": unknown_art,
                        },
                    }
                ],
            }
        ],
    }

    composer = ReportComposer(ws)
    generated = composer.generate(summary=summary, project=proj.to_dict(), report_format="all")
    by_type = {g.artifact_type: g for g in generated}
    assert "report_json" in by_type and "report_html" in by_type

    # REPORT_SCHEMA remains strictly valid (additionalProperties: false untouched).
    report_json = json.loads(by_type["report_json"].path.read_text(encoding="utf-8"))
    jsonschema.validate(instance=report_json, schema=REPORT_JSON_SCHEMA)

    # Media files exported for clean artifacts only; quarantined excluded.
    media_dir = ws / "reports" / run_id / "media"
    assert (media_dir / f"{png_art['artifact_id']}.png").is_file()
    assert (media_dir / f"{vid_art['artifact_id']}.webm").is_file()
    assert (media_dir / f"{trc_art['artifact_id']}.zip").is_file()
    assert not (media_dir / f"{dirty_art['artifact_id']}.png").exists()
    assert not (media_dir / f"{unknown_art['artifact_id']}.png").exists()

    # Raw XSS payload must never appear unescaped inside report.html.
    html_text = by_type["report_html"].path.read_text(encoding="utf-8")
    assert xss_payload not in html_text
    assert "\\u003c/script\\u003e" in html_text
    assert f"media/{png_art['artifact_id']}.png" in html_text
    assert f"media/{vid_art['artifact_id']}.webm" in html_text
    assert f"media/{trc_art['artifact_id']}.zip" in html_text
    manifest_json = html_text.split("const mediaManifest = ")[1].split(";")[0]
    assert dirty_art["artifact_id"] not in manifest_json
    assert unknown_art["artifact_id"] not in manifest_json
    assert 'role="dialog"' in html_text


def test_report_html_refuses_symlinked_media_dir(tmp_path: Path) -> None:
    import pytest

    ws = tmp_path / "ws_sym"
    proj_dir = tmp_path / "proj_sym"
    proj_dir.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    proj = project_add_command(str(proj_dir), scope_types=["ui"], confirm_ownership=True, workspace_path=ws)
    assert isinstance(proj, Project)

    db_path = ws / ".asta" / "asta.db"
    RunStateMachine(db_path)
    run_id = "run_symmedia001"
    with closing(connect_sqlite(db_path)) as conn:
        conn.execute(
            """
            INSERT INTO run_state_machine
            (run_id, project_id, plan_revision, content_hash, state, scope_types_json, risk_approval, created_at, updated_at)
            VALUES (?, ?, 1, 'h1', 'failed', '["ui"]', 'high', '2026-12-23T00:00:00Z', '2026-12-23T00:00:00Z')
            """,
            (run_id, proj.id),
        )
        conn.execute(
            """
            INSERT INTO check_state_machine
            (check_id, run_id, check_key, capability_id, state)
            VALUES ('chk_sym', ?, 'Check(test_level=ui)', 'playwright_ui', 'failed')
            """,
            (run_id,),
        )
        conn.execute(
            """
            INSERT INTO attempt_state_machine
            (attempt_id, check_id, attempt_number, state)
            VALUES ('att_sym', 'chk_sym', 1, 'Failed')
            """
        )
        conn.commit()

    pm = PersistenceManager(ws)
    png_art = pm.artifact_manager.store_artifact("att_sym", "screenshot", b"\x89PNG\r\n\x1a\nOK", redaction_state="checked_clean")
    media_dir = ws / "reports" / run_id / "media"
    media_dir.parent.mkdir(parents=True, exist_ok=True)
    try:
        media_dir.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("Symlink creation not permitted on this Windows host")

    summary = {
        "run_id": run_id,
        "project_id": proj.id,
        "status": "failed",
        "overall_verdict": "Failures found",
        "quality_disposition": "Rejected",
        "scope_types": ["ui"],
        "plan_revision": 1,
        "content_hash": "h1",
        "started_at": "2026-12-23T00:00:00Z",
        "completed_at": "2026-12-23T00:00:10Z",
        "checks": [
            {
                "check_id": "chk_sym",
                "check_key": "Check(test_level=ui)",
                "capability_id": "playwright_ui",
                "test_type": "ui",
                "status": "Failed",
                "expectation_source": "user_criteria",
                "attempts": [
                    {
                        "attempt_id": "att_sym",
                        "attempt_number": 1,
                        "status": "Failed",
                        "exit_code": 1,
                        "duration_seconds": 1,
                        "artifacts": {"screenshot": png_art},
                    }
                ],
            }
        ],
    }
    # Consistent with run-directory symlink refusal: ReportError, handled
    # cleanly by CLI/API/MCP callers; nothing is written outside.
    with pytest.raises(ReportError, match="symlinked media"):
        ReportComposer(ws).generate(summary=summary, project=proj.to_dict(), report_format="html")
    assert not (outside / f"{png_art['artifact_id']}.png").exists()
