# M4a Implementation Plan (`v2.0.0`) — Parallel Single-Host Worker Pool (`ASTA-401` & `ASTA-402`)

> **Scope:** [ASTA_M2_M6_IMPLEMENTATION_BACKLOG.md](file:///D:/Alabhya/ASTA/docs/planning/milestones/ASTA_M2_M6_IMPLEMENTATION_BACKLOG.md#L126-L133) (`ASTA-401`, `ASTA-402`)  
> **Baseline:** Commit `3dccc11` on `m1d-3-migration` (`v1.8.0`; host suite `560 passed, 28 skipped, 2 warnings`; live Docker E2E across all 10 suites `57 passed, 1 skipped`, `0` leaked `asta-` networks)  
> **Target Version:** `1.8.0` → `2.0.0`  
> **Invariants Preserved:** Deterministic AI-free verdicts, `DockerSandbox`-only target execution (`:ro` source/draft mounts), `ApprovalBinding` integrity, zero edits to `polycalc/`, `apps/api/`, or `apps/web/`.

---

## Goal Description

Today ASTA enforces `max_workers = 1` across `asta/schema.py`, `asta/state_machine.py`, and `asta/worker/runner.py`, executing every check sequentially in a single `for` loop. Multi-language repositories (Python + Vitest + Go + Playwright + security scanners) therefore pay the sum of all check wall-clock durations instead of running independent checks concurrently.

**M4a (`v2.0.0`)** lifts the single-worker bottleneck on a single host while keeping `max_workers = 1` as the safe default:
1. **Per-check worker lease scheduler (`ASTA-401`):** Add SQLite WAL mode + `busy_timeout=30000` across all DB helpers, introduce a durable `worker_leases` table (`UNIQUE(run_id, check_id)`, `resource_group` mutual exclusion, PID/expiry recovery), and dispatch independent checks concurrently via `ThreadPoolExecutor(max_workers=effective_max_workers)` while preserving deterministic report ordering and existing single-run-coordinator semantics (`active_worker`).
2. **Isolated concurrent scratch dirs, Docker networks, sidecar coordination & leak-free cleanup (`ASTA-402`):** Eliminate shared mutable instance state on `WorkerRunner`, serialize checks sharing stateful sidecars via a `resource_group="sidecar"` lease, harden `sandbox_id` entropy, eliminate Windows `os.replace` contention in `ArtifactManager.store_artifact`, prevent cross-run auth-file sweeping in `worker_scratch`, fix `asta-sidecar-{run_id}` double-creation when infra + app sidecars are combined, fix `cancel.py`'s `--json` race, and guarantee zero leaked containers/networks/leases across concurrent cancel, timeout, and `fail_fast` events.

---

## User Review Required

> [!IMPORTANT]
> **Key Design Decisions (confirm or override when approving):**
> 1. **Single-run parallel check pool (keep single run-coordinator per workspace):**
>    - Existing tests (`tests/test_state_machine.py:45`, `tests/test_state_machine.py:137`, `tests/test_execution_e2e.py:397`) explicitly enforce that two *separate* runs cannot hold `active_worker` simultaneously (`"Worker slot is occupied..."`) and mutate `active_worker.pid` directly for crash recovery.
>    - **Recommendation:** Keep `active_worker` as the **run-level coordinator lock** (100% backward-compatible), and add **`worker_leases`** for **per-check parallel execution** inside a run (`max_workers = 1..16`, default `1`). Cross-run concurrent scheduling belongs naturally to **M4b/M6c** (`apps/api/` + distributed queue).
> 2. **Sidecar-using checks serialize via `resource_group="sidecar"`:**
>    - `runner.py:1184` and `runner.py:2079` call `reset_sidecar()` (`DROP SCHEMA public CASCADE;`, `FLUSHALL`) after every sidecar-using check. Running two checks against the same Postgres/Redis/app sidecar concurrently would wipe each other's state mid-flight, while spawning N full sidecar clusters (N Postgres + N Kafka/Zookeeper) risks exhausting RAM and Docker's ~30-subnet default bridge pool on Docker Desktop WSL2.
>    - **Recommendation:** Non-sidecar checks run fully in parallel up to `max_workers`, while checks declaring `sidecar.enabled` or `service_sidecars` share `resource_group="sidecar"` so at most one sidecar check executes at a time (still running concurrently alongside all unit/lint/security/non-sidecar checks!).
> 3. **`fail_fast` uses a dedicated `stop_event` (distinct from user `cancel`):**
>    - When a check fails with `--fail-fast`, `stop_event` is set so unstarted queued checks are marked `Skipped` (`"Skipped due to fail_fast"`), and in-flight sibling checks are signalled cleanly via a separate `abort_reason="fail_fast"` path so the overall run ends as **`failed`**, never mislabeled **`cancelled`**.
> 4. **`max_workers` is an execution knob (outside `ApprovalBinding` hash):**
>    - Like `--timeout` and `--fail-fast`, changing `max_workers` does not alter check commands, selectors, scope, network policy, or risk ceiling, so `--max-workers N` on `run`/`rerun`/`test` does not invalidate an approved plan hash. Hard ceiling: `1..16` (default `1`).

> [!WARNING]
> **Docker Desktop Subnet Pool Note:** Docker Desktop's default bridge address pool has ~30 subnets. Non-API/non-Playwright checks already use `network_mode="none"` (0 bridge networks), whereas each concurrent Playwright check creates 2 bridge networks (`asta-pw-{attempt_id}` + `asta-pw-egress-{attempt_id}`). With `max_workers <= 4` on typical projects this stays well under the limit; stress tests and docs will explicitly note lowering `--max-workers` if running >8 concurrent Playwright shards.

---

## Confirmed Decisions

1. **`max_workers` ceiling:** `1..16` (default `1`).
2. **In-flight checks on `--fail-fast`:** Abort running sibling containers promptly via a dedicated `fail_fast_event` (distinct from user `cancel_event`), marking aborted siblings `Skipped` (`"Aborted due to fail_fast"`) while ending the overall run as **`failed`** (never `cancelled`).
3. **Approval binding:** Keep `max_workers` outside `ApprovalBinding.content_hash` (same as `--timeout` and `--fail-fast`) so scaling concurrency does not invalidate an approved plan.

---

## Architecture & Concurrency Flow

```mermaid
flowchart TD
    CLI["CLI / MCP: asta run|rerun|test --max-workers N (default: asta.toml -> 1)"] --> Coord["Coordinator Thread: acquire active_worker slot"]
    Coord --> Prep["Phase 1 (sequential): _prepare_environments() -> .asta/env_cache/ (:ro in Phase 2)"]
    Prep --> Sidecars["Phase 1.5 (sequential): start infra sidecars FIRST, then app sidecar (shared network)"]
    Sidecars --> Pool["Phase 2: ThreadPoolExecutor(max_workers=effective_N)"]
    Pool --> Queue["Scheduler deque of (idx, plan_check, check_id, resource_group)"]
    Queue -->|"acquire_check_lease(run_id, check_id, worker_id, resource_group)"| Lease{"SQLite WAL + BEGIN IMMEDIATE\n(worker_leases)"}
    Lease -->|"group busy"| Requeue["Defer behind running exclusive check"]
    Lease -->|"leased"| Worker["Worker thread: unique sandbox_id (12 hex), scratch-{sandbox_id}, network=none or asta-pw-{attempt_id}"]
    Worker --> Cleanup["Per-attempt finally: cleanup_injections + wipe auth + reset_sidecar (only if group=='sidecar') + proxy teardown + sandbox.cleanup() + release_check_lease()"]
    Cleanup --> Slot["Store result at results[idx] under results_lock"]
    Pool -->|"All futures drained / cancel / fail_fast"| Teardown["Phase 3: teardown app sidecar + infra sidecars + verify zero leaked resources"]
    Teardown --> Finalize["Assemble check_evaluations/check_details in original plan order [0..k-1] -> _finalize_execution_summary()"]
```

### Root-Cause Bug Traps Caught During Research (Prevented Up Front)

| # | Location | Latent Bug Under Concurrency | Planned Fix |
|---|---|---|---|
| 1 | `state_machine.py`, `persistence.py`, `audit.py`, `credentials.py` | Missing `PRAGMA journal_mode=WAL` and `busy_timeout=30000` on connections/reads → `database is locked` under N threads. | Add shared `asta/sqlite_utils.py` helper (`open_sqlite`, WAL, `busy_timeout=30000`, `synchronous=NORMAL`, `check_same_thread=False` where needed) and route all DB opens through it. |
| 2 | `persistence.py:663-673` | Simultaneous `store_artifact()` calls on the same SHA-256 hash can hit Windows `WinError 5`/`32` on `os.replace` / `read_bytes`. | Guard `by_hash` write/verify with a module-level `threading.Lock` + small bounded retry on transient `PermissionError`. |
| 3 | `runner.py:1184, 2079` | Concurrent checks sharing Postgres/Redis/MySQL/Kafka call `reset_sidecar()` mid-flight and wipe sibling checks' DB state. | Enforce `resource_group="sidecar"` exclusivity inside `worker_leases` (atomic SQLite check in `BEGIN IMMEDIATE`). |
| 4 | `runner.py:440 vs 949` | When BOTH `service_sidecars` and app `sidecar` are enabled, `_start_sidecar` tries to create `asta-sidecar-{run_id}` a second time and crashes. | Pass `existing_network_name` into `_start_sidecar` so both share the existing run-scoped `asta-sidecar-{run_id}` network cleanly. |
| 5 | `sandbox.py:118` | `self._sandbox_id = str(uuid.uuid4())[:8]` has only 32 bits of entropy for `scratch-{id}` and `asta-net-{id}`. | Widen to `uuid.uuid4().hex[:12]` (48 bits). |
| 6 | `runner.py:293-303` | `WorkerRunner.__init__` blindly unlinks all `storageState.json` / `auth_headers.json` under `worker_scratch/`, risking deletion of an active run's auth files. | Skip sweeping `worker_scratch/` whenever `has_any_active_run()` is true (still sweep orphaned files when idle). |
| 7 | `runner.py:1001` | `check_id` hashes `f"{run_id}:{c.capability_id}"`, colliding in `check_state_machine` if two checks share a `capability_id`. | Hash `f"{run_id}:{c.key}"` (unique per plan check; fallback to `idx` if needed). |
| 8 | `runner.py:1165, 1323` | Reusing `cancel_check` for `fail_fast` would mislabel a `fail_fast` run as `cancelled`. | Keep separate `cancel_event` (user cancel) and `fail_fast_event` (`--fail-fast` stop); pass combined abort probe to sandbox while recording `fail_fast` skips separately from `cancelled`. |
| 9 | `runner.py:1042-1305` | Parallel completion order would scramble `check_evaluations`, `check_details`, and `report.json` / Markdown tables. | Store outputs in pre-allocated `results: list[... | None]` indexed by original plan index `idx` and assemble in `[0..n-1]` order after joining all futures. |
| 10 | `runner.py:311-317, 947-997` | Sidecar fields (`_sidecar_network`, `_sidecar_container`, `_service_sidecar_manager`, etc.) live on `self` (racy if `execute_run` / `_resume_paused_run` are reused). | Move per-run sidecar & cancellation handles into a local `_RunExecutionContext` dataclass passed explicitly into worker helpers. |
| 11 | `cancel.py:354` | In `--json` mode with a live `worker_pid`, `cancel.py` skips `_wait_for_worker_cleanup`'s guard and calls `DockerSandbox.cleanup_by_run_id()` directly, racing the worker's own cleanup. | Remove the rogue `else: cleanup_info = DockerSandbox.cleanup_by_run_id(...)` branch; always respect `worker_pid` cleanup result consistently for both text and JSON output. |
| 12 | `project_lifecycle.py:350`, `schema.py:45` | `schema.py` locks `"max_workers": {"const": 1}` while `project_lifecycle.py` checks only `max_workers <= 0` (no upper bound). | Align both to integer `1..16` (and validate `ProjectConfig.max_workers` in `models.py`). |

---

## Proposed Changes

Ordered strictly dependency-first across 4 verifiable waves.

---

### Wave 1 — SQLite Concurrency Foundation & `worker_leases` Schema (`ASTA-401`)

#### [NEW] [sqlite_utils.py](file:///D:/Alabhya/ASTA/asta/sqlite_utils.py)
Create a small stdlib-only SQLite connection helper (no circular imports):
```python
"""Thread-safe SQLite connection helpers with WAL mode and busy timeouts."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

DEFAULT_BUSY_TIMEOUT_MS = 30_000
DEFAULT_CONNECT_TIMEOUT_S = 30.0
_WAL_INITIALIZED_PATHS: set[str] = set()


def configure_sqlite_connection(conn: sqlite3.Connection, db_path: Path) -> sqlite3.Connection:
    """Apply busy_timeout, WAL journal mode (once per DB path), and NORMAL sync."""
    conn.execute(f"PRAGMA busy_timeout = {DEFAULT_BUSY_TIMEOUT_MS}")
    key = str(Path(db_path).resolve())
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
```

#### [MODIFY] [state_machine.py](file:///D:/Alabhya/ASTA/asta/state_machine.py)
- Route `_init_tables`, `_db_transaction`, and every read query (`get_run_state`, `get_audit_events`, `get_checks_for_run`, `get_attempts_for_check`, `get_latest_run`, `get_check_state`, `get_attempt_state`, `resume_run`, `get_run_snapshot_history`) through `connect_sqlite` / `sqlite_transaction`.
- Add `worker_leases` table and indexes in `_init_tables()` (keeping `active_worker` untouched for backward compatibility):
  ```sql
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
  );
  CREATE INDEX IF NOT EXISTS idx_worker_leases_run ON worker_leases(run_id);
  CREATE INDEX IF NOT EXISTS idx_worker_leases_group ON worker_leases(run_id, resource_group);
  ```
- Add optional `worker_id` column migration (`PRAGMA table_info(check_state_machine)`) on `check_state_machine` (additive, non-breaking).
- Add atomic lease methods on `StateMachineEngine`:
  - `acquire_check_lease(run_id: str, check_id: str, worker_id: str, *, max_workers: int, resource_group: str | None = None, lease_ttl_seconds: int = 120) -> tuple[bool, str, str | None]`:
    Inside `BEGIN IMMEDIATE`:
    1. Reclaim expired leases (`lease_expires_at < now`) or dead-PID leases (`not _worker_process_is_alive(pid)`) for `run_id`.
    2. Refuse if `run_id` is in `CANCELLED` / terminal state.
    3. Refuse if `(run_id, check_id)` is already leased (`"Check already leased"`).
    4. Refuse if `resource_group is not None` and another active lease in `run_id` holds the same `resource_group` (`"Resource group busy"`).
    5. Refuse if active lease count for `run_id` `>= max_workers` (`"Worker pool at capacity"`).
    6. Insert lease row with `lease_id = f"lease_{uuid.uuid4().hex[:12]}"`, stamp `check_state_machine.worker_id = worker_id`, and return `(True, "Lease acquired", lease_id)`.
  - `heartbeat_check_lease(lease_id: str, *, lease_ttl_seconds: int = 120) -> bool`
  - `release_check_lease(lease_id: str, *, check_id: str | None = None) -> bool`
  - `list_active_leases(run_id: str | None = None) -> list[dict]`
  - `has_any_active_run() -> bool` (checks `active_worker` rows with live PIDs OR `run_state_machine` in `initializing`/`running`).
- Update `recover_interrupted_workers()`:
  - Delete orphaned/dead-PID rows from `worker_leases` alongside `active_worker` when pausing an interrupted run.
- Update `cancel_run()`:
  - Delete `worker_leases` rows for `run_id` alongside `active_worker`.
- Update `RunStateMachine.complete_run()` and `mark_partial()`:
  - Delete any lingering `worker_leases` rows for `run_id` in the same transaction.
- **Keep `transition_run(..., INITIALIZING)` and `acquire_worker_slot()` semantics unchanged** so `tests/test_state_machine.py:45` and `137` continue passing verbatim.

#### [MODIFY] [persistence.py](file:///D:/Alabhya/ASTA/asta/persistence.py)
- Update `_sqlite_connection()` (line 29) and `delete_project_data()` (line 1392) to use `connect_sqlite` (WAL + `busy_timeout=30000`).
- Add a module-level `_ARTIFACT_STORE_LOCK = threading.Lock()` around the `hash_path` check / temp write / `os.replace` / integrity verify block in `ArtifactManager.store_artifact()` (lines 654–674), with up to 3 brief retries (`0.02s * attempt`) on transient Windows `PermissionError`.
- In `has_active_run_for_project()`, also check `worker_leases` if the table exists (no migration crash on old DBs).

#### [MODIFY] [audit.py](file:///D:/Alabhya/ASTA/asta/audit.py) & [credentials.py](file:///D:/Alabhya/ASTA/asta/credentials.py)
- Route all `sqlite3.connect(self.db_path)` calls through `connect_sqlite(self.db_path)` so concurrent check threads writing audit events or credential injection rows never fail with `database is locked`.
- Guard `CredentialInjectionManager` per-`(run_id, check_id)` cleanup strictly so Thread A's `cleanup_injections(run_id=run_id, check_id=check_a)` cannot affect Thread B's `check_b` (already scoped by `check_id`; double-check under test).

---

### Wave 2 — Config Schema, Models & Concurrent Sandbox/Sidecar Isolation (`ASTA-402`)

#### [MODIFY] [schema.py](file:///D:/Alabhya/ASTA/asta/schema.py)
- Line 45: change `"max_workers": {"const": 1}` to:
  ```python
  "max_workers": {"type": "integer", "minimum": 1, "maximum": 16},
  ```
- Export `MAX_WORKERS_LIMIT = 16` constant so `models.py`, `project_lifecycle.py`, `run.py`, `rerun.py`, `test.py`, and `mcp_server.py` share one single source of truth.

#### [MODIFY] [models.py](file:///D:/Alabhya/ASTA/asta/models.py)
- Clamp/validate `ProjectConfig.max_workers` in `from_dict` / `__post_init__` to integer `1..MAX_WORKERS_LIMIT` (raising `ValueError` on `<= 0` or `> MAX_WORKERS_LIMIT` or non-int/bool).

#### [MODIFY] [sandbox.py](file:///D:/Alabhya/ASTA/asta/worker/sandbox.py)
- Line 118: change `self._sandbox_id = str(uuid.uuid4())[:8]` to `self._sandbox_id = uuid.uuid4().hex[:12]` (48-bit entropy for concurrent `scratch-{sandbox_id}` and `asta-net-{sandbox_id}`).

#### [MODIFY] [docker_sandbox.py](file:///D:/Alabhya/ASTA/asta/worker/docker_sandbox.py)
- Keep `DockerSandbox._setup_network()` returning `"none"` when `not policy.enabled` (zero bridge subnets consumed by unit/security checks).
- Add defensive retry in `_prepare_mounts()` if `scratch-{self.sandbox_id}` unexpectedly collides (`exist_ok=False` check with regenerated suffix).
- In `cleanup()` and `cleanup_by_run_id()`, guard against `NotFound` races when concurrent teardown removes networks/containers.
- Add `cleanup_by_run_id()` support for removing `asta-pw-*` / `asta-pw-egress-*` / `asta-sidecar-*` networks labeled `asta.run_id={run_id}` (already filtered by `label=asta.run_id={run_id}`!). Verify `proxy_container`, `internal_net`, and `egress_net` in `_start_playwright_egress_proxy()` all carry `asta.run_id={run_id}`.

#### [MODIFY] [sidecars.py](file:///D:/Alabhya/ASTA/asta/worker/sidecars.py)
- Protect `SidecarManager._containers`, `_sidecar_specs`, `_sidecar_envs` access with `self._lock = threading.RLock()` (defensive for concurrent status reads / teardown).
- Ensure `start_sidecar()` uses ephemeral host port bindings (`{f"{spec.port}/tcp": None}` — already set!) and container-DNS aliases strictly scoped inside `self._network_name` (already isolated per `run_id`).
- Add `attach_existing_network(network_name: str)` method so `runner.py` doesn't reach into private `svc_mgr._network` attribute directly.

---

### Wave 3 — Parallel Scheduler, Context Isolation & Cancel/Fail-Fast Hardening (`ASTA-401` + `ASTA-402`)

#### [MODIFY] [runner.py](file:///D:/Alabhya/ASTA/asta/worker/runner.py)
1. **Per-run context dataclass `_RunExecutionContext`:**
   Hold `run_id`, `worker_id`, `source_path`, `max_workers`, `sidecar_config`, `sidecar_container`, `sidecar_network`, `sidecar_health_url`, `sidecar_port`, `sidecar_started`, `service_sidecar_manager`, `service_connection_env`, `cancel_event: threading.Event`, `fail_fast_event: threading.Event`, `run_canaries_lock: threading.Lock`, `run_canaries: list[str]`, `progress_lock: threading.Lock`, and `results_lock: threading.Lock` locally inside each run instead of mutating `self._sidecar_*` / `self._service_sidecar_manager`.
   - Keep read-only compatibility attributes initialized in `__init__` (`None`/`False`/`8000`), and fix `_start_sidecar` to accept `existing_network_name: str | None = None` so infra sidecars + app sidecar share `asta-sidecar-{run_id}` without crashing!
2. **Guard `worker_scratch/` stale-file sweep in `WorkerRunner.__init__`:**
   ```python
   if not self.state_machine.engine.has_any_active_run():
       ... # sweep orphaned storageState.json / auth_headers.json
   ```
   Prevents a second CLI invocation (`asta status` / `asta cancel` / second `WorkerRunner`) from deleting an active run's ephemeral Playwright auth files.
3. **Unique `check_id` derivation:**
   Change `f"chk_{hashlib.sha256(f'{run_id}:{c.capability_id}'.encode()).hexdigest()[:12]}"` → `f"chk_{hashlib.sha256(f'{run_id}:{c.key}'.encode()).hexdigest()[:12]}"`.
4. **Shared helper `WorkerRunner._execute_checks_pool(...)` (used by BOTH `execute_run()` AND `_resume_paused_run()`!):**
   - Signature takes `ctx: _RunExecutionContext`, `work_items: list[tuple[int, PlanCheck, str]]`, `prepared_caches`, `image_prov`, `explicit_timeout_assertion`, `timeout_override`, `keep_artifacts_on_fail`, `fail_fast`, `progress_cb`, `max_workers: int`.
   - Classify each `plan_check`:
     ```python
     def _resource_group_for_check(plan_check: PlanCheck) -> str | None:
         spec = plan_check.execution_spec or {}
         if (spec.get("sidecar") or {}).get("enabled") or spec.get("service_sidecars"):
             return "sidecar"
         return None
     ```
   - Effective pool width: `pool_size = max(1, min(MAX_WORKERS_LIMIT, int(max_workers), max(1, len(work_items))))`.
   - Fast path when `pool_size == 1`: executes sequentially with exact existing behavior while still acquiring/releasing `worker_leases` rows so single-worker runs test the exact same lease contract!
   - Parallel path (`pool_size > 1`):
     - Use a `ThreadPoolExecutor(max_workers=pool_size, thread_name_prefix=f"asta-{ctx.run_id}")` coordinated by a scheduling loop on the main run thread:
       - Maintain `pending: deque[tuple[int, PlanCheck, str, str | None]]` and `in_flight: dict[Future, tuple[int, PlanCheck, str, str, str | None]]` (tracks `lease_id` and `resource_group`).
       - Before dispatching each item, check `cancel_requested` (SQLite poll cached with tiny `0.1s` throttle or `ctx.cancel_event.is_set()`) and `ctx.fail_fast_event.is_set()`.
       - Call `state_machine.engine.acquire_check_lease(run_id, check_id, worker_id=f"{ctx.worker_id}-t{idx}", max_workers=pool_size, resource_group=group)`.
       - If `resource_group` is currently busy, keep the item deferred in `deferred` and check the next independent item so non-sidecar checks saturate all remaining slots immediately!
       - Inside each worker thread:
         - Start a lightweight daemon heartbeat loop (or renew lease on attempt start + every 30s, stopped via a per-check `threading.Event` in `finally:`).
         - Pass `cancel_check=lambda: _is_cancel_requested() or ctx.fail_fast_event.is_set()` into `_execute_single_attempt`.
         - Wrap `progress_cb` with `ctx.progress_lock` so terminal lines never interleave mid-line.
         - Append credentials/auth canaries to `ctx.run_canaries` under `ctx.run_canaries_lock`.
         - On `fail_fast` failure (`chk_eval.status in (FAILED, ERROR)`), set `ctx.fail_fast_event.set()`.
         - Distinguish `abort_due_to_cancel` (`_is_cancel_requested()`) vs `abort_due_to_fail_fast` (`ctx.fail_fast_event.is_set() and not _is_cancel_requested()`): mark fail-fast aborted checks `CheckState.SKIPPED` / `"Skipped due to fail_fast"` so run status resolves to **`failed`**, NOT **`cancelled`**.
         - Always in worker `finally:`: wipe creds/auth, call `reset_sidecar()` only when `group == "sidecar"`, release `lease_id` via `release_check_lease(lease_id, check_id=check_id)`.
       - Use `concurrent.futures.wait(in_flight.keys(), timeout=0.1, return_when=FIRST_COMPLETED)` to drain completions promptly, push deferred items back once their `resource_group` clears, and handle `KeyboardInterrupt` / unexpected errors by setting `ctx.cancel_event`, draining all `in_flight` futures cleanly before Phase 3 sidecar teardown!
   - After all futures complete, assemble `check_evaluations`, `check_details`, and `cleanup_reports` in **strict original index order `[0..len-1]`** so `report.json`, Markdown, JUnit XML, and `asta diff` remain 100% deterministic!
5. **Update `execute_run(...)` and `rerun_project(...)` signatures:**
   - Add `max_workers: int | None = None`.
   - Resolve `effective_max_workers = max_workers if max_workers is not None else project.config.max_workers`, validated against `1..MAX_WORKERS_LIMIT` (raise `PreflightError(..., exit_code=2)` if out of bounds).
   - Forward `max_workers` from `rerun_project()` to `execute_run()`.
   - Record `"max_workers": effective_max_workers` in `run_state_machine` metadata / run summary JSON (optional additive field; verify `REPORT_JSON_SCHEMA` permits or keep it on `RunExecutionSummary` only if schema requires `additionalProperties: false`).

#### [MODIFY] [cancel.py](file:///D:/Alabhya/ASTA/asta/commands/cancel.py)
- Route the `SELECT pid FROM active_worker` queries (lines 174 and 319) through `connect_sqlite(db_path)`.
- Fix line 354's rogue `else: cleanup_info = DockerSandbox.cleanup_by_run_id(active_run_id)` branch: do NOT race the active worker's own teardown when `worker_pid is not None` in `--json` mode! Always trust `_wait_for_worker_cleanup` when `worker_pid is not None`, and call `DockerSandbox.cleanup_by_run_id(active_run_id)` only when `worker_pid is None` (dead/unregistered worker).

---

### Wave 4 — CLI, Interactive Shell, MCP & `v2.0.0` Docs Sync

#### [MODIFY] [run.py](file:///D:/Alabhya/ASTA/asta/commands/run.py), [rerun.py](file:///D:/Alabhya/ASTA/asta/commands/rerun.py), [test.py](file:///D:/Alabhya/ASTA/asta/commands/test.py)
- Add `@click.option("--max-workers", type=click.IntRange(1, MAX_WORKERS_LIMIT), default=None, help="Maximum concurrent check workers (1..16; defaults to asta.toml max_workers or 1).")`.
- Pass `max_workers` into `runner.execute_run(...)` / `runner.rerun_project(...)` when provided.

#### [MODIFY] [project_lifecycle.py](file:///D:/Alabhya/ASTA/asta/commands/project_lifecycle.py)
- Line 350: replace `if max_workers <= 0:` with `if max_workers < 1 or max_workers > MAX_WORKERS_LIMIT:` and clear error message `"--max-workers must be between 1 and 16."`.

#### [MODIFY] [shell.py](file:///D:/Alabhya/ASTA/asta/ui/shell.py) & [mcp_server.py](file:///D:/Alabhya/ASTA/asta/mcp_server.py)
- `shell.py`: add `"--max-workers"` to `_VALUE_OPTIONS["run"]`, `_VALUE_OPTIONS["rerun"]`, and `_VALUE_OPTIONS["test"]`.
- `mcp_server.py`: add `max_workers: int | None = None` to `AstaMCPService.run()`, `asta_run()`, `asta_rerun()`, and `asta_test()` (clamping/validating `1..MAX_WORKERS_LIMIT` with structured `invalid_usage` error when out of range).

#### [MODIFY] Version & Docs Sync (Final Wave Only)
- Bump `1.8.0` → `2.0.0` in `pyproject.toml`, `asta/__init__.py`, `README.md`, `CLAUDE.md`, `AGENTS.md`, `docs/reference/README.md`, `docs/reference/CLI_USER_GUIDE.md`, `docs/reference/ASTA_ALL_COMMANDS_REFERENCE.txt`.
- Refresh the recorded Docker E2E baseline line to include `3dccc11` (`57 passed, 1 skipped`, `0` leaked `asta-` networks) + new M4a results.
- Archive the executed plan into `docs/plans/executed-plans/m4a-v2.0.0-plan.md` and update `docs/plans/current_plan.md`.

---

## Verification Plan

### Automated Tests

#### 1. New Unit & Concurrency Stress Suite (`tests/test_m4a_parallel_worker_pool.py` — no Docker required via barrier-synchronized fake `DockerSandbox`!)
- **Schema & config bounds:** `asta.toml` accepts `max_workers = 1`, `4`, `16`; rejects `0`, `-1`, `17`, `"4"`, `true`; `asta project update --max-workers 17` exits `2`; `max_workers` override does not invalidate `ApprovalBinding`.
- **SQLite WAL & concurrent lease engine (`ASTA-401`):**
  - Spawn 12 threads racing `acquire_check_lease()` against 8 checks with `max_workers=4`: verify active leases never exceed `4`, no `check_id` is double-leased, zero `OperationalError: database is locked`, and all leases release cleanly.
  - Exclusive `resource_group="sidecar"`: verify two `"sidecar"` checks never hold simultaneous leases while non-sidecar checks run concurrently in remaining slots.
  - Dead-PID & expired-lease reclamation: insert a lease with `pid=-999999` or past `lease_expires_at`, verify next `acquire_check_lease` / `recover_interrupted_workers()` reclaims it cleanly.
  - Backward compatibility: two separate runs still collide on `active_worker` (`"occupied"`).
- **Parallel scheduler determinism & safety (`ASTA-401` + `ASTA-402`):**
  - Using a `threading.Barrier(3)` inside a stubbed `_execute_single_attempt` on 3 independent checks (`max_workers=3`), prove true concurrent execution (would deadlock if sequential!) and verify `check_evaluations` / `check_details` / `report.json` preserve exact original plan order `[0, 1, 2]` regardless of completion order.
  - Sidecar reset serialization: prove 2 checks with `service_sidecars=["postgres"]` never overlap `reset_sidecar` or execution (atomic counter asserts max concurrency `== 1` for sidecar group, `>= 2` overall with a parallel unit check).
  - Concurrent `ArtifactManager.store_artifact()` stress (16 threads writing identical & unique content hashes simultaneously): zero `PermissionError` / integrity mismatch.
  - `fail_fast=True` under `max_workers=3`: failing check triggers `fail_fast_event`, unstarted check is marked `Skipped`, overall run status is **`failed`** (NOT **`cancelled`**), and all leases are released.
  - Concurrent cancel stress: cancelling mid-run releases all `worker_leases` and `active_worker`, preserves already-completed check results, marks unstarted checks `Skipped`, and produces valid `cleanup` report.
  - `WorkerRunner.__init__` does NOT sweep `worker_scratch/` when another live run holds `active_worker`.
  - `_start_sidecar` with `existing_network_name` reuses `asta-sidecar-{run_id}` without creating a duplicate network.
  - CLI (`run`/`rerun`/`test --max-workers`), `shell.py` `_VALUE_OPTIONS`, and MCP (`asta_run`/`asta_rerun`/`asta_test`) parity, plus `cancel.py --json` not double-calling `cleanup_by_run_id` when `worker_pid` is active.

#### 2. Live Docker Concurrency & Cleanup E2E Suite (`tests/test_m4a_docker_e2e.py`, skipped cleanly when Docker/images missing)
- Run a mixed multi-language project (e.g., temporary copy of `polycalc/` — **never mutating repo `polycalc/`!** — or a generated Python + Node/Go fixture) with `--max-workers 3` inside real `asta-worker:1.0` / `:1.1` containers:
  - Assert overlapping container execution timestamps (true parallelism verified!).
  - Assert zero scratch-dir/network/port collisions, unchanged source SHA-256 hash, deterministic `report.json` ordering, and `0` leftover `asta-` containers or networks.
- Live Docker concurrent cancellation test: start 3 slow sleep-guarded checks with `--max-workers 3`, cancel from a second thread/subprocess, assert `run_status == "cancelled"`, `0` leftover `worker_leases`, and `0` leftover `asta-` containers or networks.

#### 3. Exact Commands (repo root, PowerShell)
```powershell
# Targeted M4a + backward-compatibility regression slice
$b = Join-Path $env:TEMP ("asta-m4a-" + [guid]::NewGuid().ToString("N"))
.\.venv\Scripts\python.exe -m pytest tests/test_m4a_parallel_worker_pool.py tests/test_state_machine.py tests/test_config.py tests/test_cli.py tests/test_m2c_mcp_server.py tests/test_interactive_ui.py tests/test_reporting_m1c.py -rs -q -o addopts= -p no:cacheprovider --basetemp $b

# Full host test suite + lint + lock check
$b = Join-Path $env:TEMP ("asta-m4a-full-" + [guid]::NewGuid().ToString("N"))
.\.venv\Scripts\python.exe -m pytest -rs -q -o addopts= -p no:cacheprovider --basetemp $b
uv run --no-sync ruff check asta/ tests/
uv lock --check --offline

# Live Docker E2E (with Docker Desktop running + all 7 asta-worker* images)
$b = Join-Path $env:TEMP ("asta-m4a-docker-" + [guid]::NewGuid().ToString("N"))
.\.venv\Scripts\python.exe -m pytest tests/test_m4a_docker_e2e.py tests/test_execution_e2e.py tests/test_gate_c_docker.py tests/test_m1_bug_garden_e2e.py tests/test_m2a_docker_e2e.py tests/test_m2b_docker_e2e.py tests/test_m2d_draft_approval_and_execution.py tests/test_m3a_docker_e2e.py tests/test_m3b_explore_and_followup.py tests/test_m3d_source_fix.py tests/test_sandbox.py -rs -q -o addopts= -p no:cacheprovider --tb=short --basetemp $b
docker network ls --format '{{.Name}}' | Select-String '^asta-'
```

### Manual Verification
1. Copy `polycalc/` to a temp directory (never edit repo `polycalc/`) and set `max_workers = 3` in the temp copy's `asta.toml` (or pass `--max-workers 3` to `asta run`).
2. Run `asta run <temp-polycalc> --types unit --max-workers 3`, confirm Python + Vitest + Go checks run concurrently in terminal progress and complete cleanly with `docker ps -a` / `docker network ls` showing zero leftover `asta-` resources.
3. Repeat with `asta test <temp-fixture> --max-workers 3 --fail-fast` to confirm unstarted checks skip cleanly and the run ends as `failed` (not `cancelled`).
4. Confirm `git status -s polycalc/ apps/` stays empty.
