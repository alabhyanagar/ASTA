# ASTA Project Rules (`v1.8.0`)

> See root [CLAUDE.md](../../CLAUDE.md) and [.claude/rules/execution-guardrails.md](../../.claude/rules/execution-guardrails.md) for the primary Claude Code CLI guide and wave guardrails.

## Architecture & Scope
- `asta/`: Core engine (`audit.py`, `capability.py`, `cli.py`, `configuration.py`, `context_extractor.py`, `coverage.py`, `credentials.py`, `evaluator.py`, `inspection.py`, `language_boundary.py`, `mcp_server.py`, `models.py`, `oracle_extractor.py`, `persistence.py`, `planner.py`, `planner_selectors.py`, `planner_specs.py`, `recommendation.py`, `reporting.py`, `schema.py`, `scope.py`, `state_machine.py`, `taxonomy.py`, `toml_validator.py`), `asta/commands/`, `asta/adapters/`, `asta/worker/`, `asta/ai/`, and `asta/ui/shell.py`.
- `tests/`: Pytest verification suite (`540 passed, 28 skipped` latest `v1.8.0` sandboxed host run; `529 passed, 6 skipped` `v1.4.0` baseline with Docker Desktop and built worker images).
- **Never edit `polycalc/`** (`polycalc/backend/app.py` is kept with intentional API contract bugs for demonstrations).
- Never scan or search `Other-Older-demo-ref-docs/`, `work/`, `final-docs/`, `.venv/`, `.asta/`, `reports/`, `dist/`, `__pycache__/`, or `uv.lock` unless explicitly asked. Always scope `Grep` and `Glob` to `asta/`, `tests/`, and `docs/`.

## Running Tests, Lint & CLI (PowerShell 5.1)
- Always use `.venv\` (`.\.venv\Scripts\python.exe`) for Python/pytest and `uv run --no-sync` for dev tools; use `;` instead of `&&`/`||`:
  - Single test file: `.\.venv\Scripts\python.exe -m pytest tests/test_capability.py -q -o addopts= -p no:cacheprovider --basetemp $env:TEMP\asta-t-1`
  - Single test case: `.\.venv\Scripts\python.exe -m pytest tests/test_capability.py -k "test_name" -q -o addopts= -p no:cacheprovider --basetemp $env:TEMP\asta-t-2`
  - Full suite: `.\.venv\Scripts\python.exe -m pytest -q -o addopts= -p no:cacheprovider --basetemp $env:TEMP\asta-tests-run`
  - Lint: `uv run --no-sync ruff check asta/ tests/`
  - Lockfile: `uv lock --check`
  - CLI check: `.\.venv\Scripts\python.exe -m asta.cli --help`

## Plan Execution Workflow
- Read [docs/plans/current_plan.md](../plans/current_plan.md) when executing planned implementation waves, and treat legacy M1 docs as superseded by root `CLAUDE.md` and actual source files.

## Strict File Editing Rules
1. ALWAYS call `Read` with explicit `offset` and `limit` on the exact target lines immediately before calling `Edit` (`Update`).
2. Keep `old_string` minimal (3–5 unique lines). Never pass large multi-function blocks to `Edit`.
3. If `Edit` fails with `String to replace not found in file`, do NOT retry the same `Edit` call. Immediately `Read` the exact line range to check indentation/comments and retry once.

## Tool & MCP Routing
- Use `context7` (`resolve-library-id` -> `query-docs`) ONLY when verifying unfamiliar third-party Python APIs (e.g., `schemathesis`, `pytest`, `pydantic`). Do not call it for internal `asta` modules.
- Keep responses and code diffs concise. Do not rewrite untouched functions.