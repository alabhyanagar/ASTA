"""Tests for M5a Task 4: visual_baselines migration 1.6.0, GC/backup safety, and baseline CLI."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import CliRunner

from asta.audit import AuditEventType, AuditLogger
from asta.cli import cli
from asta.commands.common import KNOWN_TOP_LEVEL_COMMANDS, _infer_command_name
from asta.models import Project
from asta.persistence import (
    ArtifactKind,
    BackupIntegrityError,
    BackupManager,
    PersistenceManager,
)
from asta.visual_diff import make_snapshot_key


def _png_bytes(tag: str) -> bytes:
    """Distinct valid PNG per tag (baseline approval validates PNG content)."""
    import io

    from PIL import Image

    digest = hashlib.sha256(tag.encode()).digest()
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), (digest[0], digest[1], digest[2])).save(buf, format="PNG")
    return buf.getvalue()


def _write_blob(pm: PersistenceManager, content: bytes) -> tuple[str, Path]:
    digest = hashlib.sha256(content).hexdigest()
    path = pm.artifacts_dir / "by_hash" / digest[:2] / digest[2:4] / digest
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return digest, path


def _make_python_repo(tmp_path: Path, name: str) -> Path:
    repo = tmp_path / name
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "pyproject.toml").write_text(
        f'[project]\nname = "{name}"\nversion = "0.1.0"\n',
        encoding="utf-8",
    )
    (repo / "test_sample.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    return repo


def _seed_state_machine_attempt(
    pm: PersistenceManager,
    *,
    project_id: str,
    run_id: str,
    check_id: str,
    attempt_id: str,
) -> None:
    from asta.state_machine import RunStateMachine

    sm = RunStateMachine(pm.db_path)
    sm.start_run(
        run_id,
        project_id,
        1,
        f"plan-hash-{run_id}",
        ["ui"],
        "low",
        [{"check_id": check_id, "check_key": "Check(test_level=ui)", "capability_id": "playwright_ui"}],
    )
    with closing(sqlite3.connect(pm.db_path)) as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO attempt_state_machine
            (attempt_id, check_id, attempt_number, state)
            VALUES (?, ?, 1, 'Passed')
            """,
            (attempt_id, check_id),
        )
        conn.commit()


def _write_run_summary(workspace: Path, project_id: str, summary: dict) -> Path:
    runs_dir = workspace / ".asta" / "projects" / project_id / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    run_file = runs_dir / f"run_{summary['run_id']}.json"
    run_file.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return run_file


def test_migration_1_6_0_fresh_and_artifact_kinds(tmp_path: Path) -> None:
    assert ArtifactKind.VISUAL_BASELINE == "visual_baseline"
    assert ArtifactKind.VISUAL_DIFF == "visual_diff"
    assert ArtifactKind.LAYOUT_AUDIT == "layout_audit"

    pm = PersistenceManager(tmp_path)
    assert pm.migration_manager.get_applied_migrations() == [
        "1.0.0",
        "1.1.0",
        "1.2.0",
        "1.3.0",
        "1.4.0",
        "1.5.0",
        "1.6.0",
    ]
    with closing(sqlite3.connect(pm.db_path)) as conn:
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        indexes = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")
        }
    assert "visual_baselines" in tables
    assert "idx_visual_baselines_project" in indexes


def test_migration_1_6_0_upgrades_1_5_0_db_idempotently(tmp_path: Path) -> None:
    pm = PersistenceManager(tmp_path)
    pm.store_coverage_metrics(
        "run-existing",
        {"tool": "pytest", "line_rate": 0.75, "branch_rate": None, "per_file": []},
    )
    with closing(sqlite3.connect(pm.db_path)) as conn:
        conn.execute("DELETE FROM schema_migrations WHERE version = '1.6.0'")
        conn.execute("DROP TABLE visual_baselines")
        conn.commit()

    reopened = PersistenceManager(tmp_path)
    assert "1.6.0" in reopened.migration_manager.get_applied_migrations()
    assert reopened.get_coverage_metrics("run-existing")["line_rate"] == pytest.approx(0.75)

    reopened_again = PersistenceManager(tmp_path)
    assert reopened_again.migration_manager.get_applied_migrations().count("1.6.0") == 1


