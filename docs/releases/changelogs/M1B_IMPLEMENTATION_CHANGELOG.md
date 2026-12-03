# M1b Implementation Changelog

**Date:** 2026-11-30  
**Scope:** ASTA M1b pytest vertical slice and Gate C readiness

## Summary of issues fixed

- Fixed a cancellation race in which a late worker completion could overwrite the durable Skipped state written by asta cancel.
- Made cancellation preserve an attempt that completed before cancellation committed, and finalize its check consistently.
- Added explicit Docker prerequisite skips for live Gate C and E2E tests. These skips say that the gate/vertical slice is unverified; they do not count as acceptance.
- Reconciled the handoff and readiness checklist with the implementation and current environment.

## Files modified

- asta/state_machine.py
  - Made attempt completion and cancellation state decisions transactional.
  - Prevented worker completion from overwriting an already-terminal attempt.
  - Preserved completed attempts and finalized their running check when cancellation arrives afterward.
- asta/worker/runner.py
  - Reconciled the runner's result with the durable attempt state when cancellation wins the race.
- tests/test_state_machine.py
  - Added tests for both cancellation/completion race orderings.
- tests/test_gate_c_docker.py
  - Uses an explicit skip reason when the live Docker daemon or worker image is unavailable.
- tests/test_execution_e2e.py
  - Uses an explicit skip reason when Docker E2E prerequisites are unavailable, stating that M1b remains unverified.
- AGENT_HANDOFF.md
  - Replaced stale M1b-not-started, subprocess-fallback, API-adapter, and report-composer guidance with the current scope and status.
- M1A_M1B_READINESS_CHECKLIST.md
  - Recorded implementation progress, outstanding live Docker evidence, and the current test results.
- M1B_IMPLEMENTATION_CHANGELOG.md
  - Recorded this change and its verification limits.

## CLI behavior and cancellation lifecycle

- Target-code execution remains Docker-only and fail-closed if Docker or the approved worker image is unavailable.
- Cancellation now has deterministic persistence ordering:
  - If cancellation commits while an attempt is still running, that attempt remains Skipped, and a later worker write cannot replace it.
  - If an attempt was durably completed first, cancellation preserves that attempt and finalizes its check from the stored result.
  - Checks that had not started remain Skipped.

## Previous verification results (superseded by the live sign-off addendum below)

- Full suite: **235 passed, 17 skipped, 0 failed** in 34.54 seconds (Python 3.12.6, Windows).
- The 12 Docker-dependent tests (5 E2E and 7 Gate C) explicitly skipped because the Docker daemon was unreachable and asta-worker:1.0 was not available. Gate C and live E2E behavior therefore remain **unverified**.
- The remaining 5 skips are existing platform/environment-specific skips.
- ruff check --select F821 asta/ tests/test_state_machine.py tests/test_gate_c_docker.py tests/test_execution_e2e.py: passed.
- Ruff across the changed Python files with the full configured rules reports 133 style/modernization diagnostics in the checked files. Full lint cleanliness is not claimed.
- Pytest emitted 567 warnings, mainly existing datetime.utcnow() deprecations and enum collection warnings.

## Previous environment blocker (resolved by the live sign-off addendum below)

The current Windows environment cannot reach the configured Docker daemon endpoint. Start Docker Desktop with the Linux/WSL2 engine, confirm docker info, then run:

    docker build -t asta-worker:1.0 asta/worker
    .\venv\Scripts\python.exe -m pytest -q -rs tests/test_gate_c_docker.py tests/test_execution_e2e.py
    .\venv\Scripts\python.exe -m pytest -q

Only mark M1b complete after those live tests pass and the passing/failing fixture journeys confirm source integrity, no network access, evidence persistence, deterministic statuses, cancellation, and cleanup.

## Live M1b sign-off addendum — 2026-11-30

The earlier environment blocker and test totals above are historical. M1b acceptance has now passed on the supported Windows + Docker Desktop WSL2 setup.

### Additional fixes completed

- `asta/commands/cancel.py`: cancellation now lets the active worker observe the persisted cancel state and verify its own Docker cleanup. It avoids a competing Docker client while a worker is stopping; orphaned runs still use run-scoped cleanup.
- `asta/state_machine.py`: worker liveness on Windows now uses `OpenProcess` / `GetExitCodeProcess` rather than `os.kill(pid, 0)`, which raised `SystemError` for the real CLI child-process cancellation journey.
- `tests/test_execution_e2e.py`: cancellation is exercised as separate real CLI processes and is followed by a fresh plan, approval, and passing run. The test confirms the canceled run's cleanup evidence and state.
- `tests/test_sandbox.py`: Docker unavailability is explicitly mocked in the two fallback tests, so their expectations do not depend on whether Docker Desktop is installed or running.
- `AGENT_HANDOFF.md` and `M1A_M1B_READINESS_CHECKLIST.md`: replaced stale blocked/unverified M1b status with the observed live sign-off.

### Verified environment and results

- Python **3.12.6** on Windows.
- Docker Desktop **29.8.1**, context `desktop-linux`, Linux kernel `6.6.87.2-microsoft-standard-WSL2`.
- Worker image `asta-worker:1.0`, image ID `sha256:c74f128d0fc1177f5cd3d2ae62eaee155997f5bdf15eaba503d994a420ee5974`.
- Gate C live isolation suite: **7/7 passed**.
- Docker E2E suite: **5/5 passed**.
- Full command `python -m pytest -v --tb=short`: **254 passed, 5 skipped, 0 failed** in 72.29 seconds.
- The five skips are platform-specific tests for Windows permission semantics, host-file isolation, Linux `RLIMIT_AS` memory limits, Docker-only disk isolation, and symlink creation support. None are live Gate C or E2E acceptance tests.
- Pytest reported **1,161 warnings**, primarily existing `datetime.utcnow()` deprecations and collection warnings.

### Trust boundary

Only run projects the user owns or is explicitly authorized to test. Target code remains Docker-only, source-read-only, resource-bounded, and fail-closed when isolation cannot be verified. This completion does not authorize testing third-party targets.

## Current-session recheck — 2026-12-01

The historical live results above remain recorded from 2026-11-30. In the current session, Docker Desktop was installed but its process/service and Linux engine pipe were unavailable. The full suite completed with **253 passed, 18 skipped, 0 failed**; the five M1b CLI E2E tests and seven Gate C tests skipped because Docker was unavailable, so this run does not re-verify the live cancellation-order scenario or Gate C. The M1c Docker Bug Garden also skipped. The five remaining skips are the existing Windows/environment-specific cases. See `AGENT_HANDOFF.md` for the next live verification commands.

### Final current-session suite after M1c regression coverage — 2026-12-01

The earlier full-suite run completed with **254 passed, 18 skipped, 0 failed** in 26.14 seconds (720 warnings). The additional test covers API target, OpenAPI hash, approved origin, and assertion binding into a persisted plan. Docker-dependent tests skipped because the Linux Docker daemon was unavailable at that time. This was a pre-Docker historical recheck and is superseded by the final live verification below.

## Final live verification — 2026-12-01

After Docker Desktop access was enabled and `asta-worker:1.0` was rebuilt, the complete suite passed with **270 passed, 5 skipped, 0 failed** in 109.75 seconds (1,351 warnings). The 5/5 M1b Docker E2E tests and 7/7 Gate C tests ran and passed. The M1c mixed Python/API Bug Garden also passed, including report generation and replay. The five skips are platform-specific Windows/environment limitations, not Docker acceptance skips. See `M1A_M1B_READINESS_CHECKLIST.md` and `AGENT_HANDOFF.md` for the image digest, skip list, and current milestone handoff.
