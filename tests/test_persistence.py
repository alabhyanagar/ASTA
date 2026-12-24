from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from asta.audit import AuditActorType, AuditEventType, AuditFacade, AuditLogger, AuditSeverity
from asta.persistence import (
    BackupIntegrityError,
    BackupManager,
    Migration,
    MigrationManager,
    PersistenceManager,
    RetentionPolicy,
)
from asta.state_machine import RunStateMachine


def test_workspace_migrations_and_audit_share_one_database(tmp_path: Path):
    manager = PersistenceManager(tmp_path)

    assert manager.db_path == tmp_path / ".asta" / "asta.db"
    assert manager.migration_manager.get_applied_migrations() == [
        "1.0.0",
        "1.1.0",
        "1.2.0",
        "1.3.0",
        "1.4.0",
        "1.5.0",
        "1.6.0",
    ]
    assert not (tmp_path / ".asta" / "audit.db").exists()

    audit = AuditFacade(manager.db_path)
    event_id = audit.target_authorized(
        actor_id="test-user",
        actor_source="pytest",
        target="local-fixture",
        reason="Authorized smoke fixture",
        metadata={"target": "local-fixture", "token": "sk-test-secret-value"},
    )

    event = audit.logger.get_event(event_id)
    assert event is not None
    assert event["event_type"] == AuditEventType.TARGET_AUTHORIZED.value
    assert "[REDACTED]" in event["metadata_json"]

    state_machine = RunStateMachine(manager.db_path)
    assert state_machine.start_run(
        "run-smoke", "project-smoke", 1, "plan-hash", ["unit"], "high",
        [{"check_id": "check-smoke", "check_key": "pytest-unit", "capability_id": "pytest"}],
    )
    with closing(sqlite3.connect(manager.db_path)) as connection:
        tables = {row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )}
    assert {"schema_migrations", "projects", "runs", "audit_events", "run_state_machine"}.issubset(tables)


def test_artifact_store_is_content_addressed_and_retention_is_disabled(tmp_path: Path):
    manager = PersistenceManager(tmp_path)
    content = b"stable test evidence"

    first = manager.artifact_manager.store_artifact("attempt-1", "stdout", content)
    second = manager.artifact_manager.store_artifact("attempt-2", "stdout", content)

    assert first["content_hash"] == hashlib.sha256(content).hexdigest()
    assert first["file_path"] == second["file_path"]
    assert Path(first["file_path"]).read_bytes() == content
    assert manager.artifact_manager.get_artifact(first["artifact_id"]) == content
    assert manager.artifact_manager.verify_artifact_integrity(first["artifact_id"])
    assert RetentionPolicy().get_retention_days("unapproved-category") == -1
    assert manager.retention_manager.cleanup_expired() == {
        "runs_deleted": 0,
        "artifacts_deleted": 0,
        "audit_events_deleted": 0,
        "snapshots_deleted": 0,
    }

    Path(first["file_path"]).write_bytes(b"tampered evidence")
    assert not manager.artifact_manager.verify_artifact_integrity(first["artifact_id"])
    with pytest.raises(IOError, match="integrity verification failed"):
        manager.artifact_manager.get_artifact(first["artifact_id"])


def test_legacy_audit_database_imports_once_without_deleting_source(tmp_path: Path):
    metadata_dir = tmp_path / ".asta"
    legacy_path = metadata_dir / "audit.db"
    target_path = metadata_dir / "asta.db"
    legacy = AuditLogger(legacy_path)
    legacy.log_event(
        event_type=AuditEventType.PLAN_REVISION_CREATED,
        severity=AuditSeverity.INFO,
        actor_type=AuditActorType.USER,
        actor_id="test-user",
        actor_source="pytest",
        entity_type="plan",
        entity_id="plan-1",
        action="create_revision",
        reason="Legacy migration fixture",
    )

    target = AuditLogger(target_path)

    imported = target.query_events(entity_type="plan", entity_id="plan-1")
    assert len(imported) == 1
    assert imported[0]["event_type"] == AuditEventType.PLAN_REVISION_CREATED.value
    assert legacy_path.exists()
    assert len(target.query_events(entity_type="plan", entity_id="plan-1")) == 1