def test_upsert_get_list_delete_visual_baseline_and_validation(tmp_path: Path) -> None:
    pm = PersistenceManager(tmp_path)
    h1, blob1 = _write_blob(pm, _png_bytes("ONE"))
    h2, _blob2 = _write_blob(pm, _png_bytes("TWO"))
    missing_hash = hashlib.sha256(b"not-stored").hexdigest()

    with pytest.raises(ValueError, match="hex"):
        pm.upsert_visual_baseline(
            project_id="proj_a",
            snapshot_key="home_1234",
            browser="chromium",
            viewport="1280x720",
            content_hash="NOT-HEX",
        )
    with pytest.raises(ValueError, match="hex"):
        pm.upsert_visual_baseline(
            project_id="proj_a",
            snapshot_key="home_1234",
            browser="chromium",
            viewport="1280x720",
            content_hash=h1.upper(),
        )
    with pytest.raises(ValueError, match="not found"):
        pm.upsert_visual_baseline(
            project_id="proj_a",
            snapshot_key="home_1234",
            browser="chromium",
            viewport="1280x720",
            content_hash=missing_hash,
        )

    tampered_hash, tampered_path = _write_blob(pm, _png_bytes("ORIG"))
    tampered_path.write_bytes(_png_bytes("TAMPERED"))
    with pytest.raises(ValueError, match="mismatch"):
        pm.upsert_visual_baseline(
            project_id="proj_a",
            snapshot_key="home_1234",
            browser="chromium",
            viewport="1280x720",
            content_hash=tampered_hash,
        )

    expected_id = (
        "vbl_"
        + hashlib.sha256(b"proj_a:home_1234:chromium:1280x720:light").hexdigest()[:16]
    )
    fp1 = [{"tag": "h1", "role": "", "x": 10, "y": 20, "w": 100, "h": 40}]
    first = pm.upsert_visual_baseline(
        project_id="proj_a",
        snapshot_key="home_1234",
        browser="chromium",
        viewport="1280x720",
        theme="light",
        content_hash=h1,
        artifact_id="art_1111111111111111",
        dom_fingerprint=fp1,
        source_run_id="run_1",
        approved_by="alice",
    )
    assert first["baseline_id"] == expected_id
    assert first["content_hash"] == h1
    assert first["file_path"] == str(blob1)
    assert first["dom_fingerprint"] == fp1

    old_created_at = "2020-01-01T00:00:00Z"
    with closing(sqlite3.connect(pm.db_path)) as conn:
        conn.execute(
            "UPDATE visual_baselines SET created_at = ? WHERE baseline_id = ?",
            (old_created_at, expected_id),
        )
        conn.commit()

    fp2 = [{"tag": "h1", "role": "", "x": 12, "y": 22, "w": 120, "h": 44}]
    updated = pm.upsert_visual_baseline(
        project_id="proj_a",
        snapshot_key="home_1234",
        browser="chromium",
        viewport="1280x720",
        theme="light",
        content_hash=h2,
        artifact_id="art_2222222222222222",
        dom_fingerprint=fp2,
        source_run_id="run_2",
        approved_by="bob",
    )
    assert updated["baseline_id"] == expected_id
    assert updated["created_at"] == old_created_at
    assert updated["content_hash"] == h2
    assert updated["artifact_id"] == "art_2222222222222222"
    assert updated["dom_fingerprint"] == fp2
    assert updated["source_run_id"] == "run_2"
    assert updated["approved_by"] == "bob"

    fetched = pm.get_visual_baseline("proj_a", "home_1234", "chromium", "1280x720", "light")
    assert fetched is not None
    assert fetched["content_hash"] == h2
    assert fetched["dom_fingerprint"] == fp2

    pm.upsert_visual_baseline(
        project_id="proj_a",
        snapshot_key="settings_5678",
        browser="firefox",
        viewport="390x844",
        theme="dark",
        content_hash=h1,
    )
    assert len(pm.list_visual_baselines("proj_a")) == 2
    assert len(pm.list_visual_baselines("proj_a", browser="firefox")) == 1
    assert len(pm.list_visual_baselines("proj_a", viewport="390x844", theme="dark")) == 1
    assert pm.list_visual_baselines("proj_b") == []

    # Exact (project_id, baseline_id) scoping
    assert not pm.delete_visual_baseline("proj_b", expected_id)
    assert pm.delete_visual_baseline("proj_a", expected_id)
    assert not pm.delete_visual_baseline("proj_a", expected_id)
    assert pm.get_visual_baseline("proj_a", "home_1234", "chromium", "1280x720", "light") is None


