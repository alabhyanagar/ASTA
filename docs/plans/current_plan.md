# Current Plan — ASTA (`v2.3.0`, M5b Next)

**Baseline:** M1–M3d + M4a (`v2.0.0`) + M4b (`v2.1.0`, commit `3af98eb`) + M4c (`v2.2.0`, `ASTA-405` & `ASTA-406`) + M5a (`v2.3.0`, `ASTA-501` & `ASTA-502`) implemented and verified (host + live Docker E2E across Chromium, Firefox, and WebKit).  
**Last Executed Plan:** [executed-plans/last-implemented-plan.md](executed-plans/last-implemented-plan.md) ([m5a-v2.3.0-plan.md](executed-plans/m5a-v2.3.0-plan.md)).  
**Verification (`v2.3.0` M5a Task 8):** Live Docker E2E (`tests/test_m5a_docker_e2e.py`) `3 passed in 93.36s (0:01:33)`, `0` leftover `asta-` networks (`chromium 133.0.6943.16`, `firefox 134.0`, `webkit 18.2`; `clipped_text`/`contrast_low`/`element_overlap`/`horizontal_overflow` detected; visual baseline `no_baseline` → approved → `0` px pass → `304957/921600` (`33.09%`) `visual_regression` + `report.html` viewer); `tests/test_ux_projects_plans_runs.py` `5 passed in 19.40s`; `apps/web@2.3.0` `tsc --noEmit && vite build` passed (`1.87s`, `dist/assets/index-93MioJUz.js 217.69 kB`); `ruff check asta/ tests/ apps/api/app.py` `All checks passed!`; `uv lock --check --offline` `Resolved 82 packages in 6ms`; `polycalc/` untouched.

## Completed in M5a (`v2.3.0`)

- `asta/worker/layout_audit.py` & explorer hook: deterministic multi-viewport responsive layout probe (`horizontal_overflow`, `element_overlap`, `clipped_text`, `contrast_low`), DOM fingerprints, and allowlist parsers (`ASTA-501`).
- `asta/visual_diff.py` & `asta/persistence.py` (`1.6.0`) & `asta/commands/baseline.py`: Pillow pixel/DOM diffing with `MAX_VISUAL_IMAGE_PIXELS` bounds, `visual_baselines` table, and `asta baseline list|approve|delete` (`ASTA-502`).
- `asta/schema.py`, `asta/commands/plan.py`, `asta/worker/black_box_web_worker.py`, `asta/worker/runner.py`: `[visual]` config, `--browsers`/`--viewports`/`--themes`/`--responsive`/`--visual`/`--visual-threshold`, dual-keyed `ApprovalBinding`, cross-browser `chromium`/`firefox`/`webkit` execution, and host-side diffing.
- `asta/reporting.py`, `asta/triage.py`, `asta/api/`, `apps/web/`: CSP-safe offline Baseline/Actual/Diff viewer (`media/art_*.png`), layout/visual triage categories, API media types, Web UI support, and `tests/test_m5a_docker_e2e.py`.

## Next Milestone — M5b (`v2.4.0`)

- Next milestone per roadmap (**M5b `v2.4.0`**).
- Deferred refactor-only PR (non-blocking): split oversized modules (`runner.py`, `reporting.py`, `mcp_server.py`, `evaluator.py`, `explorer.py`) and lazy-load commands in `asta/commands/__init__.py`.
