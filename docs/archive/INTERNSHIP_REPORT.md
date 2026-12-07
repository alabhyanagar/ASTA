# INTERNSHIP REPORT: AUTONOMOUS SOFTWARE TESTING PLATFORM (ASTA)

---

## 1. ORGANIZATION PROFILE

### 1.1 Overview of the Organization
*[To be completed by the author — insert organization overview, background, mission, and vision.]*

### 1.2 Core Offerings and Domain Focus
*[To be completed by the author — insert core products, services, and domain focus areas.]*

### 1.3 Internship Role and Responsibilities
During the internship period (`16-11-2026` to `06-12-2026`, excluding scheduled examination holidays and weekends), I worked as an **AI / ML & Software Engineering Intern** on the design, implementation, verification, and demonstration of **ASTA (Autonomous Software Testing Platform)**—a CLI-first, locally installed, deterministic software testing and governance platform.

My core responsibilities spanned the complete software engineering lifecycle:
- **Requirements & Architecture Specification:** Authored and refined product/technical artifacts including the Product Requirements Document (`PRD.md`), Software Requirements Specification (`SRS.md`), Technical Architecture Document (`TAD.md`), Architectural Decision Records (`ADR_REGISTER.md`), and security threat model (`SECURITY_THREAT_MODEL.md`), resolving 15 open TBD items and freezing 12 ADRs.
- **Core Testing & Governance Engine:** Implemented project intake, TOML/JSON schema validation, read-only multi-stack static inspection, canonical test taxonomy, capability applicability evaluation, deterministic test planning, and plan-bound approval workflows.
- **Containerized Sandbox & Egress Security:** Built and hardened the isolated Docker execution backend (`DockerSandbox`), implementing read-only source mounts, non-root execution, dropped Linux capabilities, strict resource limits, and SSRF/DNS-rebinding egress guards.
- **Adapters, Evaluation & Multi-Format Reporting:** Developed native test adapters (`pytest_adapter`, `schemathesis_adapter`, `httpx_adapter`) and adapter SPI manifests, deterministic evaluation logic, and multi-format reporting (JSON, Markdown, interactive HTML, JUnit XML, SARIF, CSV, PDF) with cryptographic replay.
- **CLI, Testing & Demo Engineering:** Built and debugged the unified `asta` CLI, executed 270+ automated tests (including adversarial security and bug-garden suites), reorganized documentation into `docs/`, and engineered the **PolyCalc** multi-stack demo application for live presentation.

### 1.4 Work Environment and Learning Experience
The development environment combined **Windows 11**, **Docker Desktop (Linux containers)**, **Python 3.12**, **VS Code**, and **Git**, managed with `uv` / `venv` and `pytest`. Work followed a disciplined milestone-gated methodology (**M0 Design Freeze → M1a Safe Skeleton → M1b Isolated Pytest Slice → M1c API & Reporting → M1d Gate D Release**), where every requirement was traced to code and verified through automated tests before advancing.

Key professional and technical takeaways from this environment included:
- Designing **fail-closed security boundaries** where untrusted repositories are inspected without code execution and tested inside ephemeral, network-isolated containers.
- Enforcing **deterministic engineering guarantees**—separating AI-assisted drafting/suggestions from deterministic, evidence-backed pass/fail verdicts.
- Practicing **release-gate discipline**, including dependency/license auditing (65 packages), SHA-256 artifact hashing, and cross-platform Windows/Linux container troubleshooting.

---

## 2. INTRODUCTION

### 2.1 Project Overview
**ASTA (Autonomous Software Testing Platform)** is a locally installed, CLI-first software testing orchestration and governance application. Given a local software repository, ASTA performs read-only static inspection to identify languages, frameworks, manifests, and test suites; constructs a deterministic, versioned test plan with explicit risk levels and resource limits; requires human review and approval before execution; runs approved checks inside isolated Docker containers; evaluates outcomes deterministically from collected evidence; and generates both domain-specific and consolidated reports across seven output formats.

Unlike opaque cloud CI scripts or unconstrained AI coding agents, ASTA keeps the user in control of test scope, target authorization, credentials, and verdicts while maintaining a tamper-evident SQLite audit trail and content-addressed artifact store.

### 2.2 Problem Statement
Modern multi-language software projects face recurring testing and governance challenges:
1. **Fragmented Tooling:** Teams juggle separate commands and output formats across Python (`pytest`), JavaScript/TypeScript (`vitest`/`jest`), Go (`go test`), and OpenAPI contract tools (`schemathesis`), making unified visibility difficult.
2. **Unsafe Local Execution:** Running unvetted or third-party test suites directly on a developer's host machine risks arbitrary file modification, secret leakage from environment variables, and unintended outbound network calls.
3. **Non-Deterministic & Unverifiable Verdicts:** Ad-hoc scripts and LLM-based test tools often conflate heuristic opinions with verified pass/fail outcomes, hide untested or skipped scope, and lack immutable run evidence.
4. **High Manual Setup Overhead:** Identifying project stacks, binding expectations, tracking regressions across runs, and producing compliance-ready reports (JUnit XML, SARIF, HTML, PDF) require significant manual glue code.

