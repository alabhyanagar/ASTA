# Bug Garden and Acceptance Benchmark Report — ASTA Milestone 1

**Document Status:** Gate D Release Verification Evidence (`2026-12-02`)
**Scope:** Milestone 1 (M1b Python/`pytest` + M1c OpenAPI/`Schemathesis` + `HTTPX` API isolated execution vertical slices)
**Canonical Index:** [Documentation Index](DOCUMENTATION_INDEX.md)
**Related:** [Traceability Matrix](TRACEABILITY_MATRIX.md), [Verification and Quality Plan](VERIFICATION_AND_QUALITY_PLAN.md), [M1 CLI Implementation Backlog](ASTA_M1_CLI_IMPLEMENTATION_BACKLOG.md)

> [!IMPORTANT]
> **Measurement Scope Disclosure (`NFR-EVAL` / `VERIFICATION_AND_QUALITY_PLAN`):**
> The evidence in this report covers **functional defect-detection acceptance runs** across three deterministic M1 fixtures (two Python smoke fixtures and one mixed unit + OpenAPI API bug-garden project) plus the full repository unit/integration/isolation test suite (`283 passed, 5 skipped, 0 failed`).
> Cross-repository **statistical benchmark metrics** (false-positive rate, duplicate-finding rate, or precision/recall across a large third-party bug-garden corpus) and **separate non-execution phase timings** (`planning_seconds`, `queue_seconds`, `evaluation_seconds`, `reporting_seconds`), **line/branch code coverage**, and **mutation scores** are explicitly **`Not measured`** in M1 (`"not measured"` in `report.json`).

---

## 1. Test Environment and Worker Build

All live execution runs in this report ran on `2026-12-02` against an unmodified M1d-1 codebase with live Linux Docker containers orchestrated from the Windows host CLI:

| Component | Exact Verified Version / Identifier | Notes |
|---|---|---|
| Host OS | `Windows-11-10.0.26300-SP0` (`Windows 10.0.26300.10075`) | Native CLI execution in editable venv |
| Host Python & CLI | Python `3.12.6` (MSC v.1940 64-bit), `asta 1.0.0` *(historical M1 snapshot; repo is now `v1.8.0`)* | Originally installed in `venv/` (current repo uses `.venv/`) |
| WSL2 Subsystem | WSL `2.6.3.0`, Kernel `6.6.87.2-microsoft-standard-WSL2` | Distros: `Ubuntu` (v2), `docker-desktop` (v2) |
| Docker Engine | Client & Server `29.8.1` (`linux x86_64`, `desktop-linux`) | Docker Desktop WSL2 backend |
| Worker Container Image | `asta-worker:1.0` (`sha256:e70e57d96efbad1ee949ad12a7b8753d2d4c72fe4e0c6a9e3fb0cc56ee6e962b`) | Built `2026-12-02T05:49:13Z` (`11:19:13 IST`) from [asta/worker/Dockerfile](../asta/worker/Dockerfile) |
| Worker Base OS & Python | `Debian GNU/Linux 13.8 (trixie)`, Python `3.12.16 x86_64` | Non-root user `asta` (`1000:1000`); no Docker SDK installed inside container |
| Worker Execution Tools | `pytest 8.4.2`, `httpx 0.28.1`, `schemathesis 4.34.2`, `requests 2.34.2`, `PyYAML 6.0.2`, `jsonschema 4.26.0`, `pydantic 2.14.4` | Pinned in container image |

---

## 2. Repository Test Suite Summary (Gate D Closure Recheck - 2026-12-02)

Latest full suite command executed against the running Docker Desktop WSL2 backend with an isolated temporary pytest base directory: `python -m pytest -q -o addopts= -p no:cacheprovider --tb=short --basetemp <unique-temp-directory>`.

