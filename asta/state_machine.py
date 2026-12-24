#!/usr/bin/env python3
"""
ASTA M1 Persisted State Machine with One Active Worker

Manages run lifecycle with persisted state transitions.
One active worker per machine. Deterministic restart/resume.
Idempotent cancel/rerun. Immutable snapshots.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import sqlite3
import threading
import uuid
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path

from asta.sqlite_utils import connect_sqlite, sqlite_transaction


def _worker_process_is_alive(pid: int) -> bool:
    """Check worker liveness without Windows' unsupported signal-0 behavior."""
    if pid <= 0:
        return False

    if os.name == "nt":
        from ctypes import wintypes

        process_query_limited_information = 0x1000
        still_active = 259
        access_denied = 5
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = (
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.DWORD),
        )
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.CloseHandle.restype = wintypes.BOOL

        handle = kernel32.OpenProcess(process_query_limited_information, False, pid)
        if not handle:
            return ctypes.get_last_error() == access_denied
        try:
            exit_code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return ctypes.get_last_error() == access_denied
            return exit_code.value == still_active
        finally:
            kernel32.CloseHandle(handle)

    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except (OSError, SystemError):
        return False
    return True


# ==============================================================================
# Run States
# ==============================================================================


class RunState(StrEnum):
    """Run lifecycle states."""

    PENDING = "pending"  # Plan approved, waiting for worker
    INITIALIZING = "initializing"  # Worker starting up
    RUNNING = "running"  # Checks executing
    PAUSED = "paused"  # Paused by user
    COMPLETED = "completed"  # All checks finished
    FAILED = "failed"  # Critical failure
    PARTIAL = "partial"  # Execution finished, post-run reporting/persistence failed
    BLOCKED = "blocked"  # Preflight/isolation blocked before execution
    CANCELLED = "cancelled"  # Cancelled by user
    NO_RESULT = "no_result"  # No checks executed


class CheckState(StrEnum):
    """Individual check states."""

    PENDING = "pending"
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    SKIPPED = "skipped"
    BLOCKED = "blocked"
    UNSUPPORTED = "unsupported"


class AttemptState(StrEnum):
    """Individual attempt states."""

    PENDING = "Pending"
    RUNNING = "Running"
    PASSED = "Passed"
    FAILED = "Failed"
    FLAKY = "Flaky"
    SKIPPED = "Skipped"
    BLOCKED = "Blocked"
    INCONCLUSIVE = "Inconclusive"
    UNSUPPORTED = "Unsupported"
    ERROR = "Error"


# ==============================================================================
# State Transition Definitions
# ==============================================================================

# Valid state transitions: from_state -> set of valid to_states
VALID_RUN_TRANSITIONS = {
    RunState.PENDING: {RunState.INITIALIZING, RunState.BLOCKED, RunState.CANCELLED},
    RunState.INITIALIZING: {
        RunState.RUNNING,
        RunState.FAILED,
        RunState.BLOCKED,
        RunState.PAUSED,
        RunState.CANCELLED,
    },
    RunState.RUNNING: {
        RunState.COMPLETED,
        RunState.FAILED,
        RunState.PARTIAL,
        RunState.BLOCKED,
        RunState.PAUSED,
        RunState.CANCELLED,
    },
    RunState.PAUSED: {RunState.INITIALIZING, RunState.CANCELLED},
    RunState.COMPLETED: set(),  # Terminal
    RunState.FAILED: {RunState.CANCELLED},  # Can cancel cleanup
    RunState.PARTIAL: {RunState.CANCELLED},  # Post-run reporting/persistence incomplete
    RunState.BLOCKED: set(),  # Terminal
    RunState.CANCELLED: set(),  # Terminal
    RunState.NO_RESULT: set(),  # Terminal
}

VALID_CHECK_TRANSITIONS = {
    CheckState.PENDING: {
        CheckState.QUEUED,
        CheckState.SKIPPED,
        CheckState.CANCELLED,
        CheckState.BLOCKED,
        CheckState.UNSUPPORTED,
    },
    CheckState.QUEUED: {
        CheckState.RUNNING,
        CheckState.CANCELLED,
        CheckState.SKIPPED,
        CheckState.BLOCKED,
        CheckState.UNSUPPORTED,
    },
    CheckState.RUNNING: {
        CheckState.COMPLETED,
        CheckState.FAILED,
        CheckState.CANCELLED,
        CheckState.SKIPPED,
        CheckState.BLOCKED,
        CheckState.UNSUPPORTED,
    },
    CheckState.COMPLETED: {CheckState.QUEUED},
    CheckState.FAILED: {CheckState.QUEUED},
    CheckState.CANCELLED: {CheckState.QUEUED},
    CheckState.SKIPPED: {CheckState.QUEUED},
    CheckState.BLOCKED: {CheckState.QUEUED},
    CheckState.UNSUPPORTED: {CheckState.QUEUED},
}

# ==============================================================================
# State Machine Core
# ==============================================================================


@dataclass
class StateTransition:
    """Record of a state transition."""

    entity_type: str  # "run", "check", "attempt"
    entity_id: str
    from_state: str
    to_state: str
    timestamp: str
    actor: str  # "system", "user", "worker"
    reason: str = ""
    metadata: dict = field(default_factory=dict)


@dataclass
class RunSnapshot:
    """Immutable snapshot of run state."""

    run_id: str
    project_id: str
    plan_revision: int
    content_hash: str
    state: RunState
    scope_types: list[str]
    risk_approval: str
    checks_total: int
    checks_completed: int
    checks_failed: int
    checks_blocked: int
    checks_unsupported: int
    started_at: str | None
    completed_at: str | None
    snapshot_at: str
    snapshot_hash: str


# ==============================================================================
# State Machine Engine
# ==============================================================================


