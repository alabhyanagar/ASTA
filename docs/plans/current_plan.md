# Current Plan — ASTA (`v2.0.0`, M4b Next)

**Baseline:** M1–M3d + M4a (`v2.0.0`, `ASTA-401` & `ASTA-402`) implemented and verified on top of `3dccc11` (`v1.8.0`).  
**Last Executed Plan:** [executed-plans/last-implemented-plan.md](executed-plans/last-implemented-plan.md) ([m4a-v2.0.0-plan.md](executed-plans/m4a-v2.0.0-plan.md)).  
**Verification (`v2.0.0` M4a):** Full host + live Docker run recorded `591 passed, 6 skipped, 1 failed` (caught `check_id` collision between `schemathesis_api` and `httpx_api_assert`), fixed in `asta/worker/runner.py`, and re-verified `16 passed in 258.66s (0:04:18)` across `test_m1_bug_garden_e2e.py`, `test_m4a_parallel_worker_pool.py`, `test_m4a_docker_e2e.py`, and `test_execution_e2e.py`; `ruff` clean; `uv lock --check --offline` clean; `0` leaked `asta-` networks; `polycalc/` and `apps/` untouched.

## Completed in M4a (`v2.0.0`)

- SQLite WAL + `busy_timeout=30000` (`asta/sqlite_utils.py`) across `state_machine.py`, `persistence.py`, `audit.py`, `credentials.py`, `commands/cancel.py`.
- Durable `worker_leases` table (`UNIQUE(run_id, check_id)`, `resource_group="sidecar"` mutual exclusion, TTL/PID reclamation) keeping `active_worker` backward-compatible as the run-coordinator lock.
- Parallel check pool (`ThreadPoolExecutor`, `max_workers` `1..16`, outside `ApprovalBinding.content_hash`, separate `cancel_event`/`fail_fast_event`, deterministic original plan-index ordering).
- Isolated concurrent scratch dirs (`sandbox_id` 12 hex), Windows `ArtifactManager.store_artifact` lock/retry, shared `asta-sidecar-{run_id}` reuse, active-run `worker_scratch/` sweep guard, `cancel.py` `--json` race fix, CLI/shell/MCP `--max-workers` parity, and live Docker E2E (`tests/test_m4a_docker_e2e.py`).

## Next Milestone — M4b (`v2.1.0`): FastAPI REST API & React/Vite Web UI

- **`ASTA-403` (P1):** FastAPI `/api/v1/*` REST API (`apps/api/app.py`) with local HS256 JWT auth over ASTA's shared core services.
- **`ASTA-404` (P1):** React/TypeScript/Vite Web UI (`apps/web/`) with intake, plan review/approval, live SSE/WebSocket progress, cancel/rerun, diffs, bug cards, and embedded Playwright trace/video playback.
- Deferred refactor-only PR (non-blocking): split oversized modules (`runner.py`, `reporting.py`, `mcp_server.py`, `evaluator.py`, `explorer.py`) and lazy-load commands in `asta/commands/__init__.py`.
