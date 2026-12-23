# Current Plan — ASTA (`v2.1.0`, M4c Next)

**Baseline:** M1–M3d + M4a (`v2.0.0`) + M4b (`v2.1.0`, `ASTA-403` & `ASTA-404`) implemented and verified on host.  
**Last Executed Plan:** [executed-plans/last-implemented-plan.md](executed-plans/last-implemented-plan.md) ([m4b-v2.1.0-plan.md](executed-plans/m4b-v2.1.0-plan.md)).  
**Verification (`v2.1.0` M4b):** `apps/web` `npm run build` passed (`828ms`), `npm test` `4 passed (4)` test files (`4 passed (4)` tests); M4b backend tests `20 passed, 1 skipped in 16.63s`; full non-Docker regression suite `583 passed, 10 skipped, 2 warnings in 283.71s (0:04:43)`; live Docker E2E (7 suites) `21 passed in 733.01s (0:12:13)` with `0` leftover `asta-` networks; `ruff check asta/ tests/ apps/api/app.py` `All checks passed!`; `uv lock --check --offline` `Resolved 81 packages in 2ms`; `polycalc/` untouched. **Unverified:** `tests/test_m4b_web_e2e.py` (skipped — `playwright` Python package absent from `.venv`).

## Completed in M4b (`v2.1.0`)

- Optional `[api]` extra (`fastapi 0.168.4`, `uvicorn`, `PyJWT`, `sse-starlette`) mirrored in `pyproject.toml`, `requirements.txt`, and `uv.lock`.
- Pure-stdlib safe, redacted Playwright `trace.zip` parser (`asta/trace_viewer.py`) shared by offline `report.html` and the Web UI.
- Runtime `state_machine`-joined artifact ACL helpers in `asta/persistence.py` (no host `file_path` leakage) + optional validated `run_id` injection on `WorkerRunner.execute_run`.
- FastAPI `/api/v1/*` backend (`asta/api/`, thin `apps/api/app.py` launcher) with HS256 JWT auth (24h access / 7d revocable refresh / 60s single-artifact `media_ticket`), `IF-API-002` strict validation error envelope, single-host `ApiRunManager` with 500ms WAL SSE diff stream, cross-project ACLs (`FR-REP-009`), HTTP `Range` (`206`) streaming, and dual launch workflows (`asta serve` + `uvicorn apps.api.app:app --reload`).
- Offline `report.html` Playwright media/trace timeline viewer (`asta/reporting.py`, preserving `REPORT_JSON_SCHEMA`).
- React 18 + TypeScript + Vite WCAG 2.2 AA Web UI (`apps/web/`).

## Next Milestone — M4c (`v2.2.0`): PR Comments & Issue-Tracker Sync

- **`ASTA-405` (P1):** GitHub/GitLab PR comments & status gates (`asta/integrations/git_pr.py`, `asta/commands/run.py` `--ci-mode` / `asta publish`).
- **`ASTA-406` (P1):** Jira / GitHub Issues / Linear deduplicated ticket sync (`asta/integrations/issues.py`, `asta/commands/publish.py`, explicit `--publish` allowlist opt-in).
- Deferred refactor-only PR (non-blocking): split oversized modules (`runner.py`, `reporting.py`, `mcp_server.py`, `evaluator.py`, `explorer.py`) and lazy-load commands in `asta/commands/__init__.py`.