def test_backup_validates_visual_baselines_references(tmp_path: Path) -> None:
    workspace = tmp_path / "ws_backup"
    backup_root = tmp_path / "backups"
    pm = PersistenceManager(workspace)
    digest, blob_path = _write_blob(pm, _png_bytes("BACKUP"))
    pm.upsert_visual_baseline(
        project_id="proj_bkp",
        snapshot_key="home_bkp",
        browser="chromium",
        viewport="1280x720",
        theme="light",
        content_hash=digest,
    )
    bm = BackupManager(pm.db_path, pm.artifacts_dir, backup_root)

    # Passes when intact
    backup_path = bm.create_backup("intact")
    assert backup_path.is_dir()

    # Corrupt blob is rejected
    blob_path.write_bytes(_png_bytes("CORRUPT"))
    with pytest.raises(BackupIntegrityError, match="visual_baselines|missing or corrupt"):
        bm.create_backup("corrupt")

    # Missing blob is rejected
    blob_path.unlink()
    with pytest.raises(BackupIntegrityError, match="missing or corrupt"):
        bm.create_backup("missing")

    # Pre-1.6.0 DB without visual_baselines table passes safely
    legacy_ws = tmp_path / "ws_legacy"
    legacy_pm = PersistenceManager(legacy_ws)
    with closing(sqlite3.connect(legacy_pm.db_path)) as conn:
        conn.execute("DROP TABLE visual_baselines")
        conn.commit()
    legacy_bm = BackupManager(legacy_pm.db_path, legacy_pm.artifacts_dir, backup_root)
    assert legacy_bm.create_backup("legacy").is_dir()


def test_delete_project_data_gc_preserves_shared_visual_baseline_blob(tmp_path: Path) -> None:
    pm = PersistenceManager(tmp_path)
    shared_hash, shared_blob = _write_blob(pm, _png_bytes("SHARED"))
    only_a_hash, only_a_blob = _write_blob(pm, _png_bytes("ONLY_A"))

    pm.upsert_visual_baseline(
        project_id="proj_a",
        snapshot_key="shared_page",
        browser="chromium",
        viewport="1280x720",
        content_hash=shared_hash,
    )
    pm.upsert_visual_baseline(
        project_id="proj_a",
        snapshot_key="only_a_page",
        browser="chromium",
        viewport="1280x720",
        content_hash=only_a_hash,
    )
    pm.upsert_visual_baseline(
        project_id="proj_b",
        snapshot_key="shared_page",
        browser="chromium",
        viewport="1280x720",
        content_hash=shared_hash,
    )

    res_a = pm.delete_project_data("proj_a")
    assert pm.list_visual_baselines("proj_a") == []
    assert len(pm.list_visual_baselines("proj_b")) == 1
    assert shared_hash in res_a["retained_shared_hashes"]
    assert only_a_hash in res_a["removed_artifact_hashes"]
    assert shared_blob.is_file()
    assert not only_a_blob.exists()

    res_b = pm.delete_project_data("proj_b")
    assert pm.list_visual_baselines("proj_b") == []
    assert shared_hash in res_b["removed_artifact_hashes"]
    assert not shared_blob.exists()

    # Pre-1.6.0 DB without visual_baselines table is safe to delete from
    legacy_ws = tmp_path / "ws_legacy_gc"
    legacy_pm = PersistenceManager(legacy_ws)
    with closing(sqlite3.connect(legacy_pm.db_path)) as conn:
        conn.execute("DROP TABLE visual_baselines")
        conn.commit()
    legacy_res = legacy_pm.delete_project_data("proj_legacy")
    assert legacy_res["project_id"] == "proj_legacy"


def test_common_command_registration_for_baseline() -> None:
    assert "baseline" in KNOWN_TOP_LEVEL_COMMANDS
    assert _infer_command_name(["baseline", "list"]) == "baseline.list"
    assert _infer_command_name(["baseline", "approve"]) == "baseline.approve"
    assert _infer_command_name(["baseline", "delete"]) == "baseline.delete"


