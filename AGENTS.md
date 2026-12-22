# AGENTS.md — ASTA

Local-first testing platform (`v1.8.0` M1–M2d verified, M3a–M3d implemented; M4 next — see [docs/plans/current_plan.md](docs/plans/current_plan.md)): inspect a project → reviewable plan → approved checks run in a Docker worker → deterministic evaluation → evidence/reports. Python ≥3.12, Windows-first (verified baseline: Win11 + Docker Desktop/WSL2). See [README.md](README.md), [CLAUDE.md](CLAUDE.md), [docs/reference/README.md](docs/reference/README.md), and [docs/reference/CLI_USER_GUIDE.md](docs/reference/CLI_USER_GUIDE.md).

## Commands (repo root, PowerShell)

- Env is `.venv/` (older docs saying `venv/` are stale). Never use global `python` or bare `pytest`.
- Tests: `.\.venv\Scripts\python.exe -m pytest -q`; single file/case: `.\.venv\Scripts\python.exe -m pytest tests/test_planner.py -k <name> -q`.
- Full-suite verification (clears the `-v --tb=short` in `addopts`, avoids cache/basetemp collisions): `.\.venv\Scripts\python.exe -m pytest -q -o addopts= -p no:cacheprovider --basetemp $env:TEMP\asta-tests-<guid>` (use a fresh GUID path per run).
- Lint: `ruff`/`black`/`mypy` are in the `[dev]` extra + `uv.lock` but may be absent from `.venv` (synced `--no-dev`); use `uv run --no-sync ruff check asta/ tests/` (line-length 100, py312, config in `pyproject.toml`). Run `uv lock --check` after touching dependencies.
- CLI: `.\.venv\Scripts\python.exe -m asta.cli --help`, or installed `asta` (`asta.cli:cli` in `pyproject.toml`). Keep the same CWD for the whole `project add → inspect → plan → approve → run → status → report` chain — state lives in `.asta/` under the CWD/workspace.
- Install: `.\.venv\Scripts\python.exe -m pip install -e ".[dev]"` or `uv sync --locked`.
- Dependencies are declared in BOTH `pyproject.toml` and `requirements.txt` (and they already drift, e.g. `rich` only in `requirements.txt`); check/update both when adding one.

## Docker & tests

- Build workers before claiming isolation/E2E results: base `docker build -t asta-worker:1.0 -f asta/worker/Dockerfile .` plus `:1.1` adapter images (`asta-worker-node:1.1`, `asta-worker-go:1.1`, `asta-worker-playwright:1.1`, `asta-worker-security:1.1`, `asta-worker-java:1.1`, `asta-worker-dotnet:1.1`).
- Docker-gated suites (`tests/test_gate_c_docker.py`, `tests/test_m2a_docker_e2e.py`, `tests/test_m2b_docker_e2e.py`, execution E2E) **skip** when the daemon or required images are missing — a skip means "unverified", not passed.
- A few Windows-only skips are expected (e.g. RLIMIT/host-isolation cases in `tests/test_sandbox_adversarial.py`, POSIX permission case in `tests/test_models.py`).

## Layout — what is real vs placeholder

- `asta/` is the only shipped package (setuptools `include = ["asta*"]`). Entry: `asta/cli.py` registers handlers from `asta/commands/`; core logic in `asta/*.py` (planner, evaluator, persistence, schema, scope, credentials…).
- `apps/api/`, `apps/web/` are empty Phase-3 placeholders (docstring/minimal stubs) — no runtime to extend yet. `apps/cli/main.py` wraps `asta.cli`, and `apps/mcp/server.py` is the live Phase 2 MCP stdio launcher delegating to `asta/mcp_server.py`.
- `asta/worker/Dockerfile` → `asta-worker:1.0` (verified pytest/Schemathesis path); M2a–M2c adapter `Dockerfile.*` build `:1.1` images (`asta-worker-node:1.1`, `asta-worker-go:1.1`, `asta-worker-playwright:1.1`, `asta-worker-security:1.1`, `asta-worker-java:1.1`, `asta-worker-dotnet:1.1`) — check `asta/adapters/manifest.py` and `docs/plans/current_plan.md` before assuming every adapter flag is finished.
- `polycalc/` and `ASTA_Smoke_Fixtures/` are separate demo/fixture projects with their own configs, not part of the `asta` package. **Never modify `polycalc/`** (`polycalc/backend/app.py` keeps intentional OpenAPI schema flaws). Point ASTA at one fixture project folder (e.g. `ASTA_Smoke_Fixtures/projects/passing_python`), never the parent.
- When searching, exclude local/generated state: `.venv/`, `.asta/`, `reports/`, `dist/`, `__pycache__/`, `work/`, `Other-Older-demo-ref-docs/`.

## Invariants — do not break

- **Deterministic verdicts only.** Pass/fail derives from tool output/exit codes and authoritative expectations (`asta/evaluator.py`); AI/LLM never decides verdicts, and AI-only expectations cannot produce `Passed`/`Failed`. Evaluator, adapters, worker, and `report --replay` stay AI-free.
- **Target code runs only in Docker.** The run path in `asta/worker/runner.py` uses `DockerSandbox` exclusively (`pull_policy="never"`, read-only source mount, separate outputs, network deny-by-default); never add a `SubprocessSandbox` fallback for target code, and never expose the Docker socket, host home, or host env into the worker.
- **Approval is bound** to project + plan revision + content hash + scope + execution spec. Run only explicitly approved scope; M1 intake is local folders only (no archives/remote Git). Don't broaden into browser/mobile/database/perf/security scanning without an approved scope change.
- Adapter commands come from allowlisted manifests (`asta/adapters/manifest.py`: fixed executables/flags, shell permanently disallowed) — extend the allowlist/manifest, don't build shell strings.
- Unmeasured coverage/mutation must be reported as `not measured`, never estimated.
- `asta.toml` (schema v1: `[project]`/`[scope]`/`[execution]`) holds config only — secrets go in credential references (env var / OS keyring / file, see `asta/credentials.py`), never literal values.
- Use Pydantic v2 models as models (not dicts) in `asta/`; keep new code typed (mypy `disallow_untyped_defs`).

## Docs worth reading before changing behavior

- `docs/reference/README.md` and `docs/plans/current_plan.md` — `v1.5.0` M1–M3a baseline, executed plan links (`docs/plans/executed-plans/last-implemented-plan.md`), and CLI workflow.
- `CLAUDE.md`, `docs/development/AGENTS.md`, `docs/development/CLAUDE.md`, `docs/reference/CLAUDE.md` — aligned environment, editing, and verification rules.
- `docs/stakeholder/decisions/RISKS_ASSUMPTIONS_OPEN_DECISIONS.md` — open decisions/release blockers; don't redistribute or claim release-ready status against it.
