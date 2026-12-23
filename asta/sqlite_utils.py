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
_WAL_INITIALIZED_KEYS: set[tuple[str, int, int]] = set()


def configure_sqlite_connection(conn: sqlite3.Connection, db_path: Path) -> sqlite3.Connection:
    """Apply busy_timeout, NORMAL sync (per connection), and WAL mode (per DB file identity)."""
    conn.execute(f"PRAGMA busy_timeout = {DEFAULT_BUSY_TIMEOUT_MS}")
    resolved = Path(db_path).resolve()
    try:
        st = resolved.stat()
        key = (str(resolved), int(st.st_ino), int(st.st_mtime_ns))
    except OSError:
        key = (str(resolved), 0, 0)
    if key not in _WAL_INITIALIZED_KEYS:
        with _WAL_LOCK:
            if key not in _WAL_INITIALIZED_KEYS:
                try:
                    mode = conn.execute("PRAGMA journal_mode = WAL").fetchone()
                    if mode and str(mode[0]).lower() == "wal":
                        _WAL_INITIALIZED_KEYS.add(key)
                except sqlite3.OperationalError:
                    # Transient contention or read-only DB; busy_timeout still protects retries.
                    pass
    try:
        conn.execute("PRAGMA synchronous = NORMAL")
    except sqlite3.OperationalError:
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
