# ASTA — Autonomous Software Testing Platform (`v2.0.0`)

ASTA is a local-first, user-directed testing platform that inspects projects statically, generates deterministic reviewable test plans, executes approved checks inside isolated Docker containers, evaluates results without AI verdicts, and produces evidence-backed reports.

- **Current Version:** `2.0.0` (Milestones **M1 + M2a–M2d + M3a–M3d + M4a** implemented; **M4b** next)
- **Runtime Baseline:** Windows 11 · Python `>= 3.12` (`.venv\`) · Docker Desktop / Linux containers (WSL2)
- **Documentation:** [Full Reference Overview](docs/reference/README.md) · [CLI User Guide (`v2.0.0`)](docs/reference/CLI_USER_GUIDE.md) · [All Commands Reference](docs/reference/ASTA_ALL_COMMANDS_REFERENCE.txt)
- **Agent Guides:** [CLAUDE.md](CLAUDE.md) · [AGENTS.md](AGENTS.md)

---

## Key Capabilities (`v2.0.0`)

- **Project Intake & Discovery:** Local project folders (`--confirm-ownership`) and live URLs (`--black-box`); static language/framework/route/symbol extraction (`asta inspect --context`, `--spec`, `--crawl`) with `.asta.toml` schema v1 config.
- **Single-API AI, Self-Healing, Exploratory, Triage & Isolated Fix (`M2d`–`M3d`):** Optional `asta ai setup` configures `.asta/ai.toml` for zero-flag `inspect`, `suggest`, `draft` (4-step pipeline + 6-category synthetic data factory + `--auto-heal`), `heal` (`ERROR`-only bounded repair in Docker with AST assertion-integrity and anti-mocking guardrails, halting immediately on `APP_BUG`), `explore` (bounded Docker Playwright explorer capturing findings, traces, and signed candidate `.spec.ts` drafts with `Inconclusive` verdict), `plan --propose-next` (proposing follow-up checks strictly as `Pending` recommendations until `--approve-recommendation`), `report` (cross-layer root-cause triage clusters, per-bug `bug-cards` Markdown/JSON exports, and evidence-cited `inferred` explanations that reject nonexistent artifact IDs), and opt-in `fix --allow-source-fix` (branch-isolated `app_bug` patches leaving the primary checkout untouched with Docker regression-gated `--export`), with `--no-ai` opt-out and `--replay` AI bypass.
- **Plan & Approval Binding:** Scope-, `--changed-since`-, and `--include-drafts`-filtered plans with revision, SHA-256 content & draft bundle hashes, and exact human approval binding (`asta plan`, `asta approve`, `asta test --allow-ai-drafts`), plus named plans.
- **Docker-Isolated Execution (`asta run`, `asta test`, `asta rerun`):**
  - Python (`pytest`), OpenAPI (`schemathesis`), HTTP assertions (`httpx`)
  - Polyglot support: JS/TS (`vitest`/`jest` with `:ro` preload), Go (`go test`), Java (`junit`), .NET (`dotnet test`)
  - Security scanners (`semgrep`, `bandit`, `gitleaks`, `pip-audit`, `osv-scanner`), Playwright browser UI/accessibility (`axe-core`) & black-box auditing, app + infra service sidecars, line/branch coverage & `[quality_gates]`
- **Deterministic Evaluation, Reporting & Interfaces:** AI-free verdicts (`asta/evaluator.py`), SHA-256 content-addressed artifacts + `--replay` (`json`, `markdown`, `html`, `junit`, `sarif`, `csv`, `pdf`), run diffs (`asta diff`), interactive Rich/`prompt_toolkit` shell (`asta` / `asta ui`), and Phase 2 MCP stdio server (`asta mcp serve` / `apps/mcp/server.py`).

---

## Quickstart (Windows PowerShell)

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"

docker build -t asta-worker:1.0 -f asta/worker/Dockerfile .
.\.venv\Scripts\python.exe -m asta.cli --help
```

Run tests and lint from repo root:

```powershell
$testBase = Join-Path $env:TEMP ("asta-tests-" + [guid]::NewGuid().ToString("N"))
.\.venv\Scripts\python.exe -m pytest -q -o addopts= -p no:cacheprovider --basetemp $testBase
uv run --no-sync ruff check asta/ tests/
```

See [docs/reference/README.md](docs/reference/README.md) and [docs/reference/CLI_USER_GUIDE.md](docs/reference/CLI_USER_GUIDE.md) for full setup, worker Dockerfiles, and CLI examples.
