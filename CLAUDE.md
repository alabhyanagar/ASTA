# CLAUDE.md — ASTA Repository Guide (`v2.3.1`)

> **Stage:** **M1 + M2a–M2d + M3a–M3d + M4a–M4c + M5a (`v2.3.1` stability)** implemented (last executed plan: [docs/plans/executed-plans/last-implemented-plan.md](docs/plans/executed-plans/last-implemented-plan.md); next milestone status in [docs/plans/current_plan.md](docs/plans/current_plan.md)).  
> **Guardrails:** Always follow [.claude/rules/execution-guardrails.md](.claude/rules/execution-guardrails.md) (keep your session understanding, verify exact line numbers/signatures/counts on disk, inspect `git diff --name-only` after every wave).  
> **Never modify `polycalc/`** (`polycalc/backend/app.py` is intentionally kept with OpenAPI contract flaws for testing demonstrations).

---

## 1. Environment & Verified Commands (Windows 11, PowerShell 5.1)

- **Shell syntax:** Use `;` (not `&&` or `||`). Use `.venv/` directly (`.\.venv\Scripts\python.exe`), never global `python`, `.\venv\`, or bare `pytest`.
- **Single test file/case:**
  ```powershell
  .\.venv\Scripts\python.exe -m pytest tests/test_planner.py -q -o addopts= -p no:cacheprovider --basetemp $env:TEMP\asta-t-1
  .\.venv\Scripts\python.exe -m pytest tests/test_planner.py -k <test_name> -q -o addopts= -p no:cacheprovider --basetemp $env:TEMP\asta-t-2
  ```
- **Full test verification suite** (use a fresh `$env:TEMP\asta-tests-<id>` per run; latest `v2.0.0` full host + live Docker run: `591 passed, 6 skipped, 1 failed` before the `check_id` hash fix, followed by `16 passed` across `test_m1_bug_garden_e2e.py`, `test_m4a_parallel_worker_pool.py`, `test_m4a_docker_e2e.py`, and `test_execution_e2e.py`; `0` leaked `asta-` networks; `6` Windows-host/symlink skips):
  ```powershell
  $testBase = Join-Path $env:TEMP ("asta-tests-" + [guid]::NewGuid().ToString("N"))
  .\.venv\Scripts\python.exe -m pytest -q -o addopts= -p no:cacheprovider --basetemp $testBase
  ```
- **Lint & Dependencies:**
  ```powershell
  uv run --no-sync ruff check asta/ tests/
  uv lock --check
  ```
  - Dependencies exist in both `pyproject.toml` and `requirements.txt` — keep both aligned when adding packages, then run `uv lock --check`.
- **CLI & Interactive Shell:** `.\.venv\Scripts\python.exe -m asta.cli --help` or `asta` (launches Rich/`prompt_toolkit` TUI when no subcommand is passed). Keep the same CWD across `project add -> inspect -> plan -> approve -> run -> status -> report`; workspace state lives under `.asta/`.

---

## 2. Docker Worker Images

- Base Python / Schemathesis image: `docker build -t asta-worker:1.0 -f asta/worker/Dockerfile .`
- Adapter `:1.1` images (built alongside M2a–M2c): `asta-worker-node:1.1`, `asta-worker-go:1.1`, `asta-worker-playwright:1.1`, `asta-worker-security:1.1`, `asta-worker-java:1.1`, `asta-worker-dotnet:1.1` (Dockerfiles in `asta/worker/`).
- Docker-gated tests (`tests/test_gate_c_docker.py`, `tests/test_m2a_docker_e2e.py`, `tests/test_m2b_docker_e2e.py`, `tests/test_execution_e2e.py`) skip when the daemon or required images are unavailable — report skips as **unverified**, never as passed.

---

## 3. Codebase Layout (Real Runtime vs Stubs vs Fixtures)

- **`asta/`** (only shipped package via `pyproject.toml`):
  - **CLI & TUI:** `cli.py`, `commands/` (`project_add.py`, `project_lifecycle.py`, `inspect.py`, `plan.py`, `approve.py`, `run.py`, `rerun.py`, `status.py`, `cancel.py`, `diff.py`, `report.py`, `suggest.py`, `draft.py`, `explore.py`, `fix.py`, `heal.py`, `test.py`, `common.py`), `ui/shell.py`.
  - **Core Engine:** `models.py`, `schema.py`, `configuration.py`, `capability.py`, `inspection.py`, `scope.py`, `planner.py`, `planner_selectors.py`, `planner_specs.py`, `recommendation.py`, `evaluator.py`, `reporting.py`, `coverage.py`, `persistence.py`, `state_machine.py`, `audit.py`, `credentials.py`, `taxonomy.py`, `toml_validator.py`.
  - **M2c–M3d Intelligence & Interfaces:** `context_extractor.py`, `oracle_extractor.py`, `draft_manifest.py`, `ai/` (`gap_analysis.py`, `generator.py`, `healer.py`, `explorer.py`, `triage.py`, `fixer.py`, `data_factory.py`, `advisor.py`, `prompts.py`, `provider.py` `LLMClient`), `mcp_server.py`.
  - **Adapters (`asta/adapters/`):** `manifest.py` + `pytest_adapter.py`, `httpx_adapter.py`, `schemathesis_adapter.py`, `jest_adapter.py`, `go_test_adapter.py`, `junit_adapter.py`, `dotnet_test_adapter.py`, `playwright_adapter.py`, `playwright_crawler.py`, `security_adapter.py`.
  - **Docker Runtime (`asta/worker/`):** `runner.py`, `docker_sandbox.py`, `egress.py`, `env_prep.py`, `sidecars.py`, `preflight.py`, `result_parser.py`, `auth_session.py`, `api_worker.py`, `black_box_web_worker.py`, `entrypoint.py`, plus `Dockerfile*`.
- **`apps/`:**
  - `apps/cli/main.py`: active wrapper re-exporting `asta.cli`.
  - `apps/mcp/server.py`: active Phase 2 stdio MCP launcher delegating to `asta.mcp_server.create_mcp_server`.
  - `apps/api/app.py`, `apps/web/`: intentional Phase 3 placeholders (docstring/minimal stubs).
- **Do not search unless asked:** `.venv/`, `.asta/`, `reports/`, `dist/`, `__pycache__/`, `work/`, `Other-Older-demo-ref-docs/`, `final-docs/`, `uv.lock`. Scope `Grep`/`Glob` to `asta/`, `tests/`, and `docs/`.
- **`polycalc/` & `ASTA_Smoke_Fixtures/`:** External demo/test targets. **Do not edit `polycalc/`.**

---

## 4. Non-Negotiable Architecture Invariants

1. **Deterministic Verdicts Only:** Pass/fail comes strictly from tool output, exit codes, and authoritative expectations (`asta/evaluator.py`). Evaluator, adapters, worker, and `report --replay` stay AI-free; AI advisories/diagnoses in `plan`/`report` are labeled non-authoritative.
2. **Docker-Only Target Execution:** Target tests run solely via `DockerSandbox` (`pull_policy="never"`, `/workspace/source:ro`, writable `/workspace/outputs:rw`, network deny-by-default). Never add a `SubprocessSandbox` fallback or expose Docker socket/host env/home into workers.
3. **Allowlisted Adapter Commands:** Commands build argv lists validated against `ALLOWED_EXECUTABLES` and manifest `allowed_flags` (`asta/adapters/manifest.py`); shell execution is permanently disallowed.
4. **Bound Approval:** Executions bind strictly to project + plan revision + content hash + scope + execution spec. Never run outside approved scope.
5. **No Fabricated Metrics:** Unmeasured coverage/mutation MUST stay `"not measured"` (`0%` fabrication forbidden). For `[quality_gates]` thresholds with `not measured` metrics, **warn/skip** (`exit_code = 0`) unless a measured threshold is breached.
6. **Secrets & Config:** `asta.toml` (schema v1: `[project]`, `[scope]`, `[execution]`, optional `[quality_gates]`, `[security]`, `[auth]`, `[api]`, `[ai]`) stores config only; secrets go in `env:`, `os-keyring:`, or `file:` references (`asta/credentials.py`) and are redacted from outputs.
7. **Pydantic & Typing:** Keep Pydantic v2 models as models (`model_dump()`, attribute access) and type all new functions (`mypy` `disallow_untyped_defs`).

---

## 5. Development, Editing & Verification Workflow

- **Read before Edit:** Always `Read` the exact target line range before calling `Edit`; keep `old_string` minimal (3–5 unique lines). Never guess symbol names or parameter lists from memory.
- **Plan-Driven Execution & Wave Gate:**
  - Active implementation plan lives in [docs/plans/current_plan.md](docs/plans/current_plan.md) with hard execution rules in [.claude/rules/execution-guardrails.md](.claude/rules/execution-guardrails.md). Read the target wave/files carefully and verify each symbol against actual code before modifying.
  - Execute one wave at a time cleanly (checking `git diff --name-only`, targeted wave pytest, `uv run --no-sync ruff check asta/ tests/`, and `git status -s polycalc/ apps/` after every wave), then store completed plans under `docs/plans/executed-plans/` and mirror the latest completed plan to `docs/plans/executed-plans/last-implemented-plan.md` when requested.
- **Honest Verification:** Only report tests/checks as passing after running them following the final edit, and explicitly state skipped suites.
- **Canonical Docs:** [docs/reference/README.md](docs/reference/README.md), [docs/reference/CLI_USER_GUIDE.md](docs/reference/CLI_USER_GUIDE.md), [docs/reference/ASTA_ALL_COMMANDS_REFERENCE.txt](docs/reference/ASTA_ALL_COMMANDS_REFERENCE.txt), [docs/memory/implementation-roadmap.md](docs/memory/implementation-roadmap.md), and [docs/stakeholder/decisions/RISKS_ASSUMPTIONS_OPEN_DECISIONS.md](docs/stakeholder/decisions/RISKS_ASSUMPTIONS_OPEN_DECISIONS.md).
