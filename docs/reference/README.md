# ASTA - Autonomous Software Testing Platform (`v1.3.2`)

ASTA is a local-first, user-directed software testing platform. It inspects a project, identifies supported checks, builds a reviewable plan, runs approved checks in an isolated Docker worker, evaluates results deterministically, and produces evidence-backed reports.

## Current Verified Baseline (`v1.3.2` — M1 + M2a + M2b + M2c)

- **Environment:** Windows 11, Python `>=3.12` (`.venv/`), Docker Desktop with its WSL2 Linux engine, base image `asta-worker:1.0`, plus `:1.1` adapter images (`asta-worker-node:1.1`, `asta-worker-go:1.1`, `asta-worker-playwright:1.1`, `asta-worker-security:1.1`, `asta-worker-java:1.1`, `asta-worker-dotnet:1.1`).
- **Intake and Check Slices:** Local project folders (`--confirm-ownership`) and live URLs (`--black-box` + `--crawl`). Supported domains include Python (`pytest`), OpenAPI/HTTP (`schemathesis`, `httpx`), JS/TS (`vitest`/`jest`), Go (`go test`), Java (`junit`), .NET (`dotnet test`), browser UI/accessibility (`playwright` + `axe-core`), and offline security scanners (`semgrep`, `bandit`, `gitleaks`, `pip-audit`, `osv-scanner`).
- **Controlled Execution:** Workers use a read-only `/workspace/source:ro` mount, separate writable `/workspace/outputs:rw`, resource limits, and deny-by-default network policy (with scoped HTTP egress for authorized API/Playwright checks). Plans and approvals bind strictly to revision, scope, execution spec, and content hash.
- **Deterministic Verdicts:** Evaluation derives strictly from tool outputs and authoritative expectations (`asta/evaluator.py`); AI/LLM never decides pass/fail. Reports include consolidated/per-domain Markdown, versioned JSON (`1.0.0`), HTML, JUnit XML, SARIF, CSV, PDF, and `--replay` evidence verification.
- **Latest Recorded Test Suite (`v1.3.2`):** `479 passed, 22 skipped` on host `.venv\` without a running Docker daemon (the 22 skips reflect Docker-daemon and Windows-POSIX environment gates — Docker E2E suites require Docker Desktop running with built worker images). Test counts are point-in-time evidence and do not certify software as bug-free or release-ready.

## Developer setup (Windows)

This is a developer setup, not a signed installer or clean-machine release qualification.

### Prerequisites

- Windows 11 with WSL2
- Python 3.12.6
- Docker Desktop using the WSL2 Linux engine

### Installation

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"

docker info
docker build -t asta-worker:1.0 -f asta/worker/Dockerfile .
docker image inspect asta-worker:1.0 --format 'ImageID={{.Id}}'
.\.venv\Scripts\asta.exe --help
```

*(Note: older docs refer to `venv/`; the current repository checkout uses `.venv/`.)*

The locked runtime install/uninstall path was also verified in a disposable environment with `uv sync --locked --no-dev`. See the [deployment operations guide](../operations/DEPLOYMENT_OPERATIONS_GUIDE.md) for its limits.

## Typical CLI workflow

Use the same current working directory for all commands because ASTA stores workspace state relative to it. Only test projects you own or are authorized to assess. Review the target and plan before approving checks.

```powershell
.\.venv\Scripts\Activate.ps1
$project = 'D:\path\to\authorized-project'

asta project add $project --types unit,integration --confirm-ownership
asta project list
asta inspect $project
asta plan $project --types unit,integration --name unit-plan
asta approve $project --plan unit-plan
asta run $project --plan unit-plan --name run-1
asta status $project
asta report $project --run-id run-1 --format all
asta report $project --run-id run-1 --replay --json
```

