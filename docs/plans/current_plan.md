# Implementation Plan: Milestone `M2b` (`v1.2.0`) — Coverage, E2E Media Artifacts, Diff Scoping, Auth Sessions & Security Scanners

**Status:** Approved (`2026-12-11`) — awaiting explicit user instruction before starting implementation.

## Confirmed Design Decisions

1. **Dedicated Security Worker Image (`ASTA-213`):** Package `semgrep`, `bandit`, `gitleaks`, `pip-audit`, and `osv-scanner` into a dedicated `asta-worker-security:1.1` image (`Dockerfile.security`), keeping `asta-worker:1.0` compact (`301MB`).
2. **Vulnerability DB Sync (`ASTA-213`):** Sync `pip-audit` / `osv-scanner` vulnerability DBs during Phase 1 (`prepare_env`) into `.asta/env_cache/vuln_db/` with an image-baked offline fallback so Phase-2 scans run strictly `--network none`.
3. **Quality Gate Enforcement (`ASTA-210`):** Reject runs (`QualityDisposition = "Rejected"`, exit code `1`) by default when `[quality_gates]` coverage thresholds fail, overridable via `fail_on_gate_breach = false`.

## Goal Description

Milestone **`M2b` (`v1.2.0`)** upgrades ASTA's deterministic execution, evidence, and security analysis pipeline across five work items (`ASTA-210`–`ASTA-214`) defined in [ASTA_M2_M6_IMPLEMENTATION_BACKLOG.md](file:///D:/Alabhya/ASTA/docs/planning/milestones/ASTA_M2_M6_IMPLEMENTATION_BACKLOG.md#L61-L70):

1. **`ASTA-210` — Line/Branch Coverage, Quality Gates & Coverage Diffs:** Measure real code coverage across Python (`pytest-cov`), JS/TS (`jest` / `vitest`), and Go (`go test -coverprofile`), store canonical coverage artifacts in SQLite + `.asta/artifacts/by_hash/`, extend `REPORT_JSON_SCHEMA` (`ADR-038`) without violating `"not measured"` honesty guarantees (`FR-EVAL-010`), wire `DeterministicEvaluator.evaluate_quality_gates()` to optional `[quality_gates]` config, and display coverage deltas in `asta diff` and reports.
2. **`ASTA-211` — Playwright E2E, `axe-core`, Trace/Screenshot Ingestion & Batching:** Ingest failure screenshots (`.png`), Playwright traces (`.zip`), and `axe-core` JSON reports emitted under `/workspace/outputs/pw_artifacts/`, store them safely in `ArtifactManager`, surface accessibility violations explicitly as `Failed` checks/findings, enable shard/batch flags for multi-spec suites, and embed evidence references into `failure_bundle.json` and `report.html`.
3. **`ASTA-212` — Activate `--changed-since` Regression Scoping:** Wire `--changed-since <git-ref>` in both `asta plan` and `asta test` using sanitized read-only `git diff` + static import/filename graph mapping with uncertain-change fallback and full provenance recording (`FR-INS-007`).
4. **`ASTA-213` — Static SAST, Secrets & Dependency Vulnerability Scanners:** Add sandboxed `Semgrep`, `Bandit`, `Gitleaks`, `pip-audit`, and `OSV-Scanner` adapters under `--types security` (opt-in, offline Phase-2 worker execution, redacted findings, full SARIF 2.1.0 & `REPORT_JSON_SCHEMA` support).
5. **`ASTA-214` — Authenticated Session / Playwright `storageState` & Token Handoff:** Extend `CredentialResolver` / `CredentialInjectionManager` / `WorkerRunner` with sandboxed login/token-exchange bootstrap and ephemeral Playwright `storageState.json` / auth cookie injection, registering dynamic session tokens as `SecretRedactor` canaries and never persisting raw session credentials to SQLite, artifacts, or reports (`ADR-040`).

---

## User Review Required

- **Schema Updates (`REPORT_JSON_SCHEMA` & `ASTA_TOML_SCHEMA`):** Additive optional `"coverage"` object (`ADR-038`) and expanded `$defs.finding` properties (`rule_id`, `file_path`, `line`, `advisory_id`, `package_name`, etc.) in `REPORT_JSON_SCHEMA`; optional `[quality_gates]`, `[security]`, and `[auth]` blocks in `ASTA_TOML_SCHEMA`.
- **Zero Plaintext Secret Persistence (`ASTA-213`, `ASTA-214`):** Scanner findings pass through `SecretRedactor` before storage/reporting; ephemeral `storageState` & exchanged session tokens exist only in memory/`0o600` container scratch for the attempt duration and are wiped in `finally:`.