| Scope / Suite Slice | Result Summary | Timing / Conditions |
|---|---|---|
| Full repository suite (`tests/test_*.py`) | **`283 passed, 5 skipped, 0 failed`** (`288` collected) | `125.36s`; 2,700 warnings; includes M1d-1 closure, live Gate C, E2E, and Bug Garden tests |
| Ruff (`asta/`, `tests/`) | **Passed, 0 errors** | `ruff check asta/ tests/` returned `All checks passed!` |
| Dependency lock | **Passed** | `uv lock --check` resolved 66 records; Docker and keyring are in lock |
| Dependency advisory scan | **No known vulnerabilities reported** | `uv audit` on 2026-12-02; 65 locked dependency packages; point-in-time, not a source-code audit |
| Windows Credential Manager | **Passed** | ASTA `CredentialResolver` round-trip via `keyring.backends.Windows.WinVaultKeyring`; temporary item removed |
| Disposable install/uninstall | **Passed** | `uv sync --locked --no-dev`; `asta --help`; `uv pip check` (50 packages); ASTA removed and import/entry point absent |
| Backup/restore regression | **Passed** | 7 persistence tests; hash restoration, tamper rejection, and immediate Windows cleanup |
| Upgrade/rollback | **Not qualified** | No prior tagged release or built distribution exists for a version-transition test |
| Live Gate C + E2E + Bug Garden slice (`test_m1_bug_garden_e2e.py`, `test_execution_e2e.py`, `test_gate_c_docker.py`) | **`13 passed, 0 failed`** (`0 skipped` when Docker running) | `87.77s` with real `asta-worker:1.0` containers |
| Platform-specific skips (`5 skipped`, all Windows host constraints) | 1. `tests/test_models.py::TestProjectIntakeValidation::test_permission_error` (`os.name == 'nt'`)<br>2. `tests/test_sandbox_adversarial.py::TestSandboxAdversarial::test_host_file_access_denied` (`win32`)<br>3. `tests/test_sandbox_adversarial.py::TestSandboxAdversarial::test_resource_limit_memory` (`win32`)<br>4. `tests/test_sandbox_adversarial.py::TestSandboxAdversarial::test_no_disk_write_outside_workdir` (`win32`)<br>5. `tests/test_sandbox_adversarial.py::TestSandboxAdversarial::test_no_symlink_escape` (`OSError`/`NotImplementedError` symlink unsupported) | Host subprocess sandbox checks skipped on Windows are covered inside the active Linux container runtime by `tests/test_gate_c_docker.py` (which does not use `SubprocessSandbox` and forbids subprocess fallback). |

---

## 3. Acceptance Fixture Corpus and Run Conditions

Three controlled, deterministic acceptance projects were executed through the full `asta` CLI lifecycle (`project add` → `inspect` → `plan` → `approve` → `run` → `report` → `report --replay`) inside isolated temporary workspaces with real `asta-worker:1.0` containers on `2026-12-02`:

1. **`mixed_unit_api_bug_garden`** (exact fixture from [tests/test_m1_bug_garden_e2e.py](../tests/test_m1_bug_garden_e2e.py)):
   - **Scope:** `["unit", "api"]`, `risk_approval = "high"`, `timeout_seconds = 60`, `max_workers = 1`.
   - **Planted Defects (3 distinct channels):**
     - `pytest_unit`: `tests/test_planted_bug.py::test_planted_unit_defect` asserts `2 + 2 == 5`.
     - `schemathesis_api`: `openapi.yaml` (`3.0.3`) specifies HTTP `200` on `GET /api/contract`, whereas local test HTTP server returns `500` + `Set-Cookie: session=ASTA_BUG_GARDEN_SECRET_CANARY_7e9c`.
     - `httpx_api_assert`: `asta.toml` assertion `planted-api-defect` expects HTTP `200` on `GET /api/assert`, whereas local test HTTP server returns `500` + secret canary header/cookie.
   - **Run Conditions:** Target `http://host.docker.internal:<ephemeral_port>` explicitly authorized via `allow_private_targets = true` and `plan --target-url`; credential reference `os-keyring:asta-api:bug-garden` resolved in-memory via injected `keyring_backend` for `Authorization` without persisting secret values.
   - **Detection Method:** Deterministic JUnit XML parser + `schemathesis 4.34.2` OpenAPI validation + `httpx 0.28.1` assertion worker (`SecretRedactor` active on all streams/headers/bodies).

2. **`passing_python`** (copy of [ASTA_Smoke_Fixtures/projects/passing_python](../../ASTA_Smoke_Fixtures/projects/passing_python/README.md)):
   - **Scope:** `["unit", "integration"]`.
   - **Fixture Contents:** Checkout sample library (`pricing.py`, `inventory.py`, `checkout.py`) with 5 unit tests (`test_inventory.py`, `test_pricing.py`) and 2 integration tests (`test_checkout.py`), 0 planted defects.
   - **Run Conditions:** `--network none` inside read-only `/workspace/source` Docker worker containers (`pytest 8.4.2`).

