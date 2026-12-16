# Root-Cause Diagnosis & Fix Plan (`polycalc` Test Failures + ASTA Shell/Worker Bugs)

## Summary of What Actually Happened in Your Session

Not all tests failed — **Python unit tests (`9/9`) and Go unit tests (`6/6`) passed**, while the failures and warnings came from **five ASTA platform/UX bugs** plus **three `polycalc` target/environment issues**:

| Session Step / Check | Observed Outcome | Category | Verified Root Cause |
|---|---|---|---|
| **1. `unit-test-plan-1` (`run_1cc3eab1cdf2`)**<br>`pytest_unit`, `go_unit` | **Passed** (`9/9` Python, `6/6` Go, `98.8%` line cov), but **Quality Disposition: `Needs review`** | **ASTA Bug** | `asta/evaluator.py` (`_resolve_case_module`) resolves JUnit `classname` (`tests.unit.test_calc.TestCalculator`) only from repo root (`polycalc/`), not from Python subproject roots (`polycalc/backend/`), falsely flagging all 9 standard `assert` tests as unresolved custom helpers. |
| **1b. `unit-test-plan-1` (`run_1cc3eab1cdf2`)**<br>`jest_unit` | **Error** (`Required JUnit XML evidence is missing (exit_code=1)`) | **ASTA Bug** | `DockerSandbox` mounts `/workspace/source` strictly `:ro`. Vite 5.4.21 tries writing `vitest.config.ts.timestamp-*.mjs` (`EROFS`), and Vitest 1.6.1 `ResultsCache.writeToCache()` tries `mkdir .../node_modules/.vite/vitest` inside `:ro` source. |
| **2. `polycalc-api` (`run_bed4625350fa`)**<br>`GET /health` (`schemathesis_api`) | **Failed** (`ST104 Missing Content-Type header`) even though `Content-Type: application/json` was returned | **ASTA Bug** | `asta/adapters/schemathesis_adapter.py` builds a synthetic `requests.Response()` without `.raw.headers`. Schemathesis 4.34 reads `response.raw.headers`, sees empty headers, and falsely reports `ST104`. |
| **2b. `polycalc-api` (`run_bed4625350fa`)**<br>`POST /calc` (`schemathesis_api`) | **Failed** (`ST103 Undocumented status code 400`, `ST202 Schema-valid request rejected`) | **Target (`polycalc`) Defect** | `polycalc/backend/app.py` types `CalcRequest.operation: str` (allowing arbitrary strings in OpenAPI) and raises `HTTPException(400, ...)` at runtime while FastAPI only documents `200`/`422`. Schemathesis legitimately caught this schema mismatch. |
| **3. `inspect --crawl` & `run-ui` (`run_058479468a13`)**<br>`playwright_ui` | **Failed** (`502 Bad Gateway` / `[Errno 101] Network is unreachable`) | **Target Env + ASTA Diagnostic Bug** | **Verified via `Get-NetTCPConnection`:** Vite on port `3000` is listening only on IPv6 `[::1]:3000` (because `polycalc/frontend/vite.config.ts` omits `server.host`), whereas Docker Desktop `host.docker.internal` (`192.168.65.254`) forwards only to IPv4 `127.0.0.1:3000` -> `ConnectionRefusedError`. Then `asta/worker/egress.py` falls through to IPv6 `host.docker.internal` inside an IPv4-only bridge (`enable_ipv6=False`), overwriting `ConnectionRefusedError` with `[Errno 101] Network is unreachable`. |
| **4. Frontend integration test file**<br>(`--types integration`) | Not yet executed (`excluded` by `--types unit`), but broken on inspection | **Target (`polycalc`) Defect** | `polycalc/frontend/tests/integration/api.test.ts` has a stray `})` on line 57 and `.ts` extension while `vitest.config.ts` matches `tests/**/*.test.tsx`. |
| **5. Interactive Shell UX** (`/add`, `/approve`, `/inspect`) | Backslashes stripped; `/approve unit-test-plan-1` lost project; `/inspect --crawl --max-pages 15` prompted & rejected URLs | **ASTA UX Bugs** | 1) `asta/ui/shell.py` uses `shlex.split(raw)` (`posix=True`) which eats `\` on Windows.<br>2) `_VALUE_OPTIONS["inspect"]` omits `--max-pages` and `--max-depth`, so `"15"` was mistaken for `PATH`, suppressing active-project injection.<br>3) `/approve <plan>` passes plan name as `PATH`.<br>4) `inspect` falls back to `Path(url)` for unregistered/mismatched URLs (`localhost` vs `127.0.0.1`). |

---

## Proposed Implementation Plan

### Workstream A — ASTA Worker, Adapter, & Evaluator Fixes (High Priority)

#### 1. Read-only (`:ro`) Vitest support without weakening sandbox immutability
- **Files:** [runner.py](file:///D:/Alabhya/ASTA/asta/worker/runner.py), [docker_sandbox.py](file:///D:/Alabhya/ASTA/asta/worker/docker_sandbox.py)
- **What changes:**
  - Keep `/workspace/source` strictly `:ro` (`AGENTS.md` invariant preserved).
  - For `jest_adapter` runs with `runner == "vitest"`, materialize a minimal Node 20 ESM preload helper inside the per-attempt `/workspace/outputs/.asta-vitest-ro.mjs` and pass `NODE_OPTIONS=--import=/workspace/outputs/.asta-vitest-ro.mjs` via `extra_allowed_env_keys`.
  - Preload intercepts only `/workspace/source/**/*.timestamp-*.mjs` (redirecting `writeFile`/`unlink` + `node:module` `register()` resolution to `/workspace/outputs/.asta-vite-cfg/`) and `/workspace/source/**/node_modules/.vite*` writes/mkdirs (redirecting to `/workspace/outputs/.asta-vite-cache/`).
  - Proven in `asta-worker-node:1.1` against `polycalc/frontend:ro`: Vitest runs cleanly, writes `/workspace/outputs/junit.xml`, and exits `0`.
  - Plan hashes and saved plans remain valid with zero `command_argv` breaking changes.

#### 2. Fix Schemathesis `ST104` false-positive on valid HTTP responses
- **Files:** [schemathesis_adapter.py](file:///D:/Alabhya/ASTA/asta/adapters/schemathesis_adapter.py)
- **What changes:**
  - Replace bare `requests.Response()` construction with `schemathesis.core.transport.Response` (or attach `raw` headers using `urllib3.HTTPResponse` / `HTTPHeaderDict` multi-value header mapping) preserving all response headers cleanly (including `Content-Type` and repeated headers like `Set-Cookie`).
  - Add unit test covering `Response.from_any` / `case.validate_response` with lowercase `"content-type": "application/json"` so `ST104` cannot regress.

#### 3. Fix `pytest` assertion checker for subproject layouts (e.g. `backend/`)
- **Files:** [evaluator.py](file:///D:/Alabhya/ASTA/asta/evaluator.py), [result_parser.py](file:///D:/Alabhya/ASTA/asta/worker/result_parser.py), [runner.py](file:///D:/Alabhya/ASTA/asta/worker/runner.py)
- **What changes:**
  - Update `_resolve_case_module(source_root, classname, candidate_roots=...)` to check `source_root` first and then any discovered subproject/selector base directories (from `check_details` selectors/`package_dir` or direct child manifests such as `backend/`, `app/`, `services/*/`), while preserving strict `is_relative_to(source_root)` path confinement.
  - Eliminate false `Needs review` disposition on normal subproject pytest suites like `polycalc/backend/tests/unit/test_calc.py`.

#### 4. Fix egress IPv6 error masking + clear IPv4 loopback diagnostics & crawl failure surfacing
- **Files:** [egress.py](file:///D:/Alabhya/ASTA/asta/worker/egress.py), [playwright_crawler.py](file:///D:/Alabhya/ASTA/asta/adapters/playwright_crawler.py)
- **What changes:**
  - In `EgressPolicyValidator.request_http_checked` (and `do_CONNECT`), collect per-address failures across `resolved_ips` instead of letting an IPv6 `Network is unreachable` (`ENETUNREACH`) on an IPv4-only Docker bridge overwrite an earlier IPv4 `ConnectionRefusedError`; prefer reporting the concrete non-unreachable upstream failure (and include a clear hint when translating loopback -> `host.docker.internal` fails with connection refused, e.g., bind dev server to `127.0.0.1` / `0.0.0.0` instead of `::1` only).
  - In `black_box` `--crawl` output reporting (`inspect` / `playwright_crawler`), warn explicitly if any/all crawled pages returned HTTP `5xx` (such as `502`), instead of silently treating a failed gateway page as valid crawled structure for `/draft`.

---

### Workstream B — Interactive Shell & CLI UX Fixes (`asta/ui/shell.py`, `commands/`)

#### 5. Preserve Windows paths in interactive shell tokenizer
- **Files:** [shell.py](file:///D:/Alabhya/ASTA/asta/ui/shell.py)
- **What changes:**
  - Implement `_split_shell_tokens(raw: str)` using `shlex.split(raw, posix=(os.name != "nt"))` plus clean matching quote removal (`'...'` / `"..."`) on Windows so `/add D:\Alabhya\ASTA\polycalc ...` works both quoted and unquoted without losing backslashes.

#### 6. Complete `_VALUE_OPTIONS` and support convenient `/approve <plan>`
- **Files:** [shell.py](file:///D:/Alabhya/ASTA/asta/ui/shell.py), [approve.py](file:///D:/Alabhya/ASTA/asta/commands/approve.py)
- **What changes:**
  - Add `"--max-pages"`, `"--max-depth"` to `_VALUE_OPTIONS["inspect"]` (and verify every Click option taking values across all top-level commands matches `_VALUE_OPTIONS`, including `-n`, `--spec`, `--format`, etc.).
  - When active project exists and `/approve <arg>` passes a single non-path argument that is not a registered project path/URL (or matches a plan name/revision on the active project), route it as `--plan <arg>` against the active project rather than treating the plan name as a missing project `PATH`.

#### 7. Clearer black-box URL matching & diagnostics in `inspect`
- **Files:** [inspect.py](file:///D:/Alabhya/ASTA/asta/commands/inspect.py)
- **What changes:**
  - Strip accidental surrounding quotes from interactive `click.prompt("Project path or URL")` input.
  - When `path` starts with `http://` or `https://` and `Project.load` returns `None`, fail immediately with an accurate black-box message (`"Black-box URL '...' is not registered in this workspace. Run 'asta project add <url> --black-box --confirm-ownership' first."`) instead of falling into `Path(path)` (`Project path does not exist or is not a directory`). Also surface a specific hint if a loopback alias (`localhost` vs `127.0.0.1`) is registered on the same port.

---

## Verification Plan

After implementing Workstreams A and B:
1. Run `.\.venv\Scripts\python.exe -m pytest -q -o addopts= -p no:cacheprovider --basetemp $env:TEMP\asta-tests-<guid>` covering unit + new regression tests for Vitest `:ro` preload, `schemathesis_adapter` headers, `evaluator` subproject paths, `egress` IPv4/IPv6 error reporting, and `shell.py` Windows token/option/approve handling.
2. Run `uv run --no-sync ruff check asta/ tests/`.
3. Verify Docker-backed tests (`tests/test_m2a_docker_e2e.py`, `tests/test_gate_c_docker.py`) against live `asta-worker:1.0` & `asta-worker-node:1.1`.
