# ASTA M1a Completion and M1b Readiness Checklist

**Updated:** 2026-12-01  
**Project:** ASTA  
**Reference fixture:** ASTA_Smoke_Fixtures/projects/passing_python  
**Source plan:** final-docs/ASTA_M1_CLI_IMPLEMENTATION_BACKLOG.md

> M1b live Docker acceptance was completed on 2026-11-30. The five remaining skips are platform-specific tests listed in the verification record below; the Gate C and E2E suites ran and passed.

## 1. M1a status — complete

- [x] Project intake, ownership/authorization confirmation, static inspection, and explicit scope selection.
- [x] Deterministic plan generation, revision/content hash, plan display, and approval binding.
- [x] Local SQLite state, versioned migrations, audit events, and content-addressed artifact foundation.
- [x] Lifecycle state machine, single-worker enforcement, recovery checkpoint, and immutable snapshots.
- [x] asta run fail-closed behavior; M1a did not execute target code.
- [x] The passing Python fixture was run directly by the developer and its own tests reported 7 passed. This was not an ASTA worker execution.

## 2. M1b implementation status

### Implemented and covered by tests

- [x] Adapter manifest validation, allowlisted command templates, pytest adapter, output schema validation, and registry.
- [x] Deterministic AI-free evaluator and canonical attempt/run dispositions.
- [x] Plan-bound execution specifications and approval checks before worker startup.
- [x] Docker-only worker runner, evidence/artifact persistence, source hash checks, status and cancellation paths.
- [x] Fail-closed behavior when Docker is unavailable; no SubprocessSandbox fallback for target code.
- [x] Cancellation race protection: a cancellation committed first cannot be overwritten by a late worker result; a completed attempt committed first is preserved.
- [x] Unit, egress, planner/approval, and state-machine coverage passed in the latest full-suite run.

### Live M1b acceptance — complete

- [x] Start the Linux Docker daemon/WSL2 engine and verify the `asta-worker:1.0` image.
- [x] Execute all seven Gate C adversarial isolation tests; verify read-only source, separate output, no host secrets/socket, network denial, privilege reduction, resource limits, path containment, redaction, and cleanup.
- [x] Execute the passing and controlled-failure pytest CLI journeys inside Docker.
- [x] Execute live cancellation and verify cleanup, preserved partial evidence, durable attempt/check state, and skipped unstarted work; then execute a fresh approved run.
- [x] Confirm fixture source hashes remain unchanged and local pytest checks have no network access.
- [x] Record the Docker engine, worker image, and full-suite results below.

## 3. M1b historical verification record — 2026-11-30

Environment: Python 3.12.6, Windows, Docker Desktop 29.8.1, Docker context `desktop-linux`, Linux kernel `6.6.87.2-microsoft-standard-WSL2`, worker image digest `sha256:c74f128d0fc1177f5cd3d2ae62eaee155997f5bdf15eaba503d994a420ee5974`.

| Check | Result |
|---|---|
| Full pytest suite | **254 passed, 5 skipped, 0 failed** in 72.29 seconds |
| Docker E2E tests | **5/5 passed** |
| Gate C tests | **7/7 passed** |
| Remaining platform-specific skips | 5: Windows permission semantics, host-file isolation, Linux `RLIMIT_AS` memory limits, Docker-only disk isolation, and symlink support |
| Warnings | 1,161, primarily existing `datetime.utcnow()` deprecations and collection warnings |

## 4. Commands to close M1b

From D:\agent_software_testing\ASTA-main:

    docker info
    docker build -t asta-worker:1.0 asta/worker
    .\venv\Scripts\python.exe -m pytest -q -rs tests/test_gate_c_docker.py tests/test_execution_e2e.py
    .\venv\Scripts\python.exe -m pytest -q

Then run the approved passing and controlled-failure fixtures through the ASTA CLI. Verify each run’s exact approved scope, deterministic verdict, JUnit/stdout/stderr evidence hashes, source unchanged result, no network access, and cleanup status. The live cancellation test must show that completed attempts remain intact and unstarted checks become Skipped.

## 5. Out of scope for M1b

- API checks/adapters (including Schemathesis and HTTPX), API credentials, and WebSocket/GraphQL/SOAP testing.
- Markdown/JSON domain and consolidated report composition pending report-schema approval.
- Browser/UI/mobile/database/performance/security scanning agents.
- AI planning or AI pass/fail decisions, self-healing, auto-fix, web UI, and hosted storage.

## 6. M1b exit decision

**M1b is complete and verified.** The full suite passed with zero failures, and all live Gate C and Docker E2E tests ran successfully. Project-code execution remains Docker-only and fail-closed. Test only projects the user owns or is authorized to test; the platform is not a substitute for permission to assess a target.

## 7. Latest M1 acceptance recheck — 2026-12-01

This record supersedes the earlier current-session notes that described Docker as unavailable. Docker Desktop/WSL2 was started with approved access, the worker image was rebuilt, and the live suites ran.

| Check | Result |
|---|---|
| Full test suite | **270 passed, 5 skipped, 0 failed** (109.75 seconds; 1,351 warnings) |
| M1b Docker CLI journeys | **5 passed** |
| Gate C Docker isolation tests | **7 passed** |
| M1c mixed Python/API Bug Garden with report and replay | **1 passed** |
| Focused API/CLI regression tests | **24 passed** |
| Changed-file Ruff `E4,E7,E9,F` checks | **Passed** |
| Full configured Ruff on 7 changed Python files | **Passed, 0 diagnostics** |
| Worker image | `asta-worker:1.0`, SHA-256 `b5196f65add946032b33d72bedd11d909a462d07d32c8edfbf0c9b90bf0eb022` |

The five skips are platform limitations: Windows permission semantics; host-file isolation and disk isolation requiring Linux DockerSandbox rather than Windows SubprocessSandbox; Linux `RLIMIT_AS`; and symlink creation unsupported by the current environment.

### M1c live acceptance

- [x] Rebuilt the Linux worker image with compatible, pinned pytest/Schemathesis and API adapter dependencies.
- [x] Verified the API worker imports without the host Docker SDK.
- [x] Verified mixed unit/API execution detects the planted unit and API defects, writes versioned reports, replays deterministically, preserves the source hash, and cleans up the worker.
- [x] Full suite, including M1b Docker E2E and Gate C, completed with 0 failures.

**M1a/M1b/M1c execution and acceptance tests are complete.** `uv.lock` still lacks the previously added `keyring` dependency; `uv` is unavailable in this environment, so regenerate the lock on an environment with `uv` before using `uv sync --locked`.
