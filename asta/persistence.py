#!/usr/bin/env python3
"""
ASTA M1 local persistence implementation.

The initial local implementation uses stdlib SQLite with versioned SQL migrations
and SHA-256 content-addressed artifact files. Hosted database/storage backends are
future options, not part of the current local-first milestone.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import sqlite3
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any

from asta.sqlite_utils import connect_sqlite

_ARTIFACT_STORE_LOCK = threading.Lock()


@contextlib.contextmanager
def _sqlite_connection(database_path: Path, *args: Any, **kwargs: Any):
    """Commit or roll back a SQLite transaction and always close its handle."""
    connection = connect_sqlite(database_path, *args, **kwargs)
    try:
        yield connection
        if connection.in_transaction:
            connection.commit()
    except BaseException:
        if connection.in_transaction:
            connection.rollback()
        raise
    finally:
        connection.close()


# ==============================================================================
# Physical Data Contracts
# ==============================================================================


class EntityType(StrEnum):
    """Types of entities in the persistence layer."""

    PROJECT = "project"
    RUN = "run"
    CHECK = "check"
    ATTEMPT = "attempt"
    FINDING = "finding"
    ARTIFACT = "artifact"
    APPROVAL = "approval"
    RECOMMENDATION = "recommendation"
    AUDIT_EVENT = "audit_event"
    CREDENTIAL_REF = "credential_ref"


class ArtifactKind(StrEnum):
    """Canonical artifact types stored through ArtifactManager (ASTA-211/213)."""

    STDOUT = "stdout"
    STDERR = "stderr"
    JUNIT_XML = "junit_xml"
    WORKER_META = "worker_meta"
    COVERAGE = "coverage"
    SCREENSHOT = "screenshot"
    TRACE = "trace"
    VIDEO = "video"
    AXE_RESULTS = "axe_results"
    SCAN_REPORT = "scan_report"
    REPORT_JSON = "report_json"
    VISUAL_BASELINE = "visual_baseline"
    VISUAL_DIFF = "visual_diff"
    LAYOUT_AUDIT = "layout_audit"


def _is_sha256_hex(value: Any) -> bool:
    """Return True iff value is a 64-character lowercase hex SHA-256 digest."""
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(char in "0123456789abcdef" for char in value)
    )


class IDFormat(StrEnum):
    """ID format strategies."""

    UUID = "uuid"  # UUID v4
    CONTENT_HASH = "content_hash"  # SHA256 of content
    COMPOSITE = "composite"  # Type + hash prefix
    SEQUENTIAL = "sequential"  # Sequential integer (for internal)


@dataclass
class IDPolicy:
    """ID generation policy for each entity type."""

    entity_type: EntityType
    format: IDFormat
    prefix: str = ""
    length: int = 12  # For hash-based IDs

    def generate(self, content: str = None) -> str:
        """Generate an ID according to policy."""
        if self.format == IDFormat.UUID:
            import uuid

            return f"{self.prefix}{uuid.uuid4().hex[:self.length]}"
        elif self.format == IDFormat.CONTENT_HASH:
            if content is None:
                content = datetime.now(UTC).isoformat()
            return f"{self.prefix}{hashlib.sha256(content.encode()).hexdigest()[:self.length]}"
        elif self.format == IDFormat.COMPOSITE:
            if content is None:
                content = datetime.now(UTC).isoformat()
            return f"{self.prefix}{hashlib.sha256(content.encode()).hexdigest()[:self.length]}"
        elif self.format == IDFormat.SEQUENTIAL:
            # Would need a sequence generator
            return f"{self.prefix}000001"
        return self.generate()


# M1 ID Policies
M1_ID_POLICIES = {
    EntityType.PROJECT: IDPolicy(EntityType.PROJECT, IDFormat.CONTENT_HASH, "proj_", 12),
    EntityType.RUN: IDPolicy(EntityType.RUN, IDFormat.CONTENT_HASH, "run_", 12),
    EntityType.CHECK: IDPolicy(EntityType.CHECK, IDFormat.CONTENT_HASH, "chk_", 12),
    EntityType.ATTEMPT: IDPolicy(EntityType.ATTEMPT, IDFormat.CONTENT_HASH, "att_", 12),
    EntityType.FINDING: IDPolicy(EntityType.FINDING, IDFormat.CONTENT_HASH, "fnd_", 12),
    EntityType.ARTIFACT: IDPolicy(EntityType.ARTIFACT, IDFormat.CONTENT_HASH, "art_", 16),
    EntityType.APPROVAL: IDPolicy(EntityType.APPROVAL, IDFormat.CONTENT_HASH, "apr_", 12),
    EntityType.RECOMMENDATION: IDPolicy(
        EntityType.RECOMMENDATION, IDFormat.CONTENT_HASH, "rec_", 12
    ),
    EntityType.AUDIT_EVENT: IDPolicy(EntityType.AUDIT_EVENT, IDFormat.CONTENT_HASH, "aud_", 12),
    EntityType.CREDENTIAL_REF: IDPolicy(
        EntityType.CREDENTIAL_REF, IDFormat.CONTENT_HASH, "cred_", 12
    ),
}

# ==============================================================================
# Immutable Snapshots
# ==============================================================================


@dataclass
class SnapshotMetadata:
    """Metadata for an immutable snapshot."""

    snapshot_id: str
    entity_type: EntityType
    entity_id: str
    content_hash: str
    created_at: str
    schema_version: str
    parent_snapshot_id: str | None = None  # For lineage

    def to_dict(self) -> dict:
        return asdict(self)


class SnapshotStore:
    """Stores immutable snapshots of entities."""

    def __init__(self, db_path: Path):
        self.db_path = db_path
        self._init_schema()

    def _init_schema(self):
        """Initialize snapshot storage schema."""
        with _sqlite_connection(self.db_path) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS snapshots (
                    snapshot_id TEXT PRIMARY KEY,
                    entity_type TEXT NOT NULL,
                    entity_id TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    content_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    schema_version TEXT NOT NULL,
                    parent_snapshot_id TEXT,
                    FOREIGN KEY (parent_snapshot_id) REFERENCES snapshots(snapshot_id)
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_snapshots_entity
                ON snapshots(entity_type, entity_id)
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_snapshots_hash
                ON snapshots(content_hash)
            """)

    def create_snapshot(
        self,
        entity_type: EntityType,
        entity_id: str,
        content: dict,
        schema_version: str = "1.0",
        parent_snapshot_id: str | None = None,
    ) -> SnapshotMetadata:
        """Create an immutable snapshot of an entity."""
        content_json = json.dumps(content, sort_keys=True)
        content_hash = hashlib.sha256(content_json.encode()).hexdigest()

        snapshot_id = M1_ID_POLICIES[entity_type].generate(content_json)
        created_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")

        metadata = SnapshotMetadata(
            snapshot_id=snapshot_id,
            entity_type=entity_type,
            entity_id=entity_id,
            content_hash=content_hash,
            created_at=created_at,
            schema_version=schema_version,
            parent_snapshot_id=parent_snapshot_id,
        )

        with _sqlite_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO snapshots
                (snapshot_id, entity_type, entity_id, content_hash, content_json, created_at, schema_version, parent_snapshot_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
                (
                    snapshot_id,
                    entity_type.value,
                    entity_id,
                    content_hash,
                    content_json,
                    created_at,
                    schema_version,
                    parent_snapshot_id,
                ),
            )

        return metadata

    def get_latest_snapshot(
        self, entity_type: EntityType, entity_id: str
    ) -> SnapshotMetadata | None:
        """Get the latest snapshot for an entity."""
        with _sqlite_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute(
                """
                SELECT * FROM snapshots
                WHERE entity_type = ? AND entity_id = ?
                ORDER BY created_at DESC LIMIT 1
            """,
                (entity_type.value, entity_id),
            )
            row = cursor.fetchone()
            if row:
                return SnapshotMetadata(**dict(row))
        return None

    def get_snapshot_history(
        self, entity_type: EntityType, entity_id: str
    ) -> list[SnapshotMetadata]:
        """Get all snapshots for an entity (lineage)."""
        with _sqlite_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute(
                """
                SELECT * FROM snapshots
                WHERE entity_type = ? AND entity_id = ?
                ORDER BY created_at ASC
            """,
                (entity_type.value, entity_id),
            )
            return [SnapshotMetadata(**dict(row)) for row in cursor.fetchall()]


# ==============================================================================
# SQLite Schema (M1 Implementation)
# ==============================================================================

