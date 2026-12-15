# Executed Plan — Interactive CLI UI, Multi-Plan Selection, `asta project list`, Named Runs & Removing `sta` (`v1.3.1`)

**Status:** Executed & Verified  
**Release / Baseline:** `v1.3.1` (post-M2c UX Upgrade)  
**Date:** 2026-12-15

## Approved Decisions
1. **Interactive UI Library:** `rich>=13.7.0` + `prompt-toolkit>=3.0.48` (BSD-3-Clause), launching automatically on bare `asta` in interactive TTY sessions and explicitly via `asta ui [PATH]`, while non-TTY `asta` and `asta --help` continue emitting Click help.
2. **Multi-Plan Selection Semantics:** `asta plan --name <label>`, `asta plan --list`, `asta plan --select <rev_or_name>`, plus `--plan <rev_or_name>` on `approve`, `run`, `rerun`, and MCP (`asta_plan`, `asta_list_plans`, `asta_select_plan`, `asta_approve`, `asta_run`), preserving valid `ApprovalBinding`s per `(project_name, plan_revision, content_hash)`.
3. **Named Runs:** Optional `--name` / `--run-name` (`^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`) rejected on per-project duplicate (`exit_code=2`), persisted across `RunExecutionSummary`, `run_<n>.json`, and SQLite `run_state_machine.run_name`, listed via `asta status --list`, and accepted directly in `asta diff` and `asta report --run-id`.
4. **`sta` Removal:** Removed `sta = "asta.cli:cli"` from `pyproject.toml` and all user-facing docs/help guidance (`CLI_USER_GUIDE.md`, `ASTA_ALL_COMMANDS_REFERENCE.txt`, `AGENTS.md`).

## Implemented Components
- **Alias Cleanup & Version Bump (`v1.3.1`):** [pyproject.toml](file:///D:/Alabhya/ASTA/pyproject.toml), [requirements.txt](file:///D:/Alabhya/ASTA/requirements.txt), [uv.lock](file:///D:/Alabhya/ASTA/uv.lock), [asta/__init__.py](file:///D:/Alabhya/ASTA/asta/__init__.py), [AGENTS.md](file:///D:/Alabhya/ASTA/AGENTS.md), [tests/test_cli.py](file:///D:/Alabhya/ASTA/tests/test_cli.py).
- **Project Listing (`asta project list`):** [asta/models.py](file:///D:/Alabhya/ASTA/asta/models.py), [asta/commands/project_lifecycle.py](file:///D:/Alabhya/ASTA/asta/commands/project_lifecycle.py), [asta/commands/__init__.py](file:///D:/Alabhya/ASTA/asta/commands/__init__.py), [asta/cli.py](file:///D:/Alabhya/ASTA/asta/cli.py), [asta/commands/common.py](file:///D:/Alabhya/ASTA/asta/commands/common.py).
- **Multi-Plan Management & Selection:** [asta/planner.py](file:///D:/Alabhya/ASTA/asta/planner.py), [asta/recommendation.py](file:///D:/Alabhya/ASTA/asta/recommendation.py), [asta/commands/plan.py](file:///D:/Alabhya/ASTA/asta/commands/plan.py), [asta/commands/approve.py](file:///D:/Alabhya/ASTA/asta/commands/approve.py), [asta/commands/run.py](file:///D:/Alabhya/ASTA/asta/commands/run.py), [asta/commands/rerun.py](file:///D:/Alabhya/ASTA/asta/commands/rerun.py), [asta/worker/preflight.py](file:///D:/Alabhya/ASTA/asta/worker/preflight.py), [asta/worker/runner.py](file:///D:/Alabhya/ASTA/asta/worker/runner.py), [asta/mcp_server.py](file:///D:/Alabhya/ASTA/asta/mcp_server.py).
- **Named Runs, Listing & Diff/Report Resolution:** [asta/worker/result_parser.py](file:///D:/Alabhya/ASTA/asta/worker/result_parser.py), [asta/state_machine.py](file:///D:/Alabhya/ASTA/asta/state_machine.py), [asta/reporting.py](file:///D:/Alabhya/ASTA/asta/reporting.py), [asta/commands/status.py](file:///D:/Alabhya/ASTA/asta/commands/status.py), [asta/commands/diff.py](file:///D:/Alabhya/ASTA/asta/commands/diff.py), [asta/commands/report.py](file:///D:/Alabhya/ASTA/asta/commands/report.py), [asta/commands/test.py](file:///D:/Alabhya/ASTA/asta/commands/test.py).
- **Interactive Terminal UI (`asta` / `asta ui`):** [asta/ui/__init__.py](file:///D:/Alabhya/ASTA/asta/ui/__init__.py), [asta/ui/shell.py](file:///D:/Alabhya/ASTA/asta/ui/shell.py).
- **Docs & Tests:** [CLI_USER_GUIDE.md](file:///D:/Alabhya/ASTA/docs/reference/CLI_USER_GUIDE.md), [ASTA_ALL_COMMANDS_REFERENCE.txt](file:///D:/Alabhya/ASTA/docs/reference/ASTA_ALL_COMMANDS_REFERENCE.txt), [tests/test_ux_projects_plans_runs.py](file:///D:/Alabhya/ASTA/tests/test_ux_projects_plans_runs.py), [tests/test_interactive_ui.py](file:///D:/Alabhya/ASTA/tests/test_interactive_ui.py).

## Verification
- `uv lock --check`: `Resolved 80 packages in 2ms`
- `uv run --no-sync ruff check --no-cache asta/ apps/mcp/ tests/`: `All checks passed!`
- Targeted UX/UI/CLI/MCP pytest (`tests/test_ux_projects_plans_runs.py tests/test_interactive_ui.py tests/test_cli.py tests/test_m2c_mcp_server.py`): `28 passed in 31.15s`
- Full pytest suite (excluding Docker-gated/POSIX-skipped checks where daemon unavailable): `466 passed, 22 skipped in 178.18s`
