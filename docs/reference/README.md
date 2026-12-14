# ASTA - Autonomous Software Testing Platform

ASTA is a local-first, user-directed software testing platform. It inspects a project, identifies supported checks, builds a reviewable plan, runs approved checks in an isolated worker, evaluates results deterministically, and produces evidence-backed reports.

## What M1 verifies

- **Verified environment:** Windows 11, Python 3.12.6, Docker Desktop 29.8.1 with its WSL2 Linux engine, and worker image `asta-worker:1.0`. This is a tested environment tuple, not a claim of broad platform support or guaranteed hostile-code containment.
- **Local intake and check slices:** M1 accepts local project folders only; archives and remote Git URLs are unsupported. Scope is selected with CLI flags or `asta.toml`. Supported checks are Python unit/integration tests through `pytest` and checked OpenAPI API tests through Schemathesis and HTTPX, subject to applicability and approval.
- **Controlled execution:** The supported worker uses a read-only source mount, separate output workspace, resource limits, and deny-by-default network policy. Plans and approvals are tied to their exact revision and content hash.
- **Deterministic results:** The evaluator uses test output and authoritative expectations; AI/LLM does not select approvals or decide pass/fail in M1. Reports include per-domain Markdown, consolidated Markdown, versioned JSON, and evidence verification through replay.
- **Latest recorded suite (2026-12-02):** `283 passed, 5 skipped, 0 failed` (288 collected; 2,700 warnings). The five skips are documented below. The test result does not prove the whole project bug-free, secure, compliant, or release-ready.

M1 is a local Python/pytest and checked OpenAPI API testing slice. Browser, mobile, database, performance, broad security scanning, autonomous fixes, and general AI testing are not M1 features.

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
.\venv\Scripts\Activate.ps1
$project = 'D:\path\to\authorized-project'

asta project add $project --types unit,integration --confirm-ownership
asta inspect $project
asta plan $project --types unit,integration
asta approve $project
asta run $project
asta status $project
asta report $project --run-id '<run-id>' --format all
asta report $project --run-id '<run-id>' --replay --json
```

Project scope can also be configured in `asta.toml`. `asta plan` supports `--target-url`, `--openapi-spec`, and `--sidecar` for explicitly scoped API checks. Additional `v1.0.0` CLI commands include `asta project update`, `archive`, `delete`, `asta test` (all-in-one shortcut), `asta init` (scaffolding config), `asta suggest` & `asta draft` (AI-free static gap analysis via `asta/ai/gap_analysis.py`), `asta diff` (run comparison), and `asta run --ci-mode` (`pr_summary.*` and `failure_bundle.json`). Report outputs cover Markdown, JSON (`1.0.0`), HTML, JUnit XML, SARIF, CSV, and PDF. Deletion removes ASTA-managed state and leaves the target source directory untouched. Use each command's `--help` for options, including `--json` and approval exclusions.

## Project layout

```text
pyproject.toml, requirements.txt, uv.lock, LICENSE
asta/                   Shared CLI, planning, adapters, evaluation, reporting, persistence
asta/ai/                AI-free static gap analysis & starter draft templates (v1.0.0)
asta/commands/          CLI command handlers (`test`, `init`, `suggest`, `draft`, `diff`, core lifecycle)
asta/adapters/          pytest, schemathesis, httpx (verified) + jest/go/junit/dotnet/playwright (M2a scaffolds)
asta/worker/            Docker worker, sandbox, egress controls, sidecar scaffolds, worker runners
apps/cli/               Entry-point wrapper for the shared CLI
apps/mcp/               M2 placeholder; not a completed interface
apps/api/               M3 REST API placeholder
apps/web/               M3 web UI placeholder
polycalc/               Multi-language demo app (FastAPI + React/Vitest + Go + docker-compose)
tests/                  Unit, integration, CLI, Docker isolation, and E2E tests
docs/                   Architecture specs, ADRs, milestone backlogs, operations, and release evidence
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
.\venv\Scripts\python.exe -m pytest -q -o addopts= -p no:cacheprovider --tb=short --basetemp $testBase
.\venv\Scripts\ruff.exe check asta/ tests/
.\venv\Scripts\uv.exe lock --check
```

The latest recorded full-suite result is **283 passed, 5 skipped, 0 failed** (288 collected; 2,700 warnings). The five skips were:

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
- **M2c (`v1.3.0`) Implemented:** Deterministic `SymbolContextExtractor`, Ollama-first `[ai]` `LLMClient` gateway (`allow_remote = false` default), NL scope normalization (`asta plan --nl`), Phase 2 MCP stdio server (`asta mcp serve` / `apps/mcp/server.py`), URL-only `--black-box` intake + sandboxed Playwright DOM crawler (`asta inspect --crawl`), and `--spec` `RequirementOracle` ingestion.

See the [CLI User Guide & Manual (`v1.3.0`)](CLI_USER_GUIDE.md) for the complete reference covering every command and flag. Also see the [M1 backlog](../planning/milestones/ASTA_M1_CLI_IMPLEMENTATION_BACKLOG.md), [M2–M6 completion backlog](../planning/milestones/ASTA_M2_M6_IMPLEMENTATION_BACKLOG.md), [traceability matrix](../architecture/specs/TRACEABILITY_MATRIX.md), [benchmark report](../testing/BUG_GARDEN_BENCHMARK_REPORT.md), and [open decisions](../stakeholder/decisions/RISKS_ASSUMPTIONS_OPEN_DECISIONS.md).

No automated test suite can prove an application is entirely defect-free.
