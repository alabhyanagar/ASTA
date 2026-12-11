# Executed Plan: M2b (`v1.2.0`) — Coverage, E2E Media Artifacts, Diff Scoping, Auth Sessions & Security Scanners

**Status:** Executed & Verified (`2026-12-11`, branch `m1d-3-migration`, commits `079e4d0..ffa2bad`)
**Approved Decisions (from plan):**
- Dedicated security worker image `asta-worker-security:1.1` (`Dockerfile.security`); `asta-worker:1.0` stays compact and gains only `pytest-cov==6.0.0`.
- Vuln DBs (pip-audit/OSV) sync in Phase 1 (`prepare_env`) into `.asta/env_cache/vuln_db/`; Phase-2 scans run `--network none`.
- Quality-gate breach rejects the run (`Rejected`, exit `1`) by default; `fail_on_gate_breach = false` overrides.

---

## Executed Actions

### ASTA-210 — Coverage, quality gates & diffs (`34db067`)
- New `asta/coverage.py`: typed `CoverageReport`/`PerFileCoverage` (fractions 0–1) + parsers for pytest-cov JSON, Jest/Vitest `coverage-summary.json`, and Go coverprofiles. Missing branch stays `None`; no artifact ⇒ `not measured`.
- Adapters emit fixed coverage flags (pytest `--cov=.` + JSON report to `/workspace/outputs`, jest/vitest `--coverage`, go `-coverprofile=`); runner parses host-side, stores `coverage` artifacts, merges per-run (`COVERAGE_FILE` env keeps coverage.py data out of the read-only source).
- `DeterministicEvaluator.evaluate_run(coverage=, quality_gates=)` wires thresholds; `[quality_gates]` in `ASTA_TOML_SCHEMA`; gate breach ⇒ `Rejected` + exit 1 (unless overridden).
- Persistence migration `1.5.0` (`coverage_metrics`) + `store/get_coverage_metrics`; additive optional `coverage` object in `REPORT_JSON_SCHEMA` (still `1.0.0`), Markdown/HTML rendering, `asta diff` coverage deltas.

### ASTA-211 — Playwright media, axe, batching (`876ced5`)
- `playwright_adapter`: fixed `--screenshot=only-on-failure --trace=retain-on-failure`, validated `--shard=` batching, axe-core parsing; violations ⇒ `accessibility_violations` ⇒ evaluator `Failed`.
- Runner collects `pw_artifacts/` media (png/zip/webm/axe JSON) under per-kind byte caps into `ArtifactManager` (`screenshot`/`trace`/`video`/`axe_results`); axe JSON redacted structurally; refs flow into reports and `failure_bundle.json` (`pw_artifacts`).

### ASTA-212 — `--changed-since` (`3253f22`)
- `inspection.inspect_git_diff`: sanitized ref → resolved SHA → read-only `git diff --name-status -z` + untracked listing; repo-root enforced.
- `map_changed_files_to_tests`: static Python import graph (stdlib `ast`, no execution) + naming conventions; config/conftest/`__init__` and unmappable code ⇒ uncertain; docs ignored.
- Planner narrows selectors per adapter inside `_bind_execution_specs` (approval-bound via `execution_spec.changed_since`), zero-impacted ⇒ excluded, uncertain ⇒ full-suite fallback recorded; `PlanProvenance` fields added to the content hash. Wired in `asta plan` and `asta test` (reuse guard bypassed when scoping); `--full-suite` overrides.

### ASTA-213 — Security scanners (`ada4160`, fixes in `4552ed4`)
- New `security_adapter` (semgrep/bandit/gitleaks/pip-audit/osv-scanner): fixed argv per tool, offline rules baked into `asta/worker/security_rules.yml`, normalized redacted findings, severity-driven outcomes (`fail_on_severity`, default `high` blocks).
- Capabilities `security_sast/bandit/secrets/sca/osv` (`--types security`), planner tool prerequisites + `[security].tools` filtering, runner preflight exact-argv validation, dedicated `asta-worker-security:1.1` image, Phase-1 vuln-DB sync in `prepare_env`, Phase-2 offline scans, `scan_report` artifacts, `security_finding` entries in JSON/SARIF reports.
- Live-verified: image builds (756MB); semgrep rules fire offline; pip-audit Phase-1 sync → Phase-2 `--network none` scan finds PYSEC-2018-28 (10 vulns for requests==2.19.0).

### ASTA-214 — Auth sessions (`bd87b93`)
- `[auth]` schema (`header_token` | `token_exchange` | `storage_state`, credential references only); planner binds reference-only `auth_session` into API/Playwright specs.
- `token_exchange` runs inside `api_worker` over scoped egress (POST `{"credential": …}` to same-origin `login_path`; token from `token_field` JSON or cookie; dynamic token scrubbed from output).
- `storage_state`: `AuthSessionMaterial` carries cookie/localStorage values as canaries; runner writes `0o600` scratch `storageState.json`, exposes only its path via `ASTA_STORAGE_STATE`, unlinks it after execution and before preserve-on-fail, and excludes it from artifact collection. Zero persistence to DB/artifacts/reports/audit.

### Docs & version (`4552ed4`)
- `pyproject.toml` → `1.2.0` (+ `uv.lock`), CLI_USER_GUIDE M2b notes, CHANGES.md v1.2.0 entry, `tests/test_m2b_docker_e2e.py` live proof.

---

## Verification Results
- **Ruff:** `uv run --no-sync ruff check asta/ tests/` — all checks passed.
- **Full suite (Docker active):** `420 passed, 5 skipped, 1 warning (pre-existing schemathesis)` — includes all five new M2b suites and live Docker E2E (`test_m2b_docker_e2e`: measured coverage end-to-end; offline semgrep/bandit/gitleaks/pip-audit/osv findings end-to-end). A fresh-context final review blocked the first pass (dead gitleaks/osv flags, binary-media secret persistence, mapper false-exclusion, empty SARIF, averaged coverage merge, unbound gates); all Critical/Important findings were fixed in `ffa2bad` with RED→GREEN tests and live re-verification.
- **Worker images:** `asta-worker:1.0` rebuilt (304MB, pytest-cov 6.0.0); `asta-worker-security:1.1` built (756MB).
- Remaining 5 skips are Windows-host platform constraints (pre-existing).

## Rulings (deviations from plan text, recorded during execution)
- `REPORT_JSON_SCHEMA` lives in `reporting.py` (plan said `schema.py`); schema version stays `1.0.0` with additive coverage.
- No `ArtifactKind`/`Finding` class existed; added `ArtifactKind` StrEnum (string-compatible) and normalized finding dicts.
- pytest coverage flags are fixed tokens in `build_command` (like `--junitxml` precedent), parsed runner-side.
- Configured-but-unmeasured coverage gate fails closed (`actual=None`), never fabricates 0%.
- pip-audit/OSV severities default `high` (no CVSS in these report formats; OSV `database_specific.severity` CRITICAL honored).
- Vuln-DB sync happens on Phase-1 cache miss; no DB baked into the image.
- `token_exchange` login contract: POST JSON `{"credential": …}`; token via `token_field` (JSON) or same-name cookie.
