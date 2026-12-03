# ASTA Repository and Milestone Status Audit

**Audit date:** 2026-11-30  
**Repository path:** D:/agent_software_testing/ASTA-main  
**Audit mode:** Read-only. No source, test, or existing project documentation files were changed in this audit. This report is the only requested output file.

## Executive summary

The repository contains the M1a planning foundation, the M1b pytest execution slice and Docker worker, and an M1c reporting implementation. Current verification is **251 passed, 3 failed, 5 skipped out of 259 collected** on Windows with Python 3.12.6 and pytest 9.2.0, with a reachable Linux Docker engine.

All seven live Gate C Docker isolation tests passed. Four of five live E2E tests passed. The remaining E2E rerun test is order-dependent: it passes alone, but after the cancellation E2E case a subsequent CLI invocation can print "Aborted!" and exit 1. Two other tests fail because they assume Docker is unavailable while this audit host has a working Docker daemon. Therefore **M1a is complete; M1b is implemented but not fully verified; M1c reporting is implemented, while API adapters, operational API credential wiring, and the full API bug-garden acceptance slice remain incomplete**.

Ruff is installed but reports 1,113 diagnostics across asta/ and tests/. The supplied repository directory has no .git metadata, so git status and history cannot be obtained.

## 1. Repository file inventory and Git state

### Git state

The requested commands were attempted at D:/agent_software_testing/ASTA-main:

- git status -s
- git log -n 5 --oneline

Both returned: **fatal: not a git repository (or any of the parent directories): .git**. The .git directory/file is absent at this path, so there is no verified clean/dirty state and no commit history to report.

### Inventory totals

- asta/: 110 files total: 41 source/document files and 69 generated .pyc bytecode files.
- tests/: 43 files total: 20 source/test files and 23 generated .pyc bytecode files.
- Repository-root Markdown/changelog files: 8.
- Bytecode entries are generated cache artifacts; each is the compiled form of its corresponding source module or test.

### asta/ source and documentation files

| File | One-line summary |
|---|---|
| asta/audit.py | Audit event types, logging, querying, and legacy audit import. |
| asta/capability.py | Capability registry and deterministic applicability evaluation. |
| asta/cli.py | Top-level Click CLI wiring and command entrypoints. |
| asta/configuration.py | Loads and validates project-local asta.toml configuration. |
| asta/credentials.py | Credential references, resolution, per-check injection abstractions, and audit hooks. |
| asta/evaluator.py | Deterministic AI-free attempt, check, and run evaluation. |
| asta/inspection.py | Static project inspection and evidence-based project profile discovery. |
| asta/language_boundary.py | Declares and checks the supported language boundary for checks. |
| asta/models.py | Project, plan, profile, and run data models plus workspace paths. |
| asta/persistence.py | SQLite migrations, run/check/attempt persistence, and content-addressed artifacts. |
| asta/planner.py | Deterministic test planning, check selection, change detection, and plan provenance. |
| asta/recommendation.py | Recommendations, review workflow, and plan-bound approval bindings. |
| asta/reporting.py | Versioned JSON, per-domain/consolidated Markdown reports, replay, and integrity checks. |
| asta/schema.py | Versioned asta.toml schema and parser. |
| asta/scope.py | Canonical test-scope normalization and validation. |
| asta/state_machine.py | Durable run/check/attempt lifecycle transitions, cancellation, and recovery. |
| asta/taxonomy.py | Canonical testing dimensions, aliases, and taxonomy versions. |
| asta/toml_validator.py | Compatibility wrapper for shared TOML validation. |
| asta/__init__.py | Package initialization and public package metadata. |
| asta/adapters/manifest.py | Adapter manifest contract, strict validation, and registry implementation. |
| asta/adapters/pytest_adapter.py | Pytest command execution mapping and deterministic JUnit/output parsing. |
| asta/adapters/__init__.py | Adapter package exports. |
| asta/commands/approve.py | CLI plan review and approval command. |
| asta/commands/cancel.py | CLI active-run cancellation and persisted cleanup/audit reporting. |
| asta/commands/inspect.py | CLI static project inspection command. |
| asta/commands/plan.py | CLI explicit-scope plan generation and plan persistence. |
| asta/commands/project_add.py | CLI project registration and ownership/authorization intake. |
| asta/commands/report.py | CLI generation and replay of versioned run reports. |
| asta/commands/rerun.py | CLI retry/resume entrypoint for saved project runs. |
| asta/commands/run.py | CLI execution entrypoint for approved checks in Docker. |
| asta/commands/status.py | CLI persisted run-state display. |
| asta/commands/__init__.py | Command imports and exports. |
| asta/worker/Dockerfile | Definition of the isolated ASTA worker image. |
| asta/worker/docker_sandbox.py | Docker isolation, runtime controls, resource limits, and cleanup. |
| asta/worker/egress.py | Target-bound deny-by-default egress and redirect/DNS policy validation. |
| asta/worker/entrypoint.py | Worker container command execution and signal forwarding. |
| asta/worker/IMPLEMENTATION_PLAN_sandbox.md | Detailed sandbox design and implementation notes. |
| asta/worker/runner.py | Approval-gated orchestration, worker execution, persistence, and rerun handling. |
| asta/worker/sandbox.py | Sandbox request/results, resource models, and sandbox factory. |
| asta/worker/subprocess_sandbox.py | Local subprocess sandbox implementation used outside the fail-closed target-code path. |
| asta/worker/__init__.py | Worker package exports. |