def test_baseline_cli_approve_list_delete_and_guards(tmp_path: Path, monkeypatch) -> None:
    workspace = tmp_path / "ws_cli"
    workspace.mkdir()
    repo = _make_python_repo(tmp_path, "visapp")
    monkeypatch.chdir(workspace)

    runner = CliRunner()
    add_res = runner.invoke(
        cli,
        ["project", "add", str(repo), "--types", "unit", "--confirm-ownership", "--json"],
    )
    assert add_res.exit_code == 0, add_res.output
    project = Project.load(str(repo), workspace)
    assert project is not None

    pm = PersistenceManager(workspace)
    run_id = "run_vis_001"
    check_id = "chk_vis_001"
    attempt_id = "att_vis_001"
    _seed_state_machine_attempt(
        pm,
        project_id=project.id,
        run_id=run_id,
        check_id=check_id,
        attempt_id=attempt_id,
    )

    clean_png = _png_bytes("CLEAN1")
    clean_art = pm.artifact_manager.store_artifact(
        attempt_id, "screenshot", clean_png, redaction_state="checked_clean"
    )
    route_png = _png_bytes("ROUTE2")
    route_art = pm.artifact_manager.store_artifact(
        attempt_id, "screenshot", route_png, redaction_state="checked_clean"
    )
    quarantined_art = pm.artifact_manager.store_artifact(
        attempt_id, "screenshot", _png_bytes("SECRET"), redaction_state="quarantined"
    )
    fp = [{"tag": "button", "role": "button", "x": 4, "y": 8, "w": 80, "h": 32}]

    summary = {
        "run_id": run_id,
        "project_id": project.id,
        "status": "completed",
        "verdict": "Passed in tested scope",
        "quality_disposition": "Accepted",
        "started_at": "2026-12-24T00:00:00Z",
        "completed_at": "2026-12-24T00:01:00Z",
        "checks": [
            {
                "check_id": check_id,
                "check_key": "Check(test_level=ui)",
                "capability_id": "playwright_ui",
                "test_type": "ui",
                "status": "Passed",
                "attempts": [
                    {
                        "attempt_id": attempt_id,
                        "attempt_number": 1,
                        "status": "Passed",
                        "artifacts": {
                            "screenshot": {
                                **clean_art,
                                "snapshot_key": "home_clean",
                                "browser": "chromium",
                                "viewport": "1280x720",
                                "theme": "light",
                                "dom_fingerprint": fp,
                            },
                            "screenshot_2": {
                                **route_art,
                                "url": "http://localhost:8000/dashboard",
                                "browser": "firefox",
                                "viewport": "mobile",
                                "theme": "dark",
                            },
                            "screenshot_3": {
                                **quarantined_art,
                                "snapshot_key": "secret_page",
                                "browser": "chromium",
                                "viewport": "1280x720",
                                "theme": "light",
                            },
                        },
                    }
                ],
            }
        ],
    }
    _write_run_summary(workspace, project.id, summary)

    # 1. Approve without --all or any filter -> exit 2
    no_filter = runner.invoke(
        cli, ["baseline", "approve", str(repo), "--run-id", run_id, "--json"]
    )
    assert no_filter.exit_code == 2, no_filter.output
    no_filter_payload = json.loads(no_filter.stdout)
    assert no_filter_payload["command"] == "baseline.approve"
    assert no_filter_payload["exit_code"] == 2

    # 2. Approve --all refuses quarantined artifact atomically -> exit 2, nothing inserted
    all_quar = runner.invoke(
        cli, ["baseline", "approve", str(repo), "--run-id", run_id, "--all", "--json"]
    )
    assert all_quar.exit_code == 2, all_quar.output
    all_quar_payload = json.loads(all_quar.stdout)
    assert all_quar_payload["command"] == "baseline.approve"
    assert all_quar_payload["exit_code"] == 2
    assert pm.list_visual_baselines(project.id) == []

    # 3. Approve single clean candidate by snapshot-key succeeds
    approve_one = runner.invoke(
        cli,
        [
            "baseline",
            "approve",
            str(repo),
            "--run-id",
            run_id,
            "--snapshot-key",
            "home_clean",
            "--json",
        ],
    )
    assert approve_one.exit_code == 0, approve_one.output
    approve_payload = json.loads(approve_one.stdout)
    assert approve_payload["command"] == "baseline.approve"
    assert approve_payload["status"] == "approved"
    assert approve_payload["data"]["count"] == 1
    approved_row = approve_payload["data"]["baselines"][0]
    assert approved_row["snapshot_key"] == "home_clean"
    assert approved_row["content_hash"] == clean_art["content_hash"]
    assert approved_row["dom_fingerprint"] == fp
    baseline_id = approved_row["baseline_id"]

    # 4. Approve URL-derived candidate using normalized viewport & browser filter
    approve_route = runner.invoke(
        cli,
        [
            "baseline",
            "approve",
            str(repo),
            "--run-id",
            run_id,
            "--browser",
            "firefox",
            "--viewport",
            "mobile",
            "--theme",
            "dark",
            "--json",
        ],
    )
    assert approve_route.exit_code == 0, approve_route.output
    route_row = json.loads(approve_route.stdout)["data"]["baselines"][0]
    assert route_row["snapshot_key"] == make_snapshot_key("http://localhost:8000/dashboard")

    # 5. List all and filtered
    list_all = runner.invoke(cli, ["baseline", "list", str(repo), "--json"])
    assert list_all.exit_code == 0, list_all.output
    list_payload = json.loads(list_all.stdout)
    assert list_payload["command"] == "baseline.list"
    assert list_payload["data"]["count"] == 2

    list_filtered = runner.invoke(
        cli,
        ["baseline", "list", str(repo), "--browser", "chromium", "--json"],
    )
    assert list_filtered.exit_code == 0, list_filtered.output
    assert json.loads(list_filtered.stdout)["data"]["count"] == 1

    # 6. Audit event logged for approval
    audit_logger = AuditLogger(pm.db_path)
    approved_events = audit_logger.query_events(
        event_type=AuditEventType.VISUAL_BASELINE_APPROVED
    )
    assert len(approved_events) == 2

    # 7. Delete existing baseline succeeds and emits audit event
    del_ok = runner.invoke(
        cli, ["baseline", "delete", str(repo), baseline_id, "--json"]
    )
    assert del_ok.exit_code == 0, del_ok.output
    del_payload = json.loads(del_ok.stdout)
    assert del_payload["command"] == "baseline.delete"
    assert del_payload["data"]["deleted"] is True

    deleted_events = audit_logger.query_events(
        event_type=AuditEventType.VISUAL_BASELINE_DELETED
    )
    assert len(deleted_events) == 1
    assert deleted_events[0]["entity_id"] == baseline_id

    # 8. Delete missing baseline -> exit 2
    del_missing = runner.invoke(
        cli, ["baseline", "delete", str(repo), "vbl_doesnotexist", "--json"]
    )
    assert del_missing.exit_code == 2, del_missing.output
    assert json.loads(del_missing.stdout)["error"]["code"] == "baseline_not_found"

    # 9. Invalid filter -> exit 2
    bad_browser = runner.invoke(
        cli, ["baseline", "list", str(repo), "--browser", "safari", "--json"]
    )
    assert bad_browser.exit_code == 2, bad_browser.output

    # 10. Tampered blob on disk blocks approval -> exit 2
    Path(clean_art["file_path"]).write_bytes(_png_bytes("TAMPERED"))
    approve_tampered = runner.invoke(
        cli,
        [
            "baseline",
            "approve",
            str(repo),
            "--run-id",
            run_id,
            "--snapshot-key",
            "home_clean",
            "--json",
        ],
    )
    assert approve_tampered.exit_code == 2, approve_tampered.output

    # 11. Missing/unverified artifact metadata blocks approval -> exit 2
    summary["checks"][0]["attempts"][0]["artifacts"]["screenshot_4"] = {
        "artifact_id": "art_0000000000000000",
        "artifact_type": "screenshot",
        "snapshot_key": "unverified_page",
        "browser": "chromium",
        "viewport": "1280x720",
        "theme": "light",
    }
    _write_run_summary(workspace, project.id, summary)
    approve_unverified = runner.invoke(
        cli,
        [
            "baseline",
            "approve",
            str(repo),
            "--run-id",
            run_id,
            "--snapshot-key",
            "unverified_page",
            "--json",
        ],
    )
    assert approve_unverified.exit_code == 2, approve_unverified.output

    # 12. Archived project blocks approve/delete while allowing list
    arch = runner.invoke(cli, ["project", "archive", str(repo), "--json"])
    assert arch.exit_code == 0, arch.output
    assert runner.invoke(cli, ["baseline", "list", str(repo), "--json"]).exit_code == 0
    assert (
        runner.invoke(
            cli,
            [
                "baseline",
                "approve",
                str(repo),
                "--run-id",
                run_id,
                "--snapshot-key",
                "home_clean",
                "--json",
            ],
        ).exit_code
        == 2
    )
    assert (
        runner.invoke(
            cli, ["baseline", "delete", str(repo), route_row["baseline_id"], "--json"]
        ).exit_code
        == 2
    )