Project scope can also be configured in `asta.toml`. `asta plan` supports `--target-url`, `--openapi-spec`, and `--sidecar` for explicitly scoped API checks. Additional `v1.0.0` CLI commands include `asta project update`, `archive`, `delete`, `asta test` (all-in-one shortcut), `asta init` (scaffolding config), `asta suggest` & `asta draft` (AI-free static gap analysis via `asta/ai/gap_analysis.py`), `asta diff` (run comparison), and `asta run --ci-mode` (`pr_summary.*` and `failure_bundle.json`). Report outputs cover Markdown, JSON (`1.0.0`), HTML, JUnit XML, SARIF, CSV, and PDF. Deletion removes ASTA-managed state and leaves the target source directory untouched. Use each command's `--help` for options, including `--json` and approval exclusions.

## Project layout

```text
README.md, CLAUDE.md, AGENTS.md, pyproject.toml, requirements.txt, uv.lock, LICENSE
asta/                   Core CLI, planning, adapters, evaluation, reporting, persistence, MCP, UI
asta/ai/                AI-free gap analysis/drafting (`gap_analysis.py`) + Ollama-first `LLMClient` (`provider.py`)
asta/commands/          CLI command handlers (`project`, `inspect`, `plan`, `approve`, `run`, `rerun`, `status`, `cancel`, `diff`, `report`, `test`, `init`, `suggest`, `draft`, `mcp`, `ui`)
asta/adapters/          `pytest`, `schemathesis`, `httpx`, `jest`/`vitest`, `go_test`, `junit`, `dotnet_test`, `playwright`, `playwright_crawler`, `security`
asta/worker/            Docker sandbox, egress proxy, env cache prep, sidecars, preflight, auth sessions, API & black-box Playwright workers
asta/ui/                Rich + prompt_toolkit interactive CLI shell (`asta` / `asta ui`)
apps/cli/               Entry-point wrapper re-exporting `asta.cli`
apps/mcp/               Live Phase 2 MCP stdio launcher (`asta mcp serve` / `apps/mcp/server.py`)
apps/api/               M3 REST API placeholder (stub)
apps/web/               M3 web UI placeholder (stub)
polycalc/               Untouchable multi-language demo fixture (FastAPI + React/Vitest + Go)
tests/                  Full pytest suite (unit, CLI, isolation, coverage, security, black-box, MCP, Docker E2E)
docs/                   Architecture specs, ADRs, implementation plans (`docs/plans/current_plan.md`), operations, and reference manuals
```

## Configuration and data

An optional `asta.toml` in the project root uses schema version 1. Its required sections are `[project]`, `[scope]`, and `[execution]`; M1 supports one worker per workspace. For example:

```toml
schema_version = 1

[project]
name = "my-project"
source = "."

[scope]
types = ["unit"]
risk_approval = "low"

[execution]
timeout_seconds = 60
max_workers = 1
```

ASTA stores run state in SQLite and evidence in a content-addressed artifact store. Credential settings use references (environment variable, OS keyring, or file where supported); do not put secret values in `asta.toml`.

## Verification

Run from the repository root with Docker available for live worker checks:

```powershell
$testBase = Join-Path $env:TEMP ("asta-tests-" + [guid]::NewGuid().ToString("N"))
.\.venv\Scripts\python.exe -m pytest -q -o addopts= -p no:cacheprovider --tb=short --basetemp $testBase
uv run --no-sync ruff check asta/ tests/
uv lock --check
```

The latest recorded host verification result (`v1.3.2` without Docker Desktop running) is **479 passed, 22 skipped**, covering unit, CLI, security, black-box, MCP, and interactive shell regression suites alongside 22 expected skips (5 Windows-only host skips plus Docker-gated E2E suites when the daemon is unavailable):