### tests/ files

| File | One-line summary |
|---|---|
| tests/test_adapters_and_evaluator.py | Manifest, pytest output mapping, deterministic statuses, and AI-free evaluator tests. |
| tests/test_capability.py | Capability registry and applicability-state tests. |
| tests/test_cli.py | CLI wiring, workspace propagation, scope selection, and approval workflow tests. |
| tests/test_config.py | asta.toml validation, precedence, safety, and no-side-effect tests. |
| tests/test_egress_adversarial.py | Egress allow/deny, SSRF, redirect, and DNS-rebinding tests. |
| tests/test_execution_e2e.py | Live Docker CLI journeys for pass/failure, gates, cancellation, and rerun. |
| tests/test_gate_c_docker.py | Live Docker isolation and adversarial containment tests. |
| tests/test_inspection.py | Static project inspection and detected-fact tests. |
| tests/test_language_boundary.py | Language boundary declaration and validation tests. |
| tests/test_models.py | Project intake, profile, and model serialization tests. |
| tests/test_persistence.py | SQLite migrations, audit import, and artifact persistence tests. |
| tests/test_planner.py | Deterministic planning and check-selection tests. |
| tests/test_planner_and_approval_m1b.py | M1b plan binding, approval, and fail-closed execution-gate tests. |
| tests/test_recommendation.py | Recommendation review, approval binding, and audit behavior tests. |
| tests/test_reporting_m1c.py | Report schema, domain outputs, replay, redaction, and evidence-integrity tests. |
| tests/test_sandbox.py | Sandbox interface and factory behavior tests. |
| tests/test_sandbox_adversarial.py | Host isolation, resource, network, filesystem, and secret-redaction tests. |
| tests/test_state_machine.py | Persisted lifecycle, worker ownership, cancellation races, rerun, and recovery tests. |
| tests/test_taxonomy.py | Taxonomy enums, canonical IDs, aliases, and serialization tests. |
| tests/__init__.py | Test package initialization. |

### Generated .pyc files

Every path below is a generated bytecode cache for the named source/test module; these are not additional implementations.

