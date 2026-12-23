"""WAL SQLite deduplication ledger for published PR comments, statuses, and bug tickets."""

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from asta.sqlite_utils import connect_sqlite


@dataclass(frozen=True)
class PublishedRecord:
    """Persisted remote reference preventing duplicate comments and tickets."""

    project_id: str
    kind: str
    provider: str
    target_ref: str
    fingerprint: str
    remote_id: str
    remote_url: str | None
    remote_state: str | None
    last_run_id: str
    updated_at: str


class PublishLedger:
    """SQLite-backed idempotency ledger stored in ``.asta/asta.db``."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _init_schema(self) -> None:
        with closing(connect_sqlite(self.db_path)) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS published_records (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    target_ref TEXT NOT NULL,
                    fingerprint TEXT NOT NULL,
                    remote_id TEXT NOT NULL,
                    remote_url TEXT,
                    remote_state TEXT,
                    last_run_id TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE (project_id, kind, provider, target_ref, fingerprint)
                )
                """
            )
            conn.commit()

    def get_record(
        self,
        *,
        project_id: str,
        kind: str,
        provider: str,
        target_ref: str,
        fingerprint: str,
    ) -> PublishedRecord | None:
        with closing(connect_sqlite(self.db_path)) as conn:
            row = conn.execute(
                """
                SELECT project_id, kind, provider, target_ref, fingerprint,
                       remote_id, remote_url, remote_state, last_run_id, updated_at
                FROM published_records
                WHERE project_id = ? AND kind = ? AND provider = ?
                  AND target_ref = ? AND fingerprint = ?
                """,
                (project_id, kind, provider, target_ref, fingerprint),
            ).fetchone()
            if row is None:
                return None
            return PublishedRecord(*row)

    def upsert_record(
        self,
        *,
        project_id: str,
        kind: str,
        provider: str,
        target_ref: str,
        fingerprint: str,
        remote_id: str,
        remote_url: str | None,
        remote_state: str | None,
        last_run_id: str,
    ) -> PublishedRecord:
        now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        with closing(connect_sqlite(self.db_path)) as conn:
            conn.execute(
                """
                INSERT INTO published_records
                (project_id, kind, provider, target_ref, fingerprint,
                 remote_id, remote_url, remote_state, last_run_id, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(project_id, kind, provider, target_ref, fingerprint)
                DO UPDATE SET
                    remote_id = excluded.remote_id,
                    remote_url = excluded.remote_url,
                    remote_state = excluded.remote_state,
                    last_run_id = excluded.last_run_id,
                    updated_at = excluded.updated_at
                """,
                (
                    project_id,
                    kind,
                    provider,
                    target_ref,
                    fingerprint,
                    str(remote_id),
                    remote_url,
                    remote_state,
                    last_run_id,
                    now,
                ),
            )
            conn.commit()
        return PublishedRecord(
            project_id=project_id,
            kind=kind,
            provider=provider,
            target_ref=target_ref,
            fingerprint=fingerprint,
            remote_id=str(remote_id),
            remote_url=remote_url,
            remote_state=remote_state,
            last_run_id=last_run_id,
            updated_at=now,
        )

    def list_records(self, project_id: str, *, run_id: str | None = None) -> list[PublishedRecord]:
        with closing(connect_sqlite(self.db_path)) as conn:
            if run_id is not None:
                rows = conn.execute(
                    """
                    SELECT project_id, kind, provider, target_ref, fingerprint,
                           remote_id, remote_url, remote_state, last_run_id, updated_at
                    FROM published_records
                    WHERE project_id = ? AND last_run_id = ?
                    ORDER BY updated_at DESC
                    """,
                    (project_id, run_id),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT project_id, kind, provider, target_ref, fingerprint,
                           remote_id, remote_url, remote_state, last_run_id, updated_at
                    FROM published_records
                    WHERE project_id = ?
                    ORDER BY updated_at DESC
                    """,
                    (project_id,),
                ).fetchall()
            return [PublishedRecord(*row) for row in rows]
