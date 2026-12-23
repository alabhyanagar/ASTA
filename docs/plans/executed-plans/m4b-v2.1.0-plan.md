# Executed Plan — ASTA M4b FastAPI REST API & React/Vite Web UI (`v2.1.0`)

**Status:** Executed & Verified (Host regression + live Docker E2E across all 7 suites + API contract/ACL + React/Vite build & Vitest; Playwright Chromium E2E skipped — `playwright` absent from `.venv`)  
**Spec:** `ASTA-403`, `ASTA-404`, `IF-API-001`, `IF-API-002`, `IF-UI-001`, `FR-REP-006`, `FR-REP-009`, `ADR-026`, `ADR-032`, `NFR-USE-002`  
**Version:** `v2.0.0` → `v2.1.0`

## Waves Delivered
1. **Wave 1 — Dependencies, Trace Parser & Persistence/Runner Hooks:**
   - Added `[project.optional-dependencies].api` (`fastapi>=0.115.0`, `uvicorn>=0.30.0`, `PyJWT>=2.9.0`, `sse-starlette>=2.1.0`) in `pyproject.toml`, mirrored in `requirements.txt`, locked & installed (`fastapi 0.168.4`).
   - Added pure-stdlib bounded/redacted `asta/trace_viewer.py` (`TraceSummary`, zip-bomb/traversal/header/bearer/query redaction).
   - Added `ArtifactManager.get_artifact_metadata`, `list_artifacts_for_run`, and `resolve_run_project_id` in `asta/persistence.py` joining runtime `state_machine` tables (`attempt_state_machine -> check_state_machine -> run_state_machine` and `run_artifacts -> run_state_machine`), omitting host `file_path`.
   - Added optional validated `run_id: str | None = None` parameter to `WorkerRunner.execute_run`.
2. **Wave 2 — FastAPI Core (`asta/api/`):**
   - `config.py`, `errors.py`, `auth.py` (HS256 JWT, 24h access / 7d refresh / 60s single-artifact `media_ticket`, SQLite `api_revoked_tokens` revocation, 32-byte secret floor, loopback default), `schemas.py` (`extra="forbid"`), and `run_manager.py` (synchronous `IF-API-002` preflight validation, atomic `_slot_lock`, daemon thread execution, 500ms WAL SSE diff emitter).
3. **Wave 3 — `/api/v1/*` Routers, Offline Media Viewer & Dual Launch Workflows:**
   - `asta/api/routers/{auth,projects,plans,runs,reports,artifacts}.py` + `asta/api/app.py` + thin `apps/api/app.py` launcher + `asta/commands/serve.py` (`asta serve` + `uvicorn apps.api.app:app --reload`).
   - Extended `ReportComposer.generate` and `render_html(report, media_manifest=...)` in `asta/reporting.py` to export verified, `checked_clean` `screenshot`/`video`/`trace` media beside `report.html` with XSS-escaped offline Trace Timeline and accessible modal dialog without changing `REPORT_JSON_SCHEMA`.
4. **Wave 4 — React 18 + TypeScript + Vite Web UI (`apps/web/`):**
   - Accessible WCAG 2.2 AA design system (`tokens.css`, `app.css`), `sessionStorage` auth context, `fetch()` `ReadableStream` SSE client (`Authorization` header, zero JWT in URL), `MediaViewer` (`Blob` screenshots, 60s `media_ticket` video Range playback, searchable Trace Timeline), and pages for Login, Projects/Intake, Profile, Plans/Approvals, Runs/Live Monitor, Diff, and Report/Bug Cards/Exports.
5. **Wave 5 — Verification & `v2.1.0` Docs Sync:**
   - Added `tests/test_trace_viewer.py`, `tests/test_api_auth_and_acl.py`, `tests/test_api_contract.py`, `tests/test_reporting_media_viewer.py`, `tests/test_m4b_web_e2e.py`, and `apps/web/src/__tests__/*.test.tsx`.
   - Bumped `v2.1.0` across `pyproject.toml`, `asta/__init__.py`, `apps/web/package.json`, `uv.lock`, `tests/test_ux_projects_plans_runs.py`, `README.md`, `CLI_USER_GUIDE.md`, `ASTA_ALL_COMMANDS_REFERENCE.txt`, and `TRACEABILITY_MATRIX.md`.

## Observed Verification Output
- `apps/web` build (`tsc --noEmit && vite build`): passed (`dist/assets/index-Dl8fMP49.js 211.46 kB`, `built in 828ms`).
- `apps/web` Vitest (`npm test`): `4 passed (4)` test files, `4 passed (4)` tests (`2.16s`).
- Targeted M4b backend tests (`test_trace_viewer.py`, `test_api_auth_and_acl.py`, `test_api_contract.py`, `test_reporting_media_viewer.py`, `test_m4b_web_e2e.py`, `test_ux_projects_plans_runs.py`): `20 passed, 1 skipped in 16.63s` (`test_m4b_web_e2e.py` skipped: `playwright` Python package not installed in `.venv`).
- Full non-Docker regression suite (`pytest` ignoring 7 Docker E2E files): `583 passed, 10 skipped, 2 warnings in 283.71s (0:04:43)`.
- Live Docker E2E (7 suites: `test_gate_c_docker.py`, `test_m2a_docker_e2e.py`, `test_m2b_docker_e2e.py`, `test_m3a_docker_e2e.py`, `test_m4a_docker_e2e.py`, `test_execution_e2e.py`, `test_m1_bug_garden_e2e.py`): `21 passed in 733.01s (0:12:13)` (`0` leftover `asta-` networks).
- Ruff lint (`uv run --no-sync ruff check asta/ tests/ apps/api/app.py`): `All checks passed!`.
- Lockfile (`uv lock --check --offline`): `Resolved 81 packages in 2ms`.
- Unverified: headless Chromium `test_m4b_web_e2e.py` (`playwright` absent in `.venv`).
