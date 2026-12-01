# ASTA M1c Implementation Changelog

**Date:** 2026-12-01  
**Status:** M1c implementation and live Docker acceptance complete (2026-12-01); `uv.lock` regeneration remains a separate dependency-management follow-up.

## Summary

Implemented the M1c REST API testing and reporting slice on top of M1a/M1b. The plan now binds API targets, allowed origins, OpenAPI path and SHA-256, assertions, network policy, limits, and credential reference so approval covers the exact API execution inputs. REST checks use HTTPX assertions and Schemathesis contract generation through a fixed API worker. Outbound requests are checked against the approved target policy; redirects to unapproved origins and unsafe address ranges are rejected. Credentials are resolved only for their scoped check, redacted from evidence, and cleared during cleanup. Existing versioned report generation and deterministic replay remain available.

The CLI supports `asta plan --target-url ... --openapi-spec ...`. Regression tests cover plan binding and the fixed API worker. The final live Docker acceptance is recorded at the end of this changelog; it supersedes the earlier pending notes below, which document prior attempts before Docker access was available.

Earlier implementation and verification sections below are retained as history. The final section records the current release-gate result.

## Changes by file

### API adapter and worker path

- `asta/adapters/httpx_adapter.py` — added deterministic HTTP assertion execution, response evidence, schema checks, and sensitive-header redaction.
- `asta/adapters/schemathesis_adapter.py` — added bounded OpenAPI contract testing with checked request callbacks and structured outcomes.
- `asta/adapters/manifest.py` — added adapter manifest definitions and validation for API adapters.
- `asta/adapters/__init__.py` — exported and registered the new adapters.
- `asta/worker/api_worker.py` — added the fixed API worker entry point; validates source-contained specs and hashes, rejects external references, and emits structured results.
- `asta/worker/egress.py` — added approved-origin validation, pinned address transport, redirect checks, SSRF protections, and response bounds.
- `asta/worker/runner.py` — connected API preflight and adapter execution, validates output, resolves scoped credentials, redacts secrets, and clears injected values during cleanup.
- `asta/worker/sandbox.py` — routes only approved API checks through the bounded API network path and keeps ordinary checks network-disabled.
- `asta/worker/docker_sandbox.py` — added API-specific worker setup and scoped environment/network handling while preserving isolated execution.
- `asta/worker/Dockerfile` — added pinned API-worker dependencies and ASTA package files required inside the worker image.

### Planning, configuration, and credentials

- `asta/commands/plan.py` — added `--target-url` and `--openapi-spec`, validates HTTP(S) target and source-contained OpenAPI input, hashes the specification, and records its version as inspection evidence.
- `asta/planner.py` — binds API target, allowed origin, specification hash, assertions, credential reference, network policy, limits, and execution command into each applicable plan check.
- `asta/capability.py` — registered API adapter capabilities and applicability signals; expects OpenAPI version facts for Schemathesis support decisions.
- `asta/schema.py` — added validation for API configuration and assertion settings.
- `asta/credentials.py` — added scoped credential resolution/injection management and cleanup, including credential reference parsing and secret redaction support.
- `pyproject.toml` — declared the OS keyring dependency for credential resolution.
- `requirements.txt` — declared the OS keyring dependency for pip installations.

### Tests and project documentation

- `tests/test_api_adapters_m1c.py` — added HTTP assertions, Schemathesis outcomes, checked transport, SSRF redirect rejection, worker redaction/malformed-output checks, and persisted API plan-binding coverage.
- `tests/test_credentials.py` — added scoped credential lookup, denial, and cleanup coverage.
- `tests/test_m1_bug_garden_e2e.py` — added Docker-gated mixed Python/API end-to-end acceptance and report replay coverage.
- `tests/test_capability.py` — supplies API assertion evidence when checking HTTPX capability applicability.
- `tests/test_egress_adversarial.py` — covers allowed-origin and egress restrictions.
- `README.md` — documents the API configuration shape and M1c implementation/live-acceptance status.
- `AGENT_HANDOFF.md` — records current milestone status, verification evidence, and next live Docker steps.
- `M1A_M1B_READINESS_CHECKLIST.md` — preserves M1b history and records current M1c implementation checks and remaining live acceptance.
- `M1B_IMPLEMENTATION_CHANGELOG.md` — preserves the dated M1b Docker sign-off and adds the current-session test recheck without relabeling skipped Docker tests as passed.

## Verification results

- Focused API, credential, reporting, capability, and egress suite: **63 passed** (7.52 seconds; 171 warnings).
- Full suite: **254 passed, 18 skipped, 0 failed** (26.14 seconds; 720 warnings).
- The 18 skips include 13 Docker-dependent tests (five M1b E2E, seven Gate C, one M1c Bug Garden) and five platform/environment-specific tests.
- Ruff focused check across adapters, the API worker/egress code, and related M1c test files: **passed**. Repository-wide Ruff cleanliness is not claimed; existing legacy findings remain in older touched modules.
- The new persisted-plan regression test confirms the target URL, OpenAPI SHA-256, approved origin, and HTTPX assertion are bound into the plan. It also caught and fixed missing OpenAPI version evidence that had caused valid specs to be classified as unsupported.

