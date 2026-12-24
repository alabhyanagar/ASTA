# Last Executed Plan — ASTA M5a Visual Regression & Cross-Browser Matrix (`v2.3.0`)

**Status:** Executed & Verified (Host unit/integration suites + live Docker E2E across Chromium, Firefox, and WebKit + `apps/web` build + Ruff + `uv lock --check --offline`)  
**Archived Copy:** [m5a-v2.3.0-plan.md](m5a-v2.3.0-plan.md)  
**Baseline Version:** `v2.3.0`  

Implemented M5a (`ASTA-501`, `ASTA-502`) across Tasks 1–8:
- **Tasks 1–2 (`asta/worker/layout_audit.py`, explorer hook):** Pure deterministic JS layout audit (`horizontal_overflow`, `element_overlap`, `clipped_text`, `contrast_low`), DOM fingerprints, and viewport/browser/theme allowlist parsers integrated into both the Playwright black-box worker and exploratory agent.
- **Task 3 (`asta/visual_diff.py`):** Deterministic Pillow visual & DOM diff engine (`compare_png_bytes`, `diff_dom_fingerprints`, `make_snapshot_key`, `VisualDiffResult`) with `MAX_VISUAL_IMAGE_PIXELS` bounds and magenta `#ff2e63` diff rendering.
- **Task 4 (`asta/persistence.py`, `asta/commands/baseline.py`):** SQLite `visual_baselines` migration `1.6.0`, GC/backup safety, `AuditEventType.VISUAL_BASELINE_*`, and `asta baseline list|approve|delete`.
- **Task 5 (`asta/schema.py`, `asta/commands/plan.py`, `asta/recommendation.py`):** Optional `[visual]` `asta.toml` section, `--browsers`/`--viewports`/`--themes`/`--responsive`/`--visual/--no-visual`/`--visual-threshold` flags, dual-keyed `ApprovalBinding`, and cross-browser matrix planning.
- **Task 6 (`asta/worker/black_box_web_worker.py`, `asta/worker/runner.py`):** Engine-isolated launch options for `chromium`, `firefox`, and `webkit`, `browser_engine`/`browser_version` in `worker_meta.json`, host-side Pillow diffing, and run-scoped `visual_baseline`/`visual_diff` artifacts.
- **Task 7 (`asta/reporting.py`, `asta/triage.py`, `asta/api/`, `apps/web/`):** CSP-safe offline Baseline/Actual/Diff viewer (`media/art_*.png`), layout/visual triage categories, strict report schema, API media types, and Web UI support.
- **Task 8 & Final Review (`tests/test_m5a_docker_e2e.py`, final fix wave, shared-key binding fix, docs sync):** Full non-Docker suite `738 passed, 11 skipped, 2 warnings in 326.16s (0:05:26)` (plus `68 passed in 21.86s` targeted after shared-key `ApprovalBinding` fix); live Docker E2E across all 8 suites `24/24` passing (`23 passed` in batch + `4 passed in 67.77s` re-run of `test_m1_bug_garden_e2e.py` & `test_m5a_docker_e2e.py`, `0` leaked `asta-` networks); `apps/web@2.3.0` build passed (`1.67s`) + Vitest `4 files / 6 tests passed`; `ruff` `All checks passed!`; `uv lock --check --offline` `Resolved 82 packages in 2ms`; `polycalc/` untouched. (`test_m4b_web_e2e.py` remains skipped — `playwright` Python package absent in `.venv`.)
