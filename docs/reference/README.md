# ASTA - Autonomous Software Testing Platform (`v2.3.1`)

ASTA is a local-first, user-directed software testing platform. It inspects a project, identifies supported checks, builds a reviewable plan, runs approved checks in an isolated Docker worker, evaluates results deterministically, and produces evidence-backed reports.

## Current Verified Baseline (`v2.3.1` — M1 + M2a–M2d + M3a–M3d + M4a–M4c + M5a)

- **Environment:** Windows 11, host Python `>=3.12` (`.venv/`), Docker Desktop with its WSL2 Linux engine, base image `asta-worker:1.0` (worker Python `3.12` inside Linux containers), plus `:1.1` adapter images (`asta-worker-node:1.1`, `asta-worker-go:1.1`, `asta-worker-playwright:1.1`, `asta-worker-security:1.1`, `asta-worker-java:1.1`, `asta-worker-dotnet:1.1`).
- **Intake and Check Slices:** Local project folders (`--confirm-ownership`) and live URLs (`--black-box` + `--crawl`). Supported domains include Python (`pytest`), OpenAPI/HTTP (`schemathesis`, `httpx`), JS/TS (`vitest`/`jest`), Go (`go test`), Java (`junit`), .NET (`dotnet test`), browser UI/accessibility (`playwright` + `axe-core`), and offline security scanners (`semgrep`, `bandit`, `gitleaks`, `pip-audit`, `osv-scanner`).
- **Controlled Execution:** Workers use a read-only `/workspace/source:ro` mount, separate writable `/workspace/outputs:rw`, resource limits, and deny-by-default network policy (with scoped HTTP egress for authorized API/Playwright checks). Plans and approvals bind strictly to revision, scope, execution spec, and content hash.
- **Deterministic Verdicts:** Evaluation derives strictly from tool outputs and authoritative expectations (`asta/evaluator.py`); AI/LLM never decides pass/fail. Reports include consolidated/per-domain Markdown, versioned JSON (`1.0.0`), HTML, JUnit XML, SARIF, CSV, PDF, and `--replay` evidence verification.
- **Latest Recorded Test Suite (`v2.0.0` M4a):** Full host + live Docker run on `v2.0.0` recorded `591 passed, 6 skipped, 1 failed` before the `check_id` hash fix (`{run_id}:{idx}:{c.key}:{c.capability_id}`), followed by `16 passed` across `test_m1_bug_garden_e2e.py`, `test_m4a_parallel_worker_pool.py`, `test_m4a_docker_e2e.py`, and `test_execution_e2e.py` (`0` leaked `asta-` networks; `6` Windows-host/symlink skips). Prior `3dccc11` (`v1.8.0`) live Docker E2E recorded `57 passed, 1 skipped` (`0` leaked `asta-` networks). Test counts are point-in-time evidence and do not certify software as bug-free or release-ready.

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

Project scope can also be configured in `asta.toml`. `asta plan` supports `--target-url`, `--openapi-spec`, and `--sidecar` for explicitly scoped API checks. Additional CLI commands include `asta project update`, `archive`, `delete`, `asta test` (all-in-one shortcut), `asta init` (scaffolding config), `asta suggest` & `asta draft` (static gap analysis via `asta/ai/gap_analysis.py`, auto-enhancing with AI when `.asta/ai.toml` is enabled; pass `--no-ai` to force AI-free), `asta ai` (`setup`/`status`/`disable`), `asta explore`, `asta heal`, `asta fix --allow-source-fix`, `asta diff` (run comparison), and `asta run --ci-mode` (`pr_summary.*` and `failure_bundle.json`). Report outputs cover Markdown, JSON (`1.0.0`), HTML, JUnit XML, SARIF, CSV, PDF, and `--format bug-cards`. Deletion removes ASTA-managed state and leaves the target source directory untouched. Use each command's `--help` for options, including `--json` and approval exclusions.

## Project layout