**asta/**

- asta/__pycache__/audit.cpython-310.pyc; asta/__pycache__/audit.cpython-311.pyc; asta/__pycache__/audit.cpython-312.pyc
- asta/__pycache__/capability.cpython-311.pyc; asta/__pycache__/capability.cpython-312.pyc
- asta/__pycache__/cli.cpython-311.pyc; asta/__pycache__/cli.cpython-312.pyc
- asta/__pycache__/configuration.cpython-311.pyc; asta/__pycache__/configuration.cpython-312.pyc
- asta/__pycache__/evaluator.cpython-312.pyc
- asta/__pycache__/inspection.cpython-311.pyc; asta/__pycache__/inspection.cpython-312.pyc
- asta/__pycache__/language_boundary.cpython-312.pyc
- asta/__pycache__/models.cpython-311.pyc; asta/__pycache__/models.cpython-312.pyc
- asta/__pycache__/persistence.cpython-310.pyc; asta/__pycache__/persistence.cpython-312.pyc
- asta/__pycache__/planner.cpython-311.pyc; asta/__pycache__/planner.cpython-312.pyc
- asta/__pycache__/recommendation.cpython-311.pyc; asta/__pycache__/recommendation.cpython-312.pyc
- asta/__pycache__/reporting.cpython-312.pyc
- asta/__pycache__/schema.cpython-311.pyc; asta/__pycache__/schema.cpython-312.pyc
- asta/__pycache__/scope.cpython-311.pyc; asta/__pycache__/scope.cpython-312.pyc
- asta/__pycache__/state_machine.cpython-310.pyc; asta/__pycache__/state_machine.cpython-311.pyc; asta/__pycache__/state_machine.cpython-312.pyc
- asta/__pycache__/taxonomy.cpython-311.pyc; asta/__pycache__/taxonomy.cpython-312.pyc
- asta/__pycache__/toml_validator.cpython-312.pyc
- asta/__pycache__/__init__.cpython-311.pyc; asta/__pycache__/__init__.cpython-312.pyc
- asta/adapters/__pycache__/manifest.cpython-311.pyc; asta/adapters/__pycache__/manifest.cpython-312.pyc
- asta/adapters/__pycache__/pytest_adapter.cpython-312.pyc
- asta/adapters/__pycache__/__init__.cpython-311.pyc; asta/adapters/__pycache__/__init__.cpython-312.pyc
- asta/commands/__pycache__/approve.cpython-311.pyc; asta/commands/__pycache__/approve.cpython-312.pyc
- asta/commands/__pycache__/cancel.cpython-311.pyc; asta/commands/__pycache__/cancel.cpython-312.pyc
- asta/commands/__pycache__/inspect.cpython-311.pyc; asta/commands/__pycache__/inspect.cpython-312.pyc
- asta/commands/__pycache__/plan.cpython-311.pyc; asta/commands/__pycache__/plan.cpython-312.pyc
- asta/commands/__pycache__/project_add.cpython-311.pyc; asta/commands/__pycache__/project_add.cpython-312.pyc
- asta/commands/__pycache__/report.cpython-311.pyc; asta/commands/__pycache__/report.cpython-312.pyc
- asta/commands/__pycache__/rerun.cpython-311.pyc; asta/commands/__pycache__/rerun.cpython-312.pyc
- asta/commands/__pycache__/run.cpython-312.pyc
- asta/commands/__pycache__/status.cpython-312.pyc
- asta/commands/__pycache__/__init__.cpython-311.pyc; asta/commands/__pycache__/__init__.cpython-312.pyc
- asta/worker/__pycache__/docker_sandbox.cpython-311.pyc; asta/worker/__pycache__/docker_sandbox.cpython-312.pyc
- asta/worker/__pycache__/egress.cpython-311.pyc; asta/worker/__pycache__/egress.cpython-312.pyc
- asta/worker/__pycache__/runner.cpython-311.pyc; asta/worker/__pycache__/runner.cpython-312.pyc
- asta/worker/__pycache__/sandbox.cpython-311.pyc; asta/worker/__pycache__/sandbox.cpython-312.pyc
- asta/worker/__pycache__/subprocess_sandbox.cpython-311.pyc; asta/worker/__pycache__/subprocess_sandbox.cpython-312.pyc
- asta/worker/__pycache__/__init__.cpython-311.pyc; asta/worker/__pycache__/__init__.cpython-312.pyc

**tests/**

- tests/__pycache__/test_adapters_and_evaluator.cpython-312-pytest-9.2.0.pyc
- tests/__pycache__/test_capability.cpython-312-pytest-9.2.0.pyc
- tests/__pycache__/test_cli.cpython-312-pytest-9.2.0.pyc
- tests/__pycache__/test_config.cpython-312-pytest-9.2.0.pyc
- tests/__pycache__/test_egress_adversarial.cpython-312-pytest-9.2.0.pyc
- tests/__pycache__/test_execution_e2e.cpython-311-pytest-7.4.4.pyc; tests/__pycache__/test_execution_e2e.cpython-312-pytest-9.2.0.pyc
- tests/__pycache__/test_gate_c_docker.cpython-311-pytest-7.4.4.pyc; tests/__pycache__/test_gate_c_docker.cpython-312-pytest-9.2.0.pyc
- tests/__pycache__/test_inspection.cpython-312.pyc
- tests/__pycache__/test_language_boundary.cpython-312.pyc
- tests/__pycache__/test_models.cpython-312.pyc
- tests/__pycache__/test_persistence.cpython-312.pyc
- tests/__pycache__/test_planner.cpython-312.pyc
- tests/__pycache__/test_planner_and_approval_m1b.cpython-312-pytest-9.2.0.pyc
- tests/__pycache__/test_recommendation.cpython-312-pytest-9.2.0.pyc
- tests/__pycache__/test_reporting_m1c.cpython-312-pytest-9.2.0.pyc
- tests/__pycache__/test_sandbox.cpython-312-pytest-9.2.0.pyc
- tests/__pycache__/test_sandbox_adversarial.cpython-312-pytest-9.2.0.pyc
- tests/__pycache__/test_state_machine.cpython-312-pytest-9.2.0.pyc
- tests/__pycache__/test_taxonomy.cpython-312-pytest-9.2.0.pyc
- tests/__pycache__/__init__.cpython-311.pyc; tests/__pycache__/__init__.cpython-312.pyc

### Repository-root Markdown and changelog files

| File | One-line summary |
|---|---|
| AGENT_HANDOFF.md | Developer handoff, safety boundaries, milestone status, and next verification steps. |
| CHANGES.md | High-level project change history. |
| CLAUDE.md | Development environment and repository-agent instructions. |
| CLI_FIX_CHANGELOG.md | CLI wiring and workspace-path repair record. |
| M1A_M1B_READINESS_CHECKLIST.md | M1a/M1b implementation and acceptance checklist. |
| M1B_IMPLEMENTATION_CHANGELOG.md | M1b implementation and historical verification record. |
| README.md | Product overview, installation/use guidance, and CLI workflow. |
| TECH_STACK.md | Technology stack and architecture choices. |

## 2. Exact test suite and lint baseline

### Full test run

Command run from the repository root using Python 3.12.6:

**python -m pytest -v --tb=short -p no:cacheprovider --basetemp <audit temp directory outside the repository>**

The no-cache and external temp options avoid adding pytest cache/temp output to the repository.

| Result | Count |
|---|---:|
| Collected | 259 |
| Passed | 251 |
| Failed | 3 |
| Skipped | 5 |
| Warnings | 984 |
| Duration | 46.75 seconds |

The pytest warning summary is dominated by datetime.utcnow() deprecations. Pytest also emits a collection warning for asta/language_boundary.py:33 because the enum class TestLanguage resembles a test class.

### Every failing test

| Test and exact location | Assertion / exception | Root cause assessment |
|---|---|---|
| tests/test_execution_e2e.py:316, TestM1bEndToEndCLI.test_rerun_completed_and_paused_checkpoint_flaky_history | In the full run, the assertion that the plan CLI returned exit code 0 failed; Click returned SystemExit(1). An isolated order reproduction failed later at tests/test_execution_e2e.py:320 when the run command returned SystemExit(1). Captured output in that reproduction was "Running pytest_unit (attempt 1/1)... Aborted!". | This is a real M1b acceptance gap and is order-dependent. The test passes alone (1 passed in 12.76s) but fails after the cancellation test. The evidence points to an interrupt/abort condition leaking into a later CLI invocation after cancellation. The underlying interrupt source was not exposed by Click, so its exact implementation-level cause remains to be isolated. |
| tests/test_sandbox.py:277, TestSandboxFactory.test_create_subprocess_fallback | Expected SandboxBackend.SUBPROCESS; got SandboxBackend.DOCKER. | The test assumes Docker is unavailable and does not force that condition. The live Docker daemon is available in this audit environment, so the factory correctly selects Docker. Make this test deterministic by mocking the Docker backend as unavailable. |
| tests/test_sandbox.py:282, TestSandboxFactory.test_create_no_fallback_raises | Expected RuntimeError; no exception raised. | Same environment assumption as the preceding failure: fallback=False only raises when Docker is unavailable, but Docker is available. Mock Docker unavailability in the test instead of relying on host state. |

### Every skipped test and exact reason

These were independently rerun with pytest -rs; all five skip reasons were confirmed:

| Test | Exact skip reason |
|---|---|
| tests/test_models.py:339, TestProjectIntakeValidation.test_permission_error | Permission test not applicable on Windows |
| tests/test_sandbox_adversarial.py:40, TestSandboxAdversarial.test_host_file_access_denied | Full host file isolation requires DockerSandbox on WSL2 |
| tests/test_sandbox_adversarial.py:139, TestSandboxAdversarial.test_resource_limit_memory | Memory limits via RLIMIT_AS not available on Windows SubprocessSandbox |
| tests/test_sandbox_adversarial.py:177, TestSandboxAdversarial.test_no_disk_write_outside_workdir | Full disk write isolation requires DockerSandbox on WSL2 |
| tests/test_sandbox_adversarial.py:210, TestSandboxAdversarial.test_no_symlink_escape | Symlink creation not supported |

The five skips are platform-specific tests of the subprocess sandbox. They are distinct from the live Docker Gate C tests, which ran successfully.

### Live M1b result detail

- All seven tests in tests/test_gate_c_docker.py passed with the Linux Docker worker.
- Four tests in tests/test_execution_e2e.py passed: passing fixture, controlled-failure fixture, missing-prerequisite/stale-approval blocking, and cancellation/cleanup.
- The fifth E2E rerun/flaky-history test is the failure described above.
- The passing and controlled-failure journeys reported source unchanged and cleanup verified.
- Do not mark M1b complete until the order-dependent rerun failure is fixed and the full suite passes.

### Ruff

Command: **ruff check asta/ tests/ --statistics --no-cache**

Ruff is installed. It exited 1 and reported **1,113 errors**, of which 945 are marked fixable and 87 unsafe fixes are available. Largest rule counts:

| Rule | Count | Rule | Count |
|---|---:|---|---:|
| UP006 | 475 | F401 | 135 |
| UP045 | 129 | UP037 | 91 |
| UP035 | 55 | I001 | 49 |
| F811 | 45 | E712 | 43 |
| UP042 | 33 | W292 | 26 |
| E722 | 9 | F841 | 6 |
| F541 | 5 | B007 | 4 |
| UP024 | 2 | W293 | 1 |
| UP017 | 1 | UP007 | 1 |
| B904 | 1 | B005 | 1 |
| B905 | 1 |  |  |

Ruff also warns that top-level linter settings in pyproject.toml are deprecated in favor of the lint section. This audit did not autofix or modify files.

## 3. Milestone-by-milestone completion breakdown

Evaluation basis: final-docs/ASTA_M1_CLI_IMPLEMENTATION_BACKLOG.md (especially the M1a/M1b/M1c exit criteria at lines 173-175), final-docs/SRS.md, final-docs/TAD.md, and final-docs/DATA_AND_ARTIFACT_CONTRACTS.md. A backlog item is not considered done merely because code exists; tests and live evidence were considered where applicable.

### M1a - Planning foundation

| Item | Classification | Evidence and limits |
|---|---|---|
| CLI project add, inspect, plan, approve | Done & Verified | Command registration and path propagation are covered by tests/test_cli.py; the checklist records M1a complete at M1A_M1B_READINESS_CHECKLIST.md:10-17. |
| Static project inspection and asta.toml validation | Done & Verified | asta/inspection.py and asta/configuration.py; tests/test_inspection.py and tests/test_config.py pass. Inspection is static and does not execute project modules. |
| Scope/taxonomy normalization, capability matching, language boundary | Done & Verified | asta/scope.py, asta/taxonomy.py, asta/capability.py, and asta/language_boundary.py; corresponding test modules pass. API capability catalog entries do not mean API execution adapters exist. |
| Deterministic planner, revisions/hashes, approval bindings, SQLite persistence, audit | Done & Verified | asta/planner.py, asta/recommendation.py, asta/persistence.py, asta/audit.py, and tests/test_planner.py, tests/test_recommendation.py, tests/test_persistence.py, and tests/test_cli.py pass. |
| Cross-file backup/restore proof, encryption/secret-store decision, retention duration, broader storage/recovery policy | Implemented with Issues/Gaps / Open decisions | final-docs/DATA_AND_ARTIFACT_CONTRACTS.md:139-152 explicitly leaves coordinated backup/restore validation, encryption, retention/deletion periods, and some compatibility decisions open. These do not invalidate the verified M1a planning core but remain release/data-governance work. |

**M1a decision:** Complete for the defined planning-foundation scope.

### M1b - Execution engine and Gate C

| Item | Classification | Evidence and limits |
|---|---|---|
| ASTA-060 adapter manifest and registry | Done & Verified | asta/adapters/manifest.py:75 defines AdapterManifest and includes AdapterRegistry; manifest contract tests pass. |
| ASTA-061/063 pytest adapter and deterministic output mapping | Done & Verified | asta/adapters/pytest_adapter.py:222 and tests/test_adapters_and_evaluator.py cover command allowlisting, JUnit parsing, malformed output, and status mapping. |
| ASTA-070 to ASTA-074 Docker isolation, network denial, resource controls, cleanup, Gate C adversarial proof | Done & Verified for the live tests run | asta/worker/docker_sandbox.py and asta/worker/egress.py; all seven tests/test_gate_c_docker.py cases passed, covering read-only source, separate outputs, non-root/reduced privileges, environment scrubbing, network denial, resource caps, cancellation, and cleanup. Windows-only subprocess adversarial tests remain skipped for their stated platform limitations. |
| ASTA-080/081 AI-free evaluator and retry/flaky/verdict rules | Done & Verified | asta/evaluator.py:186 and tests/test_adapters_and_evaluator.py cover all eight attempt statuses, expectation provenance, retry history, and verdict rules. |
| Live run/status/cancel/rerun and persisted evidence | Implemented with Issues/Gaps | Passing and controlled-failure runs, status/report visibility, blocked preflight, and cancellation cleanup pass in the E2E suite. The cancellation-then-rerun E2E fails with Click "Aborted!" output; M1b acceptance therefore remains open. |
| Documentation of live environment and results | Implemented with Issues/Gaps | AGENT_HANDOFF.md:30,38 and M1B_IMPLEMENTATION_CHANGELOG.md:44 still say Docker was unavailable and record 235 passed/17 skipped/0 failed. This audit ran live Gate C tests and found 251 passed/3 failed/5 skipped. The handoff/readiness records are stale and must be reconciled after fixes. |

**M1b decision:** Not complete. Gate C tests passed, but the full M1b E2E acceptance and full suite are not green.

### M1c - Reporting, REST API adapters, and credentials

| Item | Classification | Evidence and limits |
|---|---|---|
| ReportComposer, per-domain/consolidated Markdown, report.json schema v1.0.0, replay, redaction and evidence validation | Done & Verified for the implemented report slice | asta/reporting.py:21,261,532; asta/commands/report.py:13-19; and all seven tests in tests/test_reporting_m1c.py passed, including deterministic replay and corruption/redaction cases. |
| REST API adapters (Schemathesis/HTTPX) and plan flags for authorized target/OpenAPI input | Not Started | The adapter inventory contains only manifest.py and pytest_adapter.py. No SchemathesisAdapter or HttpxAdapter exists. asta/commands/plan.py:17-23 exposes only risk-approval and types options; no target-url/openapi-spec options are present. The capability catalog alone is not API execution. Backlog item ASTA-062 is at final-docs/ASTA_M1_CLI_IMPLEMENTATION_BACKLOG.md:121. |
| Scoped API credential injection | Implemented with Issues/Gaps | asta/credentials.py contains credential references/resolution/injection abstractions, but no dedicated tests/test_credentials.py exists and the runner/planner/adapter path does not call CredentialInjectionManager. It is not yet verified as an operational per-check API credential feature. Backlog item ASTA-053 at final-docs/ASTA_M1_CLI_IMPLEMENTATION_BACKLOG.md:113 makes it conditional on an authenticated supported adapter. |
| Full Python/API Bug Garden and complete M1 acceptance journey | Not Started | tests/test_execution_e2e.py exercises Python pass/failure, blockers, cancellation, and rerun. It has no API defect fixture or API adapter execution case. Backlog items ASTA-110/111 at final-docs/ASTA_M1_CLI_IMPLEMENTATION_BACKLOG.md:163-164 require the representative Python/API fixtures and the full report/API/cancel/rerun/recovery journey. |

**M1c decision:** Reporting is implemented and verified. M1c as a whole is incomplete until ASTA-062/API execution, operational scoped credentials where needed, API bug-garden cases, and full release acceptance are addressed.

## 4. Prioritized remaining bugs, blockers, and missing components

| Priority | Item / bug / missing component | Milestone | Exact file and reference | Needed next action |
|---|---|---|---|---|
| P0 | Cancellation-then-rerun E2E aborts; standalone test passes but ordered suite can show "Aborted!" and exit 1 | M1b | tests/test_execution_e2e.py:304-320; full-suite failure at :316; ordered reproduction at :320; asta/commands/cancel.py:41; asta/worker/runner.py:447,543-610 | Trace the interruption source after cancel, ensure cancellation state/worker cleanup cannot abort the next independent run, and add a regression test for cancel followed by a fresh run. |
| P1 | Sandbox factory tests are coupled to host Docker availability | M1b test reliability | tests/test_sandbox.py:271-285 | Mock Docker unavailable for the fallback and no-fallback tests; keep separate tests for the live Docker case. |
| P1 | Missing OpenAPI API adapters and CLI target/spec configuration | M1c | No API adapter file in asta/adapters/; asta/commands/plan.py:17-23; backlog ASTA-062 at final-docs/ASTA_M1_CLI_IMPLEMENTATION_BACKLOG.md:121 | Implement and verify the ASTA-062 OpenAPI adapter, exact target authorization, HTTPX/Schemathesis versions and output mapping, rate/time limits, and plan flags. |
| P1 | Credential module is not wired into test execution and lacks dedicated automated coverage | M1c | asta/credentials.py:37-55,108-170,206-365; asta/worker/runner.py:447 onward; no tests/test_credentials.py in inventory | Connect reference resolution/injection/redaction/audit to an approved authenticated check and add focused fail-closed/secret-canary tests before claiming API credential support. |
| P1 | API Bug Garden and full API acceptance journey absent | M1c | tests/test_execution_e2e.py:67-320; backlog ASTA-110/111 at final-docs/ASTA_M1_CLI_IMPLEMENTATION_BACKLOG.md:163-164 | Add isolated API pass/fail, missing-oracle, unsupported, authorization/target-boundary, and replay fixtures; execute the full release journey. |
| P2 | M1b handoff and changelog verification is stale | M1b documentation | AGENT_HANDOFF.md:30,38-39; M1A_M1B_READINESS_CHECKLIST.md:31-47; M1B_IMPLEMENTATION_CHANGELOG.md:44-53 | After tests are repaired, update these records with actual Docker/image versions and the verified current results. |
| P2 | Ruff baseline has 1,113 diagnostics | Cross-cutting quality | pyproject.toml lint configuration; command result in Section 2 | Establish a scoped lint baseline and resolve errors according to project policy; do not apply broad autofixes as part of the milestone bug fix. |
| P2 | Git history/status unavailable | Repository governance | D:/agent_software_testing/ASTA-main/.git is absent | Restore/open the actual Git checkout if change tracking, diff review, and commit-level provenance are required. |
| P3 | Pytest collection warning for TestLanguage enum | Test hygiene | asta/language_boundary.py:33 | Mark the enum as non-test or rename it to avoid pytest's false collection warning. |

## 5. Recommended next execution step

**First, fix and regression-test the cancellation-to-fresh-run abort, and make the two SandboxFactory tests mock Docker unavailability.** Then rerun tests/test_gate_c_docker.py, tests/test_execution_e2e.py, and the complete pytest suite; require zero failures before updating readiness or claiming M1b complete.

After M1b is green, continue M1c in dependency order: implement ASTA-062 OpenAPI API execution and target/spec plan inputs, wire and test scoped credentials for authenticated checks, add the API Bug Garden, then run the complete API/report/replay release acceptance journey.