M1_SQLITE_SCHEMA = """
-- ============================================================================
-- ASTA M1 SQLite Schema
-- ============================================================================

-- Projects table
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    source_path TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    profile_json TEXT NOT NULL,
    scope_json TEXT NOT NULL,
    config_json TEXT NOT NULL,
    credentials_json TEXT NOT NULL,
    dependencies_json TEXT NOT NULL,
    checks_included_json TEXT NOT NULL,
    checks_excluded_json TEXT NOT NULL,
    checks_blocked_json TEXT NOT NULL,
    checks_unsupported_json TEXT NOT NULL,
    checks_awaiting_authorization_json TEXT NOT NULL,
    authorization_confirmed INTEGER DEFAULT 0,
    ownership_confirmed INTEGER DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_projects_source ON projects(source_path);

-- Runs table
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    plan_revision INTEGER NOT NULL,
    content_hash TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    completed_at TEXT,
    scope_types_json TEXT NOT NULL,
    checks_total INTEGER DEFAULT 0,
    passed_count INTEGER DEFAULT 0,
    failed_count INTEGER DEFAULT 0,
    blocked_count INTEGER DEFAULT 0,
    unsupported_count INTEGER DEFAULT 0,
    error_count INTEGER DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_runs_project ON runs(project_id);
CREATE INDEX IF NOT EXISTS idx_runs_status ON runs(status);

-- Checks table
CREATE TABLE IF NOT EXISTS checks (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(id),
    key TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT,
    capability_id TEXT NOT NULL,
    test_type TEXT NOT NULL,
    state TEXT NOT NULL,
    reason TEXT,
    risk_level TEXT NOT NULL,
    target TEXT,
    limits_json TEXT,
    evidence_json TEXT,
    adapter_id TEXT,
    tool_versions_json TEXT
);

CREATE INDEX IF NOT EXISTS idx_checks_run ON checks(run_id);
CREATE INDEX IF NOT EXISTS idx_checks_capability ON checks(capability_id);

-- Attempts table
CREATE TABLE IF NOT EXISTS attempts (
    id TEXT PRIMARY KEY,
    check_id TEXT NOT NULL REFERENCES checks(id),
    attempt_number INTEGER NOT NULL,
    state TEXT NOT NULL,
    exit_code INTEGER,
    stdout TEXT,
    stderr TEXT,
    duration_seconds INTEGER,
    evidence_hash TEXT,
    error_message TEXT,
    started_at TEXT,
    completed_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_attempts_check ON attempts(check_id);

-- Artifacts table
CREATE TABLE IF NOT EXISTS artifacts (
    id TEXT PRIMARY KEY,
    attempt_id TEXT NOT NULL REFERENCES attempts(id),
    artifact_type TEXT NOT NULL,
    file_path TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    redaction_state TEXT,
    size_bytes INTEGER,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_artifacts_attempt ON artifacts(attempt_id);
CREATE INDEX IF NOT EXISTS idx_artifacts_hash ON artifacts(content_hash);

-- Approvals table
CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(id),
    plan_content_hash TEXT NOT NULL,
    plan_revision INTEGER NOT NULL,
    approved_checks_json TEXT NOT NULL,
    excluded_checks_json TEXT NOT NULL,
    approved_recommendations_json TEXT NOT NULL,
    declined_recommendations_json TEXT NOT NULL,
    deferred_recommendations_json TEXT NOT NULL,
    approved_at TEXT NOT NULL,
    approved_by TEXT,
    valid INTEGER DEFAULT 1,
    invalidation_reason TEXT
);

CREATE INDEX IF NOT EXISTS idx_approvals_run ON approvals(run_id);

-- Audit Events table
CREATE TABLE IF NOT EXISTS audit_events (
    event_id TEXT PRIMARY KEY,
    event_type TEXT NOT NULL,
    severity TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    actor_type TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    actor_source TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    action TEXT NOT NULL,
    reason TEXT NOT NULL,
    policy_version TEXT NOT NULL,
    outcome TEXT NOT NULL,
    metadata_json TEXT NOT NULL,
    redacted_fields_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_audit_timestamp ON audit_events(timestamp);
CREATE INDEX IF NOT EXISTS idx_audit_entity ON audit_events(entity_type, entity_id);
CREATE INDEX IF NOT EXISTS idx_audit_type ON audit_events(event_type);
CREATE INDEX IF NOT EXISTS idx_audit_actor ON audit_events(actor_type, actor_id);

-- Snapshots table (for immutable entity history)
CREATE TABLE IF NOT EXISTS snapshots (
    snapshot_id TEXT PRIMARY KEY,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    content_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    parent_snapshot_id TEXT REFERENCES snapshots(snapshot_id)
);

CREATE INDEX IF NOT EXISTS idx_snapshots_entity ON snapshots(entity_type, entity_id);
CREATE INDEX IF NOT EXISTS idx_snapshots_hash ON snapshots(content_hash);

-- Credential References table (never stores actual secrets)
CREATE TABLE IF NOT EXISTS credential_refs (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    reference_type TEXT NOT NULL,  -- 'os-keyring', 'env', 'file'
    reference_value TEXT NOT NULL, -- e.g., 'os-keyring:my-secret' or 'ENV_VAR_NAME'
    purpose TEXT NOT NULL,
    allowed_targets_json TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_cred_project ON credential_refs(project_id);
"""

# ==============================================================================
# Migration Management (Alembic-style)
# ==============================================================================


@dataclass
class Migration:
    """Database migration definition."""

    version: str
    name: str
    up_sql: str
    down_sql: str
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat().replace("+00:00", "Z"))

    def to_dict(self) -> dict:
        return asdict(self)