```text
README.md, CLAUDE.md, AGENTS.md, pyproject.toml, requirements.txt, uv.lock, LICENSE
asta/                   Core CLI, planning, adapters, evaluation, AI-free triage (`triage.py`), draft manifest (`draft_manifest.py`), reporting, persistence, MCP, UI
asta/ai/                Gap analysis (`gap_analysis.py`), 4-step synthesis (`generator.py`), self-healing (`healer.py`), exploratory browser agent (`explorer.py`), AI triage explanation (`triage.py` re-exporting `asta.triage`), opt-in branch-isolated fixer (`fixer.py`), synthetic data (`data_factory.py`), advisory (`advisor.py`), single-API `LLMClient` (`provider.py`)
asta/commands/          CLI command handlers (`project`, `ai`, `inspect`, `plan`, `approve`, `run`, `rerun`, `status`, `cancel`, `diff`, `report`, `test`, `init`, `suggest`, `draft`, `explore`, `fix`, `heal`, `mcp`, `ui`)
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

The latest recorded verification (`v2.0.0` M4a, host + live Docker Desktop) is **`591 passed, 6 skipped, 1 failed`** before the 1-line `check_id` collision fix in `asta/worker/runner.py`, followed by **`16 passed`** on the targeted re-run (`test_m1_bug_garden_e2e.py`, `test_m4a_parallel_worker_pool.py`, `test_m4a_docker_e2e.py`, `test_execution_e2e.py`, `0` leaked `asta-` networks). The `6` skips are Windows-host/symlink constraints (including `tests/test_m2d_draft_approval_and_execution.py:348`):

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

- **M2d (`v1.4.0`) Implemented:** Single-API workspace `.asta/ai.toml` config (`asta ai setup|status|disable`) with zero-flag auto-AI and `--no-ai`/`--model`, 6-category synthetic data factory, 4-step `DraftGenerator` (`--focus`, `--max-files`, `--generate-drafts`) with `draft_manifest.json` SHA-256 verification, hash-bound `--include-drafts` (`asta plan`/`approve`/`test --allow-ai-drafts`) executing inside read-only `/workspace/drafts:ro`, advisory `recommend_plan_with_ai` & Markdown/HTML `diagnose_report_with_ai` (AI forced OFF on `--replay`), and shell/MCP parity (`asta_test`).
- **M3a (`v1.5.0`) Implemented:** Bounded `SelfHealingEngine` (`asta heal`, `asta draft --ai --auto-heal`), `WorkerRunner.execute_draft_diagnostic()` inside `DockerSandbox`, AST assertion-integrity and SUT anti-mocking guardrails (`ASTA-301`, `ASTA-302`), `resign_draft_dir()`, `/heal` shell parity, and `asta_heal` MCP tool.
- **M3b (`v1.6.0`) Implemented:** Bounded exploratory Playwright browser agent (`asta explore`, `asta/ai/explorer.py`, `asta-worker-playwright:1.1`, `Inconclusive` verdict + signed candidate `.spec.ts` drafts) and iterative `Observe → Propose Next Plan` loop (`asta plan --propose-next --from-run`, `asta approve --approve-recommendation` / `--decline-recommendation`) with `/explore` shell & `asta_explore`/`asta_plan`/`asta_approve` MCP parity (`ASTA-303`, `ASTA-304`).
- **M3c (`v1.7.0`) Implemented:** Cross-layer root-cause triage (`asta/ai/triage.py`, `build_triage_report`), standalone `--format bug-cards` (`bug_cards.json`, `bug_cards.md`, `bug_card_<bug_id>.md`), Markdown/HTML/SARIF triage panels, `asta status --run-id` triage summary, `asta_report` MCP parity, and strictly evidence-cited `explain_triage_with_ai` rejecting nonexistent citations (`ASTA-305`, `ASTA-306`).
- **M3d (`v1.8.0`) Implemented:** Opt-in branch-isolated `asta fix --allow-source-fix` (`asta/ai/fixer.py`, `asta/commands/fix.py`, `WorkerRunner.execute_source_fix_regression()`), preserving the primary source checkout hash, restricting edits to confirmed `app_bug` findings, blocking export unless Docker regression checks pass, with `/fix` shell and `asta_fix` MCP parity (`ASTA-307`, `ASTA-308`). Active planning and archive pointers live in [docs/plans/current_plan.md](../plans/current_plan.md).

See the [CLI User Guide & Manual (`v2.3.1`)](CLI_USER_GUIDE.md) for the complete reference covering every command and flag. Also see the [M1 backlog](../planning/milestones/ASTA_M1_CLI_IMPLEMENTATION_BACKLOG.md), [M2–M6 completion backlog](../planning/milestones/ASTA_M2_M6_IMPLEMENTATION_BACKLOG.md), [implementation roadmap](../memory/implementation-roadmap.md), [traceability matrix](../architecture/specs/TRACEABILITY_MATRIX.md), [benchmark report](../testing/BUG_GARDEN_BENCHMARK_REPORT.md), and [open decisions](../stakeholder/decisions/RISKS_ASSUMPTIONS_OPEN_DECISIONS.md).

No automated test suite can prove an application is entirely defect-free.
