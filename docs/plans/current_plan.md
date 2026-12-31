# Current Plan — ASTA (`v2.3.1` stability, G2 in progress, M5b after G1-G4)

**G2 (2026-12-31, branch `feat/g2-cases`, unmerged):** structured test cases + AI-proposed plan per gap-closing roadmap (G1 understand → G2 structured test cases → G3 code generation + approved write-back → G4 per-test-case reporting → M5b). G1 merged @ `f6ea344` after manual verification. G2 manual verification pending.

**Stability release v2.3.1 (2026-12-24):** four-wave bug/leak/UX stabilization on M5a (host-damage + Linux suite green; all M5a review findings; whole-app audit incl. duplicate shell error; docs/version). Verified on Linux: non-Docker suite `774 passed, 10 skipped, 0 warnings`; ruff clean; web build + Vitest 6 passed; fresh-user smoke (add/inspect/plan/approve, run blocked clearly without Docker, API health/auth, MCP handshake). NOT re-verified here: 24 Docker E2E, Windows, live browsers — pending user manual test on Windows. Note: snapshot-key digest/viewport canonicalization and plan-hash coverage changed; re-approve visual baselines and plans created before v2.3.1 if they show as unapproved/orphaned.

**Baseline:** M1–M3d + M4a (`v2.0.0`) + M4b (`v2.1.0`, commit `3af98eb`) + M4c (`v2.2.0`, `ASTA-405` & `ASTA-406`) + M5a (`v2.3.0`, `ASTA-501` & `ASTA-502`) implemented and verified (host + live Docker E2E across Chromium, Firefox, and WebKit).  
**Last Executed Plan:** [executed-plans/last-implemented-plan.md](executed-plans/last-implemented-plan.md) ([m5a-v2.3.0-plan.md](executed-plans/m5a-v2.3.0-plan.md)).  
**Verification (`v2.3.0` M5a Final):** Full non-Docker suite `738 passed, 11 skipped, 2 warnings in 326.16s (0:05:26)` (plus `68 passed in 21.86s` on shared-key `ApprovalBinding` fix); live Docker E2E across all 8 suites `24/24` passing (`23 passed` in batch + `4 passed in 67.77s (0:01:07)` after shared-key fix for `test_m1_bug_garden_e2e.py`, `0` leftover `asta-` networks; `chromium 133.0.6943.16`, `firefox 134.0`, `webkit 18.2`; `clipped_text`/`contrast_low`/`element_overlap`/`horizontal_overflow` detected; visual baseline `no_baseline` → approved → `0` px pass → `304957/921600` (`33.09%`) `visual_regression` + `report.html` viewer); `apps/web@2.3.0` `tsc --noEmit && vite build` passed (`1.67s`, `dist/assets/index-93MioJUz.js 217.69 kB`) + Vitest `4 files / 6 tests passed`; `ruff check asta/ tests/ apps/api/app.py` `All checks passed!`; `uv lock --check --offline` `Resolved 82 packages in 2ms`; `polycalc/` untouched. (`tests/test_m4b_web_e2e.py` remains skipped — `playwright` Python package absent in `.venv`.)

## Completed in M5a (`v2.3.0`)

- `asta/worker/layout_audit.py` & explorer hook: deterministic multi-viewport responsive layout probe (`horizontal_overflow`, `element_overlap`, `clipped_text`, `contrast_low`), DOM fingerprints, and allowlist parsers (`ASTA-501`).
- `asta/visual_diff.py` & `asta/persistence.py` (`1.6.0`) & `asta/commands/baseline.py`: Pillow pixel/DOM diffing with `MAX_VISUAL_IMAGE_PIXELS` bounds, `visual_baselines` table, and `asta baseline list|approve|delete` (`ASTA-502`).
- `asta/schema.py`, `asta/commands/plan.py`, `asta/worker/black_box_web_worker.py`, `asta/worker/runner.py`: `[visual]` config, `--browsers`/`--viewports`/`--themes`/`--responsive`/`--visual`/`--visual-threshold`, dual-keyed `ApprovalBinding`, cross-browser `chromium`/`firefox`/`webkit` execution, and host-side diffing.
- `asta/reporting.py`, `asta/triage.py`, `asta/api/`, `apps/web/`: CSP-safe offline Baseline/Actual/Diff viewer (`media/art_*.png`), layout/visual triage categories, API media types, Web UI support, and `tests/test_m5a_docker_e2e.py`.

## Next Milestone — M5b (`v2.4.0`)

- Next milestone per roadmap (**M5b `v2.4.0`**).
- Deferred refactor-only PR (non-blocking): split oversized modules (`runner.py`, `reporting.py`, `mcp_server.py`, `evaluator.py`, `explorer.py`) and lazy-load commands in `asta/commands/__init__.py`.
