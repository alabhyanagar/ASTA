"""Thread-safe SQLite connection helpers with WAL mode and busy timeouts."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

DEFAULT_BUSY_TIMEOUT_MS = 30_000
DEFAULT_CONNECT_TIMEOUT_S = 30.0
_WAL_LOCK = threading.Lock()
_WAL_INITIALIZED_PATHS: set[str] = set()


def configure_sqlite_connection(conn: sqlite3.Connection, db_path: Path) -> sqlite3.Connection:
    """Apply busy_timeout, WAL journal mode (once per DB path), and NORMAL sync."""
    conn.execute(f"PRAGMA busy_timeout = {DEFAULT_BUSY_TIMEOUT_MS}")
    key = str(Path(db_path).resolve())
    if key not in _WAL_INITIALIZED_PATHS:
        with _WAL_LOCK:
            if key not in _WAL_INITIALIZED_PATHS:
                try:
                    mode = conn.execute("PRAGMA journal_mode = WAL").fetchone()
                    if mode and str(mode[0]).lower() == "wal":
                        conn.execute("PRAGMA synchronous = NORMAL")
                        _WAL_INITIALIZED_PATHS.add(key)
                except sqlite3.OperationalError:
                    # Transient contention or read-only DB; busy_timeout still protects retries.
                    pass
    return conn


def connect_sqlite(
    db_path: Path,
    *,
    timeout: float = DEFAULT_CONNECT_TIMEOUT_S,
    row_factory: type[sqlite3.Row] | None = None,
) -> sqlite3.Connection:
    """Open a SQLite connection configured for concurrent multi-thread/process access."""
    conn = sqlite3.connect(db_path, timeout=timeout)
    if row_factory is not None:
        conn.row_factory = row_factory
    return configure_sqlite_connection(conn, db_path)


@contextmanager
def sqlite_transaction(
    db_path: Path,
    *,
    immediate: bool = True,
    timeout: float = DEFAULT_CONNECT_TIMEOUT_S,
) -> Iterator[sqlite3.Connection]:
    """Run an atomic SQLite transaction with WAL + busy_timeout and guaranteed close."""
    conn = connect_sqlite(db_path, timeout=timeout, row_factory=sqlite3.Row)
    try:
        if immediate:
            conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.commit()
    except BaseException:
        if conn.in_transaction:
            conn.rollback()
        raise
    finally:
        conn.close()
