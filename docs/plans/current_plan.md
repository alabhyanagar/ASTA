# Current Plan — ASTA (`v1.8.0` M3a–M3d Complete · Next: M4 Planning)

**Current Baseline:** `v1.8.0` (Milestones **M1 + M2a–M2d + M3a–M3d** implemented)  
**Last Executed Plan:** [executed-plans/last-implemented-plan.md](executed-plans/last-implemented-plan.md) · Archived copy: [executed-plans/m3d-v1.8.0-plan.md](executed-plans/m3d-v1.8.0-plan.md)  
**Latest Suite Verification (`v1.8.0` `.venv`, sandboxed host run):** `540 passed, 28 skipped` (`22` Docker-daemon skips with Docker unreachable in sandbox + `6` Windows-host/symlink-privilege skips, `0` failed)

---

## Completed in `v1.8.0` (M3d Slices 1–3)

- **Slice 1 (`ASTA-307`, `ASTA-308`):** `SourceFixEngine` (`asta/ai/fixer.py`), `SourceFixPayload` / `build_source_fix_prompts()` (`asta/ai/prompts.py`), and `WorkerRunner.execute_source_fix_regression()` (`asta/worker/runner.py`) with hard opt-in default, `app_bug`-only targeting, isolated `.asta/fixes/<fix_id>/repo_copy` branch copy, SHA-256 primary tree verification, Docker regression gate, and export blocking on failure/unavailability.
- **Slice 2:** `asta fix` (`asta/commands/fix.py`), `/fix` shell parity (`asta/ui/shell.py`), and `asta_fix` MCP tool (`asta/mcp_server.py`).
- **Slice 3:** [tests/test_m3d_source_fix.py](../../tests/test_m3d_source_fix.py), `v1.8.0` metadata/`uv.lock`/docs bump.

## Next Milestone (`M4a`, `v2.0.0` — Unscheduled / Planning Pending)

- **M4a (`ASTA-401`–`ASTA-402` — Parallel single-host worker pool):** Replace single global `active_worker` lock with per-check worker leases (`--max-workers N`), isolated concurrent scratch dirs/networks/dynamic ports, and leak-free cancellation cleanup.
- **M4b (`v2.1.0`, `ASTA-403`–`ASTA-404`):** FastAPI REST API (`apps/api/`) with local HS256 JWT auth + React/TypeScript/Vite Web UI (`apps/web/`) with trace/video viewer.
- **M4c (`v2.2.0`, `ASTA-405`–`ASTA-406`):** PR comments/status gates & Jira/GitHub/Linear deduplicated ticket sync (`asta publish`). See [`ASTA_M2_M6_IMPLEMENTATION_BACKLOG.md`](../planning/milestones/ASTA_M2_M6_IMPLEMENTATION_BACKLOG.md#L131-L162).
