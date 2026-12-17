# ASTA — Autonomous Software Testing Platform (`v1.3.2`)

ASTA is a local-first, user-directed testing platform that inspects projects statically, generates deterministic reviewable test plans, executes approved checks inside isolated Docker containers, evaluates results without AI verdicts, and produces evidence-backed reports.

- **Current Version:** `1.3.2` (Milestones **M1 + M2a + M2b + M2c** implemented; **M3** next)
- **Runtime Baseline:** Windows 11 · Python `>= 3.12` (`.venv\`) · Docker Desktop / Linux containers (WSL2)
- **Documentation:** [Full Reference Overview](docs/reference/README.md) · [CLI User Guide (`v1.3.2`)](docs/reference/CLI_USER_GUIDE.md) · [All Commands Reference](docs/reference/ASTA_ALL_COMMANDS_REFERENCE.txt)
- **Agent Guides:** [CLAUDE.md](CLAUDE.md) · [AGENTS.md](AGENTS.md)

---

## Key Capabilities (`v1.3.2`)

- **Project Intake & Discovery:** Local project folders (`--confirm-ownership`) and live URLs (`--black-box`); static language/framework/route/symbol extraction (`asta inspect --context`, `--spec`, `--crawl`) with `.asta.toml` schema v1 config.
- **Plan & Approval Binding:** Scope- and `--changed-since`-filtered plans with revision, content hash, and exact approval binding (`asta plan`, `asta approve`), plus named plans and optional `[ai]` NL scope normalization (`--nl`).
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