---

## Proposed Changes

### Component 1: Line/Branch Coverage, Quality Gates & Coverage Diffs (`ASTA-210`)
- **`asta/worker/Dockerfile`:** Add `pytest-cov==6.0.0`.
- **`asta/adapters/manifest.py`, `pytest_adapter.py`, `jest_adapter.py`, `go_test_adapter.py`:** Allowlist coverage flags and parse `coverage.json`, `coverage-summary.json`, and `coverage.out` into normalized line/branch/per-file metrics without inventing `0%` when absent.
- **`asta/evaluator.py`, `asta/worker/runner.py`, `asta/schema.py`:** Wire `evaluate_quality_gates()` to optional `[quality_gates]`, enforce `"coverage"` vs `"not measured"` (`ADR-038`), store coverage artifacts.
- **`asta/persistence.py`, `asta/reporting.py`, `asta/commands/diff.py`:** Add `coverage_metrics` SQLite migration, optional `REPORT_JSON_SCHEMA` `"coverage"` object, Markdown/HTML rendering, and coverage deltas in `asta diff`.

### Component 2: Playwright E2E, `axe-core`, Media Artifacts & Batching (`ASTA-211`)
- **`asta/worker/Dockerfile.playwright`, `asta/adapters/playwright_adapter.py`:** Allowlist `--shard=`, `--retries=`, `--screenshot=only-on-failure`, `--trace=retain-on-failure`; parse `*-axe.json` / `axe-results.json` violations.
- **`asta/persistence.py`, `asta/worker/runner.py`, `asta/reporting.py`:** Add `ArtifactKind` enum (`SCREENSHOT`, `TRACE`, `COVERAGE`, `SCAN_REPORT`, ...), collect `pw_artifacts/` safely under byte caps into `ArtifactManager`, link in `failure_bundle.json` and `report.html`.

### Component 3: `--changed-since` Regression Scoping (`ASTA-212`)
- **`asta/inspection.py`:** Implement sanitized read-only `inspect_git_diff(source_root, base_ref)` (`ChangedFilesResult`) and static import/naming mapper with uncertain/high-blast-radius fallback.
- **`asta/planner.py`, `asta/commands/plan.py`, `asta/commands/test.py`:** Add `--changed-since` and `--full-suite` flags, narrow check selectors safely, record provenance in `PlanProvenance`.

### Component 4: Static SAST, Secrets & Dependency Vulnerability Scanners (`ASTA-213`)
- **`asta/worker/Dockerfile.security` (NEW):** Hardened non-root image with `bandit`, `semgrep`, `gitleaks`, `pip-audit`, `osv-scanner`.
- **Security Adapters (`asta/adapters/security_adapter.py` NEW):** Manifest-validated offline adapters with `SecretRedactor` scrubbing on Gitleaks/Semgrep snippets.
- **`asta/capability.py`, `asta/planner.py`, `asta/worker/runner.py`, `asta/reporting.py`:** Opt-in `--types security` capabilities, expanded `$defs.finding` schema, full SARIF 2.1.0 severity/location emission.

### Component 5: Authenticated Session / Playwright `storageState` Handoff (`ASTA-214`)
- **`asta/schema.py`, `asta/configuration.py`:** Optional `[auth]` config (`storage_state`, `login_exchange`, `header_token` using credential references only).
- **`asta/credentials.py`, `asta/worker/docker_sandbox.py`, `asta/worker/runner.py`, `asta/worker/api_worker.py`, `asta/adapters/playwright_adapter.py`:** Ephemeral in-memory/`0o600` scratch `storageState.json` & auth token exchange, automatic canary registration in `SecretRedactor`, zero artifact/DB persistence, guaranteed `finally:` cleanup, audit logging without secrets.

---

## Verification Plan
- Unit & contract suites: `tests/test_m2b_coverage_and_gates.py`, `tests/test_m2b_playwright_artifacts.py`, `tests/test_m2b_changed_since.py`, `tests/test_m2b_security_scanners.py`, `tests/test_m2b_auth_session.py`.
- Worker image builds (`asta-worker:1.0` rebuilt + `asta-worker-security:1.1` built) and live Docker E2E (`tests/test_m2b_docker_e2e.py`).
- Full lint & test run: `ruff check --no-cache asta/ tests/` and `.\.venv\Scripts\python.exe -m pytest -v -rs -o addopts= -p no:cacheprovider --tb=short`.