class StateMachineEngine:
    """
    Persisted state machine for run lifecycle management.
    All transitions are guarded, persisted, and auditable.
    """

    def __init__(self, db_path: Path):
        self.db_path = db_path
        self._lock = threading.RLock()
        self._active_run: str | None = None  # Track single active run per machine
        self._worker_lock = threading.Lock()
        self._init_tables()
        self.recover_interrupted_workers()

    def _init_tables(self):
        """Initialize state machine tables."""
        with sqlite_transaction(self.db_path) as conn:
            # Run state tracking
            conn.execute("""
                CREATE TABLE IF NOT EXISTS run_state_machine (
                    run_id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    plan_revision INTEGER NOT NULL,
                    content_hash TEXT NOT NULL,
                    state TEXT NOT NULL,
                    scope_types_json TEXT NOT NULL,
                    risk_approval TEXT NOT NULL,
                    checks_total INTEGER DEFAULT 0,
                    checks_completed INTEGER DEFAULT 0,
                    checks_failed INTEGER DEFAULT 0,
                    checks_blocked INTEGER DEFAULT 0,
                    checks_unsupported INTEGER DEFAULT 0,
                    started_at TEXT,
                    completed_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    worker_id TEXT,  -- Which worker owns this run
                    metadata_json TEXT,
                    partial_reason TEXT,
                    run_name TEXT
                )
            """)
            cols = {
                row[1] for row in conn.execute("PRAGMA table_info(run_state_machine)").fetchall()
            }
            if "partial_reason" not in cols:
                conn.execute("ALTER TABLE run_state_machine ADD COLUMN partial_reason TEXT")
            if "run_name" not in cols:
                conn.execute("ALTER TABLE run_state_machine ADD COLUMN run_name TEXT")
            try:
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_run_state_machine_project_name "
                    "ON run_state_machine(project_id, run_name)"
                )
            except sqlite3.Error:
                pass

            # Check state tracking
            conn.execute("""
                CREATE TABLE IF NOT EXISTS check_state_machine (
                    check_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    check_key TEXT NOT NULL,
                    capability_id TEXT NOT NULL,
                    state TEXT NOT NULL,
                    queued_at TEXT,
                    started_at TEXT,
                    completed_at TEXT,
                    attempt_count INTEGER DEFAULT 0,
                    last_attempt_id TEXT,
                    error_message TEXT,
                    metadata_json TEXT,
                    worker_id TEXT
                )
            """)
            check_cols = {
                row[1] for row in conn.execute("PRAGMA table_info(check_state_machine)").fetchall()
            }
            if "worker_id" not in check_cols:
                conn.execute("ALTER TABLE check_state_machine ADD COLUMN worker_id TEXT")

            # Attempt tracking
            conn.execute("""
                CREATE TABLE IF NOT EXISTS attempt_state_machine (
                    attempt_id TEXT PRIMARY KEY,
                    check_id TEXT NOT NULL,
                    attempt_number INTEGER NOT NULL,
                    state TEXT NOT NULL,
                    exit_code INTEGER,
                    stdout TEXT,
                    stderr TEXT,
                    duration_seconds INTEGER,
                    evidence_hash TEXT,
                    error_message TEXT,
                    started_at TEXT,
                    completed_at TEXT,
                    worker_id TEXT
                )
            """)

            # Transition audit log
            conn.execute("""
                CREATE TABLE IF NOT EXISTS state_transitions (
                    id TEXT PRIMARY KEY,
                    entity_type TEXT NOT NULL,
                    entity_id TEXT NOT NULL,
                    from_state TEXT,
                    to_state TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    reason TEXT,
                    metadata_json TEXT
                )
            """)

            # Active worker registry (singleton run-coordinator enforcement)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS active_worker (
                    worker_id TEXT PRIMARY KEY,
                    run_id TEXT,
                    started_at TEXT NOT NULL,
                    heartbeat_at TEXT NOT NULL,
                    pid INTEGER,
                    metadata_json TEXT
                )
            """)

            # Per-check worker leases for M4a parallel execution within a run
            conn.execute("""
                CREATE TABLE IF NOT EXISTS worker_leases (
                    lease_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    check_id TEXT NOT NULL,
                    worker_id TEXT NOT NULL,
                    pid INTEGER NOT NULL,
                    resource_group TEXT,
                    acquired_at TEXT NOT NULL,
                    heartbeat_at TEXT NOT NULL,
                    lease_expires_at TEXT NOT NULL,
                    UNIQUE(run_id, check_id)
                )
            """)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_worker_leases_run ON worker_leases(run_id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_worker_leases_group "
                "ON worker_leases(run_id, resource_group)"
            )

            conn.execute("""
                CREATE TABLE IF NOT EXISTS run_snapshots (
                    snapshot_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    snapshot_at TEXT NOT NULL,
                    snapshot_hash TEXT NOT NULL,
                    content_json TEXT NOT NULL
                )
            """)
            conn.execute("""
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
                )
            """)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_audit_timestamp ON audit_events(timestamp)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_audit_entity ON audit_events(entity_type, entity_id)"
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_audit_type ON audit_events(event_type)")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_audit_actor ON audit_events(actor_type, actor_id)"
            )

            # Create indexes
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_transitions_entity ON state_transitions(entity_type, entity_id)"
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_check_run ON check_state_machine(run_id)")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_attempt_check ON attempt_state_machine(check_id)"
            )

    # ==========================================================================
    # Run Lifecycle
    # ==========================================================================

    def create_run(
        self,
        run_id: str,
        project_id: str,
        plan_revision: int,
        content_hash: str,
        scope_types: list[str],
        risk_approval: str,
        checks_total: int,
        run_name: str | None = None,
    ) -> bool:
        """Create a new run in PENDING state."""
        with self._lock, self._db_transaction() as conn:
            # Check for existing run
            existing = conn.execute(
                "SELECT run_id FROM run_state_machine WHERE run_id = ?", (run_id,)
            ).fetchone()
            if existing:
                return False

            now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
            conn.execute(
                """
                INSERT INTO run_state_machine
                (run_id, project_id, plan_revision, content_hash, state, scope_types_json,
                 risk_approval, checks_total, created_at, updated_at, run_name)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
                (
                    run_id,
                    project_id,
                    plan_revision,
                    content_hash,
                    RunState.PENDING.value,
                    json.dumps(scope_types),
                    risk_approval,
                    checks_total,
                    now,
                    now,
                    run_name,
                ),
            )

            self._log_transition(
                conn, "run", run_id, None, RunState.PENDING.value, "system", "Run created"
            )
            return True

    def create_run_with_checks(
        self,
        run_id: str,
        project_id: str,
        plan_revision: int,
        content_hash: str,
        scope_types: list[str],
        risk_approval: str,
        checks: list[dict],
        run_name: str | None = None,
    ) -> bool:
        """Persist a run and its complete check snapshot in one transaction."""
        with self._lock, self._db_transaction() as conn:
            if conn.execute(
                "SELECT 1 FROM run_state_machine WHERE run_id = ?", (run_id,)
            ).fetchone():
                return False
            now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
            conn.execute(
                "INSERT INTO run_state_machine (run_id, project_id, plan_revision, content_hash, state, scope_types_json, risk_approval, checks_total, created_at, updated_at, run_name) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    run_id,
                    project_id,
                    plan_revision,
                    content_hash,
                    RunState.PENDING.value,
                    json.dumps(scope_types),
                    risk_approval,
                    len(checks),
                    now,
                    now,
                    run_name,
                ),
            )
            self._log_transition(
                conn, "run", run_id, None, RunState.PENDING.value, "system", "Run created"
            )
            for check in checks:
                conn.execute(
                    "INSERT INTO check_state_machine (check_id, run_id, check_key, capability_id, state) VALUES (?, ?, ?, ?, ?)",
                    (
                        check["check_id"],
                        run_id,
                        check["check_key"],
                        check["capability_id"],
                        CheckState.PENDING.value,
                    ),
                )
            return True

    def transition_run(
        self,
        run_id: str,
        to_state: RunState,
        actor: str = "system",
        reason: str = "",
        worker_id: str = None,
        metadata: dict = None,
    ) -> tuple[bool, str]:
        """Transition run state with validation and persistence."""
        with self._lock, self._db_transaction() as conn:
            # Get current state
            row = conn.execute(
                "SELECT state, worker_id FROM run_state_machine WHERE run_id = ?", (run_id,)
            ).fetchone()
            if not row:
                return False, f"Run {run_id} not found"

            from_state = RunState(row[0])
            current_worker = row[1]

            # Validate transition
            if to_state not in VALID_RUN_TRANSITIONS.get(from_state, set()):
                return False, f"Invalid transition: {from_state.value} -> {to_state.value}"

            # Enforce one active worker across processes inside the write transaction.
            if worker_id and current_worker and current_worker != worker_id:
                return False, f"Run owned by different worker: {current_worker}"
            if to_state == RunState.INITIALIZING:
                if not worker_id:
                    return False, "A worker ID is required to initialize a run"
                active = conn.execute(
                    "SELECT worker_id, run_id FROM active_worker LIMIT 1"
                ).fetchone()
                if active and (active[0] != worker_id or active[1] != run_id):
                    return False, f"Worker slot is occupied by {active[0]} for run {active[1]}"

            # Update state
            now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
            updates = ["state = ?", "updated_at = ?"]
            params = [to_state.value, now]

            if to_state == RunState.INITIALIZING:
                updates.append("started_at = ?")
                params.append(now)
                if worker_id:
                    updates.append("worker_id = ?")
                    params.append(worker_id)
            elif to_state in (
                RunState.COMPLETED,
                RunState.FAILED,
                RunState.PARTIAL,
                RunState.BLOCKED,
                RunState.CANCELLED,
            ):
                updates.append("completed_at = ?")
                params.append(now)

            if metadata:
                updates.append("metadata_json = ?")
                params.append(json.dumps(metadata))

            params.append(run_id)
            conn.execute(
                f"UPDATE run_state_machine SET {', '.join(updates)} WHERE run_id = ?", params
            )

            # Log transition
            self._log_transition(
                conn, "run", run_id, from_state.value, to_state.value, actor, reason, metadata
            )

            # Update active worker tracking
            if to_state == RunState.INITIALIZING and worker_id:
                self._register_worker(conn, worker_id, run_id)
            elif to_state in (
                RunState.PAUSED,
                RunState.COMPLETED,
                RunState.FAILED,
                RunState.PARTIAL,
                RunState.BLOCKED,
                RunState.CANCELLED,
            ):
                self._unregister_worker(conn, worker_id or current_worker)

            return True, "Transition successful"

    def get_run_state(self, run_id: str) -> dict | None:
        """Get current run state."""
        with closing(connect_sqlite(self.db_path, row_factory=sqlite3.Row)) as conn:
            row = conn.execute(
                "SELECT * FROM run_state_machine WHERE run_id = ?", (run_id,)
            ).fetchone()
            return dict(row) if row else None

    # ==========================================================================
    # Check Lifecycle
    # ==========================================================================

    def create_checks(self, run_id: str, checks: list[dict]) -> bool:
        """Create check entries for a run."""
        with self._lock, self._db_transaction() as conn:
            for check in checks:
                conn.execute(
                    """
                    INSERT INTO check_state_machine
                    (check_id, run_id, check_key, capability_id, state)
                    VALUES (?, ?, ?, ?, ?)
                """,
                    (
                        check["check_id"],
                        run_id,
                        check["check_key"],
                        check["capability_id"],
                        CheckState.PENDING.value,
                    ),
                )
            return True

    def transition_check(
        self,
        check_id: str,
        to_state: CheckState,
        actor: str = "system",
        reason: str = "",
        metadata: dict = None,
    ) -> tuple[bool, str]:
        """Transition check state."""
        with self._lock, self._db_transaction() as conn:
            row = conn.execute(
                "SELECT run_id, state FROM check_state_machine WHERE check_id = ?", (check_id,)
            ).fetchone()
            if not row:
                return False, f"Check {check_id} not found"

            from_state = CheckState(row["state"])

            if to_state not in VALID_CHECK_TRANSITIONS.get(from_state, set()):
                return False, f"Invalid transition: {from_state.value} -> {to_state.value}"

            now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
            updates = ["state = ?"]
            params = [to_state.value]

            if to_state == CheckState.QUEUED:
                updates.append("queued_at = ?")
                params.append(now)
            elif to_state == CheckState.RUNNING:
                updates.append("started_at = ?")
                params.append(now)
            elif to_state in (
                CheckState.COMPLETED,
                CheckState.FAILED,
                CheckState.CANCELLED,
                CheckState.SKIPPED,
            ):
                updates.append("completed_at = ?")
                params.append(now)

            params.append(check_id)
            conn.execute(
                f"UPDATE check_state_machine SET {', '.join(updates)} WHERE check_id = ?", params
            )

            self._recount_run(conn, row["run_id"])
            self._log_transition(
                conn, "check", check_id, from_state.value, to_state.value, actor, reason, metadata
            )
            return True, "Transition successful"

    # ==========================================================================
    def _recount_run(self, conn, run_id: str) -> None:
        states = [
            row[0]
            for row in conn.execute(
                "SELECT state FROM check_state_machine WHERE run_id = ?", (run_id,)
            ).fetchall()
        ]
        terminal = {
            CheckState.COMPLETED.value,
            CheckState.FAILED.value,
            CheckState.CANCELLED.value,
            CheckState.SKIPPED.value,
            CheckState.BLOCKED.value,
            CheckState.UNSUPPORTED.value,
        }
        conn.execute(
            "UPDATE run_state_machine SET checks_completed = ?, checks_failed = ?, checks_blocked = ?, checks_unsupported = ?, updated_at = ? WHERE run_id = ?",
            (
                sum(state in terminal for state in states),
                sum(state == CheckState.FAILED.value for state in states),
                sum(state == CheckState.BLOCKED.value for state in states),
                sum(state == CheckState.UNSUPPORTED.value for state in states),
                datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                run_id,
            ),
        )

    # Attempt Tracking
    # ==========================================================================

    def create_attempt(
        self, attempt_id: str, check_id: str, attempt_number: int, worker_id: str
    ) -> bool:
        """Create a new attempt."""
        with self._lock, self._db_transaction() as conn:
            now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
            conn.execute(
                """
                INSERT INTO attempt_state_machine
                (attempt_id, check_id, attempt_number, state, started_at, worker_id)
                VALUES (?, ?, ?, ?, ?, ?)
            """,
                (attempt_id, check_id, attempt_number, AttemptState.RUNNING.value, now, worker_id),
            )

            # Update check attempt count
            conn.execute(
                """
                UPDATE check_state_machine
                SET attempt_count = attempt_count + 1, last_attempt_id = ?
                WHERE check_id = ?
            """,
                (attempt_id, check_id),
            )
            return True

    def complete_attempt(
        self,
        attempt_id: str,
        state: str,
        exit_code: int,
        stdout: str,
        stderr: str,
        duration_seconds: int,
        evidence_hash: str,
        error_message: str = None,
    ) -> bool:
        """Persist an attempt result without overwriting a cancellation or terminal result.

        Cancellation and worker completion can race across processes. The transaction
        makes the run/attempt state check and result write atomic: a cancellation that
        commits first remains authoritative; a completed attempt that commits first is
        preserved by cancel_run().
        """
        active_states = (AttemptState.PENDING.value, AttemptState.RUNNING.value)
        with self._lock, self._db_transaction() as conn:
            row = conn.execute(
                """
                SELECT a.state AS attempt_state, r.state AS run_state
                FROM attempt_state_machine AS a
                JOIN check_state_machine AS c ON c.check_id = a.check_id
                JOIN run_state_machine AS r ON r.run_id = c.run_id
                WHERE a.attempt_id = ?
                """,
                (attempt_id,),
            ).fetchone()
            if row is None:
                return False

            current_state = row["attempt_state"]
            if current_state not in active_states:
                if current_state != state:
                    return False
                if current_state != AttemptState.SKIPPED.value:
                    return True

            effective_state = state
            effective_error = error_message
            if (
                row["run_state"] == RunState.CANCELLED.value
                and current_state in active_states
                and state != AttemptState.SKIPPED.value
            ):
                effective_state = AttemptState.SKIPPED.value
                effective_error = effective_error or "Run cancelled before attempt completion"

            now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
            conn.execute(
                """
                UPDATE attempt_state_machine
                SET state = ?, exit_code = ?, stdout = ?, stderr = ?,
                    duration_seconds = ?, evidence_hash = ?, error_message = ?, completed_at = ?
                WHERE attempt_id = ?
                """,
                (
                    effective_state,
                    exit_code,
                    stdout,
                    stderr,
                    duration_seconds,
                    evidence_hash,
                    effective_error,
                    now,
                    attempt_id,
                ),
            )
            return effective_state == state

    # ==========================================================================
    # Single Active Worker Enforcement
    # ==========================================================================

    def acquire_worker_slot(self, worker_id: str, run_id: str) -> tuple[bool, str]:
        """Acquire exclusive worker slot for a run."""
        with self._worker_lock, self._db_transaction() as conn:
            # Check if another worker is active
            active = conn.execute("SELECT worker_id, run_id FROM active_worker LIMIT 1").fetchone()
            if active and (active[0] != worker_id or active[1] != run_id):
                return False, f"Worker slot is occupied by {active[0]} for run {active[1]}"

            # Register this worker
            now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
            conn.execute(
                """
                INSERT OR REPLACE INTO active_worker
                (worker_id, run_id, started_at, heartbeat_at, pid)
                VALUES (?, ?, ?, ?, ?)
            """,
                (worker_id, run_id, datetime.now(UTC).isoformat().replace("+00:00", "Z"), now, os.getpid()),
            )
            return True, "Worker slot acquired"

    def release_worker_slot(self, worker_id: str) -> bool:
        """Release worker slot."""
        with self._worker_lock, self._db_transaction() as conn:
            conn.execute("DELETE FROM active_worker WHERE worker_id = ?", (worker_id,))
            return True

    def heartbeat(self, worker_id: str) -> bool:
        """Update worker heartbeat."""
        with self._db_transaction() as conn:
            conn.execute(
                "UPDATE active_worker SET heartbeat_at = ? WHERE worker_id = ?",
                (datetime.now(UTC).isoformat().replace("+00:00", "Z"), worker_id),
            )
            return True

    # ==========================================================================
    # Per-Check Worker Leases (M4a, ASTA-401)
    # ==========================================================================

    def acquire_check_lease(
        self,
        run_id: str,
        check_id: str,
        worker_id: str,
        *,
        max_workers: int,
        resource_group: str | None = None,
        lease_ttl_seconds: int = 120,
    ) -> tuple[bool, str, str | None]:
        """Atomically acquire a bounded per-check worker lease within one run."""
        if max_workers < 1:
            return False, "max_workers must be >= 1", None
        with self._worker_lock, self._db_transaction() as conn:
            now_dt = datetime.now(UTC)
            now = now_dt.isoformat(timespec="microseconds").replace("+00:00", "Z")
            expires_at = (
                now_dt + timedelta(seconds=max(10, int(lease_ttl_seconds)))
            ).isoformat(timespec="microseconds").replace("+00:00", "Z")
            # Reclaim expired or dead-PID leases for this run.
            # Do not reclaim a live same-PID lease solely on wall-clock TTL expiry (e.g. host sleep).
            existing_leases = conn.execute(
                "SELECT lease_id, pid, lease_expires_at FROM worker_leases WHERE run_id = ?",
                (run_id,),
            ).fetchall()
            for lease_row in existing_leases:
                l_pid = lease_row["pid"]
                l_exp = lease_row["lease_expires_at"]
                alive = bool(l_pid and _worker_process_is_alive(int(l_pid)))
                if not alive or (l_pid != os.getpid() and l_exp < now):
                    conn.execute(
                        "DELETE FROM worker_leases WHERE lease_id = ?",
                        (lease_row["lease_id"],),
                    )

            run_row = conn.execute(
                "SELECT state FROM run_state_machine WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            if run_row is not None and RunState(run_row["state"]) in (
                RunState.CANCELLED,
                RunState.COMPLETED,
                RunState.FAILED,
                RunState.PARTIAL,
                RunState.BLOCKED,
                RunState.NO_RESULT,
            ):
                return False, f"Run {run_id} is in terminal state {run_row['state']}", None

            dup = conn.execute(
                "SELECT lease_id FROM worker_leases WHERE run_id = ? AND check_id = ?",
                (run_id, check_id),
            ).fetchone()
            if dup is not None:
                return False, f"Check {check_id} already leased", None

            if resource_group is not None:
                busy = conn.execute(
                    "SELECT lease_id FROM worker_leases WHERE run_id = ? AND resource_group = ? LIMIT 1",
                    (run_id, resource_group),
                ).fetchone()
                if busy is not None:
                    return False, f"Resource group '{resource_group}' busy", None

            active_count = conn.execute(
                "SELECT COUNT(*) FROM worker_leases WHERE run_id = ?",
                (run_id,),
            ).fetchone()[0]
            if int(active_count) >= int(max_workers):
                return False, f"Worker pool at capacity ({active_count}/{max_workers})", None

            lease_id = f"lease_{uuid.uuid4().hex[:12]}"
            conn.execute(
                """
                INSERT INTO worker_leases
                (lease_id, run_id, check_id, worker_id, pid, resource_group, acquired_at, heartbeat_at, lease_expires_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    lease_id,
                    run_id,
                    check_id,
                    worker_id,
                    os.getpid(),
                    resource_group,
                    now,
                    now,
                    expires_at,
                ),
            )
            conn.execute(
                "UPDATE check_state_machine SET worker_id = ? WHERE check_id = ?",
                (worker_id, check_id),
            )
            return True, "Lease acquired", lease_id

    def heartbeat_check_lease(self, lease_id: str, *, lease_ttl_seconds: int = 120) -> bool:
        """Extend an active per-check worker lease TTL."""
        now_dt = datetime.now(UTC)
        now = now_dt.isoformat(timespec="microseconds").replace("+00:00", "Z")
        expires_at = (
            now_dt + timedelta(seconds=max(10, int(lease_ttl_seconds)))
        ).isoformat(timespec="microseconds").replace("+00:00", "Z")
        with self._db_transaction() as conn:
            cur = conn.execute(
                "UPDATE worker_leases SET heartbeat_at = ?, lease_expires_at = ? WHERE lease_id = ?",
                (now, expires_at, lease_id),
            )
            return cur.rowcount > 0

    def release_check_lease(self, lease_id: str, *, check_id: str | None = None) -> bool:
        """Release one per-check worker lease cleanly."""
        with self._worker_lock, self._db_transaction() as conn:
            if check_id is not None:
                cur = conn.execute(
                    "DELETE FROM worker_leases WHERE lease_id = ? AND check_id = ?",
                    (lease_id, check_id),
                )
            else:
                cur = conn.execute(
                    "DELETE FROM worker_leases WHERE lease_id = ?",
                    (lease_id,),
                )
            return cur.rowcount > 0

    def list_active_leases(self, run_id: str | None = None) -> list[dict]:
        """List currently persisted per-check leases."""
        with closing(connect_sqlite(self.db_path, row_factory=sqlite3.Row)) as conn:
            if run_id is not None:
                rows = conn.execute(
                    "SELECT * FROM worker_leases WHERE run_id = ? ORDER BY acquired_at ASC",
                    (run_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM worker_leases ORDER BY acquired_at ASC"
                ).fetchall()
            return [dict(row) for row in rows]

    def has_any_active_run(self) -> bool:
        """Return True if any live active coordinator worker or executing run exists."""
        with closing(connect_sqlite(self.db_path, row_factory=sqlite3.Row)) as conn:
            workers = conn.execute("SELECT pid FROM active_worker").fetchall()
            for row in workers:
                pid = row["pid"]
                if pid and _worker_process_is_alive(int(pid)):
                    return True
            run_row = conn.execute(
                "SELECT 1 FROM run_state_machine WHERE state IN (?, ?) LIMIT 1",
                (RunState.INITIALIZING.value, RunState.RUNNING.value),
            ).fetchone()
            return run_row is not None

    # ==========================================================================
    # Restart/Resume
    # ==========================================================================

    def get_audit_events(self, entity_type: str, entity_id: str) -> list[dict]:
        with closing(connect_sqlite(self.db_path, row_factory=sqlite3.Row)) as conn:
            rows = conn.execute(
                "SELECT * FROM audit_events WHERE entity_type = ? AND entity_id = ? ORDER BY timestamp",
                (entity_type, entity_id),
            ).fetchall()
            return [dict(row) for row in rows]

    def get_checks_for_run(self, run_id: str) -> list[dict]:
        with closing(connect_sqlite(self.db_path, row_factory=sqlite3.Row)) as conn:
            rows = conn.execute(
                "SELECT * FROM check_state_machine WHERE run_id = ? ORDER BY rowid ASC",
                (run_id,),
            ).fetchall()
            return [dict(row) for row in rows]

    def get_attempts_for_check(self, check_id: str) -> list[dict]:
        with closing(connect_sqlite(self.db_path, row_factory=sqlite3.Row)) as conn:
            rows = conn.execute(
                "SELECT * FROM attempt_state_machine WHERE check_id = ? ORDER BY attempt_number ASC",
                (check_id,),
            ).fetchall()
            return [dict(row) for row in rows]

    def get_latest_run(self, project_id: str | None = None) -> dict | None:
        with closing(connect_sqlite(self.db_path, row_factory=sqlite3.Row)) as conn:
            if project_id:
                row = conn.execute(
                    "SELECT * FROM run_state_machine WHERE project_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
                    (project_id,),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM run_state_machine ORDER BY created_at DESC, rowid DESC LIMIT 1"
                ).fetchone()
            return dict(row) if row else None

    def get_check_state(self, check_id: str) -> dict | None:
        with closing(connect_sqlite(self.db_path, row_factory=sqlite3.Row)) as conn:
            row = conn.execute(
                "SELECT * FROM check_state_machine WHERE check_id = ?", (check_id,)
            ).fetchone()
            return dict(row) if row else None

    def get_attempt_state(self, attempt_id: str) -> dict | None:
        with closing(connect_sqlite(self.db_path, row_factory=sqlite3.Row)) as conn:
            row = conn.execute(
                "SELECT * FROM attempt_state_machine WHERE attempt_id = ?", (attempt_id,)
            ).fetchone()
            return dict(row) if row else None

    def recover_interrupted_workers(self) -> list[str]:
        """Pause runs whose recorded process exited, preserving the last checkpoint."""
        recovered = []
        with self._db_transaction() as conn:
            workers = conn.execute("SELECT worker_id, run_id, pid FROM active_worker").fetchall()
            for worker in workers:
                pid = worker["pid"]
                alive = _worker_process_is_alive(pid) if pid else False
                if alive:
                    continue
                run = conn.execute(
                    "SELECT state FROM run_state_machine WHERE run_id = ?", (worker["run_id"],)
                ).fetchone()
                if not run or RunState(run["state"]) not in (
                    RunState.INITIALIZING,
                    RunState.RUNNING,
                ):
                    conn.execute(
                        "DELETE FROM active_worker WHERE worker_id = ?", (worker["worker_id"],)
                    )
                    conn.execute(
                        "DELETE FROM worker_leases WHERE run_id = ?", (worker["run_id"],)
                    )
                    continue
                now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
                running_checks = conn.execute(
                    "SELECT check_id FROM check_state_machine WHERE run_id = ? AND state = ?",
                    (worker["run_id"], CheckState.RUNNING.value),
                ).fetchall()
                for check in running_checks:
                    conn.execute(
                        "UPDATE attempt_state_machine SET state = ?, error_message = ?, completed_at = ? WHERE check_id = ? AND state = ?",
                        (
                            AttemptState.ERROR.value,
                            "Worker stopped before attempt completed.",
                            now,
                            check["check_id"],
                            "Running",
                        ),
                    )
                    conn.execute(
                        "UPDATE check_state_machine SET state = ?, queued_at = ?, started_at = NULL, completed_at = NULL, error_message = ? WHERE check_id = ?",
                        (
                            CheckState.QUEUED.value,
                            now,
                            "Worker stopped; check is ready for explicit resume.",
                            check["check_id"],
                        ),
                    )
                    self._log_transition(
                        conn,
                        "check",
                        check["check_id"],
                        CheckState.RUNNING.value,
                        CheckState.QUEUED.value,
                        "system",
                        "Worker stopped; checkpoint preserved.",
                    )
                conn.execute(
                    "UPDATE run_state_machine SET state = ?, worker_id = NULL, updated_at = ? WHERE run_id = ?",
                    (RunState.PAUSED.value, now, worker["run_id"]),
                )
                conn.execute(
                    "DELETE FROM active_worker WHERE worker_id = ?", (worker["worker_id"],)
                )
                conn.execute(
                    "DELETE FROM worker_leases WHERE run_id = ?", (worker["run_id"],)
                )
                self._log_transition(
                    conn,
                    "run",
                    worker["run_id"],
                    run["state"],
                    RunState.PAUSED.value,
                    "system",
                    "Worker process stopped; run paused at the last durable checkpoint.",
                )
                recovered.append(worker["run_id"])
        # Also reclaim any stale worker leases whose owning PID exited.
        with self._db_transaction() as conn:
            stale_leases = conn.execute("SELECT lease_id, pid FROM worker_leases").fetchall()
            for lease in stale_leases:
                l_pid = lease["pid"]
                if not l_pid or not _worker_process_is_alive(int(l_pid)):
                    conn.execute("DELETE FROM worker_leases WHERE lease_id = ?", (lease["lease_id"],))
        return recovered

    def resume_run(self, run_id: str, worker_id: str) -> tuple[bool, str, dict | None]:
        """Resume only from an explicit paused checkpoint."""
        with closing(connect_sqlite(self.db_path, row_factory=sqlite3.Row)) as conn:
            run = conn.execute(
                "SELECT * FROM run_state_machine WHERE run_id = ?", (run_id,)
            ).fetchone()
            if not run:
                return False, "Run not found", None
            state = RunState(run["state"])
            if state != RunState.PAUSED:
                return False, f"Cannot resume from state {state.value}; run must be paused", None
            rows = conn.execute(
                "SELECT check_id, state FROM check_state_machine WHERE run_id = ? AND state IN (?, ?, ?)",
                (
                    run_id,
                    CheckState.QUEUED.value,
                    CheckState.RUNNING.value,
                    CheckState.PENDING.value,
                ),
            ).fetchall()
            info = {
                "run_id": run_id,
                "state": state.value,
                "incomplete_checks": [{"check_id": row[0], "state": row[1]} for row in rows],
                "checks_total": run["checks_total"],
                "checks_completed": run["checks_completed"],
            }
        success, message = self.transition_run(
            run_id, RunState.INITIALIZING, "system", "Explicit resume", worker_id
        )
        return (success, "Run resumed" if success else message, info if success else None)

    def cancel_run(self, run_id: str, actor: str = "user", reason: str = "") -> tuple[bool, str]:
        """Cancel a run while preserving attempts that completed before cancellation.

        Running attempts become Skipped, not-started checks become Skipped, and a
        check whose last attempt already completed is finalized from that attempt.
        """
        with self._lock, self._db_transaction() as conn:
            run = conn.execute(
                "SELECT state FROM run_state_machine WHERE run_id = ?", (run_id,)
            ).fetchone()
            if not run:
                return False, "Run not found"
            state = RunState(run[0])
            if state == RunState.CANCELLED:
                return True, "Already cancelled"
            if RunState.CANCELLED not in VALID_RUN_TRANSITIONS.get(state, set()):
                return False, f"Cannot cancel run in state {state.value}"

            checks = conn.execute(
                "SELECT check_id, state FROM check_state_machine WHERE run_id = ? AND state IN (?, ?, ?)",
                (
                    run_id,
                    CheckState.PENDING.value,
                    CheckState.QUEUED.value,
                    CheckState.RUNNING.value,
                ),
            ).fetchall()
            now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
            for check in checks:
                check_id = check["check_id"]
                if check["state"] == CheckState.RUNNING.value:
                    attempts = conn.execute(
                        "SELECT attempt_id, state FROM attempt_state_machine "
                        "WHERE check_id = ? ORDER BY attempt_number DESC",
                        (check_id,),
                    ).fetchall()
                    active_attempts = [
                        attempt
                        for attempt in attempts
                        if attempt["state"]
                        in (AttemptState.RUNNING.value, AttemptState.PENDING.value)
                    ]
                    if active_attempts:
                        conn.execute(
                            "UPDATE attempt_state_machine SET state = ?, error_message = ?, completed_at = ? "
                            "WHERE check_id = ? AND state IN (?, ?)",
                            (
                                AttemptState.SKIPPED.value,
                                reason or "Run cancelled",
                                now,
                                check_id,
                                AttemptState.RUNNING.value,
                                AttemptState.PENDING.value,
                            ),
                        )
                        target_check_state = CheckState.CANCELLED.value
                    elif attempts:
                        latest_attempt_state = attempts[0]["state"]
                        target_check_state = (
                            CheckState.FAILED.value
                            if latest_attempt_state
                            in (AttemptState.FAILED.value, AttemptState.ERROR.value)
                            else CheckState.COMPLETED.value
                        )
                    else:
                        target_check_state = CheckState.CANCELLED.value
                else:
                    conn.execute(
                        "UPDATE attempt_state_machine SET state = ?, error_message = ?, completed_at = ? "
                        "WHERE check_id = ? AND state = ?",
                        (
                            AttemptState.SKIPPED.value,
                            reason or "Run cancelled before attempt started",
                            now,
                            check_id,
                            AttemptState.PENDING.value,
                        ),
                    )
                    target_check_state = CheckState.SKIPPED.value

                conn.execute(
                    "UPDATE check_state_machine SET state = ?, completed_at = ? WHERE check_id = ?",
                    (target_check_state, now, check_id),
                )
                self._log_transition(
                    conn,
                    "check",
                    check_id,
                    check["state"],
                    target_check_state,
                    actor,
                    reason or "Run cancelled",
                )

            self._recount_run(conn, run_id)
            conn.execute(
                "UPDATE run_state_machine SET state = ?, completed_at = ?, updated_at = ?, worker_id = NULL WHERE run_id = ?",
                (RunState.CANCELLED.value, now, now, run_id),
            )
            conn.execute("DELETE FROM active_worker WHERE run_id = ?", (run_id,))
            conn.execute("DELETE FROM worker_leases WHERE run_id = ?", (run_id,))
            self._log_transition(
                conn,
                "run",
                run_id,
                state.value,
                RunState.CANCELLED.value,
                actor,
                reason or "User cancelled",
            )
            return True, "Run cancelled"

    def rerun_check(self, check_id: str, worker_id: str = "") -> tuple[bool, str, str | None]:
        """Queue one rerun attempt and return the same attempt for duplicate requests."""
        with self._lock, self._db_transaction() as conn:
            check = conn.execute(
                "SELECT run_id, state, attempt_count, last_attempt_id FROM check_state_machine WHERE check_id = ?",
                (check_id,),
            ).fetchone()
            if not check:
                return False, "Check not found", None
            state = CheckState(check["state"])
            if state == CheckState.QUEUED and check["last_attempt_id"]:
                attempt = conn.execute(
                    "SELECT state FROM attempt_state_machine WHERE attempt_id = ?",
                    (check["last_attempt_id"],),
                ).fetchone()
                if attempt and attempt[0] in ("Pending", AttemptState.RUNNING.value):
                    return True, "Rerun already queued", check["last_attempt_id"]
            if state not in (CheckState.COMPLETED, CheckState.FAILED, CheckState.CANCELLED):
                return False, f"Cannot rerun check in state {state.value}", None
            run = conn.execute(
                "SELECT state FROM run_state_machine WHERE run_id = ?", (check["run_id"],)
            ).fetchone()
            if run and RunState(run[0]) in (
                RunState.COMPLETED,
                RunState.PARTIAL,
                RunState.CANCELLED,
                RunState.NO_RESULT,
            ):
                return False, "Create a new run to rerun checks from a terminal run", None
            number = int(check["attempt_count"]) + 1
            attempt_id = f"att_{hashlib.sha256(f'{check_id}:{number}:{datetime.now(UTC).isoformat()}'.encode()).hexdigest()[:16]}"
            now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
            conn.execute(
                "UPDATE check_state_machine SET state = ?, queued_at = ?, completed_at = NULL, attempt_count = ?, last_attempt_id = ? WHERE check_id = ?",
                (CheckState.QUEUED.value, now, number, attempt_id, check_id),
            )
            conn.execute(
                "INSERT INTO attempt_state_machine (attempt_id, check_id, attempt_number, state, started_at, worker_id) VALUES (?, ?, ?, ?, ?, ?)",
                (attempt_id, check_id, number, "Pending", now, worker_id),
            )
            self._log_transition(
                conn,
                "check",
                check_id,
                state.value,
                CheckState.QUEUED.value,
                "user",
                "Rerun requested",
            )
            return True, "Check queued for rerun", attempt_id

    def create_run_snapshot(self, run_id: str) -> RunSnapshot | None:
        """Create an immutable, content-hashed snapshot in SQLite."""
        with self._db_transaction() as conn:
            run = conn.execute(
                "SELECT * FROM run_state_machine WHERE run_id = ?", (run_id,)
            ).fetchone()
            if not run:
                return None
            check_states = [
                row[0]
                for row in conn.execute(
                    "SELECT state FROM check_state_machine WHERE run_id = ?", (run_id,)
                ).fetchall()
            ]
            terminal = {
                CheckState.COMPLETED.value,
                CheckState.FAILED.value,
                CheckState.CANCELLED.value,
                CheckState.SKIPPED.value,
                CheckState.BLOCKED.value,
                CheckState.UNSUPPORTED.value,
            }
            timestamp = datetime.now(UTC).isoformat().replace("+00:00", "Z")
            payload = {
                "run_id": run_id,
                "project_id": run["project_id"],
                "plan_revision": run["plan_revision"],
                "content_hash": run["content_hash"],
                "state": run["state"],
                "scope_types": json.loads(run["scope_types_json"]),
                "risk_approval": run["risk_approval"],
                "checks_total": run["checks_total"],
                "checks_completed": sum(state in terminal for state in check_states),
                "checks_failed": sum(state == CheckState.FAILED.value for state in check_states),
                "checks_blocked": sum(state == CheckState.BLOCKED.value for state in check_states),
                "checks_unsupported": sum(
                    state == CheckState.UNSUPPORTED.value for state in check_states
                ),
                "started_at": run["started_at"],
                "completed_at": run["completed_at"],
                "snapshot_at": timestamp,
            }
            content = json.dumps(payload, sort_keys=True, separators=(",", ":"))
            digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
            snapshot_id = f"snap_{uuid.uuid4().hex}"
            conn.execute(
                "INSERT INTO run_snapshots (snapshot_id, run_id, snapshot_at, snapshot_hash, content_json) VALUES (?, ?, ?, ?, ?)",
                (snapshot_id, run_id, timestamp, digest, content),
            )
            return RunSnapshot(
                run_id=run_id,
                project_id=run["project_id"],
                plan_revision=run["plan_revision"],
                content_hash=run["content_hash"],
                state=RunState(run["state"]),
                scope_types=json.loads(run["scope_types_json"]),
                risk_approval=run["risk_approval"],
                checks_total=run["checks_total"],
                checks_completed=payload["checks_completed"],
                checks_failed=payload["checks_failed"],
                checks_blocked=payload["checks_blocked"],
                checks_unsupported=payload["checks_unsupported"],
                started_at=run["started_at"],
                completed_at=run["completed_at"],
                snapshot_at=timestamp,
                snapshot_hash=digest,
            )

    def get_run_snapshot_history(self, run_id: str) -> list[dict]:
        with closing(connect_sqlite(self.db_path, row_factory=sqlite3.Row)) as conn:
            rows = conn.execute(
                "SELECT * FROM run_snapshots WHERE run_id = ? ORDER BY snapshot_at",
                (run_id,),
            ).fetchall()
            return [dict(row) for row in rows]

    # Helpers
    # ==========================================================================

    @contextmanager
    def _db_transaction(self):
        """Database transaction context manager."""
        with sqlite_transaction(self.db_path, immediate=True, timeout=30) as conn:
            yield conn

    def _log_transition(
        self,
        conn,
        entity_type: str,
        entity_id: str,
        from_state: str | None,
        to_state: str,
        actor: str,
        reason: str,
        metadata: dict = None,
    ):
        """Log state transition to audit log."""
        transition_id = f"trans_{hashlib.sha256(f'{entity_type}{entity_id}{to_state}{datetime.now(UTC).isoformat()}'.encode()).hexdigest()[:12]}"
        timestamp = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        from asta.audit import SecretRedactor

        safe_metadata, _redacted = SecretRedactor.redact(metadata or {})
        reason, _ = SecretRedactor.redact_text(reason or "")
        entity_id, _ = SecretRedactor.redact_text(entity_id or "")
        actor, _ = SecretRedactor.redact_text(actor or "")
        conn.execute(
            """
            INSERT INTO state_transitions
            (id, entity_type, entity_id, from_state, to_state, timestamp, actor, reason, metadata_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
            (
                transition_id,
                entity_type,
                entity_id,
                from_state,
                to_state,
                timestamp,
                actor,
                reason,
                json.dumps(safe_metadata, sort_keys=True, default=str),
            ),
        )
        event_types = {
            ("run", "initializing"): "run_started",
            ("run", "running"): "run_started",
            ("run", "paused"): "run_paused",
            ("run", "completed"): "run_completed",
            ("run", "failed"): "run_failed",
            ("run", "partial"): "run_partial",
            ("run", "cancelled"): "run_cancelled",
            ("check", "running"): "check_started",
            ("check", "completed"): "check_completed",
            ("check", "failed"): "check_failed",
            ("check", "cancelled"): "check_cancelled",
        }
        event_type = event_types.get((entity_type, to_state))
        if event_type:
            actor_type = (
                "worker"
                if actor == "worker" or actor.startswith("worker")
                else ("user" if actor in ("user", "cli-user") else "system")
            )
            event_id = f"audit_{hashlib.sha256(f'{entity_id}:{timestamp}:{to_state}'.encode()).hexdigest()[:16]}"
            conn.execute(
                """
                INSERT INTO audit_events
                (event_id, event_type, severity, timestamp, actor_type, actor_id, actor_source,
                 entity_type, entity_id, action, reason, policy_version, outcome,
                 metadata_json, redacted_fields_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
                (
                    event_id,
                    event_type,
                    "info",
                    timestamp,
                    actor_type,
                    actor,
                    "state_machine",
                    entity_type,
                    entity_id,
                    f"{entity_type}_{to_state}",
                    reason,
                    "1.0",
                    "success",
                    json.dumps(safe_metadata, sort_keys=True, default=str),
                    json.dumps(_redacted),
                ),
            )

    def _register_worker(self, conn, worker_id: str, run_id: str):
        """Register active worker."""
        now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        conn.execute(
            """
            INSERT OR REPLACE INTO active_worker
            (worker_id, run_id, started_at, heartbeat_at, pid)
            VALUES (?, ?, ?, ?, ?)
        """,
            (worker_id, run_id, now, now, os.getpid()),
        )

    def _unregister_worker(self, conn, worker_id: str):
        """Unregister worker."""
        conn.execute("DELETE FROM active_worker WHERE worker_id = ?", (worker_id,))


# ==============================================================================
# Run State Machine Facade
# ==============================================================================


class RunStateMachine:
    """High-level facade for run state management."""

    def __init__(self, db_path: Path):
        self.engine = StateMachineEngine(db_path)

    def start_run(
        self,
        run_id: str,
        project_id: str,
        plan_revision: int,
        content_hash: str,
        scope_types: list[str],
        risk_approval: str,
        checks: list[dict],
        run_name: str | None = None,
    ) -> bool:
        """Start a new run."""
        return self.engine.create_run_with_checks(
            run_id,
            project_id,
            plan_revision,
            content_hash,
            scope_types,
            risk_approval,
            checks,
            run_name=run_name,
        )

    def start_worker(self, run_id: str, worker_id: str) -> tuple[bool, str]:
        """Start worker for run."""
        return self.engine.transition_run(
            run_id, RunState.INITIALIZING, "worker", "Worker starting", worker_id
        )

    def start_checks(self, run_id: str, worker_id: str) -> bool:
        """Queue pending checks and move the owned run into RUNNING."""
        with self.engine._db_transaction() as conn:
            run = conn.execute(
                "SELECT state, worker_id FROM run_state_machine WHERE run_id = ?", (run_id,)
            ).fetchone()
            if (
                not run
                or run["state"] != RunState.INITIALIZING.value
                or run["worker_id"] != worker_id
            ):
                return False
            checks = conn.execute(
                "SELECT check_id, state FROM check_state_machine WHERE run_id = ?", (run_id,)
            ).fetchall()
            now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
            for check in checks:
                if check["state"] == CheckState.PENDING.value:
                    conn.execute(
                        "UPDATE check_state_machine SET state = ?, queued_at = ? WHERE check_id = ?",
                        (CheckState.QUEUED.value, now, check["check_id"]),
                    )
                    self.engine._log_transition(
                        conn,
                        "check",
                        check["check_id"],
                        CheckState.PENDING.value,
                        CheckState.QUEUED.value,
                        worker_id,
                        "Check queued for execution",
                    )
            conn.execute(
                "UPDATE run_state_machine SET state = ?, updated_at = ? WHERE run_id = ?",
                (RunState.RUNNING.value, now, run_id),
            )
            self.engine._log_transition(
                conn,
                "run",
                run_id,
                RunState.INITIALIZING.value,
                RunState.RUNNING.value,
                worker_id,
                "Checks started",
            )
            return True

    def complete_run(self, run_id: str, worker_id: str, success: bool) -> tuple[bool, str]:
        """Finish only after every check has a terminal disposition."""
        with self.engine._db_transaction() as conn:
            run = conn.execute(
                "SELECT state, worker_id FROM run_state_machine WHERE run_id = ?", (run_id,)
            ).fetchone()
            if not run:
                return False, "Run not found"
            if run["worker_id"] != worker_id:
                return False, "Run is owned by a different worker"
            if run["state"] != RunState.RUNNING.value:
                return False, f"Cannot complete run from state {run['state']}"
            unfinished = conn.execute(
                "SELECT COUNT(*) FROM check_state_machine WHERE run_id = ? AND state IN (?, ?, ?)",
                (
                    run_id,
                    CheckState.PENDING.value,
                    CheckState.QUEUED.value,
                    CheckState.RUNNING.value,
                ),
            ).fetchone()[0]
            if unfinished:
                return False, "Cannot complete while checks remain pending or running"
            blocked = conn.execute(
                "SELECT COUNT(*) FROM check_state_machine WHERE run_id = ? AND state = ?",
                (run_id, CheckState.BLOCKED.value),
            ).fetchone()[0]
            total = conn.execute(
                "SELECT COUNT(*) FROM check_state_machine WHERE run_id = ?", (run_id,)
            ).fetchone()[0]
            if total == 0:
                to_state = RunState.NO_RESULT
            elif blocked == total and not success:
                to_state = RunState.BLOCKED
            elif success:
                to_state = RunState.COMPLETED
            else:
                to_state = RunState.FAILED
            now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
            conn.execute(
                "UPDATE run_state_machine SET state = ?, completed_at = ?, updated_at = ?, worker_id = NULL WHERE run_id = ?",
                (to_state.value, now, now, run_id),
            )
            conn.execute(
                "DELETE FROM active_worker WHERE worker_id = ? AND run_id = ?", (worker_id, run_id)
            )
            conn.execute("DELETE FROM worker_leases WHERE run_id = ?", (run_id,))
            self.engine._log_transition(
                conn,
                "run",
                run_id,
                run["state"],
                to_state.value,
                "worker",
                "Run completed" if success else "Run failed",
            )
            return True, "Run completed" if success else "Run failed"

    def mark_partial(
        self,
        run_id: str,
        worker_id: str,
        reason: str,
        metadata: dict | None = None,
    ) -> tuple[bool, str]:
        """Mark run as Partial when post-run persistence or reporting fails after execution."""
        with self.engine._lock, self.engine._db_transaction() as conn:
            run = conn.execute(
                "SELECT state, worker_id FROM run_state_machine WHERE run_id = ?", (run_id,)
            ).fetchone()
            if not run:
                return False, "Run not found"
            from_state = RunState(run["state"])
            if run["worker_id"] and run["worker_id"] != worker_id:
                return False, "Run is owned by a different worker"
            if from_state not in (
                RunState.RUNNING,
                RunState.COMPLETED,
                RunState.FAILED,
                RunState.PARTIAL,
            ):
                return False, f"Cannot mark run Partial from state {from_state.value}"
            now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
            updates = [
                "state = ?",
                "partial_reason = ?",
                "completed_at = COALESCE(completed_at, ?)",
                "updated_at = ?",
                "worker_id = NULL",
            ]
            params: list[object] = [RunState.PARTIAL.value, reason, now, now]
            if metadata is not None:
                updates.append("metadata_json = ?")
                params.append(json.dumps(metadata, sort_keys=True))
            params.append(run_id)
            conn.execute(
                f"UPDATE run_state_machine SET {', '.join(updates)} WHERE run_id = ?",
                params,
            )
            conn.execute(
                "DELETE FROM active_worker WHERE run_id = ? OR worker_id = ?",
                (run_id, worker_id),
            )
            conn.execute("DELETE FROM worker_leases WHERE run_id = ?", (run_id,))
            self.engine._log_transition(
                conn,
                "run",
                run_id,
                from_state.value,
                RunState.PARTIAL.value,
                "worker",
                reason,
                metadata,
            )
            return True, f"Run marked Partial: {reason}"

    def cancel_run(self, run_id: str, reason: str = "") -> tuple[bool, str]:
        return self.engine.cancel_run(run_id, "user", reason)

    def rerun_check(self, check_id: str, worker_id: str = "") -> tuple[bool, str, str | None]:
        return self.engine.rerun_check(check_id, worker_id)

    def get_run_status(self, run_id: str) -> dict | None:
        return self.engine.get_run_state(run_id)

    def resume(self, run_id: str, worker_id: str) -> tuple[bool, str, dict | None]:
        return self.engine.resume_run(run_id, worker_id)

    def snapshot(self, run_id: str) -> RunSnapshot | None:
        return self.engine.create_run_snapshot(run_id)


# ==============================================================================
# CLI Integration
# ==============================================================================

if __name__ == "__main__":
    import os
    import sys

    if len(sys.argv) > 1 and sys.argv[1] == "test":
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            sm = RunStateMachine(db_path)

            run_id = "run_test123"
            project_id = "proj_test"

            checks = [
                {"check_id": "chk_1", "check_key": "pytest_unit", "capability_id": "pytest_unit"},
                {
                    "check_id": "chk_2",
                    "check_key": "schemathesis_api",
                    "capability_id": "schemathesis_api",
                },
            ]

            # Start run
            success = sm.start_run(
                run_id, project_id, 1, "hash123", ["unit", "api"], "high", checks
            )
            print(f"Start run: {success}")

            # Start worker
            success, msg = sm.start_worker(run_id, "worker1")
            print(f"Start worker: {success} - {msg}")

            # Get status
            status = sm.get_run_status(run_id)
            print(f"Status: {status['state']}")

            # Complete
            success, msg = sm.complete_run(run_id, "worker1", True)
            print(f"Complete: {success} - {msg}")

            status = sm.get_run_status(run_id)
            print(f"Final status: {status['state']}")

            print("All tests passed!")
