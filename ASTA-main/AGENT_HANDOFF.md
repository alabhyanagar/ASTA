# ASTA Agent Handoff

**Updated 2026-12-01.** M1a, M1b, and M1c are implemented and verified. The Docker-backed Gate C, M1b execution journeys, and M1c mixed Python/API Bug Garden report-and-replay acceptance passed on Docker Desktop/WSL2. The full suite completed with 270 passed, 5 platform-specific skips, and 0 failures.

## Project mission

ASTA is a user-directed software testing agent. A user registers a project, ASTA inspects it without executing project code, proposes a deterministic test plan, and binds user approval to the exact project, plan revision, content hash, and execution specification. Approved checks run in an isolated worker and produce evidence-backed results.

## Non-negotiable execution rules

1. Project code may run only in the verified Docker worker. Never fall back to `SubprocessSandbox` for target-code execution.
2. Mount project source read-only and use a separate disposable output workspace. Unit and integration checks have no network. API checks use the fixed API worker and checked target-origin transport.
3. Do not expose the Docker socket, host home, or the host environment to the worker. Enforce resource and output limits and clean up worker resources on every exit.
4. Validate the exact project, plan revision, content hash, scope, and execution specification before worker startup. A changed plan requires fresh approval.
5. Keep evaluator, reporting, adapters, and worker code AI-free. Deterministic test output and authoritative expectations determine statuses; AI-generated hypotheses cannot establish a verdict.
6. Preserve evidence and source integrity. Report unmeasured coverage or mutation as `not measured`.
7. If Docker isolation is unavailable or unproven, block execution. A skipped live Gate C test is not a passing Gate C result.

## Milestone status

### M1a — Safe planning foundation: complete

CLI intake, static inspection, explicit scope, deterministic versioned plans, plan review and approval binding, project configuration, SQLite state, lifecycle state machine, and audit records are implemented. M1a did not execute target code.

### M1b — Pytest vertical slice and Gate C: complete and live-verified

The 2026-12-01 full-suite recheck passed the Docker-backed M1b execution journeys and Gate C isolation tests. Execution remains Docker-only and fail-closed; the trust boundary is authorized, trusted project code.

### M1c — Reporting and REST API checks: complete and live-verified

The versioned report composer and replay path, Schemathesis and HTTPX adapters, fixed API-worker dispatch, API plan inputs, plan/approval binding for target and specification hash, checked egress, per-check credential resolution, redaction, and cleanup passed component and live Docker acceptance. The mixed Python + API Bug Garden passed with its planted unit and API defects, report generation, deterministic replay, source-integrity check, and worker cleanup.

## Latest verification — 2026-12-01

- Environment: Python 3.12.6 on Windows; Docker Desktop 29.8.1, `desktop-linux`, WSL2 kernel `6.6.87.2-microsoft-standard-WSL2`.
- Rebuilt `asta-worker:1.0`; image ID/digest: `sha256:b5196f65add946032b33d72bedd11d909a462d07d32c8edfbf0c9b90bf0eb022`.
- Full suite: **270 passed, 5 skipped, 0 failed** in 109.75 seconds (1,351 warnings). The live Gate C, M1b Docker CLI journeys, and M1c Bug Garden tests ran and passed.
- M1c Bug Garden: **1 passed**. It verified the planted unit and API failures, report/replay, unchanged source, and worker cleanup.
- Focused API/CLI regression suite after final code cleanup: **24 passed**. Focused Ruff `--select E4,E7,E9,F` on the changed Python files: **all checks passed**. Full configured Ruff on the seven changed Python files: **passed with 0 diagnostics**.
- The five skips are platform-specific: Windows permission semantics; host-file isolation and disk isolation requiring Linux DockerSandbox rather than Windows SubprocessSandbox; Linux `RLIMIT_AS`; and unsupported symlink creation.
- Dependency-management follow-up: `uv.lock` does not include the previously added `keyring` dependency. The `uv` executable is unavailable here; regenerate the lock with `uv lock` before using `uv sync --locked`.

### Defects closed in this verification

- Attempt persistence now handles both the pytest result model and validated API result dictionaries.
- Package initialization is lazy so importing the fixed API worker does not import the CLI or require the host Docker SDK inside the worker.
- The worker image pins pytest 8.4.2, compatible with Schemathesis 4.34.2, and includes the locked `jsonschema` 4.26.0 and `pydantic` 2.14.4 adapter dependencies.
- API JSON output is redacted structurally and serialized again, preserving valid JSON while removing credential values. The prior raw-text redaction broke escaping and caused adapter output parsing failures.

M1a, M1b, and M1c execution/acceptance gates are complete. Regenerate `uv.lock` before using `uv sync --locked`, then continue with the next approved milestone. Do not expand M1 scope with AI verdicts, self-healing, browser/mobile/database agents, active security scans, or automatic source changes.

## Repository guidance

- The M1 CLI backlog, SRS, TAD, and data/artifact contracts define scope and acceptance criteria.
- Keep M1 AI-off workflow operational. Do not add AI pass/fail decisions, browser/mobile/database agents, active security scanning, performance testing, self-healing, or automatic code changes to this milestone.
- Test only projects the user owns or is authorized to assess; Docker isolation does not itself establish authorization or hostile-code containment.
