# Last Executed Plan — ASTA M3d Opt-In Branch-Isolated Fix Mode (`v1.8.0`)

**Status:** Executed & Verified (Host Suite; live Docker-gated tests require Docker Desktop outside sandbox)  
**Archived Copy:** [m3d-v1.8.0-plan.md](m3d-v1.8.0-plan.md)  
**Baseline Version:** `v1.8.0`  

Implemented M3d (`ASTA-307`, `ASTA-308`) across Slices 1–3:
- **Slice 1 (`asta/ai/prompts.py`, `asta/ai/fixer.py`, `asta/worker/runner.py`):** Added `SourcePatchFile`, `SourceFixPayload`, `build_source_fix_prompts()`, `FixOutcome`, `FixExportBlockedError`, `SourceFixConfig`, `FixManifest`, `compute_source_tree_hash()`, `export_fix_patch()`, `SourceFixEngine`, `FixRegressionResult`, and `WorkerRunner.execute_source_fix_regression()`. Enforced hard opt-in default (`allow_source_fix=False`), `app_bug`-only targeting, isolated branch copy under `.asta/fixes/<fix_id>/repo_copy` (zero mutation to primary checkout or its `.git/`), path/test/config safety rejection, SHA-256 primary tree verification, Docker regression gate (`isolated_source_dir` mounted `:ro`), and export blocking on failure/unavailability.
- **Slice 2 (`asta/commands/fix.py`, `commands/__init__.py`, `commands/common.py`, `cli.py`, `ui/shell.py`, `mcp_server.py`):** Added `asta fix` (`--allow-source-fix`, `--run-id`, `--bug-id`, `--selector`, `--export`, `--max-wall-clock`, `--ai/--no-ai`, `--model`, `--yes`, `--json`), `/fix` shell command & `_VALUE_OPTIONS["fix"]`, and `asta_fix` MCP tool.
- **Slice 3 (`tests/test_m3d_source_fix.py`, `v1.8.0` metadata & docs):** Added 4 tests (opt-in enforcement, non-`app_bug` + unsafe path rejection, isolated checkout hash preservation + export gating across pass/fail/Docker-unavailable, and live Docker E2E test), bumped version & `uv.lock` to `1.8.0`, and updated reference/plan documentation.
- **Verification:** `540 passed, 28 skipped, 2 warnings in 192.51s` under `.venv` (`Python 3.12.16`; `22` Docker-daemon E2E skips + `6` Windows-host/symlink skips), `ruff check` (`All checks passed!`), and `uv lock --check` (`Resolved 79 packages in 1ms`).