1. `tests/test_models.py::TestProjectIntakeValidation::test_permission_error` - POSIX permission behavior is not applicable on Windows.
2. `tests/test_sandbox_adversarial.py::TestSandboxAdversarial::test_host_file_access_denied` - full host-file isolation requires DockerSandbox on WSL2.
3. `tests/test_sandbox_adversarial.py::TestSandboxAdversarial::test_resource_limit_memory` - the `RLIMIT_AS` memory-limit check is unavailable in the Windows subprocess sandbox.
4. `tests/test_sandbox_adversarial.py::TestSandboxAdversarial::test_no_disk_write_outside_workdir` - full disk-write isolation requires DockerSandbox on WSL2.
5. `tests/test_sandbox_adversarial.py::TestSandboxAdversarial::test_no_symlink_escape` - the host did not support creating the required symlink.

The Docker Gate C tests separately exercise the worker isolation boundary on the Linux container runtime. Test counts and advisory scans are point-in-time evidence.

## Milestone status

- **M1a-M1d - COMPLETE FOR LOCAL DEVELOPMENT:** Planning and approval, isolated `pytest` and checked OpenAPI API execution, deterministic evaluation and reporting/replay, CLI lifecycle and JSON contracts, credential handling, and SQLite/artifact backup verification are implemented against the owner-approved local baseline.
- **Owner-approved baseline:** `asta` CLI, `asta.toml`, local-folder intake, Python 3.12.6, Windows with Docker Desktop/WSL2 and `asta-worker:1.0`, with Safe-class checks as the default. See the [owner decisions](../stakeholder/decisions/RISKS_ASSUMPTIONS_OPEN_DECISIONS.md).
- **Deferred until external publication/release:** ASTA's own license selection and formal legal/redistribution review. Do not redistribute ASTA before those steps.
- **Operations policy for local development:** Keep backups for 7 days; expiry is operator-managed and the period may be made editable later. Keep ASTA-managed project data until `asta project delete`. Backup/restore verifies database and artifact SHA-256 hashes. The full-workspace recovery drill is deferred.
- **Upgrade/rollback:** Qualification is deferred until a second release version exists.
- **External release sign-off:** Deferred, not granted. Remaining release and later-milestone policy items remain open where they apply.
- **M2–M6:** Planned in [`ASTA_M2_M6_IMPLEMENTATION_BACKLOG.md`](../planning/milestones/ASTA_M2_M6_IMPLEMENTATION_BACKLOG.md) (`M2` core/multi-language/oracles/gated AI → `M3` agent loops → `M4` parallel/API/UI/PR-Jira → `M5` full QA domains → `M6` mobile/packaging/SaaS `v3.0.0`).
- **M2c (`v1.3.0`–`v1.3.2`) Implemented:** Deterministic `SymbolContextExtractor`, Ollama-first `[ai]` `LLMClient` gateway (`allow_remote = false` default), NL scope normalization (`asta plan --nl`), Phase 2 MCP stdio server (`asta mcp serve` / `apps/mcp/server.py`), URL-only `--black-box` intake + sandboxed Playwright DOM crawler (`asta inspect --crawl`), `--spec` `RequirementOracle` ingestion, Rich/`prompt_toolkit` interactive shell (`asta` / `asta ui`), named plans/runs, `--openapi-spec auto`, `--import-spec`, Vitest `:ro` preload, Schemathesis header fix, subproject pytest assertion lookup, and loopback/shell UX fixes. Active remediation backlog is tracked in [docs/plans/current_plan.md](../plans/current_plan.md).

See the [CLI User Guide & Manual (`v1.3.2`)](CLI_USER_GUIDE.md) for the complete reference covering every command and flag. Also see the [M1 backlog](../planning/milestones/ASTA_M1_CLI_IMPLEMENTATION_BACKLOG.md), [M2–M6 completion backlog](../planning/milestones/ASTA_M2_M6_IMPLEMENTATION_BACKLOG.md), [implementation roadmap](../memory/implementation-roadmap.md), [traceability matrix](../architecture/specs/TRACEABILITY_MATRIX.md), [benchmark report](../testing/BUG_GARDEN_BENCHMARK_REPORT.md), and [open decisions](../stakeholder/decisions/RISKS_ASSUMPTIONS_OPEN_DECISIONS.md).

No automated test suite can prove an application is entirely defect-free.