### 2.3 Objectives
The primary objectives of ASTA are to:
1. **Automate Safe Discovery:** Inspect repositories read-only without importing or executing target modules, detecting languages, frameworks, manifests, and build/test commands.
2. **Enforce Plan-Before-Execution Governance:** Present versioned, SHA-256-hashed test plans with explicit risk levels and expectation provenance, requiring approval before any worker starts.
3. **Isolate Execution by Default:** Run tests inside hardened Docker containers (`--network none`, read-only source mount, non-root `1000:1000`, dropped capabilities, CPU/memory/PID/output caps).
4. **Guarantee Deterministic Evaluation:** Derive verdicts strictly from formal specifications, existing assertions, and configured thresholds—never from AI guesses.
5. **Produce Auditable Multi-Format Reports:** Persist immutable run snapshots and generate JSON, Markdown, interactive HTML, JUnit XML, SARIF, CSV, and PDF reports with offline `--replay` verification.

### 2.4 Scope and Boundaries
**In Scope (Milestone 1 / v1.0.0):**
- Local CLI (`asta`) supporting full governed workflow (`project`, `inspect`, `plan`, `approve`, `run`, `status`, `cancel`, `rerun`, `report`) and streamlined local workflows (`init`, `test`, `diff`, `suggest`, `draft`).
- Read-only static inspection across Python, JavaScript/TypeScript, Go, Java, and C#/.NET manifests.
- Containerized execution for `pytest_adapter` (unit & integration), `schemathesis_adapter` (OpenAPI 3.0/3.1 contract testing), and `httpx_adapter` (API assertion checks), plus ephemeral sidecar orchestration for local API targets.
- SQLite metadata/audit persistence + SHA-256 content-addressed artifact storage + secret redaction.
- Seven report formats (JSON, Markdown, HTML, JUnit XML, SARIF, CSV, PDF) and the **PolyCalc** multi-stack demonstration project.

**Explicit Boundaries:**
- **Zero AI in Execution/Evaluation:** AI modules (`asta/ai/`) never execute inside workers or assign `Passed`/`Failed` verdicts.
- **No Unapproved Scope Expansion:** ASTA never runs checks outside user-selected scope or unauthorized network targets.
- **Deferred to M2:** Full container execution runners for `jest_adapter`, `go_test_adapter`, `junit_adapter`, `dotnet_test_adapter`, and `playwright_adapter` (whose adapter SPI implementations exist as scaffolds) and `asta.yaml`-driven execution overrides.

### 2.5 Development Methodology and Workflow
ASTA was developed using an incremental, **gate-verified milestone methodology**:
- **M0 (Design Freeze — Gates A & B):** Finalized PRD, SRS, TAD, threat model, 12 ADRs, requirement traceability matrix, and strict validation contracts.
- **M1a (Safe Skeleton):** Delivered read-only `inspect`, `plan`, `approve`, SQLite persistence, and audit logging with zero target code execution.
- **M1b (Isolated Execution Vertical Slice — Gate C):** Integrated `DockerSandbox` and `pytest_adapter` with adversarial container isolation tests.
- **M1c (API Testing & Multi-Format Reporting):** Added `schemathesis_adapter`, `httpx_adapter`, SSRF/egress controls, sidecar support, and schema-validated reporting with replay.
- **M1d (Release Candidate — Gate D):** Completed unified CLI commands (`test`, `init`, `diff`, `rerun`), 65-package license/vulnerability audit, full 270+ test suite verification, v1.0.0 release, documentation reorganization, and PolyCalc live demo hardening.

---

## 3. SYSTEM ANALYSIS & DESIGN

### 3.1 Existing System vs. Proposed Solution

| Dimension | Existing Ad-Hoc Testing (`pytest` / Scripts) | Proposed Solution (**ASTA Platform**) |
|---|---|---|
| **Project Discovery** | Manual inspection of folders, configs, and dependencies | Read-only static `inspect` engine fingerprinting languages, frameworks, and manifests |
| **Execution Environment** | Runs directly on host OS with full filesystem, env, and network access | Ephemeral Docker sandbox (`read_only=True`, `/workspace/source:ro`, `--network none`, `cap_drop=["ALL"]`) |
| **Governance & Approval** | Implicit execution; any script in repo runs immediately | Versioned `plan` with SHA-256 hash + explicit `approve` binding before execution |
| **Expectation Provenance** | Undocumented pass/fail reasons | Explicit provenance (`existing_test`, `openapi_spec`, `assertion_definitions`) & 8 deterministic statuses |
| **Scope Honesty** | Skipped or unconfigured layers silently ignored | Reports explicitly list `Included`, `Excluded`, `Blocked`, `Unsupported`, `Not Applicable`, and `Unmeasured` |
| **Audit & Traceability** | Ephemeral terminal stdout lost after run | SQLite audit trail + SHA-256 content-addressed artifacts + verifiable `--replay` reports |

### 3.2 Functional and Non-Functional Requirements