def test_failed_migration_rolls_back_schema_and_history(tmp_path: Path, capsys):
    db_path = tmp_path / "asta.db"
    migrations = MigrationManager(db_path)
    invalid = Migration(
        version="9.9.9",
        name="invalid_fixture",
        up_sql="CREATE TABLE migration_probe (id INTEGER); INVALID SQL;",
        down_sql="",
    )

    assert not migrations.apply_migration(invalid)
    assert "Migration 9.9.9 failed" in capsys.readouterr().out
    with closing(sqlite3.connect(db_path)) as connection:
        tables = {row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )}
        applied = connection.execute(
            "SELECT 1 FROM schema_migrations WHERE version = '9.9.9'"
        ).fetchone()
    assert "migration_probe" not in tables
    assert applied is None
def _insert_backup_fixture(
    manager: PersistenceManager, workspace: Path, suffix: str
) -> dict[str, str]:
    project_id = f"project-{suffix}"
    run_id = f"run-{suffix}"
    check_id = f"check-{suffix}"
    attempt_id = f"attempt-{suffix}"
    timestamp = "2026-12-02T00:00:00Z"

    with closing(sqlite3.connect(manager.db_path)) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute(
            """
            INSERT INTO projects (
                id, name, source_path, created_at, updated_at, profile_json,
                scope_json, config_json, credentials_json, dependencies_json,
                checks_included_json, checks_excluded_json, checks_blocked_json,
                checks_unsupported_json, checks_awaiting_authorization_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                project_id,
                f"Backup fixture {suffix}",
                str(workspace),
                timestamp,
                timestamp,
                "{}",
                "[]",
                "{}",
                "[]",
                "[]",
                "[]",
                "[]",
                "[]",
                "[]",
                "[]",
            ),
        )
        connection.execute(
            """
            INSERT INTO runs (
                id, project_id, plan_revision, content_hash, status, started_at, scope_types_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (run_id, project_id, 1, f"plan-{suffix}", "Passed", timestamp, '["unit"]'),
        )
        connection.execute(
            """
            INSERT INTO checks (
                id, run_id, key, title, capability_id, test_type, state, risk_level
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (check_id, run_id, "pytest-unit", "Unit check", "pytest", "unit", "Passed", "low"),
        )
        connection.execute(
            """
            INSERT INTO attempts (id, check_id, attempt_number, state)
            VALUES (?, ?, ?, ?)
            """,
            (attempt_id, check_id, 1, "Passed"),
        )
        connection.commit()

    attempt_artifact = manager.artifact_manager.store_artifact(
        attempt_id, "stdout", f"attempt evidence {suffix}".encode()
    )
    run_artifact = manager.artifact_manager.store_run_artifact(
        run_id, "report", f"run evidence {suffix}".encode()
    )
    return {
        "project_id": project_id,
        "run_id": run_id,
        "attempt_id": attempt_id,
        "attempt_artifact_id": attempt_artifact["artifact_id"],
        "attempt_artifact_path": attempt_artifact["file_path"],
        "attempt_artifact_hash": attempt_artifact["content_hash"],
        "run_artifact_id": run_artifact["artifact_id"],
        "run_artifact_path": run_artifact["file_path"],
        "run_artifact_hash": run_artifact["content_hash"],
    }


def test_backup_restore_closes_handles_and_restores_database_and_artifacts(tmp_path: Path):
    workspace = tmp_path / "primary"
    backup_root = tmp_path / "backups"
    manager = PersistenceManager(workspace)
    fixture = _insert_backup_fixture(manager, workspace, "restore")
    backup_manager = BackupManager(manager.db_path, manager.artifacts_dir, backup_root)

    backup_manager.create_backup("verified")
    Path(fixture["attempt_artifact_path"]).write_bytes(b"corrupted source")
    Path(fixture["run_artifact_path"]).unlink()
    manager.db_path.unlink()

    assert backup_manager.restore_backup("verified")
    with closing(sqlite3.connect(manager.db_path)) as connection:
        assert connection.execute(
            "SELECT name FROM projects WHERE id = ?", (fixture["project_id"],)
        ).fetchone() == ("Backup fixture restore",)
        assert connection.execute(
            "SELECT id FROM runs WHERE id = ?", (fixture["run_id"],)
        ).fetchone() == (fixture["run_id"],)
        assert connection.execute(
            "SELECT id FROM attempts WHERE id = ?", (fixture["attempt_id"],)
        ).fetchone() == (fixture["attempt_id"],)

    expected_artifacts = {
        "attempt": b"attempt evidence restore",
        "run": b"run evidence restore",
    }
    for artifact_key, expected_content in expected_artifacts.items():
        artifact_path = Path(fixture[f"{artifact_key}_artifact_path"])
        content_hash = fixture[f"{artifact_key}_artifact_hash"]
        restored_content = artifact_path.read_bytes()
        assert restored_content == expected_content
        assert hashlib.sha256(restored_content).hexdigest() == content_hash

    shutil.rmtree(workspace)
    shutil.rmtree(backup_root)
    assert not list(tmp_path.rglob("*.restore-*"))
    assert not list(tmp_path.rglob("*.rollback-*"))


@pytest.mark.parametrize("tampered_file", ["asta.db", "artifact"])
def test_restore_rejects_tampered_backup_without_changing_live_workspace(
    tmp_path: Path, tampered_file: str
):
    source_workspace = tmp_path / "source"
    target_workspace = tmp_path / "target"
    backup_root = tmp_path / "backups"
    source_manager = PersistenceManager(source_workspace)
    target_manager = PersistenceManager(target_workspace)
    _insert_backup_fixture(source_manager, source_workspace, "source")
    target_fixture = _insert_backup_fixture(target_manager, target_workspace, "target")
    source_backup_manager = BackupManager(
        source_manager.db_path, source_manager.artifacts_dir, backup_root
    )
    source_backup_manager.create_backup("tampered")

    backup_path = backup_root / "tampered"
    if tampered_file == "asta.db":
        with (backup_path / "asta.db").open("ab") as backup_database:
            backup_database.write(b"tampered")
    else:
        manifest = json.loads((backup_path / "manifest.json").read_text(encoding="utf-8"))
        relative_path = next(iter(manifest["artifact_sha256"]))
        (backup_path / "artifacts" / relative_path).write_bytes(b"tampered artifact")

    live_database_hash = hashlib.sha256(target_manager.db_path.read_bytes()).hexdigest()
    live_artifact_path = Path(target_fixture["attempt_artifact_path"])
    live_artifact_hash = hashlib.sha256(live_artifact_path.read_bytes()).hexdigest()
    restore_manager = BackupManager(
        target_manager.db_path, target_manager.artifacts_dir, backup_root
    )

    with pytest.raises(BackupIntegrityError):
        restore_manager.restore_backup("tampered")

    assert hashlib.sha256(target_manager.db_path.read_bytes()).hexdigest() == live_database_hash
    assert hashlib.sha256(live_artifact_path.read_bytes()).hexdigest() == live_artifact_hash
    with closing(sqlite3.connect(target_manager.db_path)) as connection:
        assert connection.execute(
            "SELECT name FROM projects WHERE id = ?", (target_fixture["project_id"],)
        ).fetchone() == ("Backup fixture target",)
    assert not list(tmp_path.rglob("*.restore-*"))
    assert not list(tmp_path.rglob("*.rollback-*"))

    shutil.rmtree(source_workspace)
    shutil.rmtree(target_workspace)
    shutil.rmtree(backup_root)


def test_backup_manager_prunes_expired_backups_after_retention_window(tmp_path: Path):
    from datetime import UTC, datetime, timedelta

    workspace = tmp_path / "workspace"
    backup_root = tmp_path / "backups"
    manager = PersistenceManager(workspace)
    _insert_backup_fixture(manager, workspace, "prune")
    backup_manager = BackupManager(manager.db_path, manager.artifacts_dir, backup_root)

    old_path = backup_manager.create_backup("expired-backup")
    fresh_path = backup_manager.create_backup("fresh-backup")

    now = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
    old_manifest = json.loads((old_path / "manifest.json").read_text(encoding="utf-8"))
    old_manifest["created_at"] = (now - timedelta(days=8)).isoformat().replace("+00:00", "Z")
    (old_path / "manifest.json").write_text(json.dumps(old_manifest), encoding="utf-8")

    fresh_manifest = json.loads((fresh_path / "manifest.json").read_text(encoding="utf-8"))
    fresh_manifest["created_at"] = (now - timedelta(days=2)).isoformat().replace("+00:00", "Z")
    (fresh_path / "manifest.json").write_text(json.dumps(fresh_manifest), encoding="utf-8")

    pruned = backup_manager.prune_expired_backups(retention_days=7, now=now)
    assert pruned == ["expired-backup"]
    assert not old_path.exists()
    assert fresh_path.exists()
    assert [entry["backup_name"] for entry in backup_manager.list_backups()] == ["fresh-backup"]

    shutil.rmtree(workspace)
    shutil.rmtree(backup_root)
