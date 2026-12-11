# Executed Plan: Docker Execution Catch-up & Complete ASTA CLI User Guide (`v1.1.0`)

**Status:** Executed & Verified (`2026-12-09`, branch `m1d-3-migration`)  
**Approved Decisions:**
- Bump `pyproject.toml` version to `"1.1.0"` matching the `M2a` release baseline.
- Build all 6 worker Docker images locally (`asta-worker:1.0`, `asta-worker-node:1.1`, `asta-worker-go:1.1`, `asta-worker-playwright:1.1`, `asta-worker-java:1.1`, `asta-worker-dotnet:1.1`).

---

## Executed Actions

### Phase 1: Docker Worker Builds & Live Container Fixes
1. **Built all 6 ASTA worker Docker images** with `USER 1000:1000` and `asta-worker-entrypoint`:
   - `asta-worker:1.0` (`4d4b9bd138f4`, `301MB`)
   - `asta-worker-node:1.1` (`dfe46f6d5a73`, `358MB`)
   - `asta-worker-go:1.1` (`009b1b1598cd`, `1.24GB`)
   - `asta-worker-playwright:1.1` (`16b878811096`, `3.5GB`)
   - `asta-worker-java:1.1` (`451a89255f0b`, `862MB`)
   - `asta-worker-dotnet:1.1` (`d609dc1f1aa1`, `1.29GB`)
2. **Ran all previously skipped Docker E2E & Sandbox tests and resolved 3 real failures uncovered by live container runs:**
   - **[planner.py](file:///D:/Alabhya/ASTA/asta/planner.py):** Unconditional `-m unit` / `-m integration` via `test_level` caused `pytest` to collect `0` tests (`exit_code=5`) on directory-organized suites lacking `@pytest.mark.*` decorators (`passing_python`, `controlled_failure_python`, `bug-garden`, `test_execution_e2e.py`). Added `_selectors_use_marker()` so `test_level` is passed only when selected `.py` test files actually declare `@pytest.mark.<level>`.
   - **[runner.py](file:///D:/Alabhya/ASTA/asta/worker/runner.py):** `_check_target_prerequisites()` checked `(source_root / sel_path).exists()` directly, failing for monorepo subprojects using `package_dir` (e.g., `polycalc/frontend` with `tests/unit/Calculator.test.tsx`) and Go package wildcards (`./...`). Updated prerequisite checks to resolve `check_root = source_root / package_dir` and validate Go `package_dir` directories cleanly for `./...`.
   - **[test_execution_e2e.py](file:///D:/Alabhya/ASTA/tests/test_execution_e2e.py):** Increased `fresh_run` subprocess timeout in `test_active_run_cancellation_via_cli_subprocess_and_cleanup` from `15.0s` to `45.0s` to cover cold multi-container startup plus `time.sleep(3)` cleanly.

### Phase 2: Complete CLI User Guide & Version Alignment
1. **Version Sync:** Updated `version = "1.1.0"` in [pyproject.toml](file:///D:/Alabhya/ASTA/pyproject.toml#L7).
2. **Authored [CLI_USER_GUIDE.md](file:///D:/Alabhya/ASTA/docs/reference/CLI_USER_GUIDE.md):** Documented `v1.1.0` at the top, workspace vs. target path rules, exit codes (`0`–`4`), JSON envelope (`1.0.0`), standard end-to-end workflows, `asta.toml` configuration reference, Docker worker images/sidecars, troubleshooting, and every command/subcommand and flag across `asta` / `sta` (`project add/update/archive/delete`, `inspect`, `init`, `suggest`, `draft`, `plan`, `approve`, `test`, `run`, `rerun`, `status`, `cancel`, `report`, `diff`).
3. **Linked Guide in Indexes:** Updated [DOCUMENTATION_INDEX.md](file:///D:/Alabhya/ASTA/docs/reference/DOCUMENTATION_INDEX.md) and [README.md](file:///D:/Alabhya/ASTA/docs/reference/README.md).

---

## Verification Results
- **CLI completeness check:** Verified programmatically against `asta.cli:cli` Click command tree (`MISSING: []`).
- **Lint (`ruff check --no-cache asta/ tests/`):** `All checks passed!`.
- **Full unified `pytest` suite with Docker active (`.\.venv\Scripts\python.exe -m pytest -v -rs -o addopts= -p no:cacheprovider --tb=short`):**
  - **`301 passed, 5 skipped, 1 warning in 772.40s (0:12:52)`**
  - Zero Docker skips (`test_gate_c_docker.py`, `test_execution_e2e.py`, `test_m1_bug_garden_e2e.py`, `test_m2a_docker_e2e.py`, and `test_sandbox.py` all executed and passed live).
  - Remaining 5 skips are Windows-host platform constraints (`tests/test_models.py:341` POSIX permissions and 4 WSL2/Windows subprocess checks in `tests/test_sandbox_adversarial.py`).