**Functional Requirements (from `SRS.md`):**
- **FR-1 (Project Intake & Configuration):** Register local projects (`asta project add`), validate `asta.toml` / inputs fail-closed with zero side effects on error.
- **FR-2 (Static Inspection):** Fingerprint project languages, frameworks, manifests, and commands without importing or running target code.
- **FR-3 (Deterministic Planning):** Generate reproducible `Plan` revisions (`plan_1.json`, ...) from inspection facts, `CapabilityRegistry`, and `ProjectScope`.
- **FR-4 (Plan-Bound Approval):** Record cryptographic approval bindings (`bind_<id>`) and automatically invalidate prior approvals if a plan changes materially.
- **FR-5 (Isolated Execution):** Execute approved checks in `DockerSandbox`, verify source tree SHA-256 unchanged before/after runs, and support run cancellation and `--flake-check` reruns.
- **FR-6 (Deterministic Evaluation & Reporting):** Map JUnit/JSON outputs to canonical statuses (`Passed`, `Failed`, `Error`, `Flaky`, `Skipped`, `Blocked`, `Unsupported`, `Inconclusive`) and emit multi-format reports with secret redaction.

**Non-Functional Requirements (from `ADR_REGISTER.md`):**
- **NFR-1 (Security & Isolation):** Non-root user (`1000:1000`), `no-new-privileges`, no host env leakage, SSRF/DNS-rebinding protection blocking loopback/private/link-local IPs unless explicitly authorized.
- **NFR-2 (Resource Bounds):** Default limits per check: `300s` timeout, `2048 MB` memory, `2.0` CPU cores, `50` max processes, `5 MB` output cap, `60 req/min` API rate limit.
- **NFR-3 (Reproducibility & Auditability):** Identical inputs yield identical plan hashes; every state transition and approval writes an audit event in `.asta/asta.db`.
- **NFR-4 (Portability & Compliance):** Python `3.12+`, Windows 11 + Docker Desktop / Linux compatibility, MIT-licensed core with audited dependencies.

### 3.3 Hardware and Software Requirements

| Category | Minimum / Verified Specification |
|---|---|
| **Operating System** | Windows 11 (with WSL2 / Docker Desktop) or Ubuntu 22.04+ LTS |
| **Processor & RAM** | 64-bit multi-core CPU (4+ cores recommended); 8 GB+ RAM (2 GB allocated per worker container) |
| **Disk Space** | 10 GB+ free storage for Docker worker images, SQLite state, and artifacts |
| **Runtime & Container Engine** | Python `3.12+` (`3.12.10` verified), Docker Desktop `4.30+` / Docker Engine |
| **Core Python Dependencies** | `click>=8.1.0`, `docker>=7.0.0`, `pydantic>=2.7.0`, `jsonschema>=4.22.0`, `PyYAML>=6.0.1`, `httpx>=0.27.0`, `schemathesis>=4.0.0`, `requests>=2.32.3`, `keyring>=25.2.0`, `pytest>=8.2.0`, `tomli>=2.0.1` |

### 3.4 System Architecture
ASTA uses a layered, decoupled architecture separating user interaction, deterministic planning, isolated execution, evaluation, and storage:
1. **CLI Presentation Layer (`asta/cli.py`, `asta/commands/*`):** Click-based unified CLI supporting both explicit governed commands (`project`, `inspect`, `plan`, `approve`, `run`, `report`) and developer shortcuts (`test`, `init`, `diff`, `rerun`).
2. **Inspection & Planning Layer (`inspection.py`, `taxonomy.py`, `capability.py`, `planner.py`, `recommendation.py`):** Converts static repository evidence into canonical checks and cryptographically hashed plans bound to user approvals.
3. **Isolated Worker & Adapter Layer (`worker/runner.py`, `worker/docker_sandbox.py`, `worker/egress.py`, `worker/sidecars.py`, `adapters/*`):** Translates approved checks into sandboxed container commands, manages optional sidecar services, enforces network policies, and redacts outputs.
4. **Evaluation, Persistence & Reporting Layer (`evaluator.py`, `state_machine.py`, `persistence.py`, `audit.py`, `reporting.py`):** Evaluates raw artifacts deterministically, persists runs/attempts/audit events in SQLite + SHA-256 content-addressed files, and renders 7 report formats.