def test_baseline_approve_rejects_non_visual_artifact_type_from_db(
    tmp_path: Path, monkeypatch
) -> None:
    workspace = tmp_path / "ws_type_check"
    workspace.mkdir()
    repo = _make_python_repo(tmp_path, "typeapp")
    monkeypatch.chdir(workspace)

    runner = CliRunner()
    add_res = runner.invoke(
        cli,
        ["project", "add", str(repo), "--types", "unit", "--confirm-ownership", "--json"],
    )
    assert add_res.exit_code == 0, add_res.output
    project = Project.load(str(repo), workspace)
    assert project is not None

    pm = PersistenceManager(workspace)
    run_id = "run_type_001"
    check_id = "chk_type_001"
    attempt_id = "att_type_001"
    _seed_state_machine_attempt(
        pm,
        project_id=project.id,
        run_id=run_id,
        check_id=check_id,
        attempt_id=attempt_id,
    )

    spoofed_stdout = pm.artifact_manager.store_artifact(
        attempt_id, "stdout", b"not a screenshot", redaction_state="checked_clean"
    )
    spoofed_diff = pm.artifact_manager.store_artifact(
        attempt_id, "visual_diff", _png_bytes("DIFF"), redaction_state="checked_clean"
    )
    summary = {
        "run_id": run_id,
        "project_id": project.id,
        "status": "completed",
        "verdict": "Passed in tested scope",
        "quality_disposition": "Accepted",
        "started_at": "2026-12-24T00:00:00Z",
        "completed_at": "2026-12-24T00:01:00Z",
        "checks": [
            {
                "check_id": check_id,
                "check_key": "Check(test_level=ui)",
                "capability_id": "playwright_ui",
                "test_type": "ui",
                "status": "Passed",
                "attempts": [
                    {
                        "attempt_id": attempt_id,
                        "attempt_number": 1,
                        "status": "Passed",
                        "artifacts": {
                            "screenshot": {
                                "artifact_id": spoofed_stdout["artifact_id"],
                                "artifact_type": "screenshot",
                                "content_hash": spoofed_stdout["content_hash"],
                                "snapshot_key": "spoofed_stdout",
                                "browser": "chromium",
                                "viewport": "1280x720",
                                "theme": "light",
                            },
                            "screenshot_2": {
                                "artifact_id": spoofed_diff["artifact_id"],
                                "artifact_type": "screenshot",
                                "content_hash": spoofed_diff["content_hash"],
                                "snapshot_key": "spoofed_diff",
                                "browser": "chromium",
                                "viewport": "1280x720",
                                "theme": "light",
                            },
                        },
                    }
                ],
            }
        ],
    }
    _write_run_summary(workspace, project.id, summary)

    for snap_key in ("spoofed_stdout", "spoofed_diff"):
        res = runner.invoke(
            cli,
            [
                "baseline",
                "approve",
                str(repo),
                "--run-id",
                run_id,
                "--snapshot-key",
                snap_key,
                "--json",
            ],
        )
        assert res.exit_code == 2, res.output
        payload = json.loads(res.stdout)
        assert payload["error"]["code"] == "artifact_type_invalid"

    assert pm.list_visual_baselines(project.id) == []