3. **`controlled_failure_python`** (copy of [ASTA_Smoke_Fixtures/projects/controlled_failure_python](../../ASTA_Smoke_Fixtures/projects/controlled_failure_python/README.md)):
   - **Scope:** `["unit", "integration"]`.
   - **Planted Defect (1 deliberate bug):** [controlled_failure_python/smoke_app/pricing.py](../../ASTA_Smoke_Fixtures/projects/controlled_failure_python/smoke_app/pricing.py) divides by `1000` instead of `100` in `calculate_discount_cents`, causing `tests.unit.test_pricing::test_ten_percent_discount` to assert `20 == 200` while the remaining 4 unit tests and 2 integration tests pass.
   - **Expected Results Spec:** [ASTA Smoke Fixtures Expected Results](../../ASTA_Smoke_Fixtures/validation/expected-results.md).

---

## 4. Observed Results and Evidence

### 4.1 Per-Run Outcome and Timing Summary

| Fixture (`run_id`) | CLI Exit Codes (`add`/`inspect`/`plan`/`approve`/`run`/`report`/`replay`) | Overall Verdict | Quality Disposition | Checks Passed / Failed / Excluded | Measured `execution_seconds` | Source Hash Unchanged (`raw` & `tree`) | Worker Cleanup Verified |
|---|---|---|---|---|---|---|---|
| `mixed_unit_api_bug_garden` (`run_1428146ca7dc`) | `0 / 0 / 0 / 0 / 1 / 0 / 0` | `Failures found` | `Rejected` | `0 passed / 3 failed / 1 excluded` (`pytest_integration`) | `7.75s` | `True` (`86c333db...`) | `True` (`3/3` containers) |
| `passing_python` (`run_78418d2a4cbf`) | `0 / 0 / 0 / 0 / 0 / 0 / 0` | `Passed in tested scope` | `Accepted` | `2 passed / 0 failed / 2 excluded` (`httpx_api_assert`, `schemathesis_api`) | `6.094s` | `True` (`0df55034...`) | `True` (`2/2` containers) |
| `controlled_failure_python` (`run_ebd0486ecc90`) | `0 / 0 / 0 / 0 / 1 / 0 / 0` | `Failures found` | `Rejected` | `1 passed / 1 failed / 2 excluded` (`httpx_api_assert`, `schemathesis_api`) | `6.046s` | `True` (`02704887...`) | `True` (`2/2` containers) |

### 4.2 Per-Check Breakdown and Defect Detection

| Fixture | Check (`capability_id`) | Outcome | Case Counts / Observed Evidence | Container Duration (`attempt.duration_seconds`) |
|---|---|---|---|---|
| `mixed_unit_api_bug_garden` | `pytest_unit` | `Failed` | `1 executed, 1 failed` (`test_planted_unit_defect`: `assert (2 + 2) == 5`) | `3.438s` |
| `mixed_unit_api_bug_garden` | `schemathesis_api` | `Failed` | `1 executed, 1 failed` (`GET /api/contract` returned HTTP `500`, OpenAPI expected `200`; `Set-Cookie`/`response_body` `[REDACTED]`) | `2.625s` |
| `mixed_unit_api_bug_garden` | `httpx_api_assert` | `Failed` | `1 executed, 1 failed` (`planted-api-defect` `GET /api/assert` `expected status [200], got 500`; `authorization`/`Set-Cookie`/`response_body` `[REDACTED]`) | `1.687s` |
| `passing_python` | `pytest_unit` | `Passed` | `5 executed, 5 passed` (`test_inventory.py` 2/2, `test_pricing.py` 3/3) | `3.11s` |
| `passing_python` | `pytest_integration` | `Passed` | `2 executed, 2 passed` (`test_checkout.py` 2/2) | `2.984s` |
| `controlled_failure_python` | `pytest_unit` | `Failed` | `5 executed, 4 passed, 1 failed` (`tests.unit.test_pricing::test_ten_percent_discount`: `assert 20 == 200`) | `3.078s` |
| `controlled_failure_python` | `pytest_integration` | `Passed` | `2 executed, 2 passed` (`test_checkout.py` 2/2) | `2.968s` |

### 4.3 Security, Redaction, and Replay Verification

