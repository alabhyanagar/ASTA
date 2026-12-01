from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from asta.audit import AuditActorType, AuditEventType, AuditFacade, AuditLogger, AuditSeverity
from asta.persistence import Migration, MigrationManager, PersistenceManager, RetentionPolicy
from asta.state_machine import RunStateMachine


def test_workspace_migrations_and_audit_share_one_database(tmp_path: Path):
    manager = PersistenceManager(tmp_path)

    assert manager.db_path == tmp_path / ".asta" / "asta.db"
    assert manager.migration_manager.get_applied_migrations() == ["1.0.0", "1.1.0", "1.2.0", "1.3.0"]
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