class MigrationManager:
    """Manages database migrations."""

    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.migrations: list[Migration] = []
        self._register_migrations()
        self._ensure_migration_table()

    def _ensure_migration_table(self):
        """Ensure migration tracking table exists."""
        with _sqlite_connection(self.db_path) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    applied_at TEXT NOT NULL,
                    checksum TEXT NOT NULL
                )
            """)

    def _register_migrations(self):
        """Register all migrations."""
        # Migration 1: Initial schema
        self.migrations.append(
            Migration(
                version="1.0.0",
                name="initial_schema",
                up_sql=M1_SQLITE_SCHEMA,
                down_sql="DROP TABLE IF EXISTS projects, runs, checks, attempts, artifacts, approvals, audit_events, snapshots, credential_refs;",
            )
        )

        # Migration 1.1: Add language_binding column to checks
        self.migrations.append(
            Migration(
                version="1.1.0",
                name="add_language_binding",
                up_sql="ALTER TABLE checks ADD COLUMN language_binding_json TEXT;",
                down_sql="ALTER TABLE checks DROP COLUMN language_binding_json;",
            )
        )

        # Migration 1.2: Add risk_approval to runs (if missing)
        self.migrations.append(
            Migration(
                version="1.2.0",
                name="add_risk_approval_to_runs",
                up_sql="ALTER TABLE runs ADD COLUMN risk_approval TEXT DEFAULT 'high';",
                down_sql="ALTER TABLE runs DROP COLUMN risk_approval;",
            )
        )

        # Run-level artifacts (for example reports) are distinct from attempt evidence.
        self.migrations.append(
            Migration(
                version="1.3.0",
                name="add_run_artifacts",
                up_sql="""
                CREATE TABLE IF NOT EXISTS run_artifacts (
                    id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    artifact_type TEXT NOT NULL,
                    file_path TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    redaction_state TEXT,
                    size_bytes INTEGER,
                    created_at TEXT NOT NULL,
                    UNIQUE (run_id, artifact_type, content_hash)
                );
                CREATE INDEX IF NOT EXISTS idx_run_artifacts_run ON run_artifacts(run_id);
                CREATE INDEX IF NOT EXISTS idx_run_artifacts_hash ON run_artifacts(content_hash);
            """,
                down_sql="DROP TABLE IF EXISTS run_artifacts;",
            )
        )

        # Migration 1.4.0: Project lifecycle status & Partial run persistence metadata
        self.migrations.append(
            Migration(
                version="1.4.0",
                name="add_project_lifecycle_and_partial_run_fields",
                up_sql="""
                ALTER TABLE projects ADD COLUMN status TEXT DEFAULT 'active';
                ALTER TABLE projects ADD COLUMN archived_at TEXT;
                ALTER TABLE runs ADD COLUMN partial_reason TEXT;
                """,
                down_sql="",
            )
        )

        # Migration 1.5.0: run-level measured coverage metrics (ASTA-210, ADR-038)
        self.migrations.append(
            Migration(
                version="1.5.0",
                name="add_coverage_metrics",
                up_sql="""
                CREATE TABLE IF NOT EXISTS coverage_metrics (
                    id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    tool TEXT NOT NULL,
                    line_rate REAL NOT NULL,
                    branch_rate REAL,
                    per_file_json TEXT,
                    artifact_id TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_coverage_metrics_run ON coverage_metrics(run_id);
                """,
                down_sql="DROP TABLE IF EXISTS coverage_metrics;",
            )
        )

        # Migration 1.6.0: approved visual regression baselines (M5a)
        self.migrations.append(
            Migration(
                version="1.6.0",
                name="add_visual_baselines",
                up_sql="""
                CREATE TABLE IF NOT EXISTS visual_baselines (
                    baseline_id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    snapshot_key TEXT NOT NULL,
                    browser TEXT NOT NULL,
                    viewport TEXT NOT NULL,
                    theme TEXT NOT NULL DEFAULT 'light',
                    content_hash TEXT NOT NULL,
                    file_path TEXT NOT NULL,
                    artifact_id TEXT,
                    dom_fingerprint_json TEXT,
                    source_run_id TEXT,
                    approved_by TEXT,
                    approved_at TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(project_id, snapshot_key, browser, viewport, theme)
                );
                CREATE INDEX IF NOT EXISTS idx_visual_baselines_project
                ON visual_baselines(project_id);
                """,
                down_sql="DROP TABLE IF EXISTS visual_baselines;",
            )
        )

    def get_applied_migrations(self) -> list[str]:
        """Get list of applied migration versions."""
        with _sqlite_connection(self.db_path) as conn:
            cursor = conn.execute("SELECT version FROM schema_migrations ORDER BY applied_at")
            return [row[0] for row in cursor.fetchall()]

    def get_pending_migrations(self) -> list[Migration]:
        """Get migrations that haven't been applied."""
        applied = set(self.get_applied_migrations())
        return [m for m in self.migrations if m.version not in applied]

    def apply_migration(self, migration: Migration) -> bool:
        """Apply schema and tracking record in one SQLite transaction."""
        checksum = hashlib.sha256(migration.up_sql.encode()).hexdigest()
        values = (
            migration.version.replace("'", "''"),
            migration.name.replace("'", "''"),
            datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            checksum,
        )
        script = f"""
            BEGIN IMMEDIATE;
            {migration.up_sql}
            INSERT INTO schema_migrations (version, name, applied_at, checksum)
            VALUES ('{values[0]}', '{values[1]}', '{values[2]}', '{values[3]}');
            COMMIT;
        """
        with _sqlite_connection(self.db_path) as conn:
            try:
                conn.executescript(script)
                return True
            except Exception as exc:
                if conn.in_transaction:
                    conn.rollback()
                # Concurrent first-init race: another process may have
                # applied this migration while we waited for the write lock.
                try:
                    row = conn.execute(
                        "SELECT 1 FROM schema_migrations WHERE version = ?",
                        (migration.version,),
                    ).fetchone()
                except Exception:
                    row = None
                if row is not None:
                    return True
                print(f"Migration {migration.version} failed: {exc}")
                return False

    def migrate(self) -> bool:
        """Apply all pending migrations."""
        pending = self.get_pending_migrations()
        for migration in pending:
            if not self.apply_migration(migration):
                return False
        return True

    def rollback(self, target_version: str) -> bool:
        """Rollback to a specific version (not implemented for M1)."""
        # M1 doesn't support rollback; would need down_sql execution
        print("Rollback not supported in M1")
        return False


# ==============================================================================
# Artifact Digest and File/DB Consistency
# ==============================================================================


class ArtifactManager:
    """Manages artifacts with content-addressed storage."""

    def __init__(self, artifacts_dir: Path, db_path: Path):
        self.artifacts_dir = artifacts_dir
        self.db_path = db_path
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)
        self._init_artifact_store()

    def _init_artifact_store(self):
        """Initialize artifact storage directory structure."""
        (self.artifacts_dir / "by_hash").mkdir(exist_ok=True)
        (self.artifacts_dir / "by_attempt").mkdir(exist_ok=True)

    def store_artifact(
        self, attempt_id: str, artifact_type: str, content: bytes, redaction_state: str = "none"
    ) -> dict:
        """Atomically store one SHA-256 content-addressed artifact."""
        content_hash = hashlib.sha256(content).hexdigest()
        hash_path = (
            self.artifacts_dir / "by_hash" / content_hash[:2] / content_hash[2:4] / content_hash
        )
        with _ARTIFACT_STORE_LOCK:
            hash_path.parent.mkdir(parents=True, exist_ok=True)
            if hash_path.exists():
                if hashlib.sha256(hash_path.read_bytes()).hexdigest() != content_hash:
                    raise OSError(f"Artifact integrity mismatch at {hash_path}")
            else:
                temporary_path = hash_path.with_name(f".{hash_path.name}.{uuid.uuid4().hex}.tmp")
                try:
                    temporary_path.write_bytes(content)
                    for replace_attempt in range(3):
                        try:
                            os.replace(temporary_path, hash_path)
                            break
                        except PermissionError:
                            if replace_attempt == 2:
                                # Another process may have already finalized the identical hash.
                                if (
                                    hash_path.exists()
                                    and hashlib.sha256(hash_path.read_bytes()).hexdigest()
                                    == content_hash
                                ):
                                    break
                                raise
                            time.sleep(0.02 * (replace_attempt + 1))
                finally:
                    if temporary_path.exists():
                        try:
                            temporary_path.unlink()
                        except OSError:
                            pass

        artifact_id = f"art_{hashlib.sha256(f'{attempt_id}:{artifact_type}:{content_hash}'.encode()).hexdigest()[:16]}"
        with _sqlite_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO artifacts
                (id, attempt_id, artifact_type, file_path, content_hash, redaction_state, size_bytes, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
                (
                    artifact_id,
                    attempt_id,
                    artifact_type,
                    str(hash_path),
                    content_hash,
                    redaction_state,
                    len(content),
                    datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                ),
            )

        return {
            "artifact_id": artifact_id,
            "content_hash": content_hash,
            "file_path": str(hash_path),
            "size_bytes": len(content),
            "artifact_type": artifact_type,
        }

    def store_run_artifact(
        self, run_id: str, artifact_type: str, content: bytes, redaction_state: str = "none"
    ) -> dict:
        """Store a run-level artifact without fabricating an attempt record."""
        if not run_id or not artifact_type:
            raise ValueError("run_id and artifact_type are required")
        content_hash = hashlib.sha256(content).hexdigest()
        hash_path = (
            self.artifacts_dir / "by_hash" / content_hash[:2] / content_hash[2:4] / content_hash
        )
        with _ARTIFACT_STORE_LOCK:
            hash_path.parent.mkdir(parents=True, exist_ok=True)
            if hash_path.exists():
                if hashlib.sha256(hash_path.read_bytes()).hexdigest() != content_hash:
                    raise OSError(f"Artifact integrity mismatch at {hash_path}")
            else:
                temporary_path = hash_path.with_name(f".{hash_path.name}.{uuid.uuid4().hex}.tmp")
                try:
                    temporary_path.write_bytes(content)
                    for replace_attempt in range(3):
                        try:
                            os.replace(temporary_path, hash_path)
                            break
                        except PermissionError:
                            if replace_attempt == 2:
                                # Another process may have already finalized the identical hash.
                                if (
                                    hash_path.exists()
                                    and hashlib.sha256(hash_path.read_bytes()).hexdigest()
                                    == content_hash
                                ):
                                    break
                                raise
                            time.sleep(0.02 * (replace_attempt + 1))
                finally:
                    if temporary_path.exists():
                        try:
                            temporary_path.unlink()
                        except OSError:
                            pass

        artifact_id = f"art_{hashlib.sha256(f'run:{run_id}:{artifact_type}:{content_hash}'.encode()).hexdigest()[:16]}"
        with _sqlite_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO run_artifacts
                (id, run_id, artifact_type, file_path, content_hash, redaction_state, size_bytes, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
                (
                    artifact_id,
                    run_id,
                    artifact_type,
                    str(hash_path),
                    content_hash,
                    redaction_state,
                    len(content),
                    datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                ),
            )
        return {
            "artifact_id": artifact_id,
            "content_hash": content_hash,
            "file_path": str(hash_path),
            "size_bytes": len(content),
            "artifact_type": artifact_type,
        }

    def get_artifact(self, artifact_id: str) -> bytes | None:
        """Retrieve artifact content by ID."""
        with _sqlite_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute(
                "SELECT file_path, content_hash FROM artifacts WHERE id = ?", (artifact_id,)
            )
            row = cursor.fetchone()
            if row is None:
                row = conn.execute(
                    "SELECT file_path, content_hash FROM run_artifacts WHERE id = ?", (artifact_id,)
                ).fetchone()
            if row:
                content = Path(row[0]).read_bytes()
                actual_hash = hashlib.sha256(content).hexdigest()
                if actual_hash != row[1]:
                    raise OSError(f"Artifact integrity verification failed: {artifact_id}")
                return content
        return None

    def verify_artifact_integrity(self, artifact_id: str) -> bool:
        """Verify artifact content matches its hash."""
        with _sqlite_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute(
                "SELECT file_path, content_hash FROM artifacts WHERE id = ?", (artifact_id,)
            )
            row = cursor.fetchone()
            if row is None:
                row = conn.execute(
                    "SELECT file_path, content_hash FROM run_artifacts WHERE id = ?", (artifact_id,)
                ).fetchone()
            if row:
                content = Path(row[0]).read_bytes()
                actual_hash = hashlib.sha256(content).hexdigest()
                return actual_hash == row[1]
        return False

    @staticmethod
    def _existing_tables(conn: sqlite3.Connection) -> set[str]:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
        return {str(row[0]) for row in rows}

    def resolve_run_project_id(self, run_id: str) -> str | None:
        """Resolve the owning project_id for a run from run_state_machine."""
        with _sqlite_connection(self.db_path) as conn:
            tables = self._existing_tables(conn)
            if "run_state_machine" not in tables:
                return None
            row = conn.execute(
                "SELECT project_id FROM run_state_machine WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            return str(row[0]) if row and row[0] is not None else None

    def get_artifact_metadata(
        self, artifact_id: str, *, include_file_path: bool = False
    ) -> dict[str, Any] | None:
        """Resolve artifact metadata and owning project_id via runtime state_machine tables.

        Joins ``artifacts -> attempt_state_machine -> check_state_machine -> run_state_machine``
        and falls back to ``run_artifacts -> run_state_machine``. Host ``file_path`` is omitted
        unless ``include_file_path=True``.
        """
        with _sqlite_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            tables = self._existing_tables(conn)
            if {
                "artifacts",
                "attempt_state_machine",
                "check_state_machine",
                "run_state_machine",
            }.issubset(tables):
                row = conn.execute(
                    """
                    SELECT
                        a.id AS artifact_id,
                        a.attempt_id AS attempt_id,
                        a.artifact_type AS artifact_type,
                        a.file_path AS file_path,
                        a.content_hash AS content_hash,
                        a.redaction_state AS redaction_state,
                        a.size_bytes AS size_bytes,
                        a.created_at AS created_at,
                        c.run_id AS run_id,
                        r.project_id AS project_id
                    FROM artifacts a
                    JOIN attempt_state_machine att ON att.attempt_id = a.attempt_id
                    JOIN check_state_machine c ON c.check_id = att.check_id
                    JOIN run_state_machine r ON r.run_id = c.run_id
                    WHERE a.id = ?
                    """,
                    (artifact_id,),
                ).fetchone()
                if row is not None:
                    result = dict(row)
                    if not include_file_path:
                        result.pop("file_path", None)
                    return result

            if {"run_artifacts", "run_state_machine"}.issubset(tables):
                row = conn.execute(
                    """
                    SELECT
                        ra.id AS artifact_id,
                        NULL AS attempt_id,
                        ra.artifact_type AS artifact_type,
                        ra.file_path AS file_path,
                        ra.content_hash AS content_hash,
                        ra.redaction_state AS redaction_state,
                        ra.size_bytes AS size_bytes,
                        ra.created_at AS created_at,
                        ra.run_id AS run_id,
                        r.project_id AS project_id
                    FROM run_artifacts ra
                    JOIN run_state_machine r ON r.run_id = ra.run_id
                    WHERE ra.id = ?
                    """,
                    (artifact_id,),
                ).fetchone()
                if row is not None:
                    result = dict(row)
                    if not include_file_path:
                        result.pop("file_path", None)
                    return result
        return None

    def list_artifacts_for_run(
        self, run_id: str, *, include_file_path: bool = False
    ) -> list[dict[str, Any]]:
        """List all attempt-level and run-level artifacts belonging to ``run_id``."""
        items: list[dict[str, Any]] = []
        with _sqlite_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            tables = self._existing_tables(conn)
            if {
                "artifacts",
                "attempt_state_machine",
                "check_state_machine",
                "run_state_machine",
            }.issubset(tables):
                rows = conn.execute(
                    """
                    SELECT
                        a.id AS artifact_id,
                        a.attempt_id AS attempt_id,
                        a.artifact_type AS artifact_type,
                        a.file_path AS file_path,
                        a.content_hash AS content_hash,
                        a.redaction_state AS redaction_state,
                        a.size_bytes AS size_bytes,
                        a.created_at AS created_at,
                        c.run_id AS run_id,
                        r.project_id AS project_id
                    FROM artifacts a
                    JOIN attempt_state_machine att ON att.attempt_id = a.attempt_id
                    JOIN check_state_machine c ON c.check_id = att.check_id
                    JOIN run_state_machine r ON r.run_id = c.run_id
                    WHERE c.run_id = ?
                    """,
                    (run_id,),
                ).fetchall()
                items.extend(dict(r) for r in rows)

            if {"run_artifacts", "run_state_machine"}.issubset(tables):
                rows = conn.execute(
                    """
                    SELECT
                        ra.id AS artifact_id,
                        NULL AS attempt_id,
                        ra.artifact_type AS artifact_type,
                        ra.file_path AS file_path,
                        ra.content_hash AS content_hash,
                        ra.redaction_state AS redaction_state,
                        ra.size_bytes AS size_bytes,
                        ra.created_at AS created_at,
                        ra.run_id AS run_id,
                        r.project_id AS project_id
                    FROM run_artifacts ra
                    JOIN run_state_machine r ON r.run_id = ra.run_id
                    WHERE ra.run_id = ?
                    """,
                    (run_id,),
                ).fetchall()
                items.extend(dict(r) for r in rows)

        items.sort(key=lambda item: (str(item.get("created_at") or ""), str(item.get("artifact_id") or "")))
        if not include_file_path:
            for item in items:
                item.pop("file_path", None)
        return items


# ==============================================================================
# Locking and Concurrency
# ==============================================================================


class DatabaseLock:
    """File-based database locking for SQLite concurrency.

    The lock file carries ``pid:token``. A lock whose PID is dead (crashed
    holder) is reclaimed instead of bricking writes until manual deletion;
    release only unlinks a lock file still carrying our token.
    """

    def __init__(self, db_path: Path, timeout: float = 30.0):
        self.db_path = db_path
        self.lock_path = db_path.with_suffix(db_path.suffix + ".lock")
        self.timeout = timeout
        self._lock = threading.Lock()
        self._acquired = False
        self._token = uuid.uuid4().hex

    def _holder_is_dead(self) -> bool:
        try:
            raw = self.lock_path.read_text(encoding="utf-8").strip()
            pid = int(raw.split(":", 1)[0])
        except (OSError, ValueError):
            return False
        if pid == os.getpid():
            return False
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            return False
        except OSError:
            return False
        return False

    @contextlib.contextmanager
    def acquire(self):
        """Acquire database lock."""
        start = time.time()
        while time.time() - start < self.timeout:
            try:
                fd = os.open(self.lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                try:
                    os.write(fd, f"{os.getpid()}:{self._token}".encode())
                finally:
                    os.close(fd)
                self._acquired = True
                try:
                    yield
                finally:
                    self.release()
                return
            except FileExistsError:
                if self._holder_is_dead():
                    with contextlib.suppress(OSError):
                        self.lock_path.unlink()
                    continue
                time.sleep(0.1)
                continue

        raise TimeoutError(f"Could not acquire database lock within {self.timeout}s")

    def release(self):
        """Release database lock (only if it is still ours)."""
        if not self._acquired:
            return
        self._acquired = False
        try:
            raw = self.lock_path.read_text(encoding="utf-8").strip()
        except OSError:
            return
        if raw.endswith(f":{self._token}"):
            with contextlib.suppress(OSError):
                self.lock_path.unlink()


# ==============================================================================
# Backup, Deletion, Retention
# ==============================================================================


class RetentionPolicy:
    """Retention policy configuration."""

    def __init__(self):
        # Automatic deletion stays disabled until retention periods are approved.
        self.policies = {
            "source_content_days": -1,
            "run_state_days": -1,
            "markdown_reports_days": -1,
            "json_reports_days": -1,
            "audit_logs_days": -1,
            "transcripts_days": -1,
            "secret_refs_days": -1,
        }

    def get_retention_days(self, entity_type: str) -> int:
        return self.policies.get(entity_type, -1)


class BackupIntegrityError(RuntimeError):
    """Raised when a backup cannot be verified safely."""


class BackupManager:
    """Manages database and content-addressed artifact backups."""

    _FORMAT_VERSION = 1

    def __init__(self, db_path: Path, artifacts_dir: Path, backup_dir: Path):
        self.db_path = db_path
        self.artifacts_dir = artifacts_dir
        self.backup_dir = backup_dir
        self.backup_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _validate_backup_name(backup_name: str) -> str:
        allowed = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-"
        if (
            not isinstance(backup_name, str)
            or not backup_name
            or backup_name in {".", ".."}
            or not all(char in allowed for char in backup_name)
        ):
            raise ValueError("backup_name must be a simple file-name component")
        return backup_name

    @staticmethod
    def _sha256_file(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    @classmethod
    def _artifact_inventory(cls, artifacts_root: Path) -> dict[str, str]:
        inventory: dict[str, str] = {}
        if not artifacts_root.exists():
            return inventory
        if artifacts_root.is_symlink():
            raise BackupIntegrityError("Artifact directory must not be a symbolic link")

        for path in sorted(artifacts_root.rglob("*")):
            if path.is_symlink():
                raise BackupIntegrityError(f"Symbolic link in artifact store: {path}")
            if path.is_dir():
                continue
            if not path.is_file():
                raise BackupIntegrityError(f"Unsupported artifact entry: {path}")
            relative_path = path.relative_to(artifacts_root).as_posix()
            inventory[relative_path] = cls._sha256_file(path)
        return inventory

    @staticmethod
    def _validate_artifact_references(
        database_path: Path, artifacts_root: Path, inventory: dict[str, str]
    ) -> None:
        with contextlib.closing(sqlite3.connect(database_path)) as connection:
            integrity = connection.execute("PRAGMA integrity_check").fetchone()
            if integrity is None or integrity[0] != "ok":
                raise BackupIntegrityError("Backup database failed SQLite integrity_check")

            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            for table_name in ("artifacts", "run_artifacts", "visual_baselines"):
                if table_name not in tables:
                    continue
                columns = {
                    row[1]
                    for row in connection.execute(f"PRAGMA table_info({table_name})").fetchall()
                }
                if not {"file_path", "content_hash"}.issubset(columns):
                    raise BackupIntegrityError(
                        f"Backup table {table_name} has no artifact integrity fields"
                    )
                rows = connection.execute(
                    f"SELECT file_path, content_hash FROM {table_name}"
                ).fetchall()
                for file_path, content_hash in rows:
                    if not _is_sha256_hex(content_hash):
                        raise BackupIntegrityError(f"Invalid SHA-256 content hash in {table_name}")
                    if not isinstance(file_path, str) or Path(file_path).name != content_hash:
                        raise BackupIntegrityError(
                            f"Artifact path does not match its content hash in {table_name}"
                        )
                    relative_path = (
                        Path("by_hash") / content_hash[:2] / content_hash[2:4] / content_hash
                    ).as_posix()
                    if inventory.get(relative_path) != content_hash:
                        raise BackupIntegrityError(
                            f"Referenced artifact is missing or corrupt: {relative_path}"
                        )

    @classmethod
    def _validate_manifest(cls, backup_path: Path, backup_name: str) -> dict:
        manifest_path = backup_path / "manifest.json"
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise BackupIntegrityError("Backup manifest is missing or invalid") from exc

        if (
            not isinstance(manifest, dict)
            or manifest.get("format_version") != cls._FORMAT_VERSION
            or manifest.get("backup_name") != backup_name
        ):
            raise BackupIntegrityError("Backup manifest version or name is invalid")

        db_hash = manifest.get("db_sha256")
        if (
            not isinstance(db_hash, str)
            or len(db_hash) != 64
            or any(char not in "0123456789abcdef" for char in db_hash)
        ):
            raise BackupIntegrityError("Backup manifest has an invalid database hash")

        artifact_hashes = manifest.get("artifact_sha256")
        if not isinstance(artifact_hashes, dict):
            raise BackupIntegrityError("Backup manifest has no artifact hash inventory")
        for relative_path, digest in artifact_hashes.items():
            path = Path(relative_path)
            if (
                not isinstance(relative_path, str)
                or not relative_path
                or path.is_absolute()
                or "/" not in relative_path
                or "\\" in relative_path
                or any(part in {"", ".", ".."} for part in path.parts)
                or path.as_posix() != relative_path
                or not isinstance(digest, str)
                or len(digest) != 64
                or any(char not in "0123456789abcdef" for char in digest)
            ):
                raise BackupIntegrityError("Backup manifest contains an invalid artifact entry")
        return manifest

    def create_backup(
        self,
        backup_name: str = None,
        *,
        auto_prune: bool = False,
        retention_days: int = 7,
    ) -> Path:
        """Create a verified backup without leaving open SQLite handles."""
        if backup_name is None:
            backup_name = f"backup_{datetime.now(UTC).strftime('%Y%m%d_%H%M%S')}"
        backup_name = self._validate_backup_name(backup_name)

        backup_path = self.backup_dir / backup_name
        if backup_path.exists() or backup_path.is_symlink():
            raise FileExistsError(f"Backup already exists: {backup_path}")

        staging_path = self.backup_dir / f".{backup_name}.staging-{uuid.uuid4().hex}"
        staging_path.mkdir()
        try:
            backup_db_path = staging_path / "asta.db"
            with contextlib.closing(sqlite3.connect(self.db_path)) as source:
                with contextlib.closing(sqlite3.connect(backup_db_path)) as destination:
                    source.backup(destination)
                    destination.commit()

            backup_artifacts_path = staging_path / "artifacts"
            if self.artifacts_dir.exists():
                shutil.copytree(self.artifacts_dir, backup_artifacts_path, symlinks=True)
            else:
                backup_artifacts_path.mkdir()

            artifact_hashes = self._artifact_inventory(backup_artifacts_path)
            self._validate_artifact_references(
                backup_db_path, backup_artifacts_path, artifact_hashes
            )
            manifest = {
                "format_version": self._FORMAT_VERSION,
                "backup_name": backup_name,
                "created_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                "db_path": str(self.db_path),
                "artifacts_path": str(self.artifacts_dir),
                "db_sha256": self._sha256_file(backup_db_path),
                "artifact_sha256": artifact_hashes,
            }
            manifest_path = staging_path / "manifest.json"
            manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
            os.replace(staging_path, backup_path)
            if auto_prune:
                self.prune_expired_backups(retention_days=retention_days, exclude=backup_name)
            return backup_path
        except BaseException:
            if staging_path.exists():
                shutil.rmtree(staging_path)
            raise

    def prune_expired_backups(
        self,
        retention_days: int = 7,
        *,
        now: datetime | None = None,
        exclude: str | None = None,
    ) -> list[str]:
        """Remove backup directories older than retention_days (D-11)."""
        if retention_days < 0:
            raise ValueError("retention_days must be non-negative")
        reference_now = now or datetime.now(UTC)
        if reference_now.tzinfo is None:
            reference_now = reference_now.replace(tzinfo=UTC)
        cutoff = reference_now - timedelta(days=retention_days)

        pruned: list[str] = []
        if not self.backup_dir.exists():
            return pruned
        for path in sorted(self.backup_dir.iterdir()):
            if path.is_symlink() or not path.is_dir() or path.name.startswith("."):
                continue
            if exclude is not None and path.name == exclude:
                continue
            manifest_path = path / "manifest.json"
            # Only prune directories that are verifiably ASTA backups;
            # never delete unrelated directories in the backup folder.
            if not manifest_path.is_file() or manifest_path.is_symlink():
                continue
            created_at: datetime | None = None
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                if not isinstance(manifest, dict) or manifest.get("backup_name") != path.name:
                    continue
                raw_ts = str(manifest.get("created_at", "")).strip()
                if raw_ts:
                    created_at = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
                    if created_at.tzinfo is None:
                        created_at = created_at.replace(tzinfo=UTC)
            except (OSError, ValueError, TypeError):
                continue
            if created_at is None:
                continue
            if created_at < cutoff:
                shutil.rmtree(path)
                pruned.append(path.name)
        return pruned

    def list_backups(self) -> list[dict]:
        """List available backups."""
        backups = []
        if not self.backup_dir.exists():
            return backups
        for path in self.backup_dir.iterdir():
            if path.is_dir() and (path / "manifest.json").exists():
                try:
                    manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
                except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                    continue
                if not isinstance(manifest, dict):
                    continue
                manifest["path"] = str(path)
                backups.append(manifest)
        return sorted(backups, key=lambda b: str(b.get("created_at") or ""), reverse=True)

    def restore_backup(self, backup_name: str) -> bool:
        """Verify and atomically restore a database and its artifact store."""
        backup_name = self._validate_backup_name(backup_name)
        backup_path = self.backup_dir / backup_name
        if not backup_path.exists():
            return False
        if backup_path.is_symlink() or not backup_path.is_dir():
            raise BackupIntegrityError("Backup path must be a regular directory")

        manifest = self._validate_manifest(backup_path, backup_name)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.artifacts_dir.parent.mkdir(parents=True, exist_ok=True)

        restore_id = uuid.uuid4().hex
        staged_db = self.db_path.with_name(f".{self.db_path.name}.restore-{restore_id}")
        staged_artifacts = self.artifacts_dir.with_name(
            f".{self.artifacts_dir.name}.restore-{restore_id}"
        )
        rollback_db = self.db_path.with_name(f".{self.db_path.name}.rollback-{restore_id}")
        rollback_artifacts = self.artifacts_dir.with_name(
            f".{self.artifacts_dir.name}.rollback-{restore_id}"
        )
        db_moved = False
        artifacts_moved = False
        db_installed = False
        artifacts_installed = False

        try:
            shutil.copy2(backup_path / "asta.db", staged_db)
            shutil.copytree(backup_path / "artifacts", staged_artifacts, symlinks=True)
            artifact_inventory = self._artifact_inventory(staged_artifacts)
            if self._sha256_file(staged_db) != manifest["db_sha256"]:
                raise BackupIntegrityError("Backup database SHA-256 verification failed")
            if artifact_inventory != manifest["artifact_sha256"]:
                raise BackupIntegrityError("Backup artifact SHA-256 verification failed")
            self._validate_artifact_references(staged_db, staged_artifacts, artifact_inventory)

            # WAL sidecars belong to the old DB; leaving them would let a
            # stale -wal checkpoint post-backup rows into the restored DB.
            for suffix in ("-wal", "-shm"):
                sidecar = self.db_path.with_name(self.db_path.name + suffix)
                with contextlib.suppress(OSError):
                    sidecar.unlink()
            if self.db_path.exists():
                os.replace(self.db_path, rollback_db)
                db_moved = True
            if self.artifacts_dir.exists():
                os.replace(self.artifacts_dir, rollback_artifacts)
                artifacts_moved = True

            os.replace(staged_db, self.db_path)
            db_installed = True
            os.replace(staged_artifacts, self.artifacts_dir)
            artifacts_installed = True
        except BaseException:
            if artifacts_installed and self.artifacts_dir.exists():
                shutil.rmtree(self.artifacts_dir)
            if db_installed and self.db_path.exists():
                self.db_path.unlink()
            if artifacts_moved and rollback_artifacts.exists():
                os.replace(rollback_artifacts, self.artifacts_dir)
            if db_moved and rollback_db.exists():
                for suffix in ("-wal", "-shm"):
                    sidecar = self.db_path.with_name(self.db_path.name + suffix)
                    with contextlib.suppress(OSError):
                        sidecar.unlink()
                os.replace(rollback_db, self.db_path)
            raise
        finally:
            if staged_db.exists():
                staged_db.unlink()
            if staged_artifacts.exists():
                shutil.rmtree(staged_artifacts)

        if rollback_db.exists():
            rollback_db.unlink()
        if rollback_artifacts.exists():
            shutil.rmtree(rollback_artifacts)
        return True


class RetentionManager:
    """Manages retention and cleanup of old data."""

    def __init__(self, db_path: Path, artifacts_dir: Path, policy: RetentionPolicy):
        self.db_path = db_path
        self.artifacts_dir = artifacts_dir
        self.policy = policy

    def cleanup_expired(self) -> dict[str, int]:
        """No automatic deletion occurs until a retention period is approved."""
        return {
            "runs_deleted": 0,
            "artifacts_deleted": 0,
            "audit_events_deleted": 0,
            "snapshots_deleted": 0,
        }


# ==============================================================================
# Persistence Manager (Main Entry Point)
# ==============================================================================


_VISUAL_BROWSERS = frozenset({"chromium", "firefox", "webkit"})
_VISUAL_THEMES = frozenset({"light", "dark"})


def _canonical_baseline_identity(
    snapshot_key: str, browser: str, viewport: str, theme: str
) -> tuple[str, str, str, str]:
    """Validate + canonicalize a visual baseline matrix identity.

    Viewport presets canonicalize to WxH so "desktop" and "1280x720" are
    the same baseline instead of silently orphaning into no_baseline.
    """
    import re as _re

    key = str(snapshot_key or "").strip()
    if not _re.fullmatch(r"[A-Za-z0-9._-]{1,160}", key):
        raise ValueError(f"Invalid snapshot_key {snapshot_key!r}")
    norm_browser = str(browser or "").strip().lower()
    if norm_browser not in _VISUAL_BROWSERS:
        raise ValueError(
            f"Unsupported browser {browser!r}; allowed: {', '.join(sorted(_VISUAL_BROWSERS))}"
        )
    norm_theme = str(theme or "").strip().lower()
    if norm_theme not in _VISUAL_THEMES:
        raise ValueError(
            f"Unsupported theme {theme!r}; allowed: {', '.join(sorted(_VISUAL_THEMES))}"
        )
    from asta.visual_diff import canonical_viewport_name

    norm_viewport = canonical_viewport_name(str(viewport or ""))
    return key, norm_browser, norm_viewport, norm_theme


class PersistenceManager:
    """Main persistence manager coordinating all components."""

    def __init__(self, workspace_path: Path):
        self.workspace_path = workspace_path
        self.db_path = workspace_path / ".asta" / "asta.db"
        self.artifacts_dir = workspace_path / ".asta" / "artifacts"
        self.backup_dir = workspace_path / ".asta" / "backups"

        # Initialize components
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.migration_manager = MigrationManager(self.db_path)
        self.snapshot_store = SnapshotStore(self.db_path)
        self.artifact_manager = ArtifactManager(self.artifacts_dir, self.db_path)
        self.backup_manager = BackupManager(self.db_path, self.artifacts_dir, self.backup_dir)
        self.retention_manager = RetentionManager(
            self.db_path, self.artifacts_dir, RetentionPolicy()
        )

        # Apply all schema migrations before exposing persistence services.
        if not self.migration_manager.migrate():
            raise RuntimeError("ASTA local database migration failed")

    def get_connection(self):
        """Get a database connection with locking."""
        return DatabaseLock(self.db_path).acquire()

    def sync_project_record(self, project: Any) -> None:
        """Upsert the project record into SQLite alongside project.json."""
        with self.get_connection(), _sqlite_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO projects (
                    id, name, source_path, created_at, updated_at,
                    profile_json, scope_json, config_json, credentials_json, dependencies_json,
                    checks_included_json, checks_excluded_json, checks_blocked_json,
                    checks_unsupported_json, checks_awaiting_authorization_json,
                    authorization_confirmed, ownership_confirmed, status, archived_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    source_path = excluded.source_path,
                    updated_at = excluded.updated_at,
                    profile_json = excluded.profile_json,
                    scope_json = excluded.scope_json,
                    config_json = excluded.config_json,
                    credentials_json = excluded.credentials_json,
                    dependencies_json = excluded.dependencies_json,
                    checks_included_json = excluded.checks_included_json,
                    checks_excluded_json = excluded.checks_excluded_json,
                    checks_blocked_json = excluded.checks_blocked_json,
                    checks_unsupported_json = excluded.checks_unsupported_json,
                    checks_awaiting_authorization_json = excluded.checks_awaiting_authorization_json,
                    authorization_confirmed = excluded.authorization_confirmed,
                    ownership_confirmed = excluded.ownership_confirmed,
                    status = excluded.status,
                    archived_at = excluded.archived_at
                """,
                (
                    project.id,
                    project.name,
                    project.source_path,
                    project.created_at,
                    project.updated_at,
                    json.dumps(project.profile.to_dict(), sort_keys=True),
                    json.dumps(project.scope.to_dict(), sort_keys=True),
                    json.dumps(project.config.to_dict(), sort_keys=True),
                    json.dumps(project.credentials.to_dict(), sort_keys=True),
                    json.dumps(project.dependencies.to_dict(), sort_keys=True),
                    json.dumps(project.checks_included),
                    json.dumps(project.checks_excluded),
                    json.dumps(project.checks_blocked),
                    json.dumps(project.checks_unsupported),
                    json.dumps(project.checks_awaiting_authorization),
                    1 if project.authorization_confirmed else 0,
                    1 if project.ownership_confirmed else 0,
                    getattr(project, "status", "active"),
                    getattr(project, "archived_at", None),
                ),
            )
            conn.commit()

    def store_coverage_metrics(self, run_id: str, coverage: dict[str, Any]) -> str:
        """Persist measured run coverage (canonical coverage dict, ADR-038)."""
        metric_id = "cov_" + hashlib.sha256(
            f"{run_id}:{coverage.get('tool')}:{coverage.get('line_rate')}".encode()
        ).hexdigest()[:16]
        with self.get_connection(), _sqlite_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO coverage_metrics (
                    id, run_id, tool, line_rate, branch_rate, per_file_json, artifact_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    metric_id,
                    run_id,
                    str(coverage.get("tool", "unknown")),
                    float(coverage["line_rate"]),
                    coverage.get("branch_rate"),
                    json.dumps(coverage.get("per_file", []), sort_keys=True),
                    coverage.get("artifact_id"),
                    datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                ),
            )
            conn.commit()
        return metric_id

    def get_coverage_metrics(self, run_id: str) -> dict[str, Any] | None:
        """Return the latest measured coverage dict for a run, or None."""
        with _sqlite_connection(self.db_path) as conn:
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            if "coverage_metrics" not in tables:
                return None
            row = conn.execute(
                """
                SELECT tool, line_rate, branch_rate, per_file_json, artifact_id
                FROM coverage_metrics WHERE run_id = ? ORDER BY created_at DESC LIMIT 1
                """,
                (run_id,),
            ).fetchone()
        if row is None:
            return None
        result: dict[str, Any] = {
            "tool": row[0],
            "line_rate": row[1],
            "branch_rate": row[2],
            "per_file": json.loads(row[3] or "[]"),
        }
        if row[4] is not None:
            result["artifact_id"] = row[4]
        return result

    @staticmethod
    def _visual_baseline_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        raw_fp = item.get("dom_fingerprint_json")
        if raw_fp is not None:
            try:
                parsed = json.loads(raw_fp)
                item["dom_fingerprint"] = parsed if isinstance(parsed, list) else None
            except (TypeError, json.JSONDecodeError):
                item["dom_fingerprint"] = None
        else:
            item["dom_fingerprint"] = None
        return item

    def upsert_visual_baseline(
        self,
        *,
        project_id: str,
        snapshot_key: str,
        browser: str,
        viewport: str,
        theme: str = "light",
        content_hash: str,
        artifact_id: str | None = None,
        dom_fingerprint: list[dict[str, Any]] | None = None,
        source_run_id: str | None = None,
        approved_by: str = "local_user",
    ) -> dict[str, Any]:
        """Validate a content-addressed PNG blob and upsert a visual baseline record."""
        if not project_id:
            raise ValueError("project_id must be non-empty")
        snapshot_key, browser, viewport, theme = _canonical_baseline_identity(
            snapshot_key, browser, viewport, theme
        )
        if not _is_sha256_hex(content_hash):
            raise ValueError(
                f"content_hash must be 64 lowercase hex characters, got {content_hash!r}"
            )
        hash_path = (
            self.artifacts_dir / "by_hash" / content_hash[:2] / content_hash[2:4] / content_hash
        )
        artifacts_root = self.artifacts_dir.resolve()
        if (
            hash_path.is_symlink()
            or not hash_path.is_file()
            or not hash_path.resolve().is_relative_to(artifacts_root)
        ):
            raise ValueError(f"Baseline blob not found in artifact store: {hash_path}")
        actual_hash = BackupManager._sha256_file(hash_path)
        if actual_hash != content_hash:
            raise ValueError(
                f"Baseline blob integrity mismatch for {content_hash}: actual sha256={actual_hash}"
            )
        # Baseline blobs must be real PNGs, not arbitrary bytes.
        from asta.visual_diff import validate_png_bytes

        try:
            validate_png_bytes(hash_path.read_bytes())
        except (OSError, ValueError) as exc:
            raise ValueError(f"Baseline blob is not a valid PNG: {exc}") from exc
        if dom_fingerprint is not None:
            sanitized_fp: list[dict[str, Any]] = []
            for entry in list(dom_fingerprint)[:150]:
                if not isinstance(entry, dict):
                    continue
                clean = dict(entry)
                clean["tag"] = str(clean.get("tag") or "")[:64]
                clean["role"] = str(clean.get("role") or "")[:64]
                sanitized_fp.append(clean)
            dom_fingerprint = sanitized_fp

        baseline_id = (
            "vbl_"
            + hashlib.sha256(
                f"{project_id}:{snapshot_key}:{browser}:{viewport}:{theme}".encode()
            ).hexdigest()[:16]
        )
        now_iso = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        dom_fp_json = (
            json.dumps(dom_fingerprint, sort_keys=True) if dom_fingerprint is not None else None
        )
        file_path = str(hash_path)

        with self.get_connection(), _sqlite_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute(
                """
                INSERT INTO visual_baselines (
                    baseline_id, project_id, snapshot_key, browser, viewport, theme,
                    content_hash, file_path, artifact_id, dom_fingerprint_json,
                    source_run_id, approved_by, approved_at, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(project_id, snapshot_key, browser, viewport, theme) DO UPDATE SET
                    content_hash = excluded.content_hash,
                    file_path = excluded.file_path,
                    artifact_id = excluded.artifact_id,
                    dom_fingerprint_json = excluded.dom_fingerprint_json,
                    source_run_id = excluded.source_run_id,
                    approved_by = excluded.approved_by,
                    approved_at = excluded.approved_at
                """,
                (
                    baseline_id,
                    project_id,
                    snapshot_key,
                    browser,
                    viewport,
                    theme,
                    content_hash,
                    file_path,
                    artifact_id,
                    dom_fp_json,
                    source_run_id,
                    approved_by,
                    now_iso,
                    now_iso,
                ),
            )
            row = conn.execute(
                """
                SELECT * FROM visual_baselines
                WHERE project_id = ? AND snapshot_key = ? AND browser = ? AND viewport = ? AND theme = ?
                """,
                (project_id, snapshot_key, browser, viewport, theme),
            ).fetchone()
            conn.commit()
        if row is None:
            raise RuntimeError(f"Failed to retrieve upserted visual baseline {baseline_id}")
        return self._visual_baseline_row_to_dict(row)

    def get_visual_baseline(
        self,
        project_id: str,
        snapshot_key: str,
        browser: str,
        viewport: str,
        theme: str = "light",
    ) -> dict[str, Any] | None:
        """Return a stored visual baseline record for the exact matrix key, or None."""
        try:
            snapshot_key, browser, viewport, theme = _canonical_baseline_identity(
                snapshot_key, browser, viewport, theme
            )
        except ValueError:
            return None
        with _sqlite_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            tables = ArtifactManager._existing_tables(conn)
            if "visual_baselines" not in tables:
                return None
            row = conn.execute(
                """
                SELECT * FROM visual_baselines
                WHERE project_id = ? AND snapshot_key = ? AND browser = ? AND viewport = ? AND theme = ?
                """,
                (project_id, snapshot_key, browser, viewport, theme),
            ).fetchone()
        return self._visual_baseline_row_to_dict(row) if row is not None else None

    def list_visual_baselines(
        self,
        project_id: str,
        *,
        browser: str | None = None,
        viewport: str | None = None,
        theme: str | None = None,
    ) -> list[dict[str, Any]]:
        """List stored visual baselines for a project with optional matrix filters."""
        if browser is not None:
            browser = str(browser).strip().lower()
        if theme is not None:
            theme = str(theme).strip().lower()
        if viewport is not None:
            try:
                from asta.visual_diff import canonical_viewport_name

                viewport = canonical_viewport_name(viewport)
            except ValueError:
                return []
        query = "SELECT * FROM visual_baselines WHERE project_id = ?"
        params: list[Any] = [project_id]
        if browser is not None:
            query += " AND browser = ?"
            params.append(browser)
        if viewport is not None:
            query += " AND viewport = ?"
            params.append(viewport)
        if theme is not None:
            query += " AND theme = ?"
            params.append(theme)
        query += " ORDER BY snapshot_key ASC, browser ASC, viewport ASC, theme ASC"
        with _sqlite_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            tables = ArtifactManager._existing_tables(conn)
            if "visual_baselines" not in tables:
                return []
            rows = conn.execute(query, tuple(params)).fetchall()
        return [self._visual_baseline_row_to_dict(row) for row in rows]

    def delete_visual_baseline(self, project_id: str, baseline_id: str) -> bool:
        """Delete a baseline row; reclaim its blob if nothing else references it."""
        with self.get_connection(), _sqlite_connection(self.db_path) as conn:
            tables = ArtifactManager._existing_tables(conn)
            if "visual_baselines" not in tables:
                return False
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT content_hash, file_path FROM visual_baselines "
                "WHERE project_id = ? AND baseline_id = ?",
                (project_id, baseline_id),
            ).fetchone()
            if row is None:
                conn.rollback()
                return False
            content_hash, file_path = row[0], row[1]
            conn.execute(
                "DELETE FROM visual_baselines WHERE project_id = ? AND baseline_id = ?",
                (project_id, baseline_id),
            )
            still_referenced = False
            for table in ("visual_baselines", "artifacts", "run_artifacts"):
                if table in tables:
                    found = conn.execute(
                        f"SELECT 1 FROM {table} WHERE content_hash = ? LIMIT 1",
                        (content_hash,),
                    ).fetchone()
                    if found:
                        still_referenced = True
                        break
            if not still_referenced and file_path:
                # Unlink while holding the write lock so a concurrent
                # approve cannot re-reference the blob mid-delete.
                try:
                    blob = Path(file_path).resolve()
                    if blob.is_relative_to(self.artifacts_dir.resolve()) and blob.is_file():
                        blob.unlink()
                except OSError:
                    pass
            conn.commit()
            return True

    def has_active_run_for_project(
        self, project_id: str, extra_run_ids: list[str] | None = None
    ) -> bool:
        """Check whether any live active worker or executing run exists for a project."""
        from asta.state_machine import _worker_process_is_alive

        with _sqlite_connection(self.db_path) as conn:
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            run_ids = set(extra_run_ids or [])
            live_worker_runs: set[str] = set()
            if "active_worker" in tables:
                for _wid, wrid, wpid in conn.execute(
                    "SELECT worker_id, run_id, pid FROM active_worker"
                ).fetchall():
                    if wpid and _worker_process_is_alive(int(wpid)):
                        live_worker_runs.add(str(wrid))
            if "run_state_machine" in tables:
                rows = conn.execute(
                    "SELECT run_id, state FROM run_state_machine WHERE project_id = ?",
                    (project_id,),
                ).fetchall()
                for rid, state in rows:
                    run_ids.add(rid)
                    if state in ("initializing", "running") and (
                        str(rid) in live_worker_runs or "active_worker" not in tables
                    ):
                        return True
            if live_worker_runs & run_ids:
                return True
            if "worker_leases" in tables and run_ids:
                placeholders = ",".join("?" for _ in run_ids)
                for (l_pid,) in conn.execute(
                    f"SELECT pid FROM worker_leases WHERE run_id IN ({placeholders})",
                    tuple(run_ids),
                ).fetchall():
                    if l_pid and _worker_process_is_alive(int(l_pid)):
                        return True
        return False

    def delete_project_data(
        self,
        project_id: str,
        *,
        extra_run_ids: list[str] | None = None,
        extra_attempt_ids: list[str] | None = None,
    ) -> dict[str, object]:
        """Transactionally remove ASTA-owned rows and unreferenced content-addressed artifacts."""
        artifacts_root = self.artifacts_dir.resolve()
        candidate_files: dict[str, str] = {}
        unreferenced_hashes: list[str] = []
        retained_shared_hashes: list[str] = []
        deleted_run_ids: list[str] = []
        removed_files: list[str] = []

        with self.get_connection():
            conn = connect_sqlite(self.db_path, timeout=30)
            try:
                conn.execute("BEGIN IMMEDIATE")
                tables = {
                    row[0]
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table'"
                    ).fetchall()
                }
                run_ids: set[str] = set(extra_run_ids or [])
                if "run_state_machine" in tables:
                    for rid, state in conn.execute(
                        "SELECT run_id, state FROM run_state_machine WHERE project_id = ?",
                        (project_id,),
                    ).fetchall():
                        run_ids.add(rid)
                        if state in ("initializing", "running"):
                            raise RuntimeError(
                                f"Cannot delete project '{project_id}' while run '{rid}' is '{state}'."
                            )
                if "runs" in tables:
                    for rid, state in conn.execute(
                        "SELECT id, status FROM runs WHERE project_id = ?",
                        (project_id,),
                    ).fetchall():
                        run_ids.add(rid)
                        if state in ("initializing", "running"):
                            raise RuntimeError(
                                f"Cannot delete project '{project_id}' while run '{rid}' is '{state}'."
                            )
                if "active_worker" in tables and run_ids:
                    ph = ",".join("?" for _ in run_ids)
                    active_row = conn.execute(
                        f"SELECT run_id FROM active_worker WHERE run_id IN ({ph}) LIMIT 1",
                        tuple(run_ids),
                    ).fetchone()
                    if active_row:
                        raise RuntimeError(
                            f"Cannot delete project '{project_id}' while active worker is running '{active_row[0]}'."
                        )

                deleted_run_ids = sorted(run_ids)
                check_ids: set[str] = set()
                attempt_ids: set[str] = set(extra_attempt_ids or [])

                if deleted_run_ids:
                    rph = ",".join("?" for _ in deleted_run_ids)
                    if "check_state_machine" in tables:
                        check_ids.update(
                            row[0]
                            for row in conn.execute(
                                f"SELECT check_id FROM check_state_machine WHERE run_id IN ({rph})",
                                deleted_run_ids,
                            ).fetchall()
                        )
                    if "checks" in tables:
                        check_ids.update(
                            row[0]
                            for row in conn.execute(
                                f"SELECT id FROM checks WHERE run_id IN ({rph})",
                                deleted_run_ids,
                            ).fetchall()
                        )
                    if check_ids:
                        cph = ",".join("?" for _ in check_ids)
                        c_params = tuple(sorted(check_ids))
                        if "attempt_state_machine" in tables:
                            attempt_ids.update(
                                row[0]
                                for row in conn.execute(
                                    f"SELECT attempt_id FROM attempt_state_machine WHERE check_id IN ({cph})",
                                    c_params,
                                ).fetchall()
                            )
                        if "attempts" in tables:
                            attempt_ids.update(
                                row[0]
                                for row in conn.execute(
                                    f"SELECT id FROM attempts WHERE check_id IN ({cph})",
                                    c_params,
                                ).fetchall()
                            )

                    if "run_artifacts" in tables:
                        for content_hash, file_path in conn.execute(
                            f"SELECT content_hash, file_path FROM run_artifacts WHERE run_id IN ({rph})",
                            deleted_run_ids,
                        ).fetchall():
                            candidate_files[content_hash] = file_path
                        conn.execute(
                            f"DELETE FROM run_artifacts WHERE run_id IN ({rph})",
                            deleted_run_ids,
                        )
                    if "coverage_metrics" in tables:
                        conn.execute(
                            f"DELETE FROM coverage_metrics WHERE run_id IN ({rph})",
                            deleted_run_ids,
                        )

                if attempt_ids:
                    aph = ",".join("?" for _ in attempt_ids)
                    a_params = tuple(sorted(attempt_ids))
                    if "artifacts" in tables:
                        for content_hash, file_path in conn.execute(
                            f"SELECT content_hash, file_path FROM artifacts WHERE attempt_id IN ({aph})",
                            a_params,
                        ).fetchall():
                            candidate_files[content_hash] = file_path
                        conn.execute(
                            f"DELETE FROM artifacts WHERE attempt_id IN ({aph})",
                            a_params,
                        )
                    if "attempt_state_machine" in tables:
                        conn.execute(
                            f"DELETE FROM attempt_state_machine WHERE attempt_id IN ({aph})",
                            a_params,
                        )
                    if "attempts" in tables:
                        conn.execute(
                            f"DELETE FROM attempts WHERE id IN ({aph})",
                            a_params,
                        )

                if check_ids:
                    cph = ",".join("?" for _ in check_ids)
                    c_params = tuple(sorted(check_ids))
                    if "check_state_machine" in tables:
                        conn.execute(
                            f"DELETE FROM check_state_machine WHERE check_id IN ({cph})",
                            c_params,
                        )
                    if "checks" in tables:
                        conn.execute(
                            f"DELETE FROM checks WHERE id IN ({cph})",
                            c_params,
                        )

                if deleted_run_ids:
                    rph = ",".join("?" for _ in deleted_run_ids)
                    if "run_snapshots" in tables:
                        conn.execute(
                            f"DELETE FROM run_snapshots WHERE run_id IN ({rph})",
                            deleted_run_ids,
                        )
                    if "approvals" in tables:
                        conn.execute(
                            f"DELETE FROM approvals WHERE run_id IN ({rph})",
                            deleted_run_ids,
                        )
                    if "run_state_machine" in tables:
                        conn.execute(
                            f"DELETE FROM run_state_machine WHERE run_id IN ({rph})",
                            deleted_run_ids,
                        )
                    if "runs" in tables:
                        conn.execute(
                            f"DELETE FROM runs WHERE id IN ({rph})",
                            deleted_run_ids,
                        )

                if "snapshots" in tables:
                    snap_entity_ids = sorted({project_id, *deleted_run_ids})
                    sph = ",".join("?" for _ in snap_entity_ids)
                    conn.execute(
                        f"DELETE FROM snapshots WHERE entity_id IN ({sph})",
                        tuple(snap_entity_ids),
                    )
                if "visual_baselines" in tables:
                    for content_hash, file_path in conn.execute(
                        "SELECT content_hash, file_path FROM visual_baselines WHERE project_id = ?",
                        (project_id,),
                    ).fetchall():
                        candidate_files[content_hash] = file_path
                    conn.execute(
                        "DELETE FROM visual_baselines WHERE project_id = ?",
                        (project_id,),
                    )
                if "credential_refs" in tables:
                    conn.execute("DELETE FROM credential_refs WHERE project_id = ?", (project_id,))
                if "projects" in tables:
                    conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))

                still_referenced: set[str] = set()
                if "artifacts" in tables:
                    still_referenced.update(
                        row[0]
                        for row in conn.execute(
                            "SELECT DISTINCT content_hash FROM artifacts"
                        ).fetchall()
                    )
                if "run_artifacts" in tables:
                    still_referenced.update(
                        row[0]
                        for row in conn.execute(
                            "SELECT DISTINCT content_hash FROM run_artifacts"
                        ).fetchall()
                    )
                if "visual_baselines" in tables:
                    still_referenced.update(
                        row[0]
                        for row in conn.execute(
                            "SELECT DISTINCT content_hash FROM visual_baselines"
                        ).fetchall()
                    )

                for content_hash in sorted(candidate_files):
                    if content_hash in still_referenced:
                        retained_shared_hashes.append(content_hash)
                    else:
                        unreferenced_hashes.append(content_hash)

                conn.commit()
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
            finally:
                conn.close()

        if unreferenced_hashes:
            # Re-check references under a write lock and unlink while
            # holding it: a concurrent baseline approve must not end up
            # pointing at a blob deleted after our first check.
            conn = connect_sqlite(self.db_path, timeout=30)
            try:
                conn.execute("BEGIN IMMEDIATE")
                tables = {
                    row[0]
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table'"
                    ).fetchall()
                }
                referenced_now: set[str] = set()
                for table in ("artifacts", "run_artifacts", "visual_baselines"):
                    if table in tables:
                        referenced_now.update(
                            row[0]
                            for row in conn.execute(
                                f"SELECT DISTINCT content_hash FROM {table}"
                            ).fetchall()
                        )
                for content_hash in unreferenced_hashes:
                    if content_hash in referenced_now:
                        retained_shared_hashes.append(content_hash)
                        continue
                    file_path = Path(candidate_files[content_hash])
                    try:
                        resolved_art = file_path.resolve()
                        if resolved_art.is_relative_to(artifacts_root) and resolved_art.is_file():
                            resolved_art.unlink()
                            removed_files.append(str(resolved_art))
                    except OSError:
                        pass
                conn.commit()
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
            finally:
                conn.close()

        return {
            "project_id": project_id,
            "deleted_run_ids": deleted_run_ids,
            "removed_artifact_hashes": unreferenced_hashes,
            "removed_artifact_files": removed_files,
            "retained_shared_hashes": retained_shared_hashes,
        }

    def close(self):
        """Cleanup resources."""
        pass


# ==============================================================================
# CLI Integration
# ==============================================================================

if __name__ == "__main__":
    import sys

    if len(sys.argv) > 1 and sys.argv[1] == "test":
        print("Testing persistence layer...")
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            workspace = Path(tmpdir)
            pm = PersistenceManager(workspace)
            print("PersistenceManager initialized")
            print(f"DB: {pm.db_path}")
            print(f"Artifacts: {pm.artifacts_dir}")
            print("Migrations applied:", pm.migration_manager.get_applied_migrations())

            # Test artifact storage
            artifact = pm.artifact_manager.store_artifact("attempt1", "stdout", b"Hello World")
            print(
                f"Stored artifact: {artifact['artifact_id']}, hash: {artifact['content_hash'][:16]}..."
            )

            # Test snapshot
            snap = pm.snapshot_store.create_snapshot(
                entity_type=EntityType.PROJECT,
                entity_id="proj_test",
                content={"name": "test", "value": "data"},
                schema_version="1.0",
            )
            print(f"Created snapshot: {snap.snapshot_id}")

            print("All tests passed!")