- **Secret Redaction Check (`mixed_unit_api_bug_garden`):** Canary `ASTA_BUG_GARDEN_SECRET_CANARY_7e9c` appeared zero times (`secret_leaked = false`) across CLI output, worker `stdout`/`stderr`, HTTP request `authorization` headers, HTTP `Set-Cookie` headers, `.asta/` state files, `report.json`, and all Markdown reports.
- **Deterministic Replay Evidence (`asta report --run-id <run_id> --replay --json`):**
  - All runs produced Draft 2020-12 schema-valid `report.json` (`schema_version = "1.0.0"`), selected per-domain reports (`report_unit.md`, `report_integration.md`, `report_api.md`), and `report_consolidated.md`.
  - Replay produced **byte-for-byte identical** artifacts (`replay_byte_identical = true`) with matching SHA-256 digests and artifact IDs without starting any Docker worker container:
    - Bug Garden (`run_1428146ca7dc`): `report.json` `13,862 B` (`055c673918bb7d4f221b0aa6392a13a3e036bb840d6ee589ef1f4959d59db6d9`), `report_unit.md` `2,695 B`, `report_api.md` `3,095 B`, `report_consolidated.md` `3,758 B`.
    - Passing Python (`run_78418d2a4cbf`): `report.json` `8,642 B` (`feb9e633ba026ab0b828049e7fb1fde2d756a367ed14f7a564d10eea6f2faa25`), `report_unit.md` `2,534 B`, `report_integration.md` `2,548 B`, `report_consolidated.md` `3,115 B`.
    - Controlled Failure (`run_ebd0486ecc90`): `report.json` `10,085 B` (`51c4508be24e3c753bb82caa35025b4f1896460e2b86cabc118c85a321bbd6ed`), `report_unit.md` `2,720 B`, `report_integration.md` `2,691 B`, `report_consolidated.md` `3,301 B`.
- **Fail-Closed Docker Check (Verified Unreachable Engine Behavior):** When `Docker Desktop` Linux Engine is stopped (`//./pipe/dockerDesktopLinuxEngine` absent), `asta run` exits with code `2`, persists `run_status = "blocked"` with error `execution_blocked`, records zero container runs, leaves `source_unchanged = true`, and never falls back to `SubprocessSandbox`.

---

## 5. Explicitly Unmeasured Metrics (`Not measured`)

Per `FR-EVAL-010`, `NFR-PERF-002`, and Gate D honesty requirements, the following metrics were **not measured** in M1 and are recorded verbatim as `"not measured"` in JSON/Markdown reports or `Not measured` here:

| Metric / Benchmark Dimension | Recorded Value | Reason / Target Gate |
|---|---|---|
| `unmeasured_metrics.coverage` | `"not measured"` | `pytest-cov` / branch coverage parsing was not integrated in the M1 `1.0.0` snapshot above (later added in M2b `v1.2.0`; still reported as `"not measured"` whenever uncollected). |
| `unmeasured_metrics.mutation_score` | `"not measured"` | No mutation-testing adapter implemented (`"not measured"` — never estimated). |
| `timings.planning_seconds` | `"not measured"` | Phase timing instrumentation in `asta/reporting.py` currently populates only `execution_seconds`. |
| `timings.queue_seconds` | `"not measured"` | Not measured in M1 (`reporting.py` placeholder). |
| `timings.evaluation_seconds` | `"not measured"` | Not measured in M1 (`reporting.py` placeholder). |
| `timings.reporting_seconds` | `"not measured"` | Not measured in M1 (`reporting.py` placeholder). |
| Multi-project Bug Garden false-positive / duplicate-finding / recall rates | `Not measured` | M1 validated 3 deterministic controlled fixtures (`3/3` planted bug classes + `1/1` smoke defect detected), not a statistical multi-repository benchmark corpus (pending `D-08` / `D-09`). |
| Non-Python / UI / DAST / SAST / Performance checks | `Not measured` / `Unsupported` | Out of M1 scope (`pytest_unit`, `pytest_integration`, `schemathesis_api`, `httpx_api_assert` only). |

---

## 6. M2d Proof & Benchmark Gate Evidence (`v1.4.0` Manual Run vs. Mocked Automated Harness)