def test_baseline_viewport_preset_and_dimensions_matching(
    tmp_path: Path, monkeypatch
) -> None:
    workspace = tmp_path / "ws_viewport"
    workspace.mkdir()
    repo = _make_python_repo(tmp_path, "vpapp")
    monkeypatch.chdir(workspace)

    runner = CliRunner()
    add_res = runner.invoke(
        cli,
        ["project", "add", str(repo), "--types", "unit", "--confirm-ownership", "--json"],
    )
    assert add_res.exit_code == 0, add_res.output
    project = Project.load(str(repo), workspace)
    assert project is not None

    pm = PersistenceManager(workspace)
    run_id = "run_vp_001"
    check_id = "chk_vp_001"
    attempt_id = "att_vp_001"
    _seed_state_machine_attempt(
        pm,
        project_id=project.id,
        run_id=run_id,
        check_id=check_id,
        attempt_id=attempt_id,
    )

    desk_art = pm.artifact_manager.store_artifact(
        attempt_id, "screenshot", _png_bytes("DESK"), redaction_state="checked_clean"
    )
    mob_art = pm.artifact_manager.store_artifact(
        attempt_id, "screenshot", _png_bytes("MOB"), redaction_state="checked_clean"
    )
    legacy_art = pm.artifact_manager.store_artifact(
        attempt_id, "screenshot", _png_bytes("LEG"), redaction_state="checked_clean"
    )
    summary = {
        "run_id": run_id,
        "project_id": project.id,
        "status": "completed",
        "verdict": "Passed in tested scope",
        "quality_disposition": "Accepted",
        "started_at": "2026-12-24T00:00:00Z",
        "completed_at": "2026-12-24T00:01:00Z",
        "checks": [
            {
                "check_id": check_id,
                "check_key": "Check(test_level=ui)",
                "capability_id": "playwright_ui",
                "test_type": "ui",
                "status": "Passed",
                "attempts": [
                    {
                        "attempt_id": attempt_id,
                        "attempt_number": 1,
                        "status": "Passed",
                        "artifacts": {
                            "screenshot": {
                                **desk_art,
                                "snapshot_key": "home_desk",
                                "browser": "chromium",
                                "viewport": "1280x720",
                                "theme": "light",
                            },
                            "screenshot_2": {
                                **mob_art,
                                "snapshot_key": "home_mob",
                                "browser": "chromium",
                                "viewport": "mobile",
                                "theme": "light",
                            },
                            "screenshot_3": {
                                **legacy_art,
                                "snapshot_key": "home_legacy",
                                "browser": "chromium",
                                "viewport": "legacy-custom",
                                "theme": "light",
                            },
                        },
                    }
                ],
            }
        ],
    }
    _write_run_summary(workspace, project.id, summary)

    # Preset filter matches WxH candidate
    approve_desk = runner.invoke(
        cli,
        [
            "baseline",
            "approve",
            str(repo),
            "--run-id",
            run_id,
            "--viewport",
            "desktop",
            "--json",
        ],
    )
    assert approve_desk.exit_code == 0, approve_desk.output
    desk_payload = json.loads(approve_desk.stdout)
    assert desk_payload["data"]["count"] == 1
    assert desk_payload["data"]["baselines"][0]["snapshot_key"] == "home_desk"

    # WxH filter matches preset candidate
    approve_mob = runner.invoke(
        cli,
        [
            "baseline",
            "approve",
            str(repo),
            "--run-id",
            run_id,
            "--viewport",
            "390x844",
            "--json",
        ],
    )
    assert approve_mob.exit_code == 0, approve_mob.output
    mob_payload = json.loads(approve_mob.stdout)
    assert mob_payload["data"]["count"] == 1
    assert mob_payload["data"]["baselines"][0]["snapshot_key"] == "home_mob"

    # List mirrors preset <-> WxH equivalence
    list_desk = runner.invoke(
        cli, ["baseline", "list", str(repo), "--viewport", "desktop", "--json"]
    )
    assert list_desk.exit_code == 0, list_desk.output
    assert [b["snapshot_key"] for b in json.loads(list_desk.stdout)["data"]["baselines"]] == [
        "home_desk"
    ]

    list_mob = runner.invoke(
        cli, ["baseline", "list", str(repo), "--viewport", "390x844", "--json"]
    )
    assert list_mob.exit_code == 0, list_mob.output
    assert [b["snapshot_key"] for b in json.loads(list_mob.stdout)["data"]["baselines"]] == [
        "home_mob"
    ]

    # Unparseable candidate viewport does not crash filter matching
    approve_tablet = runner.invoke(
        cli,
        [
            "baseline",
            "approve",
            str(repo),
            "--run-id",
            run_id,
            "--viewport",
            "tablet",
            "--json",
        ],
    )
    assert approve_tablet.exit_code == 2, approve_tablet.output
    assert json.loads(approve_tablet.stdout)["error"]["code"] == "no_matching_candidates"


