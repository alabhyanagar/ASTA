# Executed Plan — ASTA M5a Visual Regression & Cross-Browser Matrix (`v2.3.0`)

**Status:** Executed & Verified (Host unit/integration suites + live Docker E2E across Chromium, Firefox, and WebKit + `apps/web` build + Ruff + `uv lock --check --offline`)  
**Spec:** `ASTA-501`, `ASTA-502`  
**Version:** `v2.2.0` → `v2.3.0`

## Deliverables (Tasks 1–8)
1. **Task 1 — `Pillow>=10.4.0` & Pre-Existing Playwright Hygiene:**
   - Added `Pillow>=10.4.0` to `pyproject.toml`, `requirements.txt`, and `uv.lock`; aligned `PLAYWRIGHT_ADAPTER_MANIFEST.tool_name="playwright"`, deduplicated `--output=`, fixed Playwright `timeout_ceiling` (`600s`), recorded `playwright_browsers` in `entrypoint.py`, validated `workspace_specs` in `preflight.py`, and widened `egress-proxy-{attempt_id}`.
2. **Task 2 — Shared Layout Audit Probe (`asta/worker/layout_audit.py`) & Explorer Hook:**
   - Pure JS `LAYOUT_AUDIT_JS_FUNCTION` (`build_layout_audit_snippet()`) detecting `horizontal_overflow`, `element_overlap`, `clipped_text`, and `contrast_low`, plus viewport/browser/theme allowlist parsers and DOM fingerprints integrated into `asta/ai/explorer.py` (keeping `verdict="Inconclusive"`).
3. **Task 3 — Deterministic Pillow Visual & DOM Diff Engine (`asta/visual_diff.py`):**
   - `compare_png_bytes`, `diff_dom_fingerprints`, `make_snapshot_key`, `VisualDiffResult`, safe `MAX_VISUAL_IMAGE_PIXELS` bounds, magenta `#ff2e63` diff rendering, and dimension-mismatch overlays.
4. **Task 4 — `visual_baselines` Persistence (`1.6.0`) & Baseline CLI (`asta/commands/baseline.py`):**
   - SQLite `visual_baselines` migration `1.6.0`, GC/backup safety, `AuditEventType.VISUAL_BASELINE_*`, and `asta baseline list|approve|delete` enforcing `checked_clean` SHA-256 artifact verification.
5. **Task 5 — `[visual]` Schema, Dual-Keyed Approval Bindings & Matrix Planning:**
   - Optional `[visual]` `asta.toml` section (`enabled`, `browsers`, `viewports`, `themes`, `max_diff_ratio`, `channel_tolerance`, `fail_on_missing_baseline`, `responsive_checks`), CLI flags (`--browsers`, `--viewports`, `--themes`, `--responsive`, `--visual/--no-visual`, `--visual-threshold`), dual-keyed `ApprovalBinding`, and multi-browser matrix expansion in `asta plan`.
6. **Task 6 — Cross-Browser Playwright Worker & Host-Side Diffing (`asta/worker/black_box_web_worker.py`, `asta/worker/runner.py`):**
   - Engine-isolated launch options for `chromium`, `firefox` (with `firefoxUserPrefs` proxy prefs), and `webkit`, `browser_engine`/`browser_version` recorded in `worker_meta.json`, `layout_audit.json`, run-scoped `visual_baseline`/`visual_diff` artifacts, and quarantined-PNG fail-closed handling.
7. **Task 7 — HTML Diff Viewer, Triage, API Media Types & Web UI (`asta/reporting.py`, `asta/triage.py`, `asta/api/`, `apps/web/`):**
   - CSP-safe offline Baseline/Actual/Diff viewer referencing `media/art_*.png`, `layout_defect` / `visual_regression` / `a11y_violation` triage categories, strict `REPORT_JSON_SCHEMA` validation, and Web UI support.
8. **Task 8 — Live Docker E2E Suite & `v2.3.0` Docs/Version Sync:**
   - Created `tests/test_m5a_docker_e2e.py` covering `ASTA-501` responsive defect detection, `ASTA-502` 3-engine cross-browser execution inside `asta-worker-playwright:1.1`, and `ASTA-502` `no_baseline` → `baseline approve` → clean pass → `v2` visual regression + `report.html` media viewer round-trip.
   - Bumped `2.2.0` → `2.3.0` across `pyproject.toml`, `asta/__init__.py`, `apps/web/package.json`, `uv.lock`, `tests/test_ux_projects_plans_runs.py`, `README.md`, `docs/reference/CLI_USER_GUIDE.md`, and `docs/reference/ASTA_ALL_COMMANDS_REFERENCE.txt`.

## Observed Final Verification Output
- **Full non-Docker suite:** `738 passed, 11 skipped, 2 warnings in 326.16s (0:05:26)` (plus `68 passed in 21.86s` across `test_m5a_matrix_and_bindings.py`, `test_planner.py`, and `test_m1d1_closure.py` after the shared-key `ApprovalBinding` fix for `schemathesis_api`/`httpx_api_assert`).
- **Live Docker E2E (all 8 suites):** `24/24` unique tests verified passing (`23 passed, 1 failed` in `task-6895` catching shared `Check(test_level=api)` binding overwrite → fixed → `test_m1_bug_garden_e2e.py` + `test_m5a_docker_e2e.py` `4 passed in 67.77s (0:01:07)`), `0` leftover `asta-` networks.
  - `test_m5a_responsive_layout_defects_docker_e2e`: detected `clipped_text`, `contrast_low`, `element_overlap`, `horizontal_overflow` (`count=16`, 4 defects × 2 viewports × 2 themes) on `chromium 133.0.6943.16`.
  - `test_m5a_cross_browser_matrix_docker_e2e`: 3 distinct `check_key`s passed — `chromium 133.0.6943.16`, `firefox 134.0`, `webkit 18.2`.
  - `test_m5a_visual_baseline_roundtrip_docker_e2e`: `no_baseline` → approve → `0 / 921600` (`0.0`) pass → `304957 / 921600` (`33.09%`) `visual_regression` fail + `report.html` media viewer (`media/art_*.png`).
- **Web UI Build & Tests (`apps/web@2.3.0`):** `tsc --noEmit && vite build` passed (`1.67s`, `dist/assets/index-93MioJUz.js 217.69 kB`); Vitest `4 passed (4)` files / `6 passed (6)` tests.
- **Ruff Lint (`uv run --no-sync ruff check asta/ tests/ apps/api/app.py`):** `All checks passed!`.
- **Lockfile (`uv lock --check --offline`):** `Resolved 82 packages in 2ms`.
- `polycalc/` untouched.
- **Skipped / unverified:** `tests/test_m4b_web_e2e.py` (`playwright` Python package absent in `.venv`); Windows symlink/POSIX/subprocess sandbox skips inside the 11 non-Docker skips.
