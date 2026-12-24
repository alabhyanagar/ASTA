# Executed Plan — ASTA M5a Visual Regression & Cross-Browser Matrix (`v2.3.0`)

**Status:** Executed & Verified (Host unit/integration suites + live Docker E2E across Chromium, Firefox, and WebKit + `apps/web` build + Ruff + `uv lock --check --offline`)  
**Spec:** `ASTA-501`, `ASTA-502`  
**Version:** `v2.2.0` → `v2.3.0`

## Deliverables (Tasks 1–8)
1. **Task 1 — Deterministic Layout Audit Probe (`asta/worker/layout_audit.py`):**
   - Pure JS `LAYOUT_AUDIT_JS_FUNCTION` (`build_layout_audit_snippet()`) detecting `horizontal_overflow`, `element_overlap`, `clipped_text`, and `contrast_low`, plus viewport/browser/theme allowlist parsers and DOM fingerprints.
2. **Task 2 — Explorer Responsive Hook:**
   - Integrated deterministic layout audit into the exploratory Playwright agent.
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

## Observed Verification Output (Task 8)
- **Live Docker E2E (`tests/test_m5a_docker_e2e.py`):** `3 passed in 93.36s (0:01:33)`, `0` leftover `asta-` networks.
  - `test_m5a_responsive_layout_defects_docker_e2e` (`run_c077f346098f`, `chromium 133.0.6943.16`, `playwright 1.50.0`): failed deterministically with all 4 defect kinds (`clipped_text`, `contrast_low`, `element_overlap`, `horizontal_overflow`), `count=16` (4 defects × 2 viewports × 2 themes).
  - `test_m5a_cross_browser_matrix_docker_e2e` (`run_79f31d988ae8`): 3 distinct `check_key`s passed — `chromium 133.0.6943.16`, `firefox 134.0`, `webkit 18.2`.
  - `test_m5a_visual_baseline_roundtrip_docker_e2e` (`snapshot_key=visual_bd519dee`, `chromium 133.0.6943.16`, `desktop`, `light`): Run 1 (`run_553b6ffe7df6`) `no_baseline` / check `Passed`; approved 1 baseline; Run 2 (`run_5cd2d093ba95`) `passed` with `changed_pixels=0 / 921600`, `diff_ratio=0.0`; Run 3 (`run_ea1962f70ec5`) `failed` with `changed_pixels=304957 / 921600`, `diff_ratio=0.330900`, emitting run-scoped `visual_baseline` (`art_c90b2b622565abeb`), actual screenshot (`art_246b9edc5b20f0b2`), and `visual_diff` (`art_addf177855d147bd`), rendered in `report.html` (`visual-diffs-section`, `media/art_*.png`).
- **UX / Version Suite (`tests/test_ux_projects_plans_runs.py`):** `5 passed in 19.40s`.
- **Web UI Build (`npm --prefix apps/web run build`):** `asta-web@2.3.0` built cleanly (`tsc --noEmit && vite build`, `1.87s`, `dist/assets/index-93MioJUz.js 217.69 kB`).
- **Ruff Lint (`uv run --no-sync ruff check asta/ tests/ apps/api/app.py`):** `All checks passed!`.
- **Lockfile (`uv lock --offline` & `uv lock --check --offline`):** `Updated asta v2.2.0 -> v2.3.0`, `Resolved 82 packages in 6ms`.
- `polycalc/` untouched.
