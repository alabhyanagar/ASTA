# M3d Implementation Plan (`v1.8.0`) — Opt-In Branch-Isolated Source Fix Mode (`ASTA-307` & `ASTA-308`)

> **Scope:** [ASTA_M2_M6_IMPLEMENTATION_BACKLOG.md](../../planning/milestones/ASTA_M2_M6_IMPLEMENTATION_BACKLOG.md#L121-L130) (`ASTA-307`, `ASTA-308`)  
> **Target Version:** `1.7.0` → `1.8.0`  
> **Status:** Executed & Verified at `v1.8.0` (`540 passed, 28 skipped, 2 warnings` under `.venv` sandboxed host run; `0` failed; `ruff check` & `uv lock --check` clean)

---

## Goal Description

Enable optional, approval-gated application source patching on an isolated temporary branch copy (`FR-CONF-003`, `FR-CONF-004`) while guaranteeing zero mutation of the primary source checkout and blocking patch export unless Docker regression checks pass cleanly:

1. **`ASTA-307` — Opt-In Branch-Isolated `asta fix` Engine:**
   - Disabled by default (`allow_source_fix=False`): engine, CLI, and MCP tool fail closed with `opt_in_required` unless `--allow-source-fix` / `allow_source_fix=true` is explicitly supplied.
   - Copies target source into `.asta/fixes/<fix_id>/repo_copy/` and initializes a local isolated branch `asta-fix/<fix_id>` (never mutating the primary checkout or its `.git/`).
   - Verifies SHA-256 tree hash before and after fixing (`source_hash_before == source_hash_after`).
   - Restricts patching strictly to confirmed `app_bug` triage cards and rejects path traversal, symlinks, protected configs/secrets, and test file edits.
   - Persists unified diff (`patch.diff`) and `fix_manifest.json` under `.asta/fixes/<fix_id>/`.

2. **`ASTA-308` — Patch Regression Gate & Approval Export:**
   - Added `FixRegressionResult` and `WorkerRunner.execute_source_fix_regression()` running impacted pytest checks inside `DockerSandbox` against the isolated branch copy mounted read-only as `/workspace/source:ro` (refusing to run directly on the primary source tree).
   - Strictly blocks `--export` (`FixExportBlockedError` / `export_allowed=False`) when Docker is unavailable, regression checks fail, or primary checkout hash changed unexpectedly.

---

## Implemented Changes

- **Slice 1 (`ASTA-307` / `ASTA-308` Core Engine, Prompts & Runner):** `asta/ai/prompts.py`, `asta/ai/fixer.py`, `asta/worker/runner.py`.
- **Slice 2 (CLI, Shell & MCP Parity):** `asta/commands/fix.py`, `asta/commands/__init__.py`, `asta/commands/common.py`, `asta/cli.py`, `asta/ui/shell.py`, `asta/mcp_server.py`.
- **Slice 3 (Tests, Release `v1.8.0` & Docs):** `tests/test_m3d_source_fix.py`, `tests/test_ux_projects_plans_runs.py`, `pyproject.toml`, `asta/__init__.py`, `uv.lock`, and plan/reference documentation.
