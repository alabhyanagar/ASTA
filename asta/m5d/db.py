"""DB migration/rollback/constraint/seed verification (postgres sidecar)."""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path
from typing import Any

from asta.m5d.models import finalize_result

DB_URL = "postgresql://test:test@postgres:5432/testdb"


def _connect(clients: dict[str, Any] | None) -> Any:
    if clients and clients.get("postgres") is not None:
        return clients["postgres"]
    try:
        import psycopg
    except ImportError as exc:
        raise RuntimeError(
            "psycopg not in worker image; rebuild asta-worker:1.0 for M5d") from exc
    return psycopg.connect(DB_URL, connect_timeout=10, autocommit=True)


def _run_cmd(cmd: list[str], *, source_root: Path | None, timeout: float,
             clients: dict[str, Any] | None) -> tuple[int, str]:
    if clients and clients.get("run_command") is not None:
        return clients["run_command"](cmd)
    env = {**os.environ, "DATABASE_URL": DB_URL,
           "PYTHONPATH": "/workspace/source:/opt/asta"}
    proc = subprocess.run(cmd, cwd=str(source_root or "/workspace/source"),
                          env=env, capture_output=True, text=True,
                          timeout=timeout, check=False)
    tail = (proc.stdout + proc.stderr)[-2000:]
    return proc.returncode, tail


def run_db_check(ctx: Any, check: Any, *, spec: dict[str, Any],
                 source_root: Path | None = None,
                 clients: dict[str, Any] | None = None) -> dict[str, Any]:
    started = time.monotonic()
    if check.engine != "postgres":
        return finalize_result(
            check, kind="db", assertions=[], duration=0.0,
            unsupported=f"{check.engine} DB checks unsupported in v1 "
                        "(postgres sidecar only; not measured)")
    assertions: list[dict[str, Any]] = []

    def add(name: str, passed: bool, message: str) -> None:
        assertions.append({"name": name, "passed": passed, "message": message})

    conn = _connect(clients)
    try:
        code, tail = _run_cmd(check.up_command, source_root=source_root,
                              timeout=check.timeout_seconds, clients=clients)
        add("migration_up", code == 0,
            f"up command exit {code}" + (f": {tail}" if code else ""))
        if code != 0:
            return finalize_result(check, kind="db", assertions=assertions,
                                   duration=time.monotonic() - started)
        with conn.cursor() as cur:
            for table in check.expect_tables:
                cur.execute(
                    "SELECT 1 FROM information_schema.tables "
                    "WHERE table_schema='public' AND table_name=%s", (table,))
                add(f"table:{table}", cur.fetchone() is not None,
                    f"table {table} {'exists' if cur.rowcount else 'missing'}")
            for probe in check.constraint_probes:
                try:
                    cur.execute(str(probe["sql"]))
                    add(f"probe:{probe.get('name', probe['kind'])}", False,
                        f"{probe['kind']} probe was accepted; constraint missing")
                except Exception as exc:
                    add(f"probe:{probe.get('name', probe['kind'])}", True,
                        f"{probe['kind']} probe rejected ({type(exc).__name__})")
                    try:
                        conn.rollback()
                    except Exception:
                        pass
            for seed in check.seed_personas:
                sql = seed.get("sql")
                if not sql and seed.get("file"):
                    root = (source_root or Path("/workspace/source")).resolve()
                    path = (root / str(seed["file"])).resolve()
                    if root not in path.parents:
                        raise ValueError("seed file escapes source mount")
                    sql = path.read_text(encoding="utf-8-sig")
                cur.execute(str(sql))
                expect_rows = seed.get("expect_rows")
                if expect_rows is not None and seed.get("table"):
                    cur.execute(f'SELECT count(*) FROM "{seed["table"]}"')  # noqa: S608
                    count = cur.fetchone()[0]
                    add(f"seed:{seed['persona']}", count == int(expect_rows),
                        f"persona {seed['persona']} rows={count} expected={expect_rows}")
                else:
                    add(f"seed:{seed['persona']}", True,
                        f"persona {seed['persona']} seed applied")
        if check.rollback and check.down_command:
            code, tail = _run_cmd(check.down_command, source_root=source_root,
                                  timeout=check.timeout_seconds, clients=clients)
            add("migration_down", code == 0,
                f"down/rollback exit {code}" + (f": {tail}" if code else ""))
            if code == 0 and check.reapply:
                code, tail = _run_cmd(check.up_command, source_root=source_root,
                                      timeout=check.timeout_seconds, clients=clients)
                add("migration_reapply", code == 0,
                    f"re-up exit {code}" + (f": {tail}" if code else ""))
    finally:
        try:
            conn.close()
        except Exception:
            pass
    return finalize_result(check, kind="db", assertions=assertions,
                           duration=time.monotonic() - started,
                           evidence={"engine": "postgres", "sidecar": "postgres"})