def test_baseline_approve_all_skips_unkeyed_and_validates_batch_atomically(
    tmp_path: Path, monkeypatch
) -> None:
    from asta.commands.baseline import _verify_candidate_artifact

    workspace = tmp_path / "ws_atomic"
    workspace.mkdir()
    repo = _make_python_repo(tmp_path, "atomicapp")
    monkeypatch.chdir(workspace)

    runner = CliRunner()
    add_res = runner.invoke(
        cli,
        ["project", "add", str(repo), "--types", "unit", "--confirm-ownership", "--json"],
    )
    assert add_res.exit_code == 0, add_res.output
    project = Project.load(str(repo), workspace)
    assert project is not None

    pm = PersistenceManager(workspace)
    run_id = "run_atomic_001"
    check_id = "chk_atomic_001"
    attempt_id = "att_atomic_001"
    _seed_state_machine_attempt(
        pm,
        project_id=project.id,
        run_id=run_id,
        check_id=check_id,
        attempt_id=attempt_id,
    )

    keyed_art_1 = pm.artifact_manager.store_artifact(
        attempt_id, "screenshot", _png_bytes("KEYED1"), redaction_state="checked_clean"
    )
    keyed_art_2 = pm.artifact_manager.store_artifact(
        attempt_id, "screenshot", _png_bytes("KEYED2"), redaction_state="checked_clean"
    )
    unkeyed_art = pm.artifact_manager.store_artifact(
        attempt_id, "screenshot", _png_bytes("FAIL1"), redaction_state="checked_clean"
    )

    # 1. _verify_candidate_artifact rejects blank/whitespace identity fields before commit.
    with pytest.raises(Exception) as exc_info:
        _verify_candidate_artifact(
            pm,
            {
                "snapshot_key": "   ",
                "browser": "chromium",
                "viewport": "1280x720",
                "theme": "light",
                "artifact_id": keyed_art_1["artifact_id"],
                "content_hash": keyed_art_1["content_hash"],
                "dom_fingerprint": None,
            },
            project_id=project.id,
            run_id=run_id,
        )
    assert getattr(exc_info.value, "error_code", None) == "baseline_validation_failed"

    summary = {
        "run_id": run_id,
        "project_id": project.id,
        "status": "completed",
        "verdict": "Passed in tested scope",
        "quality_disposition": "Accepted",
        "started_at": "2026-12-24T00:00:00Z",
        "completed_at": "2026-12-24T00:01:00Z",
        "checks": [
            {
                "check_id": check_id,
                "check_key": "Check(test_level=ui)",
                "capability_id": "playwright_ui",
                "test_type": "ui",
                "status": "Passed",
                "attempts": [
                    {
                        "attempt_id": attempt_id,
                        "attempt_number": 1,
                        "status": "Passed",
                        "artifacts": {
                            "screenshot": {
                                **keyed_art_1,
                                "snapshot_key": "home_ok",
                                "browser": "chromium",
                                "viewport": "1280x720",
                                "theme": "light",
                            },
                            "screenshot_2": {
                                **keyed_art_2,
                                "snapshot_key": "about_ok",
                                "browser": "chromium",
                                "viewport": "1280x720",
                                "theme": "light",
                            },
                            "screenshot_3": {
                                **unkeyed_art,
                                "browser": "chromium",
                                "viewport": "1280x720",
                                "theme": "light",
                            },
                        },
                    }
                ],
            }
        ],
    }
    _write_run_summary(workspace, project.id, summary)

    # 2. If candidate #2 fails canonical by_hash symlink check, candidate #1 is NOT committed.
    second_hash = keyed_art_2["content_hash"]
    orig_is_symlink = Path.is_symlink

    def _fake_is_symlink(self: Path) -> bool:
        if self.name == second_hash:
            return True
        return orig_is_symlink(self)

    with monkeypatch.context() as mp:
        mp.setattr(Path, "is_symlink", _fake_is_symlink)
        fail_res = runner.invoke(
            cli,
            ["baseline", "approve", str(repo), "--run-id", run_id, "--all", "--json"],
        )
    assert fail_res.exit_code == 2, fail_res.output
    assert json.loads(fail_res.stdout)["error"]["code"] == "artifact_integrity_failed"
    assert pm.list_visual_baselines(project.id) == []

    # 3. With clean blobs, `--all` approves only the 2 keyed screenshots and skips the unkeyed one.
    ok_res = runner.invoke(
        cli,
        ["baseline", "approve", str(repo), "--run-id", run_id, "--all", "--json"],
    )
    assert ok_res.exit_code == 0, ok_res.output
    payload = json.loads(ok_res.stdout)
    assert payload["data"]["count"] == 2
    assert payload["data"]["skipped_unkeyed"] == 1
    keys = {row["snapshot_key"] for row in payload["data"]["baselines"]}
    assert keys == {"home_ok", "about_ok"}
    assert unkeyed_art["artifact_id"] not in keys
