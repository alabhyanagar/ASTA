# ASTA CLI User Guide & Command Manual

**Latest ASTA Version:** `v2.6.0` *(Package metadata: `asta 2.6.0` · Milestone baseline: `M1 + M2a–M2d + M3a–M3d + M4a Parallel Pool + M4b REST API & Web UI + M4c PR/Issue Sync + M5a Visual Regression & Cross-Browser Matrix`)*  
**CLI Entrypoints:** `asta` (`python -m asta.cli`)  
**Required Runtime:** Host Python `>= 3.12` (`.venv/`), Docker Desktop / Linux Docker Engine (worker containers run Python `3.12` inside `asta-worker:1.0`)

---

## Table of Contents

1. [Overview & How ASTA Works](#1-overview--how-asta-works)
2. [Quick Reference: Which Command Should I Use?](#2-quick-reference-which-command-should-i-use)
3. [Common End-to-End Workflows](#3-common-end-to-end-workflows)
4. [Global Behavior, Exit Codes & `--json` Contract](#4-global-behavior-exit-codes--json-contract)
5. [Root Entrypoint & Group Commands](#5-root-entrypoint--group-commands)
   - [`asta` & `asta ui`](#asta--asta-ui)
   - [`asta ai`](#asta-ai)
   - [`asta project`](#asta-project)
6. [Project Lifecycle Commands](#6-project-lifecycle-commands)
   - [`asta project add`](#asta-project-add)
   - [`asta project list`](#asta-project-list)
   - [`asta project update`](#asta-project-update)
   - [`asta project archive`](#asta-project-archive)
   - [`asta project delete`](#asta-project-delete)
7. [Discovery, Configuration & Gap Analysis Commands](#7-discovery-configuration--gap-analysis-commands)
   - [`asta inspect`](#asta-inspect)
   - [`asta init`](#asta-init)
   - [`asta suggest`](#asta-suggest)
   - [`asta draft`](#asta-draft)
   - [`asta explore`](#asta-explore)
   - [`asta fix`](#asta-fix)
   - [`asta heal`](#asta-heal)
8. [Planning & Approval Commands](#8-planning--approval-commands)
   - [`asta plan`](#asta-plan)
   - [`asta approve`](#asta-approve)
9. [Test Execution & Control Commands](#9-test-execution--control-commands)
   - [`asta test`](#asta-test)
   - [`asta run`](#asta-run)
   - [`asta rerun`](#asta-rerun)
   - [`asta status`](#asta-status)
   - [`asta cancel`](#asta-cancel)
10. [Reporting & Comparison Commands](#10-reporting--comparison-commands)
    - [`asta report`](#asta-report)
    - [`asta defects` (G4)](#asta-defects-g4--case-linked-defect-reports)
    - [`asta retest` (G4)](#asta-retest-g4--rerun-failed-cases-only)
    - [`asta diff`](#asta-diff)
    - [`asta mcp serve`](#asta-mcp-serve)
    - [`asta serve`](#asta-serve)
    - [`asta publish`](#asta-publish)
    - [`asta baseline`](#asta-baseline)
11. [Black-Box Web/API & Manual Web-Page Testing Guide (`v1.8.0`)](#11-black-box-webapi--manual-web-page-testing-guide-v180)
    - [Testing `polycalc` End-to-End (Live API + React UI)](#testing-polycalc-end-to-end-live-api--react-ui)
    - [Testing Any Web Page with Manual Playwright Scripts (`codegen` -> `--import-spec`)](#testing-any-web-page-with-manual-playwright-scripts-codegen----import-spec)
12. [Appendix A: `asta.toml` Configuration Reference](#12-appendix-a-astatoml-configuration-reference)
13. [Appendix B: Supported Docker Worker Images & Sidecars](#13-appendix-b-supported-docker-worker-images--sidecars)
14. [Appendix C: Troubleshooting](#14-appendix-c-troubleshooting)

---

## 1. Overview & How ASTA Works

ASTA (**Autonomous Software Testing Platform**) is a local-first CLI tool that inspects software repositories, builds deterministic test plans, enforces explicit ownership and check approvals, executes test suites inside locked-down Docker containers, and saves evidence-backed reports without modifying your target source code.

### Key Concepts to Know Before Running Commands

- **Workspace directory vs. Target project directory:**  
  ASTA stores its database (`.asta/asta.db`), project registrations, plans, approvals, dependency caches (`.asta/env_cache/`), and generated reports (`reports/<run_id>/`) inside **your current working directory** (`workspace_path`). Run all commands for a workflow from the same workspace directory, and pass `<path>` pointing to the local repository you want to test.
- **Zero mutation of target source:**  
  Target repositories are mounted read-only (`/workspace/source:ro`) inside worker containers. Commands such as `project delete` remove only ASTA's workspace metadata and reports, never your source files.
- **Explicit two-phase or one-shot workflows:**  
  - **Controlled / Audited workflow:** `project add` → `plan` → `approve` → `run` → `report` / `diff`
  - **Quick developer workflow:** `asta test <path>` (automatically initializes if needed, plans, approves, runs, and writes reports in one command)
- **Non-interactive / Automation mode (`--json`):**  
  Passing `--json` emits a single JSON envelope to `stdout` and never blocks on interactive prompts (for example, `project add --json` and `test --json` require `--confirm-ownership`, and `project delete --json` requires `--confirm-delete`).

---

## 2. Quick Reference: Which Command Should I Use?

| Goal | Command to Run | Notes |
|---|---|---|
| Launch interactive terminal shell (TUI) | `asta` (in TTY) or `asta ui [path]` | Interactive slash commands (`/projects`, `/plans`, `/runs`, `/diff`), autocomplete, and live status bar. |
| Show CLI help | `asta --help` or `asta -h` | Works on every command/subcommand. |
| List all registered projects | `asta project list` | Shows project ID, status, mode, active plan revision, and run count. |
| Quick all-in-one local test run | `asta test <path>` | Inspects, auto-registers (with ownership confirmation), plans, approves, runs, and reports. |
| Register a repository explicitly | `asta project add <path>` | Required before step-by-step `plan` / `approve` / `run`. |
| Inspect detected stack/frameworks without registering | `asta inspect <path>` | Deterministic, fast, read-only check of languages & manifests. |
| Generate an `asta.toml` (or legacy YAML/JSON) starter config | `asta init [path]` | Writes `asta.toml` by default into the target project folder. |
| Find missing test coverage areas | `asta suggest <path>` | Static gap analysis; auto-uses AI when `.asta/ai.toml` is enabled (`--no-ai` forces AI-free). |
| Generate starter draft test files for review | `asta draft <path>` | Writes template drafts to `.asta/drafts/` (or `--output-dir`). |
| Create or update a versioned execution plan | `asta plan <path>` | Computes content-hashed checks, commands, limits, and network policy. |
| Review and approve checks before execution | `asta approve <path>` | Binds approval to the exact plan revision hash. |
| Execute the currently approved plan | `asta run <path>` | Runs approved checks inside Docker containers and generates reports. |
| Execute checks with CI exit thresholds & PR summary | `asta run <path> --ci-mode` | Writes `pr_summary.json` / `pr_summary.md` and `failure_bundle.json` on failures. |
| Re-run a project or quarantine flaky checks | `asta rerun <path>` | Preserves prior run history; add `--flake-check` to re-run only flaky checks. |
| Check latest run or list run history | `asta status [path] [--list]` | Reads persisted SQLite + JSON state; `--list` displays Run Names and Run IDs. |
| Stop an active run cleanly | `asta cancel [path]` | Stops container, marks unstarted checks `Skipped`, verifies cleanup. |
| Export or replay run reports (`markdown`, `json`, `html`, `junit`, `sarif`, `csv`, `pdf`) | `asta report [path]` | Add `--replay --run-id <id>` to rebuild reports & verify stored evidence. |
| Compare two runs for regressions or speed changes | `asta diff <run_a> <run_b>` | Highlights regressions, fixed checks, new/resolved flaky tests, and duration deltas. |
| Change registered scope, risk level, timeouts, or status | `asta project update <path> ...` | Reactivates archived projects (`--status active`) or updates limits/scope. |
| Lock a project to read-only history | `asta project archive <path>` | Blocks new plans/runs while keeping `status` and `report` readable. |
| Remove all ASTA state for a project | `asta project delete <path>` | Deletes `.asta/` project state & matching reports; keeps target code untouched. |

---

## 3. Common End-to-End Workflows

### Workflow A: Fast One-Shot Local Run (`asta test`)

Use when you want to test a repository right away without running `project add`, `plan`, and `approve` manually:

```powershell
# Run default unit + integration tests on a local folder
asta test D:\path\to\repo --confirm-ownership

# Preview the generated plan without starting Docker containers
asta test D:\path\to\repo --confirm-ownership --dry-run

# Run only a single test level or scope
asta test D:\path\to\repo --level unit --fail-fast
```

### Workflow B: Controlled / Audited Pipeline (`add` → `plan` → `approve` → `run` → `report`)

Use in CI, formal QA reviews, API/sidecar testing, or whenever you want to inspect the exact command lines and exclusions before execution:

```powershell
# 1. Register project and confirm ownership
asta project add D:\path\to\repo --types "unit,integration" --risk-approval low --confirm-ownership

# 2. Inspect detected language, frameworks, manifests, and build/test commands
asta inspect D:\path\to\repo

# 3. Generate a deterministic, hashed execution plan
asta plan D:\path\to\repo --types "unit,integration"

# 4. Review plan checks (non-mutating preview) and then approve
asta approve D:\path\to\repo --show-plan
asta approve D:\path\to\repo --confirm-all

# 5. Execute checks in isolated Docker worker containers
asta run D:\path\to\repo

# 6. Check run status or export specific report formats
asta status D:\path\to\repo
asta report D:\path\to\repo --format markdown,json,sarif
```

### Workflow C: Testing an API or Service with Ephemeral Sidecars

Use when integration, API, or system tests need a locally booted app server (`--sidecar`) and/or backing containers (`--service-sidecar`):

```powershell
asta project add D:\path\to\api-repo --types "unit,api,integration" --risk-approval medium --confirm-ownership

asta plan D:\path\to\api-repo `
  --types "unit,integration,api" `
  --openapi-spec openapi.yaml `
  --sidecar `
  --start-cmd "uvicorn app:app --host 0.0.0.0 --port 8000" `
  --health-url /health `
  --sidecar-port 8000 `
  --service-sidecar postgres,redis

asta approve D:\path\to\api-repo --confirm-all
asta run D:\path\to\api-repo --ci-mode
```

### Workflow D: Diagnosing Coverage Gaps, Flakes, and Regressions

```powershell
# Identify missing test layers and draft templates
asta suggest D:\path\to\repo
asta draft D:\path\to\repo --output-dir .\drafts-review

# Quarantine flaky checks after a run
asta rerun D:\path\to\repo --flake-check

# Compare baseline run against latest run
asta diff run_abc123 run_def456 --project D:\path\to\repo
```

---

## 4. Global Behavior, Exit Codes & `--json` Contract

### Exit Codes

| Exit Code | Meaning | Typical Triggers |
|---:|---|---|
| `0` | Success | Command completed and all executed checks passed (or metadata/report command succeeded). |
| `1` | Test failures | Run completed with failed checks or error/partial failure outcomes. |
| `2` | Blocked / Invalid usage / Not found | Missing project (`asta project add` needed), missing path, unconfirmed ownership in `--json` mode, stale or unapproved plan, archived project write attempt, invalid flags, no active run to cancel, or Docker/selector preflight failure. |
| `3` | Cancelled | Run stopped via `asta cancel` (or blocked/unsupported conditions under `asta run --ci-mode`). |
| `4` | Internal error | Unexpected unhandled runtime exception inside CLI dispatch. |

> **Note on `asta run --ci-mode`:** In addition to writing `pr_summary.json` and `pr_summary.md` under `reports/<run_id>/`, `--ci-mode` maps exit codes as `0` (all passed), `1` (failed check or `[quality_gates]` breach), `2` (flaky or error checks), or `3` (blocked or unsupported checks).

### Structured `--json` Envelope

Every command supports `--json`. When enabled:
- Exactly one JSON object is written to `stdout`.
- Interactive prompts are never shown (missing required inputs or confirmations exit immediately with code `2`).
- Schema (`CLI_JSON_SCHEMA_VERSION = "1.0.0"`):

```json
{
  "schema_version": "1.0.0",
  "command": "plan",
  "status": "created",
  "exit_code": 0,
  "data": {},
  "error": null
}
```

On failure, `"error"` contains `{"code": "<error_code>", "message": "<details>"}`.

---

## 5. Root Entrypoint & Group Commands

### `asta` & `asta ui`

Root CLI group (`ASTA - Autonomous Software Testing Platform`). Running `asta` with no subcommand inside an interactive terminal (TTY) launches ASTA's Antigravity / Claude Code-inspired interactive terminal UI (`asta ui`); in non-TTY / scripted environments or with `--help`, it prints standard CLI help.

- **Interactive UI Slash Commands:** `/projects`, `/add`, `/inspect`, `/plans`, `/plan`, `/approve`, `/run`, `/rerun`, `/test`, `/runs`, `/status`, `/diff`, `/report`, `/cancel`, `/suggest`, `/draft`, `/explore`, `/fix`, `/heal`, `/ai`, `/init`, `/mcp`, `/clear`, `/help`, `/exit`
- **Syntax:**
  ```text
  asta [COMMAND] [ARGS]...
  asta ui [PROJECT_PATH]
  ```
- **Options:**
  - `-h`, `--help` — Show root help text listing all subcommands and exit.
- **Examples:**
  ```powershell
  asta
  asta ui D:\repos\my-app
  asta --help
  ```

---

### `asta project`

Command group for managing project registrations and lifecycle state inside ASTA's workspace database.

- **When to use:** When creating, listing, updating, archiving, or deleting an ASTA project entry (without running tests directly).
- **Syntax:**
  ```text
  asta project <subcommand> [ARGS]...
  ```
- **Subcommands:** `add`, `list`, `update`, `archive`, `delete`
- **Options:**
  - `-h`, `--help` — Show `project` group help.

---

## 6. Project Lifecycle Commands

### `asta project add`

**Purpose:** Register a local project folder into the current workspace, run static inspection, confirm ownership/authorization, and optionally persist an initial test scope and risk approval ceiling.

- **When to use:** As the first step in a controlled workflow (`add` → `plan` → `approve` → `run`), or whenever registering a new repository or authorized web target URL (`--black-box`) in a workspace. Do **not** pass remote Git URLs (`git@`, `ssh://`) or archive files (`.zip`/`.tar`). Use `--black-box` exclusively for authorized live HTTP(S) web targets (`project add --black-box` never sends live traffic).
- **Syntax:**
  ```text
  asta project add PATH [OPTIONS]
  ```
- **Arguments:**
  - `PATH` *(required, text)* — Local filesystem path to the project root directory, OR an HTTP(S) target URL when `--black-box` is passed.
- **Options:**
  - `--black-box` *(flag, M2c)* — Register an authorized HTTP(S) web URL without local source directories (non-executing).
  - `--risk-approval [low|medium|high|critical]` — Set the project's allowed check risk ceiling (defaults to config/`low` if unset).
  - `--types TEXT` *(repeatable)* — Select initial scope types (repeatable or comma-separated, e.g., `--types "unit,integration"` or `--types unit --types api`). Valid taxonomy types include `unit`, `integration`, `api`, `regression`, `system`, `ui`, `accessibility`, `security`, etc.
  - `--confirm-ownership` *(flag)* — Explicitly confirm you own or are authorized to test the target repository/URL without interactive prompting (**required** when `--json` is used).
  - `--storage-state-ref TEXT` — Credential reference (`env:NAME` or `os-keyring:SERVICE:ACCOUNT`) for Playwright `storageState` auth (stored under `[auth]` in the project's `asta.toml`, never literal secrets).
  - `--json` *(flag)* — Emit structured JSON (`command: "project.add"`, `status: "created"`).
  - `-h`, `--help` — Show command help.
- **Examples:**
  ```powershell
  # Interactive ownership prompt
  asta project add D:\repos\my-app --types "unit,integration"

  # Non-interactive / scriptable registration
  asta project add D:\repos\my-app --types "unit,integration,api" --risk-approval medium --confirm-ownership --json

  # URL-only black-box intake (M2c)
  asta project add https://staging.example.com --black-box --confirm-ownership --types api --json
  ```

---

### `asta project list`

**Purpose:** List all ASTA projects registered in the current workspace along with their IDs, lifecycle status (`active`/`archived`), intake mode, active plan revision, and saved run counts.

- **Syntax:**
  ```text
  asta project list [OPTIONS]
  ```
- **Options:**
  - `--status [active|archived|all]` *(default: `all`)* — Filter listed projects by lifecycle status.
  - `--json` *(flag)* — Emit structured JSON (`command: "project.list"`).
  - `-h`, `--help` — Show command help.
- **Examples:**
  ```powershell
  asta project list
  asta project list --status active --json
  ```

---

### `asta project update`

**Purpose:** Update a registered project's display name, test scope types, risk approval ceiling, default execution timeout, maximum worker count, or lifecycle status (`active` / `archived`).

- **When to use:**
  - To reactivate an archived project (`--status active`) so plans and runs can resume.
  - To change `--types`, `--risk-approval`, `--timeout-seconds`, `--max-workers`, or `--name` without deleting project history.
  - *Note:* Changing `--types` or `--risk-approval` automatically invalidates any prior approval bindings; run `asta plan` and `asta approve` afterward before running tests. At least one update flag must be supplied.
- **Syntax:**
  ```text
  asta project update [PATH] [OPTIONS]
  ```
- **Arguments:**
  - `PATH` *(optional, text)* — Path (or identifier) of the registered project. Prompts interactively if omitted unless `--json` is set (which requires `PATH`).
- **Options:**
  - `--name TEXT` — Update the project display name (must be non-empty).
  - `--types TEXT` *(repeatable)* — Replace project scope test types (repeatable or comma-separated).
  - `--risk-approval [low|medium|high|critical]` — Update required risk approval ceiling (case-insensitive).
  - `--timeout-seconds INTEGER` — Update default execution timeout in seconds (must be `> 0`).
  - `--max-workers INTEGER` — Update maximum worker count (must be `> 0`).
  - `--status [active|archived]` — Set lifecycle status (`active` or `archived`).
  - `--storage-state-ref TEXT` — Credential reference (`env:NAME` or `os-keyring:SERVICE:ACCOUNT`) for Playwright `storageState` auth (invalidates prior approval bindings until replanned).
  - `--json` *(flag)* — Emit structured JSON (`command: "project.update"`, `status: "updated"`).
  - `-h`, `--help` — Show command help.
- **Examples:**
  ```powershell
  asta project update D:\repos\my-app --types "unit,integration,api" --risk-approval high
  asta project update D:\repos\my-app --timeout-seconds 600 --max-workers 2
  asta project update D:\repos\my-app --status active
  ```

---

### `asta project archive`

**Purpose:** Mark a registered project as `archived` (read-only historical mode).

- **When to use:** When a repository is retired or frozen and you want to preserve its SQLite history, audit trail, run summaries, and reports for `asta status` and `asta report`, while blocking any accidental `plan`, `run`, `rerun`, or config mutations.
- **Preconditions / Guards:** Blocked (exit code `2`) if the project currently has an active/running test run (`asta cancel` it first). Calling on an already-archived project is idempotent and exits `0`.
- **Syntax:**
  ```text
  asta project archive [PATH] [OPTIONS]
  ```
- **Arguments:**
  - `PATH` *(optional, text)* — Registered project path. Prompts if omitted (unless `--json`, which requires `PATH`).
- **Options:**
  - `--json` *(flag)* — Emit structured JSON (`command: "project.archive"`, `status: "archived"`).
  - `-h`, `--help` — Show command help.
- **Examples:**
  ```powershell
  asta project archive D:\repos\old-service
  asta project archive D:\repos\old-service --json
  ```

---

### `asta project delete`

**Purpose:** Permanently delete all ASTA-owned state for a registered project (`.asta/projects/<id>/`, SQLite project/run/attempt rows, unreferenced content-addressed artifacts, matching `reports/<run_id>/` directories, and its approval bindings) **without touching the target project's source files**.

- **When to use:** When cleaning up workspace state or removing an old registration cleanly.
- **Preconditions / Guards:** Blocked (exit code `2`) if an active run is still executing for that project. Requires interactive confirmation unless `--confirm-delete` / `--confirm` is passed (**required** in `--json` mode).
- **Syntax:**
  ```text
  asta project delete [PATH] [OPTIONS]
  ```
- **Arguments:**
  - `PATH` *(optional, text)* — Registered project path. Prompts if omitted (unless `--json`, which requires `PATH`).
- **Options:**
  - `--confirm-delete`, `--confirm` *(flag)* — Skip the confirmation prompt and authorize deletion of ASTA workspace data (required with `--json`).
  - `--json` *(flag)* — Emit structured JSON (`command: "project.delete"`, `status: "deleted"`).
  - `-h`, `--help` — Show command help.
- **Examples:**
  ```powershell
  asta project delete D:\repos\my-app
  asta project delete D:\repos\my-app --confirm-delete --json
  ```

---

## 7. Discovery, Configuration & Gap Analysis Commands

### `asta inspect`

**Purpose:** Inspect a local project directory deterministically **without registering it, executing project code, or importing project Python modules**, or extract bounded AST symbol context (`--context`), product requirements (`--spec`), or live DOM/form context (`--crawl` inside isolated Playwright Docker sandbox).

- **When to use:** Before adding/planning a project, to inspect detected stacks, bounded symbols (`SymbolContextExtractor`), `RequirementOracle` specs, or crawl a registered `--black-box` URL safely.
- **Syntax:**
  ```text
  asta inspect [PATH] [OPTIONS]
  ```
- **Arguments:**
  - `PATH` *(optional, text)* — Path to any local project folder OR registered `--black-box` URL / project ID. Prompts interactively if omitted unless `--json` is enabled.
- **Options:**
  - `--context` *(flag, M2c)* — Extract bounded `SymbolContextExtractor` summary (functions, routes, Pydantic/TS/Go/Java/C# schemas, nearest test snippets, and stored crawled pages) and persist `symbol_context.json` when registered.
  - `--spec PATH` *(repeatable, M2c)* — Extract structured `RequirementOracle` entries from PRDs, Markdown/text user stories, YAML, or Jira/GitHub JSON exports.
  - `--crawl` *(flag, M2c)* — Run the isolated `asta-worker-playwright:1.1` DOM/form/ARIA crawler against a registered `--black-box` project URL.
  - `--max-pages INTEGER` *(default: `15`, M2c)* — Max same-origin pages visited during `--crawl`.
  - `--max-depth INTEGER` *(default: `2`, M2c)* — Max BFS crawl depth during `--crawl`.
  - `--ai / --no-ai` *(default: auto when `.asta/ai.toml` or `[ai].enabled=true`)* — Enable or opt out of AI normalization when extracting `--spec` oracles (deterministically falls back on error).
  - `--model TEXT` — Override the configured AI model for this command.
  - `--json` *(flag)* — Emit structured JSON (`command: "inspect"`, `status: "ok"`).
  - `-h`, `--help` — Show command help.
- **Examples:**
  ```powershell
  asta inspect D:\repos\my-app --context --json
  asta inspect D:\repos\my-app --spec docs\PRD.md --spec jira.json --json
  asta inspect https://staging.example.com --crawl --max-pages 10 --json
  ```

---

### `asta init`

**Purpose:** Inspect a project directory and generate a starter configuration file (`asta.toml` by default, or legacy `asta.yaml` / `asta.json`).

- **When to use:** When onboarding a repository to check in repeatable scope, timeout, worker, or API defaults into version control. Note that `init` creates `asta.toml` inside the target folder (or `--output`) and does not register the project in `.asta/` on its own.
- **Syntax:**
  ```text
  asta init [PATH] [OPTIONS]
  ```
- **Arguments:**
  - `PATH` *(optional, text, default: `.`)* — Target project root directory to inspect and initialize.
- **Options:**
  - `-o`, `--output PATH` — Custom output file path. Defaults to `<PATH>/asta.toml` (or `asta.yaml` / `asta.json` matching `--format`).
  - `--format [toml|yaml|json]` *(default: `toml`)* — Output configuration format. When `toml` is chosen, ASTA generates and validates a schema-v1 `asta.toml`.
  - `--json` *(flag)* — Emit structured JSON (`command: "init"`, `status: "created"`).
  - `-h`, `--help` — Show command help.
- **Examples:**
  ```powershell
  # Create schema-v1 asta.toml in the current directory
  asta init

  # Inspect another project and write custom path or legacy format
  asta init D:\repos\my-app --output D:\repos\my-app\asta.toml
  asta init D:\repos\my-app --format yaml
  ```

---

### `asta suggest`

**Purpose:** Run static gap analysis against a registered project to list detected stacks, existing test counts, missing test types/coverage gaps (classified by severity `high` / `medium` / `low`), and suggested test drafts. Auto-enhances with AI when `.asta/ai.toml` (or `[ai].enabled = true`) is active; pass `--no-ai` for deterministic AI-free output.

- **When to use:** After registering a repository (`asta project add`), when you want recommendations on which missing test layers (unit, integration, API, UI, etc.) to add next without writing any files yet.
- **Syntax:**
  ```text
  asta suggest [PATH] [OPTIONS]
  ```
- **Arguments:**
  - `PATH` *(optional, text)* — Registered project path. Prompts if omitted unless `--json` is set.
- **Options:**
  - `--ai / --no-ai` *(default: auto when `.asta/ai.toml` is enabled)* — Enable or opt out of AI test gap enhancement.
  - `--model TEXT` — Override the configured AI model for this command.
  - `--json` *(flag)* — Emit structured JSON (`command: "suggest"`, `status: "completed"`).
  - `-h`, `--help` — Show command help.
- **Examples:**
  ```powershell
  asta suggest D:\repos\my-app
  asta suggest D:\repos\my-app --no-ai --json
  ```

---

### `asta understand` / `asta usecases` (G1)

**Purpose:** Index the codebase and extract evidence-cited use cases for
review before test design. Deterministic candidates (routes, CLI commands,
black-box pages/forms, public modules, spec oracles) come first; AI
enrichment (auto when `.asta/ai.toml` is enabled, `--no-ai` to force off)
may merge/rename them but every use case must cite candidate evidence —
uncited claims are dropped. Indexing never imports/executes target code and
never writes into the target repo; state lives in
`.asta/projects/<id>/understand/`.

```powershell
asta understand D:\repos\my-app --confirm-ownership --no-ai
asta understand D:\repos\my-app --spec PRD.md --yes
asta usecases D:\repos\my-app
asta usecases D:\repos\my-app --show UC-001
asta usecases D:\repos\my-app --approve UC-001
asta usecases D:\repos\my-app --reject UC-002
asta usecases D:\repos\my-app --edit UC-003 --title "Renamed"
asta usecases D:\repos\my-app --approve-all --json
```

Options: `--spec FILE` (repeatable), `--rebuild`, `--confirm-ownership`
(register local project first), `--ai/--no-ai`, `--model`, `--yes`
(confirm remote AI payload preview), `--json`. Approved use cases whose
evidence files change are flagged stale for re-review on the next run.

---

### `asta cases` (G2) and `asta plan --from-cases`

**Purpose:** Design structured test cases from **approved** use cases only.
Each case carries type, level, design technique, steps/input, expected
result, manual vs automated execution, and evidence citations. You select
type/level/technique, or accept ASTA's proposed selection (with reasons);
invalid combinations are rejected with the rule named. Expected results
trace to evidence/spec or are flagged `inferred`. Manual cases
(exploratory/usability/acceptance) are a checklist, never fake-automated.
State lives in `.asta/projects/<id>/cases/`; nothing writes into the repo.

```powershell
asta cases D:\repos\my-app --no-ai
asta cases D:\repos\my-app --types "unit,api" --techniques "boundary,equivalence" --no-ai
asta cases D:\repos\my-app --show TC-001
asta cases D:\repos\my-app --reject TC-001
asta cases D:\repos\my-app --approve-all
asta cases D:\repos\my-app --export csv
asta plan D:\repos\my-app --from-cases --name case-plan --no-ai
```

Options: `--types`, `--level`, `--techniques` (quote comma lists in
PowerShell), `--list`, `--show/--approve/--reject/--edit/--approve-all`,
`--status/--type/--technique/--execution` filters, `--export csv|md`,
`--ai/--no-ai`, `--model`, `--yes`, `--json`. `plan --from-cases` composes
the plan from approved cases (rejected cases absent; manual/pending listed,
never dropped) and binds the case payload into the approval content hash.
Plain `asta plan --types ...` is unchanged.

---

### `asta codegen` (G3) — generated tests + approved write-back

**Purpose:** Turn **approved** structured test cases (G2) into executable
test code, review the exact diff, and write it into the target repo only
with explicit approval. Deterministic templates first (Python api cases →
pytest + FastAPI `TestClient`; unit cases → pytest calling indexed
symbols / constructing indexed schemas; same case + same index ⇒
byte-identical code, no AI, no network). AI generation is opt-in
(`--ai`) for cases templates decline, validated against the code index
(no invented symbols), capped by the case's assertion strength, with
labelled deterministic fallback. Manual, rejected, proposed, and stale
cases never generate code; unsupported types/stacks are declined with
the reason named. State lives in `.asta/projects/<id>/codegen/`;
generation and preview runs never write into the target repo.

**Assertion honesty:** assertion strength follows the case's expected
source. Evidence/spec expectations get concrete assertions; `inferred`
expectations get weak assertions only (status class, no-5xx, response
shape, finite result), labelled `weak (inferred)` in the list, the code
header, the diff, and the PR body — generated code never asserts an
invented result value. To strengthen a case, vouch for its expected
result first: `asta cases <path> --edit TC-005 --expected "result == 5
for a=2, b=3, operation=add" --confirm-expected`, then regenerate.

```powershell
asta codegen D:\repos\my-app --no-ai
asta codegen D:\repos\my-app --show TC-005
asta codegen D:\repos\my-app --diff
asta codegen D:\repos\my-app --run
asta codegen D:\repos\my-app --approve-all
asta codegen D:\repos\my-app --apply
asta plan D:\repos\my-app --from-cases --name case-plan --no-ai
```

**Review:** `--list` (never regenerates), `--show TC-xxx` (concrete
inputs, assertion plan, code), `--diff` (unified diff vs the target
working tree; the approved set once anything is approved, else the
proposed set), `--approve/--reject TC-xxx`, `--approve-all`,
`--export patch`. Approval binds to the bundle content hash — if the
code or a case changes afterwards, the generated test is flagged stale
and apply refuses until you regenerate and re-review. `--run` executes
the review set in the Docker sandbox before write-back (target code
never runs on the host; Docker unavailable ⇒ reported not run, reason
named) and reports per-case pass/fail.

**Apply:** `--apply` re-verifies the hash-bound approval, refuses on a
dirty working tree in affected paths or an existing target file with
different content (new files only — existing test files are never
edited), shows the diff and requires explicit confirmation (`--yes`
for scripted use), then creates branch
`asta/generated-tests-<yyyymmdd>-<short-hash>` in the target repo,
writes and commits exactly the approved files there, restores your
original branch, and prints how to inspect/merge/delete it. It never
commits on your current branch and never merges; re-applying the same
content is a no-op. `--apply --pr` additionally pushes the branch and
opens a GitHub/GitLab PR (`--pr-provider`, `--pr-target`,
`--pr-base`, `--credential-ref`, `--allow-target`, `--api-base`,
`--remote`) through the integrations allowlist policy with secret
redaction. After apply, check out the generated branch (or merge the
PR) so the files are in the working tree, then
`asta plan --from-cases` maps each case to its `file::test_name` node
(bound into the plan approval hash) and `asta run` executes them and
summarizes per-case pass/fail/error/manual/pending.

Options: `--list`, `--show`, `--diff`, `--approve/--reject/
--approve-all`, `--export patch`, `--apply`, `--pr` (+ PR options
above), `--run`, `--run-timeout`, `--ai/--no-ai`, `--model`, `--yes`,
`--json`. The Web UI **Generated Tests** page mirrors review (labels,
diff, approve/reject) and applies only after an explicit confirm
checkbox; the API apply endpoint likewise requires
`{"confirm": true, "content_hash": "<reviewed hash>"}`. MCP exposes
`asta_list_generated` / `asta_generate_code` only — apply is never
done via MCP.

---

### `asta ai`

**Purpose:** Configure, inspect, or disable workspace `.asta/ai.toml` single-API AI integration (`setup`, `status`, `disable`). Never writes literal API key values to disk.

- **Subcommands:**
  - `asta ai setup --endpoint URL --model NAME [--provider openai] [--api-key-env ASTA_AI_API_KEY] [--allow-remote] [--no-preview-confirm] [--yes] [--verify] [--json]`
  - `asta ai status [--path PROJECT_PATH] [--json]`
  - `asta ai disable [--json]`
- **Remote consent defaults:** Loopback `ollama` keeps `allow_remote = false` and `require_preview_confirmation = true`. Remote providers require explicit `--allow-remote` (or interactive prompt) to set `allow_remote = true`, and keep payload preview confirmation enabled unless `--no-preview-confirm` is explicitly supplied.
- **Examples:**
  ```powershell
  asta ai setup --endpoint https://api.openai.com/v1 --model gpt-4o-mini --allow-remote --yes
  asta ai status --json
  asta ai disable
  ```

---

### `asta draft`

**Purpose:** Run static gap analysis and write starter test draft files to disk for human review before you decide whether to copy/adapt them into your test suite.

- **When to use:** After reviewing `asta suggest`, when you want concrete starter test templates materialized into `.asta/drafts/` (or a custom directory via `--output-dir`). Drafts are never automatically executed or injected into your source directories without your review.
- **Syntax:**
  ```text
  asta draft [PATH] [OPTIONS]
  ```
- **Arguments:**
  - `PATH` *(optional, text)* — Registered project path. Prompts if omitted unless `--json` is set.
- **Options:**
  - `-o`, `--output-dir PATH` — Output directory for generated drafts (default: `<resolved_project_path>/.asta/drafts`). For `--black-box` URL projects, drafts are written under `<workspace>/.asta/projects/<id>/drafts/`.
  - `--spec PATH` *(repeatable, M2c)* — Extract `RequirementOracle` gaps from PRDs/stories/Jira JSON and emit acceptance stub drafts under `tests/requirements/`.
  - `--import-spec PATH` *(repeatable, `v1.3.2`)* — Import external/recorded Playwright `.spec.ts`/`.spec.js`/`.spec.mjs` files (e.g., from `npx playwright codegen`) into `.asta/projects/<id>/specs/` for sandboxed black-box execution.
  - `--ai / --no-ai` *(default: auto when `.asta/ai.toml` is enabled)* — Enable or opt out of AI oracle normalization, scenario matrix, and 4-step draft synthesis (deterministic fallback + SHA-256 `draft_manifest.json`).
  - `--model TEXT` — Override the configured AI model for this command.
  - `--focus TEXT` — Focus test synthesis on a specific module, route, or capability.
  - `--max-files INTEGER` *(1–50, default: `5`)* — Maximum number of draft files to synthesize.
  - `--auto-heal` *(flag, M3a)* — Run bounded `ERROR`-only self-healing in Docker after generating drafts.
  - `--max-heal-attempts INTEGER` *(1–5, default: `3`)* — Maximum bounded repair attempts under `--auto-heal`.
  - `--allow-assertion-update` *(flag)* — Explicitly allow assertion or SUT mock changes during `--auto-heal` (disabled by default).
  - `--json` *(flag)* — Emit structured JSON (`command: "draft"`, `status: "completed"`).
  - `-h`, `--help` — Show command help.
- **Note (`v1.3.2` Crawl-to-Draft):** When `context/page_contexts.json` exists from `asta inspect <url> --crawl`, `asta draft` automatically emits `tests/e2e/crawled_web.spec.ts` covering the discovered routes, forms, and buttons.
- **Examples:**
  ```powershell
  asta draft D:\repos\my-app --spec PRD.md
  asta draft D:\repos\my-app --ai --auto-heal
  asta draft http://localhost:3000 --import-spec .\calculator.spec.ts
  asta draft D:\repos\my-app -o D:\tmp\review-drafts --json
  ```

---

### `asta explore`

**Purpose:** Launch the bounded exploratory Playwright browser agent inside isolated Docker (`asta-worker-playwright:1.1`) against an authorized same-origin HTTP(S) target (`ASTA-303`), capturing screenshots, traces, console/page/HTTP/asset/layout/a11y findings and signed candidate `.spec.ts` drafts into `.asta/drafts/` with verdict `Inconclusive` (no automatic pass/fail without an explicit oracle).

- **When to use:** To explore a running web UI or sidecar service safely inside Docker, discover routes and UI/accessibility issues, and generate human-reviewable Playwright test drafts for follow-up planning (`asta plan --propose-next`).
- **Syntax:**
  ```text
  asta explore [PATH] [OPTIONS]
  ```
- **Options:**
  - `--target-url TEXT` — Authorized HTTP(S) target URL (defaults to registered black-box URL or project config).
  - `--max-steps INTEGER` *(1–30, default: `10`)* — Hard bound on exploratory browser interactions.
  - `--max-wall-clock INTEGER` *(15–600, default: `120`)* — Hard Docker wall-clock budget in seconds.
  - `--max-files INTEGER` *(1–10, default: `3`)* — Maximum candidate Playwright `.spec.ts` draft files to emit.
  - `--focus TEXT` — Focus goal or route area to prioritize during exploration.
  - `-o`, `--output-dir PATH` — Custom output directory for signed candidate drafts.
  - `--sidecar` / `--start-cmd` / `--health-url` / `--sidecar-port` — Optional Docker sidecar service settings for local web apps.
  - `--ai / --no-ai`, `--model TEXT`, `--yes` — Optional bounded AI step guidance and `.spec.ts` draft synthesis (falls back deterministically when disabled/unavailable).
  - `--json` — Emit structured JSON (`command: "explore"`).

---

### `asta fix`

**Purpose:** Draft a minimal application source patch for a confirmed `app_bug` finding on an isolated temporary branch copy under `.asta/fixes/<fix_id>/repo_copy/` (never modifying the primary checkout or its `.git/`), run impacted checks inside `DockerSandbox`, and gate unified-diff export strictly on passing regression proof (`ASTA-307`, `ASTA-308`).

- **When to use:** Only when you explicitly opt in with `--allow-source-fix` after reviewing a triaged `app_bug` card from `asta report --format bug-cards` or `asta status --run-id`.
- **Syntax:**
  ```text
  asta fix [PATH] --allow-source-fix [OPTIONS]
  ```
- **Options:**
  - `--allow-source-fix` *(flag, default: disabled)* — Explicitly opt in to branch-isolated source patching.
  - `--run-id TEXT` — Target saved run ID or run name containing the `app_bug`.
  - `--bug-id TEXT` — Specific `BugCard` ID or `cluster_id` to target.
  - `--selector TEXT` *(repeatable)* — Impacted pytest selector(s) verified inside Docker.
  - `--export PATH` — Export verified `.patch` file (blocked unless Docker regression checks pass cleanly).
  - `--max-wall-clock INTEGER` *(15–600, default: `180`)* — Hard Docker regression timeout in seconds.
  - `--ai / --no-ai`, `--model TEXT`, `--yes`, `--json` — AI model/consent and JSON output controls.

---

### `asta heal`

**Purpose:** Run bounded `AttemptStatus.ERROR`-only self-healing on `.asta/drafts/` inside isolated Docker (`asta-worker:1.0`), repairing broken imports, syntax, or fixture wiring while enforcing AST assertion-integrity and anti-mocking guardrails (`ASTA-301`, `ASTA-302`).

- **When to use:** After `asta draft --ai` produces drafts that fail collection/syntax/import setup in Docker, without modifying application source or weakening test assertions. Halts immediately on application bugs (`APP_BUG`).
- **Syntax:**
  ```text
  asta heal [PATH] [OPTIONS]
  ```
- **Options:**
  - `--draft-dir PATH` — Draft bundle directory containing `draft_manifest.json` (defaults to the active project draft bundle).
  - `-o`, `--output-dir PATH` — Optional output directory for healed bundle (default: atomically update `--draft-dir` and re-sign `draft_manifest.json`).
  - `--max-attempts INTEGER` *(1–5, default: `3`)* — Maximum bounded self-healing attempts.
  - `--max-wall-clock INTEGER` *(5–900, default: `180`)* — Hard wall-clock budget in seconds.
  - `--max-tokens INTEGER` — Optional cumulative token limit across heal calls.
  - `--allow-assertion-update` *(flag)* — Explicitly permit assertion updates or SUT mocks during healing (disabled by default).
  - `--model TEXT` — Override configured AI model.
  - `--ai / --no-ai` — Enable or disable AI repair proposals (no-AI runs deterministic baseline classification inside Docker).
  - `--yes` — Confirm remote AI payload preview non-interactively.
  - `--json` — Emit structured JSON (`command: "heal"`).

---

## 8. Planning & Approval Commands

### `asta plan`

**Purpose:** Generate and persist a deterministic, versioned testing plan (`plan_revision`, `content_hash`) for a registered active project, resolving applicable adapters, selectors, commands, risk levels, resource limits, API targets, and sidecar configurations.

- **When to use:**
  - After `asta project add` (before `asta approve` and `asta run`).
  - Whenever you change scope (`--types`), `asta.toml` configuration, `--risk-approval`, API target URL/OpenAPI spec, or sidecar flags.
  - Material changes automatically increment `plan_revision` and invalidate stale prior approval bindings so unreviewed changes cannot execute.
- **Syntax:**
  ```text
  asta plan [PATH] [OPTIONS]
  ```
- **Arguments:**
  - `PATH` *(optional, text)* — Registered active project path. Prompts if omitted unless `--json` is enabled.
- **Options:**
  - `--risk-approval [low|medium|high|critical]` — Override configured risk approval ceiling for this plan revision.
  - `--types TEXT` *(repeatable)* — Select or replace test scope (repeatable or comma-separated, e.g., `--types "unit,integration,api"`). Falls back to `[scope].types` in `asta.toml` or the saved project scope.
  - `--target-url TEXT` — Explicitly authorize an HTTP(S) base URL (without credentials, query string, or fragment) for `api`, `ui`, or `accessibility` checks. Loopback targets (`localhost`, `127.0.0.1`, `[::1]`) are automatically routed via `host.docker.internal` inside Docker workers while keeping host metadata IPs blocked.
  - `--openapi-spec TEXT` — OpenAPI `3.0.x` / `3.1.x` `.json`/`.yaml`/`.yml` spec (max 2 MiB): a relative path inside source, an `http(s)://...` URL (same-origin when `--target-url` is set), or `auto` to probe `/openapi.json`, `/openapi.yaml`, `/swagger.json`, `/v3/api-docs` on `--target-url` and cache a SHA-256 snapshot for `schemathesis_api`.
  - `--import-spec PATH` *(repeatable, `v1.3.2`)* — Import external Playwright spec files (`.spec.ts`/`.spec.js`/`.spec.mjs`, max 512 KiB each) into `.asta/projects/<id>/specs/` with content hashes verified before Docker execution.
  - `--sidecar` *(flag)* — Start an application sidecar container alongside worker execution for local API/system tests (**requires `--start-cmd`**). Automatically sets `target_url` to `http://sidecar:<sidecar-port>/` if `--target-url` is not specified.
  - `--start-cmd TEXT` — Command used to start the app sidecar service container.
  - `--health-url TEXT` — Health check endpoint path/URL for sidecar readiness (defaults to `/health` when `--sidecar` is enabled).
  - `--sidecar-port INTEGER` *(default: `8000`)* — Container TCP port (`1`–`65535`) exposed by the app sidecar service.
  - `--service-sidecar TEXT` *(repeatable)* — Ephemeral infrastructure sidecar(s) to start for `integration` / `system` / API checks: `postgres`, `redis`, `mysql`, `kafka` (repeatable or comma-separated).
  - `--shard TEXT` — Playwright shard for batched suites, form `current/total` (e.g., `1/4`).
  - `--browsers TEXT` *(repeatable, M5a)* — Playwright browser engine(s): `chromium`, `firefox`, `webkit` (comma-separated or repeatable).
  - `--viewports TEXT` *(repeatable, M5a)* — Viewport preset(s) or `WxH` (`mobile`, `tablet`, `desktop`, e.g., `1440x900`).
  - `--themes TEXT` *(repeatable, M5a)* — Color-scheme theme(s): `light`, `dark` (comma-separated or repeatable).
  - `--responsive` *(flag, M5a)* — Enable multi-viewport deterministic layout audit checks (`horizontal_overflow`, `element_overlap`, `clipped_text`, `contrast_low`).
  - `--visual / --no-visual` *(M5a)* — Enable or disable visual regression diffing against approved baselines.
  - `--visual-threshold FLOAT` *(M5a)* — Maximum allowed pixel diff ratio for visual regression checks (`0.0`..`1.0`).
  - `--nl TEXT` *(M2c)* — Natural-language test scope description normalized via deterministic rules first (and optional `[ai]` fallback) into proposed test types (requires confirmation).
  - `--confirm-scope` *(flag, M2c)* — Confirm the `--nl` scope proposal without interactive prompting (**required** with `--nl --json`).
  - `--include-drafts DIR` *(M2d)* — Verify `draft_manifest.json` SHA-256 digests and bind validated draft tests into `/workspace/drafts:ro` (`ai_draft_human_approved`).
  - `--propose-next` *(flag, M3b)* — Inspect prior run results, exploration findings, and oracles to propose follow-up checks strictly as `Pending` recommendations with evidence links (never auto-included).
  - `--from-run TEXT` *(M3b)* — Target a specific run ID or run name when `--propose-next` is set.
  - `--ai / --no-ai` *(default: auto when `.asta/ai.toml` is enabled)* — Enable or opt out of non-authoritative `AI Plan Advisory (Inferred)` and NL scope normalization.
  - `--model TEXT` — Override the configured AI model for this command.
  - `--name TEXT` — Optional human-readable label for the new plan revision (e.g., `smoke-unit`, `full-pr`).
  - `--from-cases` *(flag, G2)* — Compose the plan from approved structured test cases (`asta cases`); cases lead, checks are execution detail, and the case payload (G4: rich per-case snapshot — steps, expected, evidence, assertion strength) is bound into the approval content hash.
  - `--regression` *(flag, G4)* — With `--from-cases` **and** `--changed-since <git-ref>` (both required; ASTA never guesses the regression base): select cases impacted by changed files (evidence files/symbols + changed-file mapping + G1 graph) **plus** previously failed/error cases **plus** open-defect cases, each with a stated reason (`changed: backend/app.py`, `previously failed: run_…`, `open defect: DEF-003`). Unselected approved cases are listed `not_selected` with reasons in the plan and report — visible, never dropped. Uncertain changed-file mapping falls back to the full approved set with the fallback reason stated. The selection is recorded hash-bound in the plan payload. Cannot combine with `--propose-next` or `--full-suite`.
  - `--list` *(flag)* — List all saved plan revisions, names, scopes, hashes, and approval status without creating a plan.
  - `--select TEXT` — Switch the active selected plan revision (by integer revision or `--name` label) and synchronize project scope.
  - `--json` *(flag)* — Emit structured JSON (`command: "plan"`, `"plan.list"`, or `"plan.select"`).
  - `-h`, `--help` — Show command help.
- **Examples:**
  ```powershell
  # Standard unit + integration named plan
  asta plan D:\repos\my-app --types "unit,integration" --name full-pr

  # Inspect saved plans and switch back to an earlier approved revision
  asta plan D:\repos\my-app --list
  asta plan D:\repos\my-app --select smoke-unit

  # API contract + sidecar + Postgres & Redis
  asta plan D:\repos\api --types "unit,integration,api" --openapi-spec openapi.yaml --sidecar --start-cmd "uvicorn app:app --host 0.0.0.0 --port 8000" --health-url /health --service-sidecar postgres,redis
  ```

---

### `asta approve`

**Purpose:** Review the current plan revision and create a cryptographic-hash-bound approval record (`approval_binding`) required before `asta run` or `asta rerun` can start a worker. High-risk or out-of-policy checks await separate authorization.

- **When to use:** After `asta plan` and before `asta run`, or whenever a plan revision changed and invalidated the previous approval.
- **Syntax:**
  ```text
  asta approve [PATH] [OPTIONS]
  ```
- **Arguments:**
  - `PATH` *(optional, text)* — Registered project path. Prompts if omitted unless non-interactive (`--json`).
- **Options:**
  - `--confirm-all` *(flag)* — Approve all eligible included checks without per-check interactive prompts.
  - `--show-plan` *(flag)* — Display the plan checks, commands, limits, and network policies without prompting or recording an approval (preview-only).
  - `--exclude TEXT` *(repeatable)* — Exclude a check ID or canonical check key (e.g., `--exclude playwright_ui`) from approval and execution.
  - `--plan TEXT` — Target a specific plan revision number or plan name (defaults to active selected plan).
  - `--include-drafts DIR` *(M2d)* — Re-verify draft bundle hashes against the active plan and bind them into the `ApprovalBinding`.
  - `--approve-recommendation TEXT` *(repeatable, M3b)* — Promote a pending follow-up recommendation ID or capability ID into included checks (respecting `--risk-approval` and recomputing `content_hash`).
  - `--decline-recommendation TEXT` *(repeatable, M3b)* — Explicitly decline a pending follow-up recommendation ID or capability ID.
  - `--json` *(flag)* — Non-interactive JSON output (`command: "approve"`). Note: in `--json` mode, also pass `--confirm-all` (or `--show-plan`) because interactive prompting is disabled.
  - `-h`, `--help` — Show command help.
- **Examples:**
  ```powershell
  # Preview the plan before approving
  asta approve D:\repos\my-app --show-plan

  # Interactive check-by-check review
  asta approve D:\repos\my-app

  # Approve all included checks except one
  asta approve D:\repos\my-app --confirm-all --exclude schemathesis_api
  ```

---

## 9. Test Execution & Control Commands

### `asta test`

**Purpose:** All-in-one local developer test runner combining **auto-registration (if missing) → inspect → plan → approve (`--confirm-all`) → run → report generation** in a single command.

- **When to use:** For rapid local development and inner-loop PR verification when you don't need separate manual `plan` and `approve` review steps.
- **Syntax:**
  ```text
  asta test [PATH] [OPTIONS]
  ```
- **Arguments:**
  - `PATH` *(optional, text)* — Path to target project directory (defaults to `.` when omitted). If not yet registered in the current workspace, `asta test` initializes it via `project add` semantics (requiring interactive confirmation or `--confirm-ownership`).
- **Options:**
  - `--types TEXT` *(repeatable)* — Test types to run (repeatable or comma-separated, e.g., `--types "unit,integration"`; defaults to `unit,integration` if neither `--types` nor `--level` is supplied).
  - `--level [unit|integration|regression|system|api|ui|accessibility]` — Add/run a single named test level.
  - `--changed-since TEXT` — Run tests affected by changes since a Git reference (e.g., `main`).
  - `--full-suite` *(flag)* — Override `--changed-since` scoping and run the full selected suite.
  - `--shard TEXT` — Playwright shard slice in `current/total` form (e.g., `1/4`).
  - `--sidecar / --no-sidecar` *(default: `--no-sidecar`)* — Start an application sidecar service for API/system tests (implicitly enabled if `--start-cmd` is provided; `--sidecar` requires `--start-cmd`).
  - `--start-cmd TEXT` — Command to start the sidecar service.
  - `--health-url TEXT` — Health check URL/path for sidecar readiness (defaults to `/health`).
  - `--sidecar-port INTEGER` *(default: `8000`)* — Container TCP port exposed by the app sidecar service.
  - `--service-sidecar TEXT` *(repeatable)* — Ephemeral infra service sidecar(s): `postgres`, `redis`, `mysql`, `kafka`.
  - `--dry-run` *(flag)* — Inspect and persist the plan, display checks, and exit without approving or running Docker containers.
  - `--fail-fast` *(flag)* — Stop executing remaining checks immediately after the first check failure.
  - `--timeout INTEGER` — Override per-check timeout in seconds.
  - `--max-workers INTEGER RANGE` — Maximum concurrent check workers (`1..16`; defaults to `asta.toml` `max_workers` or `1`).
  - `--keep-artifacts-on-fail` *(flag)* — Preserve worker artifacts on failed attempts for debugging.
  - `--confirm-ownership` *(flag)* — Confirm ownership/authorization non-interactively if the folder is not registered yet (required when auto-initializing with `--json`).
  - `-v`, `--verbose` *(flag)* — Print detected high-confidence inspection facts during Step 1.
  - `--name`, `--run-name TEXT` — Assign a memorable unique label to this run (usable directly with `asta diff` and `asta report --run-id`).
  - `--generate-drafts` *(flag, M2d)* — Run 4-step draft synthesis into `.asta/drafts/<plan_hash>/` (not executed unless `--allow-ai-drafts` is also set).
  - `--allow-ai-drafts` *(flag, M2d)* — Explicitly opt in to binding/executing verified drafts in `/workspace/drafts:ro` (`--include-drafts` fails closed without this flag).
  - `--include-drafts DIR` *(M2d)* — Bind and execute a verified draft bundle directory (requires `--allow-ai-drafts`).
  - `--focus TEXT`, `--max-files INT` *(1–50, default: `5`)* — Configure draft synthesis when `--generate-drafts` is set.
  - `--ai / --no-ai`, `--model TEXT` *(M2d)* — Control zero-flag AI draft synthesis and post-run failure diagnosis.
  - `--json` *(flag)* — Emit structured JSON (`command: "test"`, `status: "completed"`, `"drafts_generated"`, or `"plan_created"` in `--dry-run`).
  - `-h`, `--help` — Show command help.
- **Examples:**
  ```powershell
  # Run default unit + integration tests in current folder
  asta test . --confirm-ownership -v

  # Dry-run plan preview for specific level
  asta test D:\repos\polycalc --level unit --dry-run --confirm-ownership

  # Run unit + integration with fail-fast and ephemeral postgres
  asta test D:\repos\my-app --types "unit,integration" --service-sidecar postgres --fail-fast --timeout 120
  ```

---

### `asta run`

**Purpose:** Validate preflight prerequisites (active project, config consistency, valid approval binding, Docker availability & required worker images, test selectors), execute approved checks inside hardened Docker workers, evaluate results deterministically, and automatically generate run reports.

- **When to use:** After `asta plan` and `asta approve` in controlled local or CI/CD workflows. Does **not** create plans or approve checks on its own (blocks with exit code `2` if plan/approval is missing or stale).
- **Syntax:**
  ```text
  asta run [PATH] [OPTIONS]
  ```
- **Arguments:**
  - `PATH` *(optional, text)* — Registered active project path. Prompts if omitted unless `--json` is enabled.
- **Options:**
  - `--types TEXT` *(repeatable)* — Narrow execution to a subset of test types from the saved project scope (repeatable or comma-separated).
  - `--fail-fast` *(flag)* — Stop execution on first failure.
  - `--timeout INTEGER` — Override per-check timeout in seconds (bounded by adapter limit).
  - `--max-workers INTEGER RANGE` — Maximum concurrent check workers (`1..16`; defaults to `asta.toml` `max_workers` or `1`).
  - `--keep-artifacts-on-fail` *(flag)* — Preserve container scratch/diagnostic artifacts on failure.
  - `--ci-mode` *(flag)* — CI/CD mode: also generates `pr_summary.json` and `pr_summary.md` under `reports/<run_id>/`, plus `failure_bundle.json` / `.b64` whenever any check fails or errors.
  - `--plan TEXT` — Target a specific plan revision number or plan name (defaults to active selected plan).
  - `--name`, `--run-name TEXT` — Assign a memorable unique label to this run (usable directly in `asta diff`, `asta status --list`, and `asta report`).
  - `--json` *(flag)* — Emit structured JSON summary (`command: "run"`).
  - `-h`, `--help` — Show command help.
- **Artifacts Generated Automatically:**
  - Standard reports (Markdown + JSON, etc.) under `reports/<run_id>/` (when not skipped in plain JSON mode, or always when `--ci-mode` is set).
  - On failed/errored checks: `failure_bundle.json` & `failure_bundle.json.b64` containing artifact IDs (`stdout`, `stderr`, `junit_xml`).
  - With `--ci-mode`: `pr_summary.json` and `pr_summary.md`.
- **Examples:**
  ```powershell
  asta run D:\repos\my-app
  asta run D:\repos\my-app --types unit --fail-fast
  asta run D:\repos\my-app --ci-mode --keep-artifacts-on-fail --json
  ```

---

### `asta rerun`

**Purpose:** Re-execute checks for a project that already has at least one prior run, preserving all prior runs, SQLite attempt rows, and immutable evidence while creating a linked rerun (or resuming a paused/flaky checkpoint).

- **When to use:**
  - To re-verify after fixes or transient infrastructure glitches while keeping a traceable `prior_run_id` link.
  - With `--flake-check` to quarantine and rerun **only** checks marked `Flaky` in the prior run.
  - Fails closed (exit code `2`) if no prior run exists (`asta plan` / `asta run` first) or if plan/approval is invalid/stale.
- **Syntax:**
  ```text
  asta rerun [PATH] [OPTIONS]
  ```
- **Arguments:**
  - `PATH` *(optional, text)* — Registered active project path. Prompts if omitted unless `--json` is set.
- **Options:**
  - `--types TEXT` *(repeatable)* — Select types from the saved project scope.
  - `--flake-check` *(flag)* — Quarantine flaky tests: only rerun checks classified as `Flaky` in the prior run.
  - `--plan TEXT` — Target a specific plan revision number or plan name.
  - `--max-workers INTEGER RANGE` — Maximum concurrent check workers (`1..16`; defaults to `asta.toml` `max_workers` or `1`).
  - `--name`, `--run-name TEXT` — Assign a unique memorable label to this rerun.
  - `--json` *(flag)* — Emit structured JSON (`command: "rerun"`, includes `prior_run_id` and `flake_check`).
  - `-h`, `--help` — Show command help.
- **Examples:**
  ```powershell
  asta rerun D:\repos\my-app
  asta rerun D:\repos\my-app --flake-check --json
  ```

---

### `asta status`

**Purpose:** Display the persisted run state, verdict, quality disposition, check counts, per-check status/attempts, and cleanup verification for the latest run in the workspace (or for a specific project).

- **When to use:** During or after `run` / `rerun` / `test` / `cancel` (including on `archived` projects, which remain readable) to inspect state without launching a worker.
- **Syntax:**
  ```text
  asta status [PATH] [OPTIONS]
  ```
- **Arguments:**
  - `PATH` *(optional, text)* — Filter to a specific registered project. If omitted, inspects the latest persisted run across the current workspace (works with or without `--json`).
- **Options:**
  - `--list`, `--all` *(flag)* — List all saved runs (including Run Name, Run ID, Plan revision, Verdict, and Coverage) instead of just the latest run.
  - `--run-id TEXT` — Show status for a specific run by Run ID, unique prefix, or `--name` label (cannot combine with `--list`).
  - `--json` *(flag)* — Emit structured JSON (`command: "status"` or `"status.list"`).
  - `-h`, `--help` — Show command help.
- **Examples:**
  ```powershell
  asta status
  asta status --list
  asta status D:\repos\my-app --json
  ```

---

### `asta cancel`

**Purpose:** Promptly cancel the currently active (non-terminal) run in the workspace or for a specific project, preserve completed attempt evidence, mark unstarted checks as `Skipped`, and verify Docker container/network cleanup.

- **When to use:** From a second terminal (or script) while an `asta run` or `asta test` process is running and you want to abort cleanly without leaving orphaned containers or Docker networks.
- **Behavior when idle:** If no active run exists (for example, latest run is already `completed`, `failed`, or `cancelled`), exits cleanly with code `2` and does not corrupt saved state.
- **Syntax:**
  ```text
  asta cancel [PATH] [OPTIONS]
  ```
- **Arguments:**
  - `PATH` *(optional, text)* — Target a specific registered project's active run. If omitted, cancels the latest active run in the workspace.
- **Options:**
  - `--run-id TEXT` — Target a specific run by Run ID, unique prefix, or `--name` label instead of cancelling the latest active run.
  - `--json` *(flag)* — Emit structured JSON (`command: "cancel"`, `status: "cancelled"` or `"no_active_run"` / `"not_found"`).
  - `-h`, `--help` — Show command help.
- **Examples:**
  ```powershell
  asta cancel
  asta cancel D:\repos\my-app --json
  ```

---

## 10. Reporting & Comparison Commands

### `asta report`

**Purpose:** Generate deterministic reports in one or more formats (`markdown`, `json`, `html`, `junit`, `sarif`, `csv`, `pdf`, `bug-cards`, or `all`) from a saved run without rerunning target code — or deterministically replay and integrity-verify a specific run's saved evidence (`--replay`). Verdicts are always deterministic; AI is advisory only (see `--ai`).

**Per-test-case section (G4):** for a run of a `--from-cases` plan, the HTML, Markdown, and JSON reports gain a **Test Cases** section listing **every** approved case exactly once (grouped by use case): title, type/level/technique, preconditions, steps + inputs, expected result (flagged weak/`inferred` or user-confirmed), actual result, verdict (`passed`/`failed`/`error`/`skipped`/`manual`/`pending`/`not_executed`/`not_selected`), duration, failure detail, evidence (node, check, citations), selection reasons, and the linked defect id when one exists. Pending/declined/manual/not-selected cases appear **with reasons**, never silently dropped. Case detail comes from the hash-bound plan snapshot; runs predating the G4 snapshot fall back to the current case bundle and are labelled `current_bundle_fallback`. Generating a report (not `--replay`) also deterministically creates/updates case-linked defects from failed/error rows (idempotent — see `asta defects`). CSV/JUnit/SARIF/PDF are unchanged; JUnit XML stays the machine-readable record. The same rows are available via API `GET /api/v1/projects/{id}/runs/{run_id}/cases`, the Web UI run-detail **Test Cases** table, and MCP `asta_case_report` (read-only).

- **When to use:**
  - To export SARIF for GitHub Code Scanning, JUnit XML for CI dashboards, HTML/PDF for stakeholders, CSV for spreadsheets, or Markdown/JSON summaries.
  - With `--replay --run-id <id>` to re-verify SHA-256 evidence hashes from stored artifacts without ever starting a Docker worker.
- **Syntax:**
  ```text
  asta report [PATH] [OPTIONS]
  ```
- **Arguments:**
  - `PATH` *(optional, text)* — Registered project path (may be `archived` or `active`). If omitted, selects across all runs in the workspace (use `--run-id` to target a specific run).
- **Options:**
  - `--run-id TEXT` — Target run ID, prefix, or user-assigned `--name` label (defaults to latest matching run; **required** when `--replay` is passed).
  - `--format TEXT` *(default: `all`)* — Output format(s): `all`, `markdown`, `json`, `html`, `junit`, `sarif`, `csv`, `pdf`, `bug-cards` (comma-separated list allowed, e.g., `--format markdown,sarif,bug-cards`).
  - `--output-dir PATH` — Directory to write generated reports (defaults to `reports/<run_id>/` inside workspace).
  - `--replay` *(flag)* — Rebuild reports from saved results and verify stored evidence integrity; never starts a worker (**requires `--run-id`**; forces AI OFF unconditionally).
  - `--ai / --no-ai`, `--model TEXT` *(M2d/M3c, G4)* — Enable or opt out of non-authoritative `AI Failure Diagnosis` and strictly evidence-cited triage explanations in JSON/Markdown/HTML/bug cards when non-passing checks exist (disabled when `--replay` is passed; summaries citing nonexistent evidence IDs are rejected/omitted). Explicit `--ai` additionally enables the advisory per-case narrative on the Test Cases section: grounded only in the deterministic counts/rows, labelled inferred/non-authoritative, and dropped with a notice on any number mismatch. `--no-ai` is fully deterministic/offline.
  - `--json` *(flag)* — Emit structured JSON metadata including file paths, SHA-256 digests, and artifact IDs (`command: "report"`).
  - `-h`, `--help` — Show command help.
- **Examples:**
  ```powershell
  # Per-case HTML + Markdown report for a named case-plan run (quote comma lists in PowerShell)
  asta report D:\repos\my-app --run-id case-run-1 --format "html,markdown" --no-ai

  # Export SARIF and JUnit XML for latest run of a project
  asta report D:\repos\my-app --format "sarif,junit"

  # Deterministically replay and integrity-verify a specific run
  asta report D:\repos\my-app --run-id run_b34e53c8d2c7 --replay --json

  # Write HTML and PDF reports to a custom directory
  asta report D:\repos\my-app --format html,pdf --output-dir .\exports
  ```

---

### `asta defects` (G4) — case-linked defect reports

**Purpose:** List, show, and export deterministic defect reports
(`DEF-###`, per project) created from failed/error per-case results,
and record the two user-only actions: confirming severity and
closing. Defects sync idempotently from the selected/latest run
before every action, so `asta defects` works whether or not
`asta report` ran first; the same failure in a later run updates the
existing defect (history appended) instead of duplicating it. Each
defect carries title, severity **suggestion** (deterministic tiers:
error/crash > concrete/user-confirmed failure > weak/inferred
failure), status (`open`/`retest_passed`/`still_failing`/`closed`),
linked case + use case, steps to reproduce (case preconditions,
steps, inputs), expected vs actual, failure detail, environment
(run, plan name/revision/hash, check/adapter, branch/commit when
recorded, ASTA version), evidence refs, and history. A later
full-run pass never auto-closes a defect — only `asta retest` or an
explicit `--close` changes status. State lives in
`.asta/projects/<id>/defects/`; nothing is written into the target
repo, and no external tracker is filed (export only).

- **Syntax:** `asta defects [PATH] [OPTIONS]` — choose **one**
  action: `--list` (default), `--show DEF-001`, `--export md`,
  `--close DEF-001`, or `--severity DEF-001 high`.
- **Options:**
  - `--export md` — Write `DEF-###.md` per defect plus `index.md`
    (tracker-ready Markdown) to `--output-dir` (default
    `reports/defects/<project>`).
  - `--status open|retest_passed|still_failing|closed` — Filter the
    list/export.
  - `--run-id TEXT` — Sync defects from this run instead of the
    latest.
  - `--json` — Structured JSON (`command: "defects"`).
- **Examples:**
  ```powershell
  asta defects D:\repos\my-app
  asta defects D:\repos\my-app --show DEF-001
  asta defects D:\repos\my-app --export md --output-dir D:\exports\defects
  asta defects D:\repos\my-app --severity DEF-001 high
  asta defects D:\repos\my-app --status open
  asta defects D:\repos\my-app --close DEF-001
  ```
- **Other surfaces:** shell `/defects`; API
  `GET /api/v1/projects/{id}/defects[/{defect_id}]` and
  `POST /api/v1/projects/{id}/defects/{defect_id}/close|severity`
  (write scope for mutations; a read-only token never creates or
  changes defects — a write-scope list syncs the latest run first,
  matching this CLI); Web UI **Defects** page (list, detail,
  Markdown export, severity confirm, close); MCP
  `asta_list_defects` (read-only — close/severity stay CLI/UI).

---

### `asta retest` (G4) — rerun failed cases only

**Purpose:** Rerun only the failed/error test cases of a source run
(or one defect's case), in the Docker sandbox under the existing
approval/policy checks, and record the outcome against each linked
defect (`retest_passed` / `still_failing` + history) with a
before/after table. Manual/pending/not_executed/skipped cases are
listed with reasons, never run. Application-code changes (the fix
being retested) never block retest; changed **generated test code**
is stale — retest refuses with a re-plan notice instead of
executing stale nodes silently. Defects are never closed or
re-severitised here.

- **Syntax:** `asta retest [PATH] [OPTIONS]`
- **Options:**
  - `--run-id TEXT` — Source run ID or name (default: latest run,
    or the defect's last-seen run with `--defect`).
  - `--defect DEF-001` — Retest only this defect's case.
  - `--name TEXT` / `--run-name TEXT` — Label for the retest run.
  - `--json` — Structured JSON (`command: "retest"`).
- **Exit codes:** `0` every retested case passed (or nothing to
  retest), `1` at least one case still failed/error, `2`
  blocked/invalid/stale or a retested case produced no verdict.
- **Examples:**
  ```powershell
  asta retest D:\repos\my-app --name retest-1
  asta retest D:\repos\my-app --defect DEF-001
  asta retest D:\repos\my-app --run-id case-run-1
  ```
- **Other surfaces:** shell `/retest`. Retest stays CLI/shell-only —
  it is deliberately not exposed via MCP or the API.

---

### Mutation testing + `asta mocks` (M5b) — test strength & service stubs

**Mutation (opt-in technique):** `asta plan [PATH] --types unit
--techniques mutation [--mutation-paths backend/app.py]
[--mutation-max-mutants 200] [--mutation-timeout-seconds 600]
[--mutation-per-mutant-timeout-seconds 60]`. Valid for unit/integration
only; scope/caps are bound into the approval hash. mutmut (Python) and
StrykerJS (JS/TS, capability-gated) run inside the Docker sandbox on a
copy — the source tree is never mutated. Only a real run replaces
`mutation_score=not measured` with `killed/(killed+survived)`;
timeout/no-coverage/error mutants are reported separately. The
`[quality_gates] mutation_threshold` gate then enforces for real
(warn/skip while not measured). Reports (HTML/Markdown/JSON) gain a
Mutation section: score, per-file table, survivors with diffs.
Survivors propose suggested test cases (expected flagged inferred,
evidence = mutant diff) via `asta cases --list`; a survivor is a
test-strength finding, never an auto-created defect. Rebuild worker
images after upgrading so the pinned tools are present
(`docker build -t asta-worker:1.0 -f asta/worker/Dockerfile .`, node
image for StrykerJS). Unsupported stacks report the reason, never a
silent skip.

**Mocks:** `asta mocks generate|list|show|approve|reject|edit [PATH]
…` — deterministic stub proposals from G1 routes (`asta understand`
first) or `--openapi <spec inside the project>`, grouped by
`--service` (default `default`). Response bodies are schema-shaped and
flagged inferred unless the OpenAPI document carries an example;
secret-shaped values are scanned/redacted before storage. Regeneration
preserves approved/rejected/edited stubs; editing an approved stub
returns it to `edited` for re-approval. Fault modes
(`--fault timeout|error_500|malformed`) and `--delay-ms` support
error-path cases. Stubs live under `.asta/projects/<id>/mocks/`,
never in the target repo, and absolute/external/production paths are
rejected at validation.

**Mock-backed plans:** `asta plan [PATH] --types integration
--requires-mocks default --mock-expect "GET /health"
[--mock-runtime builtin|wiremock]`. Only approved stubs bind
(hash-bound into provenance + check specs); integration/API checks
receive `ASTA_MOCK_<SERVICE>_URL=http://mock-<service>:8080` on the
isolated internal sandbox network with egress disabled — external/
production `--target-url` values are rejected in mock mode. The
built-in runtime is a stdlib stub server in `asta-worker:1.0` (no new
image; rebuild it after upgrading); `wiremock` is opt-in, requires
pre-pulling `wiremock/wiremock:3.9.1`, and is labelled not verified
live by ASTA. After the run the request journal is fetched and
verified against `--mock-expect` calls: unstubbed calls and unmet
expectations are findings that fail the verdict — never silently
passed. Sidecars publish no host ports and are cleaned up in
`finally`.

**Other surfaces:** API `GET /api/v1/projects/{id}/mutation`,
`GET /api/v1/runs/{run_id}/mutation|mocks`,
`GET/POST /api/v1/projects/{id}/mocks[/generate|approve-all|{id}/approve|reject|edit]`
(write scope for review actions; read-only tokens never mutate), plan
create fields `techniques`/`mutation_*`/`requires_mocks`/`mock_expect`/
`mock_runtime`; Web UI run-detail Mutation + Mocks panels, Mocks page,
plan-form options; MCP `asta_mutation_results` / `asta_list_mocks`
(read-only — never run mutation or approve mocks); shell `/mutation`
(read-only) + `/mocks <subcommand>`. Manual script:
`docs/manual-test-script-m5b.md`.

### Protocol + async testing (M5c) — GraphQL/WebSocket/SOAP/gRPC + async outcomes

**Opt-in spec files:** approved checks live in JSON/YAML files inside
the project. `asta plan [PATH] --types "api,integration"
--protocol-check specs/protocol.json --async-check specs/async.json`
(repeatable; each flag implies its technique: `protocol` is valid for
api/integration/system, `async` for integration/system). Spec file
hashes, referenced schema/WSDL/proto hashes, targets, caps, timeouts
and credential *references* (never values) are bound into the plan
approval hash — editing a spec means a new plan + approval. Literal
secret fields in specs are rejected. Without specs, the capabilities
are excluded with an opt-in reason, never silently passed.

Protocol check example (`specs/protocol.json`):

```json
{"checks": [
  {"id": "gql-hello", "name": "GraphQL hello", "protocol": "graphql",
   "target": "/graphql", "query": "{ hello }",
   "assertions": [{"path": "data.hello", "equals": "world"}]},
  {"id": "ws-echo", "name": "WebSocket echo", "protocol": "websocket",
   "target": "/ws/echo", "messages": ["ping"],
   "expect_message_contains": ["pong"]},
  {"id": "soap-add", "name": "SOAP add", "protocol": "soap",
   "target": "/soap", "wsdl_target": "/soap/wsdl",
   "expect_operations": ["Add"],
   "envelope": "<soap:Envelope xmlns:soap=\"http://schemas.xmlsoap.org/soap/envelope/\"><soap:Body><Add><a>2</a><b>3</b></Add></soap:Body></soap:Envelope>",
   "xml_assertions": [{"path": "Envelope.Body.AddResponse.result",
                       "equals": "5"}]},
  {"id": "grpc-list", "name": "gRPC services", "protocol": "grpc",
   "expect_services": ["calc.Calculator"]}
]}
```

Async check example (`specs/async.json`; needs
`--service-sidecar redis` and the app sidecar for the HTTP trigger):

```json
{"checks": [
  {"id": "job-done", "name": "Job completes",
   "trigger": {"kind": "http", "target": "/jobs", "method": "POST",
               "body": {"a": 2, "b": 3}},
   "outcome": {"kind": "redis_key", "key": "job:result",
               "equals": "5"},
   "timeout_seconds": 30, "poll_interval_ms": 500},
  {"id": "poison-dlq", "name": "Poison message lands in DLQ",
   "trigger": {"kind": "http", "target": "/jobs/poison",
               "method": "POST"},
   "outcome": {"kind": "dlq_redis_stream", "stream": "dlq:jobs",
               "contains": "poison"},
   "timeout_seconds": 30}
]}
```

GraphQL also supports `introspection: true` with `schema_file` /
`schema_snapshot` breaking-change diff; WebSocket supports
`expect_auth_rejection`, `expect_close_code`, `expect_messages`;
SOAP supports `expect_fault`/`fault_contains`; gRPC supports unary
`grpc_service`/`grpc_method`/`request`/`expect_grpc_status` (streaming
is unsupported with reason; reflection must be enabled on the server).
Async triggers: `http`, `redis_stream`, `redis_list`, `kafka`, `none`
(scheduled/cron outcome window); outcomes: `redis_key`,
`redis_stream`, `kafka_topic`, `http`, `dlq_redis_stream`,
`dlq_kafka_topic`. ASTA talks only to its own Redis/Kafka sidecars —
external brokers and external/production targets in sidecar mode are
rejected. Caps are re-enforced in the worker (WebSocket <= 20
messages, <= 64 KiB, <= 30 s; async timeout <= 300 s). A timeout fails
with polling evidence (attempts/elapsed/last observed); inferred,
unconfirmed expected results can neither pass nor fail.

**Other surfaces:** API plan fields `protocol_checks`/`async_checks`,
read-only `GET /api/v1/projects/{id}/protocol|async` and
`GET /api/v1/runs/{run_id}/protocol|async`, project-detail discovery
evidence; Web UI run-detail Protocol & Async panel + plan-form spec
options; MCP `asta_protocol_results` / `asta_async_results`
(read-only — never execute checks or approve specs); shell
`/protocol` + `/async` (read-only). Manual script:
`docs/manual-test-script-m5c.md`. gRPC is not live-verified yet; Kafka
is fake-tested with optional manual verification. Rebuild the worker
image after upgrading (it now carries pinned websockets/redis/
kafka-python/grpcio).

---

### `asta diff`

**Purpose:** Compare two saved runs (`RUN_A` baseline vs. `RUN_B` target) to report regressions (`Passed → Failed/Error`), fixes (`Failed/Error → Passed`), newly flaky or resolved-flaky checks, newly added or removed tests, and significant duration changes (`> 10%`).

- **When to use:** After running tests on a PR or code change to verify no regressions were introduced compared to an earlier baseline run.
- **Syntax:**
  ```text
  asta diff RUN_A RUN_B [OPTIONS]
  ```
- **Arguments:**
  - `RUN_A` *(required, text)* — Baseline run name (`--name`), exact run ID, or unique prefix (e.g., `baseline` or `run_12ab`).
  - `RUN_B` *(required, text)* — Comparison run name (`--name`), exact run ID, or unique prefix.
- **Options:**
  - `--project TEXT` — Optional project path to scope run lookup. If omitted, ASTA searches saved runs across all projects in the workspace starting from `RUN_A`.
  - `--json` *(flag)* — Emit structured JSON comparison (`command: "diff"`, `status: "completed"`).
  - `-h`, `--help` — Show command help.
- **Examples:**
  ```powershell
  asta diff baseline after-fix
  asta diff run_a1b2 run_e5f6 --project D:\repos\my-app --json
  ```

---

### `asta mcp serve`

**Purpose:** Launch the Phase 2 Model Context Protocol (MCP) stdio server (`IF-MCP-001`) built on the official MIT-licensed `mcp` Python SDK (`asta.mcp_server` / `apps/mcp/server.py`).

- **Exposed MCP Tools:** `asta_inspect`, `asta_plan`, `asta_list_plans`, `asta_select_plan`, `asta_approve`, `asta_run`, `asta_rerun`, `asta_test`, `asta_status`, `asta_cancel`, `asta_report`, `asta_diff`, `asta_suggest`, `asta_draft`, `asta_explore`, `asta_fix`, `asta_heal`, `asta_init`, `asta_project_*`, `asta_understand`, `asta_list_use_cases` (G1), `asta_list_cases`, `asta_generate_cases` (G2), `asta_list_generated`, `asta_generate_code` (G3, never apply), and `asta_list_defects`, `asta_case_report` (G4, read-only — defect close/severity and retest stay CLI/UI), and `asta_mutation_results`, `asta_list_mocks` (M5b, read-only — never run mutation or approve mocks), and `asta_protocol_results`, `asta_async_results` (M5c, read-only — never execute protocol/async checks or approve specs).
- **Safety Guarantees:** Shares the exact core engine and `ApprovalBinding` checks with the CLI; `asta_approve` refuses unconfirmed automatic approvals (`confirm_human_approval=false`) and directs the host back to human CLI confirmation when needed.
- **Examples:**
  ```powershell
  asta mcp serve
  # or directly via module entrypoint:
  .\.venv\Scripts\python.exe -m apps.mcp.server
  ```

---

### `asta serve`

**Purpose:** Launch the local FastAPI `/api/v1/*` REST API (`IF-API-001`, `IF-API-002`, `FR-REP-009`, `ADR-026`) and optionally serve the built React/TypeScript/Vite Web UI (`apps/web/dist/`) on `127.0.0.1:8000` (requires optional `api` extra: `uv sync --extra api`).

- **Security Defaults:** Binds loopback `127.0.0.1` only (non-loopback hosts refused without `--allow-non-loopback`), HS256 JWT auth (24h access / 7d refresh / 60s single-artifact media ticket), bootstrap token stored at `.asta/api_bootstrap_token` (or `ASTA_API_BOOTSTRAP_TOKEN`), SSE live progress over `fetch()` `Authorization` header, and project-scoped artifact ACLs with HTTP `Range` streaming.
- **Launch Workflows (both supported):**
  ```powershell
  # Single-process (API + built Web UI bundle):
  asta serve --host 127.0.0.1 --port 8000 --open-browser

  # Split development servers:
  .\.venv\Scripts\python.exe -m uvicorn apps.api.app:app --host 127.0.0.1 --port 8000 --reload
  cd apps\web; npm run dev
  ```

---

### `asta publish`

**Purpose:** Explicitly opt-in CI/CD publishing (`ASTA-405` / `ASTA-406`) for deduplicated GitHub/GitLab PR comments, inline file/line annotations, commit status gates (`asta publish pr`), and deduplicated Jira / GitHub Issues / Linear bug-ticket sync from `ASTA-306` `BugCard`s (`asta publish issues`).

- **Safety Guarantees:** Default-off (requires `--publish` or `--dry-run`), target allowlist via `[integrations]` in `asta.toml` (or `--allow-target`), credentials resolved strictly through `CredentialResolver` (`env:VAR`, `os-keyring:svc:acct`, `file:PATH`), bearer-first + `SecretRedactor` outbound redaction, `follow_redirects=False`, and closed external tickets skipped unless `--reopen`.
- **Examples:**
  ```powershell
  asta publish pr --provider github --target owner/repo --pr 42 --run-id run_123 --dry-run
  asta publish pr --provider github --target owner/repo --pr 42 --sha abc123 --run-id run_123 --credential-ref env:GITHUB_TOKEN --annotations --status-gate --publish
  asta publish issues --provider jira --target ASTA --run-id run_123 --credential-ref env:JIRA_TOKEN --min-severity medium --publish
  ```

---

### `asta baseline`

**Purpose:** Manage approved visual regression baselines (`ASTA-502`) stored in SQLite (`visual_baselines`) backed by SHA-256 content-addressed PNG blobs.

- **Subcommands:**
  - `asta baseline list [PATH] [--browser ENGINE] [--viewport PRESET|WxH] [--theme light|dark] [--json]` — List approved visual baselines for a project.
  - `asta baseline approve [PATH] --run-id ID [--snapshot-key KEY|URL] [--browser ENGINE] [--viewport PRESET|WxH] [--theme light|dark] [--all] [--json]` — Verify `checked_clean` screenshot artifacts from a run and promote them to approved baselines. Requires `--all` or at least one explicit filter.
  - `asta baseline delete [PATH] BASELINE_ID [--json]` — Delete a visual baseline record without deleting shared content-addressed blobs.
- **Examples:**
  ```powershell
  asta baseline list http://localhost:3000 --browser chromium
  asta baseline approve http://localhost:3000 --run-id run_123 --all
  asta baseline approve http://localhost:3000 --run-id run_123 --viewport desktop --theme light
  asta baseline delete http://localhost:3000 bl_abc123
  ```

---

## 11. Black-Box Web/API & Manual Web-Page Testing Guide (`v1.8.0`)

ASTA `v1.8.0` (capability introduced in `v1.4.0`) supports live black-box testing against running local (`localhost` / `127.0.0.1`) or authorized staging HTTP(S) servers without modifying the target repository, alongside manual Playwright script recording and Dockerized replay.

### Testing `polycalc` End-to-End (Live API + React UI)

`polycalc` ships a FastAPI backend (`http://localhost:8000`, OpenAPI at `/openapi.json`) and a Vite/React frontend (`http://localhost:3000`). Keeping `polycalc/asta.toml` untouched for white-box unit tests, run black-box tests in separate terminals:

```powershell
# Terminal 1: Start PolyCalc FastAPI backend
cd D:\Alabhya\ASTA\polycalc\backend
..\..\.venv\Scripts\python.exe -m uvicorn app:app --host 0.0.0.0 --port 8000

# Terminal 2: Start PolyCalc React frontend
cd D:\Alabhya\ASTA\polycalc\frontend
npm run dev -- --host 0.0.0.0 --port 3000

# Terminal 3 (ASTA workspace, e.g. D:\Alabhya\ASTA):
# A) Black-box OpenAPI contract test against backend (:8000)
.\.venv\Scripts\python.exe -m asta.cli project add http://localhost:8000 --black-box --confirm-ownership --types api
.\.venv\Scripts\python.exe -m asta.cli plan http://localhost:8000 --types api --openapi-spec auto --name polycalc-api
.\.venv\Scripts\python.exe -m asta.cli approve http://localhost:8000 --confirm-all
.\.venv\Scripts\python.exe -m asta.cli run http://localhost:8000 --name api-smoke
.\.venv\Scripts\python.exe -m asta.cli report http://localhost:8000 --run-id api-smoke --format markdown,json

# B) Black-box browser UI + axe-core WCAG crawl/audit against frontend (:3000)
.\.venv\Scripts\python.exe -m asta.cli project add http://localhost:3000 --black-box --confirm-ownership --types "ui,accessibility"
.\.venv\Scripts\python.exe -m asta.cli inspect http://localhost:3000 --crawl --max-pages 5
.\.venv\Scripts\python.exe -m asta.cli draft http://localhost:3000
.\.venv\Scripts\python.exe -m asta.cli plan http://localhost:3000 --types "ui,accessibility" --name polycalc-ui
.\.venv\Scripts\python.exe -m asta.cli approve http://localhost:3000 --confirm-all
.\.venv\Scripts\python.exe -m asta.cli run http://localhost:3000 --name ui-smoke
.\.venv\Scripts\python.exe -m asta.cli report http://localhost:3000 --run-id ui-smoke --format markdown,json
```

> **Note:** Build/update `asta-worker-playwright:1.1` before running black-box browser checks (`docker build -t asta-worker-playwright:1.1 -f asta/worker/Dockerfile.playwright .`).

### Testing Any Web Page with Manual Playwright Scripts (`codegen` -> `--import-spec`)

To perform interactive exploratory testing in your browser and have ASTA execute the recorded assertions deterministically inside Docker:

```powershell
# 1. Record clicks, form fills, and assertions visually in Playwright Codegen
npx playwright codegen http://localhost:3000 -o calculator.spec.ts

# 2. Import the recorded spec and generate a crawl-backed plan (UI + accessibility)
asta project add http://localhost:3000 --black-box --confirm-ownership --types "ui,accessibility"
asta inspect http://localhost:3000 --crawl --max-pages 5
asta plan http://localhost:3000 --types "ui,accessibility" --import-spec .\calculator.spec.ts --name manual-e2e
asta approve http://localhost:3000 --confirm-all
asta run http://localhost:3000 --name manual-run
asta report http://localhost:3000 --run-id manual-run --format html,junit,json
```

---

## 12. Appendix A: `asta.toml` Configuration Reference

Generate a starter file with `asta init`. Schema version `1` uses `[project]`, `[scope]`, `[execution]`, and optional `[api]`:

```toml
schema_version = 1

[project]
name = "my-project"
source = "."

[scope]
types = ["unit", "integration"]
risk_approval = "low"   # low | medium | high | critical

[execution]
timeout_seconds = 300   # integer 1..300
max_workers = 1         # integer 1..16 (parallel per-check worker pool; default 1)

[api]
# target_url = "https://staging.example.com/"
# openapi_spec = "openapi.yaml"
# allow_private_targets = false
# allow_loopback_targets = false
# max_operations = 20
# credential_reference = "os-keyring:asta-api:my-project"
# credential_header = "Authorization"
# credential_prefix = "Bearer "
# assertions = [{ id = "health", path = "/health", expected_status = 200 }]

[quality_gates]   # optional, M2b (ASTA-210)
# coverage_threshold = 80.0            # minimum measured line coverage %
# branch_coverage_threshold = 70.0     # minimum measured branch coverage %
# fail_on_gate_breach = true           # true: gate breach rejects the run (exit 1)

[security]        # optional, M2b (ASTA-213)
# tools = ["semgrep", "bandit", "gitleaks", "pip-audit", "osv-scanner"]
# fail_on_severity = "high"            # critical | high | medium | low

[auth]            # optional, M2b (ASTA-214) — credential references only
# mode = "header_token"                # header_token | token_exchange | storage_state
# credential_reference = "env:MY_TOKEN"
# login_path = "/auth/login"           # token_exchange only (same-origin)
# token_field = "access_token"         # token_exchange only
# storage_state_ref = "env:ASTA_STORAGE_STATE_JSON"  # storage_state only

[ai]              # optional, M2c (ASTA-221) — disabled & Ollama-first by default
# enabled = false
# provider = "ollama"                  # ollama | anthropic | openai | gemini
# model = "qwen2.5-coder:7b"
# vision_model = "qwen2.5vl:7b"
# endpoint = "http://127.0.0.1:11434"
# credential_ref = "env:OPENAI_API_KEY"  # required for remote providers; never literal secrets
# allow_remote = false                 # explicit opt-in required for remote providers
# require_preview_confirmation = true
# max_tokens_per_run = 32000
# max_retries = 2
# timeout_seconds = 60

[visual]          # optional, M5a (ASTA-501 / ASTA-502) — deterministic layout & visual regression
# enabled = false
# browsers = ["chromium"]              # chromium | firefox | webkit
# viewports = ["mobile", "tablet", "desktop"]   # presets or WxH (e.g. "1440x900")
# themes = ["light", "dark"]           # light | dark
# max_diff_ratio = 0.005               # float 0.0..1.0
# channel_tolerance = 8                # int 0..255 per RGBA channel
# fail_on_missing_baseline = false
# responsive_checks = ["horizontal_overflow", "element_overlap", "clipped_text", "contrast_low"]
```

> **Security rule:** Never place plaintext API keys or passwords inside `asta.toml`. Always use `credential_reference` / `credential_ref` pointing to an OS keyring entry or environment variable reference.

**M2c / Black-Box Execution notes (`v1.3.0` – `v1.3.2`):**

- **Context Extractor (ASTA-220):** `asta inspect <dir> --context` extracts bounded AST/route/schema slices (`ModuleContext` / `ContextBundle`) under character budgets without importing target code.
- **Tiered LLM Gateway (ASTA-221):** `[ai]` defaults to `enabled = false` and Ollama-first; remote providers require `allow_remote = true`, payload preview confirmation, secret scrubbing (`SecretRedactor`), and `AuditFacade.ai_model_invoked()` logging.
- **Requirement Oracles (ASTA-225):** `asta inspect|draft --spec <file>` ingests Markdown PRDs, user stories, YAML, or Jira JSON exports into `RequirementOracle` records (`user_criteria`).
- **NL Scope Normalization (ASTA-222):** `asta plan <path> --nl "..." --confirm-scope` maps natural language via deterministic rules (plus optional enabled AI fallback) and always requires explicit confirmation.
- **Black-Box URL Intake, Crawler & Execution (`v1.3.0` / `v1.3.2`):** `asta project add <url> --black-box --confirm-ownership` registers authorized URLs non-executing; `asta inspect <url> --crawl` crawls into `.asta/projects/<id>/context/page_contexts.json`; `asta draft <url>` emits `tests/e2e/crawled_web.spec.ts`; `asta plan <url> --openapi-spec auto` caches OpenAPI JSON specs; `asta plan <url> --import-spec <file>` binds external Playwright specs for deterministic Docker replay (`host.docker.internal` enabled automatically for explicitly authorized loopback targets).
- **Phase 2 MCP Server (ASTA-223):** `asta mcp serve` exposes ASTA's core workflow over stdio MCP cleanly without bypassing human approvals or Docker isolation.

**M2b notes:**

- **Coverage (ASTA-210):** pytest (pytest-cov), Jest/Vitest, and Go runs measure real line/branch coverage into `report.json` (`coverage` object) and `asta diff` deltas. Unmeasured coverage is still reported as `not measured` — never estimated. A `[quality_gates]` breach sets quality disposition `Rejected` and exit code `1` unless `fail_on_gate_breach = false`.
- **Security scans (ASTA-213):** `asta test --types security` runs opt-in offline scanners (`semgrep`, `bandit`, `gitleaks`, `pip-audit`, `osv-scanner`) in `asta-worker-security:1.1` (`--network none`; vulnerability DBs sync during dependency preparation). Critical/high findings fail the check and appear as `security_finding` entries in JSON/SARIF reports.
- **Auth sessions (ASTA-214):** `header_token` reuses the static credential; `token_exchange` posts `{"credential": <resolved secret>}` to the same-origin `login_path` inside the API worker and uses the returned `token_field` value; `storage_state` writes the referenced Playwright storageState JSON to an ephemeral `0o600` scratch file and exposes its path via `ASTA_STORAGE_STATE` (wire `use: { storageState: process.env.ASTA_STORAGE_STATE }` in your `playwright.config.*`). Session secrets are never persisted to the database, artifacts, or reports.
- **Regression scoping (ASTA-212):** `asta plan|test --changed-since <git-ref>` (e.g. `HEAD~1`) narrows selectors to impacted tests via a static import graph + naming conventions, falls back to the full suite when mapping is uncertain, and records provenance in the plan. `--full-suite` overrides scoping.

---

## 13. Appendix B: Supported Docker Worker Images & Sidecars

Worker containers run as non-root `1000:1000` with read-only rootfs, `--cap-drop=ALL`, `no-new-privileges:true`, `/workspace/source:ro`, and deny-by-default networking (`--network none` unless scoped API/Playwright egress is explicitly planned).

| Adapter | Supported Scope | Worker Image | Build Command (from ASTA repo root) |
|---|---|---|---|
| `pytest_adapter` | Python unit / integration / system / regression | `asta-worker:1.0` | `docker build -t asta-worker:1.0 -f asta/worker/Dockerfile .` |
| `schemathesis_adapter` | OpenAPI contract testing | `asta-worker:1.0` | *(uses `asta-worker:1.0`)* |
| `httpx_adapter` | HTTPX API assertion checks | `asta-worker:1.0` | *(uses `asta-worker:1.0`)* |
| `jest_adapter` | JavaScript / TypeScript (Jest / Vitest) | `asta-worker-node:1.1` | `docker build -t asta-worker-node:1.1 -f asta/worker/Dockerfile.node .` |
| `go_test_adapter` | Go (`go test -json ./...`) | `asta-worker-go:1.1` | `docker build -t asta-worker-go:1.1 -f asta/worker/Dockerfile.go .` |
| `playwright_adapter` | Browser UI & axe-core accessibility | `asta-worker-playwright:1.1` | `docker build -t asta-worker-playwright:1.1 -f asta/worker/Dockerfile.playwright .` |
| `junit_adapter` | Java (Maven / Gradle / JUnit) | `asta-worker-java:1.1` | `docker build -t asta-worker-java:1.1 -f asta/worker/Dockerfile.java .` |
| `dotnet_test_adapter` | .NET (`dotnet test`) | `asta-worker-dotnet:1.1` | `docker build -t asta-worker-dotnet:1.1 -f asta/worker/Dockerfile.dotnet .` |
| `security_adapter` | Offline SAST / secrets / dependency vulnerabilities (M2b) | `asta-worker-security:1.1` | `docker build -t asta-worker-security:1.1 -f asta/worker/Dockerfile.security .` |

**Supported `--service-sidecar` values (`plan` / `test`):** `postgres`, `redis`, `mysql`, `kafka`.

---

## 14. Appendix C: Troubleshooting

- **`Project not found. Run 'asta project add' first.` (Exit code `2`)**  
  Make sure you are in the **same working directory** where you originally ran `asta project add` (workspace metadata is stored in `./.asta/`), or run `asta project add <path> --confirm-ownership` (or use `asta test <path>`).
- **`Docker worker unavailable ... image 'asta-worker...' missing` (Exit code `2`)**  
  Ensure Docker Desktop is running with the **Linux containers (WSL2)** engine, and build the required worker image(s) listed in [Appendix B](#13-appendix-b-supported-docker-worker-images--sidecars).
- **`Approval missing` / `Plan updated... invalidated` (Exit code `2`)**  
  Your scope, `asta.toml`, or plan changed since your last approval. Re-run `asta plan <path>` (if config changed) and `asta approve <path> --confirm-all`.
- **`Project '<name>' is archived and read-only` (Exit code `2`)**  
  Archived projects block mutating operations. Run `asta project update <path> --status active` to re-enable planning and execution.
- **`No active run to cancel` (Exit code `2`)**  
  There is no running job; inspect the final state with `asta status <path>`.

## Mobile testing + doctor (M6a, v2.6.0 candidate)

- `asta doctor [--port 8000] [--wheel] [--json]` — read-only checks of
  Python, Docker daemon, worker images, serve port, disk, Android
  KVM/emulator readiness and the iOS host gate, each with the exact fix
  command. `--wheel` also runs the wheel build smoke (temp dir).
- `asta plan <project> --mobile-check specs/mobile.json` — approved,
  hash-bound mobile spec (Android APK in project + Maestro journey
  steps; iOS checks host-gated unsupported without macOS + Xcode).
  Spec flag selects the mobile checks regardless of `--types`.
  Android runs only on a headless emulator in `asta-worker-android:1.0`
  (build: `docker build -t asta-worker-android:1.0 -f asta/worker/Dockerfile.android .`),
  never a host/personal device. Manual script:
  `docs/manual-test-script-m6a.md`.