*(Reference diagrams in repository: [architecture_overview.drawio.png](file:///D:/Alabhya/ASTA/docs/architecture/specs/architecture_overview.drawio.png) and [architecture_detailed.drawio.png](file:///D:/Alabhya/ASTA/docs/architecture/specs/architecture_detailed.drawio.png).)*

### 3.5 Data Flow and Control Logic
1. **Intake & Inspection:** `resolve_project_for_cli` loads/creates project metadata in `.asta/projects/<proj_id>/project.json`; `inspect_project()` emits categorized `InspectionFact` records (`language`, `framework`, `manifest`, `build_command`, `test_command`, `dependency`).
2. **Planning & Hashing:** `create_plan()` matches facts against `CapabilityRegistry` and `ProjectScope`, generating `PlanCheck` items and computing `content_hash = SHA-256(plan_revision, scope_types, policy_version, sorted checks)`.
3. **Approval Gate:** `RecommendationReviewWorkflow` binds `approved_checks` to the exact `plan_revision` and `content_hash`. `WorkerRunner` refuses execution (`PreflightError`) if no valid binding matches the current plan.
4. **Execution & Hash Verification:** Before launching containers, `WorkerRunner` computes `source_tree_hash_before`; runs each check inside `DockerSandbox`; captures `stdout`, `stderr`, `junit_xml`, and `worker_meta` into `.asta/artifacts/by_hash/`; and recomputes `source_tree_hash_after` to prove `Source Unchanged: True`.
5. **Evaluation & Reporting:** `DeterministicEvaluator` computes check/run verdicts and `QualityDisposition`, persists results to `.asta/asta.db`, and `ReportComposer` generates reports with SHA-256 verification.

### 3.6 UML Diagrams

#### 3.6.1 Use Case Diagram
```mermaid
flowchart LR
    Dev["Developer / Project Owner"]
    QA["QA Engineer"]
    Sec["Security Reviewer"]
    Lead["Engineering Lead"]

    subgraph ASTA["ASTA Platform (CLI)"]
        UC1["Inspect Project (asta inspect)"]
        UC2["Generate Test Plan (asta plan)"]
        UC3["Approve Scope & Risk (asta approve)"]
        UC4["Run Isolated Tests (asta run / asta test)"]
        UC5["Compare Runs & Rerun Flaky (asta diff / rerun)"]
        UC6["Generate & Replay Reports (asta report)"]
    end

    Dev --> UC1
    Dev --> UC2
    Dev --> UC4
    Dev --> UC5
    QA --> UC2
    QA --> UC3
    QA --> UC6
    Sec --> UC3
    Lead --> UC6
```

#### 3.6.2 Activity Diagram
```mermaid
flowchart TD
    Start(["Start: asta test / asta run"]) --> Inspect["Inspect Project Read-Only"]
    Inspect --> Plan["Create Versioned Plan + SHA-256 Hash"]
    Plan --> Gate{"Valid Approval Binding?"}
    Gate -- No --> Approve["Run asta approve / Auto-Approve Low Risk"]
    Approve --> Gate
    Gate -- Yes --> HashBefore["Compute Source Tree SHA-256 (Before)"]
    HashBefore --> Sandbox["Start Isolated DockerSandbox (ro source, no network)"]
    Sandbox --> Execute["Execute Adapter (pytest / schemathesis / httpx)"]
    Execute --> Collect["Collect & Redact JUnit / JSON / Logs"]
    Collect --> HashAfter["Verify Source Tree SHA-256 Unchanged"]
    HashAfter --> Eval["DeterministicEvaluator Assigns Verdict"]
    Eval --> Persist["Persist Run to SQLite + Content-Addressed Artifacts"]
    Persist --> Report["ReportComposer Generates Multi-Format Reports"]
    Report --> End(["End"])
```

#### 3.6.3 Class / Component Diagram
```mermaid
classDiagram
    class Project {
        +str id
        +str name
        +str source_path
        +ProjectScope scope
        +get_current_plan()
        +save()
    }
    class CapabilityRegistry {
        +dict capabilities
        +register(Capability)
        +evaluate_all(facts, scope)
    }
    class Plan {
        +int plan_revision
        +str content_hash
        +list~PlanCheck~ checks
        +save()
    }
    class WorkerRunner {
        +execute_run(project, selected_types)
        +rerun(project, flake_check)
        -_prepare_environments()
        -_start_sidecar()
    }
    class DockerSandbox {
        +execute(ExecutionRequest)
        +cleanup()
        -_wait_and_collect()
    }
    class DeterministicEvaluator {
        +evaluate_attempt()
        +evaluate_check()
        +evaluate_run()
    }
    class PersistenceManager {
        +store_artifact()
        +sync_project_record()
        +has_active_run_for_project()
    }
    class ReportComposer {
        +select_run()
        +build_report()
        +generate()
    }

    Project "1" --> "*" Plan
    CapabilityRegistry --> Plan : informs
    WorkerRunner --> DockerSandbox : isolates via
    WorkerRunner --> DeterministicEvaluator : evaluates via
    WorkerRunner --> PersistenceManager : persists to
    ReportComposer --> PersistenceManager : reads from
```

#### 3.6.4 Sequence Diagram
```mermaid
sequenceDiagram
    actor User
    participant CLI as ASTA CLI
    participant Planner as Planner & Approval
    participant Runner as WorkerRunner
    participant Docker as DockerSandbox
    participant Eval as DeterministicEvaluator
    participant DB as Persistence & Reports

    User->>CLI: asta test --types unit (or plan -> approve -> run)
    CLI->>Planner: inspect_project() + create_plan()
    Planner-->>CLI: Plan rev N (SHA-256 content_hash)
    CLI->>Planner: approve_command(confirm_all=True)
    Planner-->>CLI: ApprovalBinding (bind_id)
    CLI->>Runner: execute_run(project, selected_types)
    Runner->>Runner: Preflight checks + source SHA-256 (before)
    Runner->>Docker: Run container (/workspace/source:ro, --network none)
    Docker-->>Runner: Exit code, JUnit XML, stdout, stderr
    Runner->>Runner: Verify cleanup + source SHA-256 (after)
    Runner->>Eval: Evaluate attempt & assertions
    Eval-->>Runner: CheckEvaluation + QualityDisposition
    Runner->>DB: Save run, checks, artifacts, audit events
    Runner-->>CLI: RunSummary
    CLI->>DB: ReportComposer.generate(format="all")
    CLI-->>User: Execution Summary & Report Paths
```

---

## 4. IMPLEMENTATION

### 4.1 Tech Stack, Libraries, and Tools
- **Core Language & Packaging:** Python `>=3.12` (`pyproject.toml`, `setuptools`, `uv.lock`).
- **CLI & Configuration:** `click>=8.1.0`, `PyYAML>=6.0.1`, `tomli>=2.0.1`, `pydantic>=2.7.0`, `jsonschema>=4.22.0`.
- **Containerization & Security:** `docker>=7.0.0`, `asta/worker/Dockerfile` (`python:3.12-slim`), `keyring>=25.2.0`.
- **Test Runners & API Clients:** `pytest>=8.2.0` (`8.4.2` in worker), `schemathesis>=4.0.0` (`4.34.2` in worker), `httpx>=0.27.0` (`0.28.1` in worker), `requests>=2.32.3`.
- **Demo Target Stack (`polycalc/`):** FastAPI `0.110.0` + Uvicorn `0.29.0` (Python backend), React `18.2` + TypeScript `5.3` + Vite `5.0` + Vitest `1.2` (frontend), Go calculator module (`go.mod`), and `docker-compose.yml`.

### 4.2 Module Breakdown and Key Features

| Module / Package | Responsibility |
|---|---|
| `asta/cli.py` & `asta/commands/*` | Click command group registering `project`, `inspect`, `plan`, `approve`, `run`, `status`, `cancel`, `rerun`, `report`, `test`, `init`, `diff`, `suggest`, `draft`. |
| `asta/inspection.py` | Static repository analyzer extracting `language`, `framework`, `manifest`, `build_command`, `test_command`, and `dependency` facts. |
| `asta/capability.py` & `asta/taxonomy.py` | Registers built-in capabilities (`pytest_unit`, `pytest_integration`, `schemathesis_api`, `httpx_api_assert`), evaluates signals, and enforces risk authorization. |
| `asta/planner.py` & `asta/recommendation.py` | Creates deterministic `Plan` objects with `PlanProvenance` and manages plan-bound `ApprovalBinding` validity. |
| `asta/worker/docker_sandbox.py` | Hardened container runner enforcing `read_only=True`, `/workspace/source:ro`, `cap_drop=["ALL"]`, `no-new-privileges:true`, tmpfs `/tmp`, resource limits, and verified cleanup. |
| `asta/worker/egress.py` & `sidecars.py` | DNS/IP egress guard preventing SSRF against private/loopback ranges and ephemeral sidecar lifecycle manager for Postgres, Redis, MySQL, and API apps. |
| `asta/adapters/*` | `BaseAdapter`, `AdapterRegistry`, `pytest_adapter`, `schemathesis_adapter`, `httpx_adapter`, plus scaffolds for `jest`, `go_test`, `junit`, `dotnet_test`, and `playwright`. |
| `asta/evaluator.py` & `asta/reporting.py` | Deterministic status evaluation, custom assertion helper analysis, secret redaction, and generation of JSON, Markdown, HTML, JUnit XML, SARIF, CSV, and PDF reports. |
| `asta/persistence.py` & `asta/audit.py` | Versioned SQLite migrations (`asta.db`), content-addressed artifact store (`.asta/artifacts/by_hash/`), and structured audit event logging. |

### 4.3 End-to-End Execution Flow
1. **Initialization & Intake:** `asta project add <path>` (or `asta test` auto-init) creates `.asta/projects/<proj_id>/project.json` after confirming authorization.
2. **Inspection & Planning:** `asta plan --types unit,api` inspects the project without executing target code and writes `plan_<rev>.json` with exact command arguments, limits, and SHA-256 `content_hash`.
3. **Review & Approval:** `asta approve` displays included/excluded checks and creates `approval_bindings.json` linking `bind_<id>` to the plan hash.
4. **Sandboxed Run:** `asta run` verifies preflight state, hashes the source tree, prepares environments, launches `asta-worker:1.0` containers per check, collects JUnit XML and redacted stdout/stderr, verifies cleanup (`Cleanup Verified: True`) and source immutability (`Source Unchanged: True`), and prints the execution summary.
5. **Reporting & Comparison:** `asta report --format all` (or comma-separated formats) produces reports under `reports/<run_id>/`; `asta diff <run_a> <run_b>` highlights regressions, fixes, flaky changes, and duration deltas.

### 4.4 Database / Storage Schema and API Design

**SQLite Schema (`asta/persistence.py` → `.asta/asta.db`):**
- `projects`: Registered project IDs, names, source paths, and lifecycle status.
- `runs`: Run IDs, project foreign keys, status, verdict, `quality_disposition`, `risk_approval`, `partial_reason`, and timestamps.
- `checks` & `attempts`: Per-check outcomes, retry attempts, durations, and exit codes.
- `artifacts` & `run_artifacts`: Metadata and SHA-256 content hashes pointing into `.asta/artifacts/by_hash/<prefix>/<sha256>`.
- `approvals` & `audit_events`: Cryptographic approval records and immutable audit trail of scope changes, plan revisions, and executions.
- `snapshots`, `credential_refs`, `schema_migrations`: Run snapshots for `--replay`, non-secret credential references, and migration versioning.

**PolyCalc Demo API (`polycalc/backend/app.py`):**
- `GET /health`: Returns `{"status": "healthy", "service": "polycalc-backend"}` for sidecar readiness probing.
- `POST /calc`: Accepts `CalcRequest(operation, a, b)` (`add`, `subtract`, `multiply`, `divide`), validates division by zero (`HTTP 400`) and unknown operations (`HTTP 400`), and returns `CalcResponse(result, operation)`.

### 4.5 Challenges Encountered and Resolutions
1. **`DockerSandbox._wait_and_collect()` Signature Mismatch:** Dependency preparation passed `phase="deps"` to `_wait_and_collect()`, raising `TypeError` and leaving `fastapi` uninstalled. *Resolution:* Added optional `phase: str | None = None` to `_wait_and_collect()` in `asta/worker/docker_sandbox.py`.
2. **Offline Worker Dependencies & Pytest Markers:** Because `_prepare_environments` cleans up its container before test execution and workers run with `--network none`, `fastapi`/`uvicorn` were unavailable during `pytest_unit`, and `TestCalculator` lacked `@pytest.mark.unit` required by `-m unit`. *Resolution:* Pre-bundled `fastapi==0.115.6` and `uvicorn==0.34.0` in `asta/worker/Dockerfile`, rebuilt `asta-worker:1.0`, and added `@pytest.mark.unit` plus `sys.path` alignment in `polycalc/backend/tests/unit/test_calc.py`.
3. **`asta test` CLI & Approval Binding Bugs:** `asta test` previously crashed on positional arguments to `finish_command()`, failed to split comma-separated `--types`, ignored `--sidecar`/`--start-cmd`/`--health-url`, and produced an approval binding rejected by `WorkerRunner`. *Resolution:* Switched to keyword-only `finish_command(...)`, integrated `normalize_scope_types`, wired sidecar manifest config, and delegated approval to `approve_command(..., confirm_all=True)`.
4. **`asta report` and `asta diff` Mismatches:** `asta report` rejected comma-separated formats despite `ReportComposer` supporting them, and `asta diff` globbed missing `run_*.json` files instead of querying saved runs. *Resolution:* Enabled comma-separated format selection in `asta/commands/report.py`, added `--confirm` alias on `project delete`, and updated `asta/commands/diff.py` to resolve runs via `ReportComposer`.

---

## 5. RESULTS, TESTING & EVALUATION

### 5.1 Testing Strategy and Test Cases
Verification across ASTA spans multiple test layers in `tests/`:
- **Core Unit & Contract Tests:** `test_models.py`, `test_config.py`, `test_inspection.py`, `test_taxonomy.py`, `test_capability.py`, `test_planner.py`, `test_recommendation.py`, `test_state_machine.py`, `test_persistence.py`, `test_credentials.py`, `test_language_boundary.py`.
- **Execution, Sandbox & Security Tests:** `test_sandbox.py`, `test_sandbox_adversarial.py`, `test_egress_adversarial.py`, `test_gate_c_docker.py`, `test_adapters_and_evaluator.py`, `test_api_adapters_m1c.py`, `test_execution_e2e.py`.
- **Benchmark & CLI/Reporting Suites:** `test_m1_bug_garden_e2e.py`, `test_m1d1_closure.py`, `test_cli.py`, `test_reporting_m1c.py`.
- **Post-Fix Regression Verification:** After fixing the CLI and PolyCalc demo issues, `pytest tests/test_cli.py tests/test_reporting_m1c.py -q` passed **21/21 tests**, and `pytest tests/test_cli.py -q` passed **14/14 tests**.

### 5.2 System Outputs and Demonstrations
Live execution of ASTA against **PolyCalc** (`D:\Alabhya\ASTA\polycalc`) produced verified end-to-end results inside the isolated `asta-worker:1.0` container:
- **`asta inspect`:** Detected `python` (primary, `high` confidence), `fastapi`, `pydantic`, `pytest`, `httpx`, `uvicorn`, `react`, `jest`, `vitest`, `vite`, and manifests `pyproject.toml`, `requirements.txt`, `package.json`, `go.mod`, `docker-compose.yml`.
- **`asta plan --types unit,api`:** Generated Plan Revision `1` (`Content Hash: 77916d878309...`, `AI-Off: True`) with `pytest_unit` (`risk=low`, `Network: disabled (none)`).
- **`asta approve`:** Bound 1 included check (`bind_bf72235ceccd`).
- **`asta run` (`Run ID: run_1ceb52512d69`):**
  - `Status: completed`
  - `Overall Verdict: Passed in tested scope`
  - `Counts: total=1, passed=1, failed=0, flaky=0, skipped=0, blocked=0, unsupported=0, inconclusive=0, error=0`
  - `pytest_unit: Passed (All 6 executed test(s) passed)`
  - `Source Unchanged: True (sha256=5e691abb31a2...)`
  - `Cleanup Verified: True`

### 5.3 Performance Metrics and Analysis

| Metric / Threshold | Verified Target / Observed Result |
|---|---|
| **Release Test Suite (Gate D)** | 270+ tests passing; 65-package dependency/license audit clean (no GPL/copyleft violations) |
| **Post-Fix CLI & Reporting Suite** | 21 / 21 tests passed (`test_cli.py` + `test_reporting_m1c.py`) in ~6.5s |
| **Live PolyCalc Docker Run (`run_1ceb52512d69`)** | 6 / 6 unit tests passed in isolated container; 100% source integrity & cleanup verified |
| **Worker Resource Caps** | `300s` timeout, `2048 MB` memory, `2.0` CPU cores, `50` PIDs, `5 MB` output cap |
| **Quality Gate Targets (`ADR-QUALITY-THRESHOLDS`)** | Bug-garden recall >= 80%, flaky rate <= 10%, false-positive rate <= 5% |

### 5.4 Limitations and Edge Cases
- **Multi-Language Worker Execution Scope:** While `asta inspect` and `asta init` detect JS/TS (`vitest`/`jest`) and Go alongside Python, `CapabilityRegistry` and `WorkerRunner` currently execute `pytest_adapter`, `schemathesis_adapter`, and `httpx_adapter` in containers; JS/Go/Java/.NET/Playwright execution adapters remain scheduled for Milestone 2.
- **Configuration File Alignment:** `asta init` generates `asta.yaml`, whereas `asta/configuration.py` currently reads `asta.toml` for project-local target/API overrides.
- **Offline Worker Dependency Availability:** Because execution containers run with `--network none`, third-party Python dependencies required by target tests must be present in the worker image or pre-cached rather than downloaded at runtime.
- **Unresolved Custom Assertion Helper Flag:** Standard `assert` checks without explicit assertion-helper metadata may set `Quality Disposition` to `Needs review` even when all tests pass, prompting human audit of oracle provenance.

---

## 6. CONCLUSION AND FUTURE SCOPE

### 6.1 Key Learnings from the Internship
1. **Security-First Orchestration:** Designing container sandboxes (`read_only`, dropped capabilities, SSRF egress filtering, secret redaction) reinforced how critical isolation is when automating untrusted code execution.
2. **Deterministic Engineering over Hype:** Separating AI-assisted suggestions from deterministic, evidence-backed evaluation ensures test verdicts remain reproducible, auditable, and trustworthy.
3. **Specification-Driven Delivery:** Maintaining PRD, SRS, TAD, ADRs, and traceability matrices made debugging, milestone audits, and Gate D sign-off systematic rather than ad-hoc.
4. **End-to-End Integration Reality:** Building and debugging the live PolyCalc demo uncovered real integration edges (CLI argument parsing, Docker build context, container dependency persistence, and pytest marker filtering) that unit mocks alone did not catch.

### 6.2 Conclusion
The **ASTA (Autonomous Software Testing Platform)** project successfully delivered a working, local-first, Docker-isolated test orchestration and reporting platform (`v1.0.0`, Gate D signed off). Through deterministic planning, plan-bound approvals, hardened container execution, SQLite/SHA-256 artifact persistence, and seven-format reporting, ASTA addresses fragmentation, safety, and auditability gaps in modern software testing. The live **PolyCalc** demonstration verified end-to-end container isolation, test execution (`6/6` tests passing), source immutability, and verified cleanup.

### 6.3 Future Scope and Enhancements
- **M2 Multi-Language Execution Runners:** Wire `jest_adapter` (plus Vitest support), `go_test_adapter`, `junit_adapter`, `dotnet_test_adapter`, and `playwright_adapter` into `CapabilityRegistry` and dedicated language worker images.
- **Unified `asta.yaml` Configuration Loader:** Extend `asta/configuration.py` to consume `asta.yaml` generated by `asta init` alongside `asta.toml`.
- **Bounded AI Test Drafting:** Integrate local/API LLM workflows (`asta suggest`, `asta draft`) to propose gap-filling tests strictly as reviewable drafts requiring human approval.
- **CI/CD & Web Dashboard:** Add native GitHub Actions / GitLab CI PR comment bots consuming SARIF/JUnit outputs and a local web UI for exploring historical run diffs and interactive HTML reports.

---

## REFERENCES
1. ASTA Internal Specifications: `docs/architecture/specs/PRD.md`, `SRS.md`, `TAD.md`, `ADR_REGISTER.md`, and `SECURITY_THREAT_MODEL.md`.
2. ASTA Release & Operations Documentation: `docs/releases/changelogs/CHANGES.md` and `docs/operations/DEPLOYMENT_OPERATIONS_GUIDE.md`.
3. Python Software Foundation — Python 3.12 Documentation (`https://docs.python.org/3.12/`).
4. Pytest Documentation (`https://docs.pytest.org/`).
5. Docker Engine Security & `docker-py` SDK Documentation (`https://docs.docker.com/`).
6. Schemathesis — Property-Based API Testing for OpenAPI (`https://schemathesis.readthedocs.io/`).
7. FastAPI & HTTPX Documentation (`https://fastapi.tiangolo.com/`, `https://www.python-httpx.org/`).
8. OASIS SARIF v2.1.0 Specification & JUnit XML Reporting Format.

---

## APPENDIX A: SAMPLE CONFIGURATIONS, SCHEMAS, OR CODE

### A.1 Sample `polycalc/asta.yaml`
```yaml
version: '1.0'
stacks:
- python
- javascript
- go
test:
  python:
    unit:
      adapter: pytest_adapter
      selectors:
      - tests/unit
    integration:
      adapter: pytest_adapter
      selectors:
      - tests/integration
  javascript:
    unit:
      adapter: jest_adapter
      selectors:
      - tests/unit
    integration:
      adapter: jest_adapter
      selectors:
      - tests/integration
  go:
    unit:
      adapter: go_test_adapter
      selectors:
      - ./...
```

### A.2 Sample `asta/worker/Dockerfile`
```dockerfile
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN pip install --no-cache-dir pytest==8.4.2 httpx==0.28.1 schemathesis==4.34.2 requests==2.34.2 PyYAML==6.0.2 jsonschema==4.26.0 pydantic==2.14.4 fastapi==0.115.6 uvicorn==0.34.0

RUN groupadd -g 1000 asta \
    && useradd -u 1000 -g asta -m -d /home/asta -s /bin/sh asta \
    && mkdir -p /workspace /workspace/source /workspace/outputs \
    && chown -R asta:asta /workspace /home/asta

COPY --chown=asta:asta asta/worker/entrypoint.py /usr/local/bin/asta-worker-entrypoint
COPY --chown=asta:asta asta /opt/asta/asta
RUN chmod 0755 /usr/local/bin/asta-worker-entrypoint

ENV PYTHONPATH=/opt/asta
WORKDIR /workspace/source
USER 1000:1000

ENTRYPOINT ["python", "/usr/local/bin/asta-worker-entrypoint"]
```

### A.3 PolyCalc Backend API (`polycalc/backend/app.py`)
```python
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

app = FastAPI(title="PolyCalc API", version="1.0.0")

class CalcRequest(BaseModel):
    operation: str
    a: float
    b: float

class CalcResponse(BaseModel):
    result: float
    operation: str

@app.get("/health")
async def health():
    return {"status": "healthy", "service": "polycalc-backend"}

@app.post("/calc", response_model=CalcResponse)
async def calculate(req: CalcRequest):
    ops = {
        "add": lambda a, b: a + b,
        "subtract": lambda a, b: a - b,
        "multiply": lambda a, b: a * b,
        "divide": lambda a, b: a / b if b != 0 else None,
    }
    if req.operation not in ops:
        raise HTTPException(400, f"Unknown operation: {req.operation}")
    if req.operation == "divide" and req.b == 0:
        raise HTTPException(400, "Division by zero")
    return CalcResponse(result=ops[req.operation](req.a, req.b), operation=req.operation)
```

---

## APPENDIX B: ADDITIONAL SCREENSHOTS OR LOGS

### B.1 Verified Live Execution Log (`polycalc`)
```text
(asta) PS D:\Alabhya\ASTA\polycalc> asta inspect D:\Alabhya\ASTA\polycalc
--- Project Profile ---
Path: D:\Alabhya\ASTA\polycalc
Detected type: python
Language: primary
Frameworks: fastapi, pydantic, pytest, httpx, uvicorn, react, jest, vitest, vite
Manifests found: pyproject.toml, requirements.txt, package.json, go.mod, docker-compose.yml
Confidence: high

(asta) PS D:\Alabhya\ASTA\polycalc> asta plan --types unit,api
--- Testing Plan ---
Project: polycalc
Plan Revision: 1
Content Hash: 77916d878309...
Scope Types: unit, api
AI-Off: True
  [INCLUDED] Check(test_level=unit): Python Unit Testing (pytest)
    Adapter: pytest_adapter@1.0.0 | Network: disabled (none)

(asta) PS D:\Alabhya\ASTA\polycalc> asta approve D:\Alabhya\ASTA\polycalc
Approve 1 included check(s)? [y/N]: y
Approved 1 check(s) (binding: bind_bf72235ceccd)

(asta) PS D:\Alabhya\ASTA\polycalc> asta run D:\Alabhya\ASTA\polycalc
  Preparing test environments (installing dependencies)...
  Preparing pytest_adapter environment (requirements.txt, pyproject.toml)...
  Running pytest_unit (attempt 1/1)...
--- Execution Summary ---
  Run ID: run_1ceb52512d69
  Project: polycalc
  Status: completed
  Overall Verdict: Passed in tested scope
  Counts: total=1, passed=1, failed=0, flaky=0, skipped=0, blocked=0, unsupported=0, inconclusive=0, error=0
  Source Unchanged: True (sha256=5e691abb31a2...)
  Cleanup Verified: True
  - pytest_unit: Passed (All 6 executed test(s) passed)
```

### B.2 Architecture Diagrams
- System Overview Diagram: `docs/architecture/specs/architecture_overview.drawio.png`
- Detailed Component Architecture Diagram: `docs/architecture/specs/architecture_detailed.drawio.png`