## Acceptance steps from the earlier blocked attempt — historical

1. Start Docker Desktop with the Linux/WSL2 engine and confirm `docker info` succeeds.
2. Regenerate the dependency lock with `uv lock`; `uv` was unavailable here, so `uv.lock` was intentionally not edited.
3. Build the worker image from the repository root:

   ```powershell
   docker build -t asta-worker:1.0 -f asta/worker/Dockerfile .
   ```

4. Run `tests/test_gate_c_docker.py`, `tests/test_execution_e2e.py`, and `tests/test_m1_bug_garden_e2e.py` with Docker available; confirm the mixed Python + API run, source integrity, checked egress, evidence persistence, report generation, and replay.
5. Record live results and image digest before marking M1c fully accepted.

The current-session Docker build attempt was blocked because the Docker API named pipe was unavailable (`permission denied`/engine endpoint unavailable). Docker isolation and mixed API execution are therefore not claimed as verified by this implementation run.

## Follow-up: mixed API result serialization — 2026-12-01

### Root cause and fix

The user-provided Docker Bug Garden output showed `AttributeError("'dict' object has no attribute 'to_dict'")` after the pytest and Schemathesis checks started. The runner's API output parser returns a validated Python `dict`, while `PytestAdapter.parse_output` returns a `PytestExecutionOutput` dataclass. Attempt persistence incorrectly called `.to_dict()` on both. `asta/worker/runner.py` now has an explicit serializer for the supported dataclass and dictionary contracts, with an error for any unexpected result type. A regression test verifies both paths without weakening the E2E assertions.

### Verification

- Focused API/credentials/reporting/capability/egress suite: **64 passed** (6.30 seconds; 171 warnings).
- Full suite: **255 passed, 18 skipped, 0 failed** (26.17 seconds in `D:\agent_software_testing\ASTA-main`; 720 warnings).
- Targeted `test_mixed_unit_api_bug_garden_cli_report_and_replay`: **skipped**, because the Docker daemon and worker image were unavailable in this environment.
- `docker info` returned `permission denied while trying to connect to the docker API at npipe:////./pipe/docker_engine`; the worker image was not rebuilt.
- `ruff check tests/test_api_adapters_m1c.py`: passed. `ruff check --select E4,E7,E9,F,I asta/worker/runner.py tests/test_api_adapters_m1c.py`: passed. The full configured Ruff check on the legacy runner reports existing style/modernization diagnostics; no broad autofix was applied.

M1c remains **implemented with live acceptance pending**. Rebuild `asta-worker:1.0` with the Linux/WSL2 Docker daemon, then rerun the Bug Garden, Gate C, Docker E2E, report/replay, and full-suite acceptance before recording M1c as complete.

## Final live acceptance — 2026-12-01

This section supersedes the earlier pending status recorded in the historical verification notes above.

### Additional root causes fixed

- `asta/__init__.py` eagerly imported the CLI, which imported the host Docker controller and made `python -m asta.worker.api_worker` fail in the isolated image without the Docker SDK. Package convenience exports now load lazily; a subprocess regression test blocks the Docker SDK and verifies API-worker import still succeeds.
- The worker image pinned pytest 8.3.5 while Schemathesis 4.34.2 requires pytest 8.4 or newer. It now pins pytest 8.4.2 and includes the project-locked `jsonschema` 4.26.0 and `pydantic` 2.14.4 adapter dependencies.
- Generic text redaction changed secret text inside serialized API JSON and broke JSON escaping. Redaction now parses, sanitizes, and reserializes structured JSON while preserving valid syntax; an `output_format` contract selects this behavior for API worker output.

### Final verification results

- Docker Desktop 29.8.1, Linux/WSL2 kernel `6.6.87.2-microsoft-standard-WSL2`.
- Rebuilt `asta-worker:1.0`, image ID/digest `sha256:b5196f65add946032b33d72bedd11d909a462d07d32c8edfbf0c9b90bf0eb022`.
- `tests/test_m1_bug_garden_e2e.py::test_mixed_unit_api_bug_garden_cli_report_and_replay`: **1 passed**. It detected the planted unit/API defects, generated and replayed reports, verified unchanged source, and verified cleanup.
- Full suite with Docker enabled: **270 passed, 5 skipped, 0 failed** in 109.75 seconds (1,351 warnings). The five skips are Windows/platform-specific cases: permission semantics, host-file isolation, Linux `RLIMIT_AS`, Docker-only disk isolation on Windows, and unsupported symlink creation.
- Focused API/CLI regression suite after final cleanup: **24 passed**.
- Focused Ruff `E4,E7,E9,F` checks on the changed Python files: **passed**. Full configured Ruff on the seven changed Python files: **passed with 0 diagnostics**.

M1c's execution and acceptance gates are complete. `uv.lock` exists but does not contain the previously added `keyring` dependency, and `uv` is unavailable in this environment. Regenerate the lock with `uv lock` before using `uv sync --locked`; this does not change the passing Docker acceptance results.