> [!NOTE]
> **Evidence provenance distinction:** The timing table and `bundle_sha256` below are from a **separately recorded manual live Docker run** (`asta-worker:1.0`, local OpenAI-compatible stub, `v1.4.0`). The automated regression test `tests/test_m2d_proof_benchmark_gate.py::test_m2d_proof_benchmark_deterministic_vs_ai_parity` is a **mocked-Docker harness** (it monkeypatches `WorkerRunner._check_docker_worker_ready`, `_prepare_environments`, and `_execute_single_attempt`, using a synthetic single-test `bug_garden_m2d` fixture containing `assert 2 + 2 == 5`) that verifies CLI parity, verdict invariance, and `advisory_only` diagnosis wiring without launching containers.

### 6.1 Separately Recorded Manual Live Docker Run (`v1.4.0`)

Measured against live `asta-worker:1.0` Docker containers (`--no-ai` deterministic baseline vs `--ai` single-API endpoint with local OpenAI-compatible stub and `ASTA_AI_API_KEY`) on isolated temporary copies of `passing_python`, `controlled_failure_python`, and a 3-defect `bug_garden_m2d` target (off-by-one discount, zero-division contract, upper-bound score clamp):

| Target / Flow | Deterministic (`--no-ai`) Exit / Verdict / Time | AI (`--ai`) Exit / Verdict / Time | `ai_diagnosis` (`advisory_only`) | `report --replay` AI Calls / Diag | Verdict Parity | Source Hash Immutable |
|---|---|---|---|---|---|---|
| `passing_python` (`--types unit`) | `0` / `Passed in tested scope` / `7.14s` | `0` / `Passed in tested scope` / `5.44s` | Absent (`0` calls on pass) | `0` / Excluded | Yes | Yes |
| `controlled_failure_python` (`--types unit`) | `1` / `Failures found` / `6.33s` | `1` / `Failures found` / `4.95s` | Present (`True`, `1` call) | `0` / Excluded | Yes | Yes |
| `bug_garden_m2d` (3 planted defects, `--types unit`) | `1` / `Failures found` / `23.33s` (cold cache) | `1` / `Failures found` / `7.57s` (warm cache) | Present (`True`, `1` call) | `0` / Excluded | Yes | Yes |

### M2d Hash-Bound Draft Pipeline & Approval Gate (`passing_python`)

- **`asta draft ... --ai --max-files 1`:** Generated draft bundle (`bundle_sha256`: `203886ae896661e6d35facf380035ec008b33161272acede4c5cf48497f38077`) in `7.17s`.
- **Approval enforcement (`--include-drafts` without `--allow-ai-drafts`):** Blocked with exit code `2` (`error.code = "ai_draft_approval_required"`).
- **Approved `/workspace/drafts:ro` Docker execution (`--include-drafts ... --allow-ai-drafts --no-ai`):** Exit `0`, verdict `Passed in tested scope`, completed in `4.97s`.
- **Automated test harness (`tests/test_m2d_proof_benchmark_gate.py`, `tests/test_m2d_ai_draft_pipeline.py`, `tests/test_m2d_draft_approval_and_execution.py`):** `test_m2d_proof_benchmark_gate.py` uses monkeypatched Docker runner hooks (plus `assert 2 + 2 == 5` for `bug_garden_m2d`) to verify single-API gateway normalization, offline deterministic fallback, HTML/Markdown diagnosis escaping (`advisory_only: true`), `report --replay` AI bypass, and shell/MCP parity; live `/workspace/drafts:ro` container execution is covered separately by Docker-gated tests in `tests/test_m2d_draft_approval_and_execution.py` and `tests/test_m3a_docker_e2e.py`.

---

## 7. Reproducing the Acceptance Suite Locally

With host Python `>=3.12` (`.venv/`) and Docker Desktop Linux Engine running plus `asta-worker:1.0` built (worker containers run Linux Python `3.12` inside `asta-worker:1.0`):

```powershell
# Run full suite (includes Bug Garden, E2E smoke fixtures, and live Gate C isolation):
.\.venv\Scripts\python.exe -m pytest -q -o addopts= -p no:cacheprovider --basetemp $env:TEMP\asta-acceptance

# Or run only the live Docker acceptance tests (fixtures run in isolated temporary workspaces):
.\.venv\Scripts\python.exe -m pytest -v tests/test_m1_bug_garden_e2e.py tests/test_execution_e2e.py tests/test_gate_c_docker.py
```

Note that running against `tests/test_execution_e2e.py` uses [ASTA_Smoke_Fixtures](../../ASTA_Smoke_Fixtures/README.md) (`passing_python` directly read-only without mutating its source tree, and a temporary copy of `controlled_failure_python`).
