# AGENTS.md — ASTA

Local-first testing platform: inspect a project → reviewable plan → approved checks run in a Docker worker → deterministic evaluation → evidence/reports. Python ≥3.12, Windows-first (verified baseline: Win11 + Docker Desktop/WSL2). No root `README.md` (pyproject references one); canonical docs are `docs/reference/README.md` and `docs/reference/CLI_USER_GUIDE.md`.

## Commands (repo root, PowerShell)

- Env is `.venv/` (older docs saying `venv/` are stale). Never use global `python` or bare `pytest`.
- Tests: `.\.venv\Scripts\python.exe -m pytest -q`; single file/case: `.\.venv\Scripts\python.exe -m pytest tests/test_planner.py -k <name> -q`.
- Full-suite verification (clears the `-v --tb=short` in `addopts`, avoids cache/basetemp collisions): `.\.venv\Scripts\python.exe -m pytest -q -o addopts= -p no:cacheprovider --basetemp $env:TEMP\asta-tests-<guid>` (use a fresh GUID path per run).
- Lint: `ruff`/`black`/`mypy` are in the `[dev]` extra + `uv.lock` but may be absent from `.venv` (synced `--no-dev`); use `uv run --no-sync ruff check asta/ tests/` (line-length 100, py312, config in `pyproject.toml`). Run `uv lock --check` after touching dependencies.
- CLI: `.\.venv\Scripts\python.exe -m asta.cli --help`, or installed `asta`/`sta` (both → `asta.cli:cli` in `pyproject.toml`). Keep the same CWD for the whole `project add → inspect → plan → approve → run → status → report` chain — state lives in `.asta/` under the CWD/workspace.
- Install: `.\.venv\Scripts\python.exe -m pip install -e ".[dev]"` or `uv sync --locked`.
- Dependencies are declared in BOTH `pyproject.toml` and `requirements.txt` (and they already drift, e.g. `rich` only in `requirements.txt`); check/update both when adding one.

## Docker & tests

- Build the worker before claiming isolation/E2E results: `docker build -t asta-worker:1.0 -f asta/worker/Dockerfile .`
- Docker-gated suites (`tests/test_gate_c_docker.py`, execution E2E) **skip** when the daemon or `asta-worker:1.0` is missing — a skip means "unverified", not passed.
- A few Windows-only skips are expected (e.g. RLIMIT/host-isolation cases in `tests/test_sandbox_adversarial.py`, POSIX permission case in `tests/test_models.py`).

## Layout — what is real vs placeholder

- `asta/` is the only shipped package (setuptools `include = ["asta*"]`). Entry: `asta/cli.py` registers handlers from `asta/commands/`; core logic in `asta/*.py` (planner, evaluator, persistence, schema, scope, credentials…).
- `apps/mcp/`, `apps/api/`, `apps/web/` are empty placeholders (docstring-only stubs) — no runtime to extend yet. `apps/cli/main.py` is just a wrapper re-exporting `asta.cli`.
- `asta/worker/Dockerfile` → `asta-worker:1.0` (verified pytest/Schemathesis path); other `Dockerfile.*` + jest/go/junit/dotnet/playwright adapters are M2a scaffolds — check `asta/adapters/manifest.py` support levels before assuming a language works end-to-end.
- `polycalc/` and `ASTA_Smoke_Fixtures/` are separate demo/fixture projects with their own configs, not part of the `asta` package. Point ASTA at one fixture project folder (e.g. `ASTA_Smoke_Fixtures/projects/passing_python`), never the parent.
- When searching, exclude local/generated state: `.venv/`, `.asta/`, `reports/`, `dist/`, `__pycache__/`, `work/`, `Other-Older-demo-ref-docs/`.

## Invariants — do not break

- **Deterministic verdicts only.** Pass/fail derives from tool output/exit codes and authoritative expectations (`asta/evaluator.py`); AI/LLM never decides, and AI-only expectations cannot produce `Passed`/`Failed`. Evaluator, adapters, worker, and reporting stay AI-free.
- **Target code runs only in Docker.** The run path in `asta/worker/runner.py` uses `DockerSandbox` exclusively (`pull_policy="never"`, read-only source mount, separate outputs, network deny-by-default); never add a `SubprocessSandbox` fallback for target code, and never expose the Docker socket, host home, or host env into the worker.
- **Approval is bound** to project + plan revision + content hash + scope + execution spec. Run only explicitly approved scope; M1 intake is local folders only (no archives/remote Git). Don't broaden into browser/mobile/database/perf/security scanning without an approved scope change.
- Adapter commands come from allowlisted manifests (`asta/adapters/manifest.py`: fixed executables/flags, shell permanently disallowed) — extend the allowlist/manifest, don't build shell strings.
- Unmeasured coverage/mutation must be reported as `not measured`, never estimated.
- `asta.toml` (schema v1: `[project]`/`[scope]`/`[execution]`) holds config only — secrets go in credential references (env var / OS keyring / file, see `asta/credentials.py`), never literal values.
- Use Pydantic v2 models as models (not dicts) in `asta/`; keep new code typed (mypy `disallow_untyped_defs`).

## Docs worth reading before changing behavior

- `docs/reference/README.md` — what M1/M2a actually support, verified environment, CLI workflow.
- `docs/development/AGENTS.md`, `docs/development/CLAUDE.md`, `docs/reference/CLAUDE.md` — environment and constraint notes (env command advice differs between them; the commands above are the verified ones).
- `docs/stakeholder/decisions/RISKS_ASSUMPTIONS_OPEN_DECISIONS.md` — open decisions/release blockers; don't redistribute or claim release-ready status against it.
