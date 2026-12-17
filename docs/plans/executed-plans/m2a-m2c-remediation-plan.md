# ASTA M2a–M2c Complete Remediation & Hardening Implementation Plan

> **Audience & Purpose:** Self-contained technical implementation blueprint designed for a **fresh agent session with zero prior context**. Follow the architecture invariants strictly, inspect each referenced file before editing, apply changes wave-by-wave in dependency order, and run all verification gates before claiming completion.

---

## 0. Cold-Start Project Orientation, Environment & Non-Negotiable Invariants

### Repository Layout (What is Real vs Placeholder)
- **Root:** `D:\Alabhya\ASTA` (Windows 11, PowerShell 5.1 — **never use `&&` or `||`**, use `;` and check `$LASTEXITCODE`).
- **Python Environment:** `.venv\Scripts\python.exe` (never global `python` or bare `pytest`).
- **Shipped Package:** `asta/` only (`pyproject.toml` `include = ["asta*"]`). Entry: `asta/cli.py` -> `asta/commands/*`. Core modules: `models.py`, `schema.py`, `configuration.py`, `capability.py`, `planner.py`, `planner_selectors.py`, `planner_specs.py`, `recommendation.py`, `evaluator.py`, `reporting.py`, `coverage.py`, `oracle_extractor.py`, `context_extractor.py`, `inspection.py`, `scope.py`, `persistence.py`, `state_machine.py`, `audit.py`, `credentials.py`, `mcp_server.py`, `ui/shell.py`, `adapters/*`, `worker/*`, `ai/*`.
- **Intentional Phase-3 Stubs (Do NOT fabricate fake runtimes unless specifically building Phase 3):** `apps/api/app.py` (5-line placeholder), `apps/web/package.json` (stub). Note: `apps/mcp/server.py` IS active and delegates to `asta.mcp_server.create_mcp_server`.
- **Untouchable Demo Fixture:** **`polycalc/` MUST NOT BE MODIFIED.** `polycalc/backend/app.py` is intentionally kept with OpenAPI schema flaws to demonstrate Schemathesis bug detection; do not edit `polycalc/`.

### Strict Architecture Invariants (`AGENTS.md`)
1. **Deterministic Verdicts Only:** Pass/fail MUST derive strictly from deterministic tool output, exit codes, and authoritative specifications (`asta/evaluator.py`). AI/LLM must never decide verdicts or run inside evaluator, adapters, worker containers, or reporting.
2. **Docker-Only Target Execution:** Target code runs ONLY in `DockerSandbox` (`pull_policy="never"`, read-only `/workspace/source:ro`, writable scratch `/workspace/outputs:rw`, network deny-by-default). Never add a `SubprocessSandbox` fallback for target code, and never mount Docker socket or host secrets into worker containers.
3. **Allowlisted Adapter Commands:** Commands in `asta/adapters/*` use `validate_command_args(manifest, argv)` against `ALLOWED_EXECUTABLES` (`asta/adapters/manifest.py`); shell execution (`allow_shell`) is permanently disallowed.
4. **Honesty About Unmeasured Data:** Unmeasured coverage/mutation MUST report `"not measured"`, never fabricate `0%`. Per **Locked User Decision #2**: when `[quality_gates]` configures thresholds (`coverage_threshold > 0`, `branch_coverage_threshold > 0`, `mutation_threshold > 0`) and coverage/mutation is `not measured`, **warn/skip** cleanly instead of failing closed (`exit_code = 0`).
5. **Egress Security + Origin-Scoped WebSockets:** Preserve SSRF protections (block `169.254.169.254` metadata, private/link-local unless explicitly enabled, DNS rebinding checks, `Host` header framing). Per **Locked User Decision #3**: extend egress proxy (`asta/worker/egress.py`) to support `ws://` / `wss://` WebSocket tunnels **strictly scoped to authorized target origins**.
6. **Typing & Modeling:** Use Pydantic v2 models properly, keep new functions typed (`disallow_untyped_defs` in `pyproject.toml`), preserve existing comments/docstrings.

### Locked User Decisions
- **Execution status on start:** Implement only the waves explicitly approved by the user when executing (this document specifies Waves 1–4 cleanly in order).
- **Quality gates unmeasured behavior:** **Warn/skip** (set gate status `"not measured"` / `"skipped": True` with `exit_code = 0` when no measurement was produced; fail `exit_code = 1` ONLY when an actual measurement is strictly `< threshold`).
- **WebSocket tunnels (`ws://` / `wss://`):** **Allow origin-scoped `ws://` and `wss://`** through the Playwright HTTP/CONNECT proxy so Vite/dev-server HMR (`ws://127.0.0.1:3000`) and WebSocket apps work cleanly without bypassing domain allowlists.

### Standard Verification Commands (PowerShell)
```powershell
# Targeted pytest run (always pass fresh TEMP basetemp & clear addopts to avoid cache collisions)
.\.venv\Scripts\python.exe -m pytest tests/<file>.py -q -o addopts= -p no:cacheprovider --basetemp $env:TEMP\asta-t-<guid>

# Full pytest verification suite
.\.venv\Scripts\python.exe -m pytest -q -o addopts= -p no:cacheprovider --basetemp $env:TEMP\asta-full-<guid>

# Lint (line-length 100, py312)
uv run --no-sync ruff check asta/ tests/

# Lockfile integrity (required after any pyproject.toml change)
uv lock --check
```

---

## Architecture Overview Across Waves

```mermaid
flowchart TD
    W1["Wave 1: Core Crashes & Data Integrity (Models, Reporting, MCP, Runner, Diff)"]
    W2["Wave 2: Egress WebSockets, Shell/CLI/MCP Parity & Docs Sync"]
    W3["Wave 3: M2a/M2b Adapter, Sidecar, Security & Gate Completion"]
    W4["Wave 4: M2c/M2d Requirement Oracles, Context, Draft->Plan & Playwright Auth"]
    W1 --> W2 --> W3 --> W4
```

---

## Wave 1 — Critical Crashes, Silent Bugs & Data Integrity

> **Goal:** Fix all runtime exceptions (`TypeError`, `IndexError`), corrupted exports, broken sort order, dead exit codes, and broken `--flake-check`/`--resume` paths.

### 1.1 Fix Lexicographical Run Sorting (`run_10.json` < `run_2.json`)
- **File:** [asta/models.py](file:///D:/Alabhya/ASTA/asta/models.py) (`get_all_runs`, ~lines 1181–1197)
- **Root Cause:** `sorted(runs_dir.glob("run_*.json"))` sorts strings lexicographically (`"run_10.json" < "run_2.json"`), so `runs[-1]` used in `status.py`, `rerun.py`, and `mcp_server.py:447` returns `run_9.json` after run 10 exists.
- **Exact Fix:**
  - Extract a helper `_run_file_sort_key(path: Path) -> tuple[int, str]`: if `path.stem` is `run_<int>`, return `(0, int_padded)` / `(int(stem[4:]), path.name)` (matching how `plan_*.json` is sorted in `Project.list_plans` — check `asta/models.py` near `list_plans` for exact convention). Non-numeric fallback sorts after numbered files.
  - Also sort across projects or preserve per-project order deterministically (`sorted(runs_dir.glob("run_*.json"), key=_run_file_sort_key)`).
- **Tests (`tests/test_models.py` or `tests/test_ux_projects_plans_runs.py`):** Create `run_1.json`, `run_2.json`, `run_10.json` and assert `Project.get_runs(ws)[-1]["run_id"]` matches `run_10.json`.

### 1.2 Fix `asta_report` MCP Crash & Status Enrichment
- **File:** [asta/mcp_server.py](file:///D:/Alabhya/ASTA/asta/mcp_server.py) (`AstaMCPService.report`, ~lines 520–528; `AstaMCPService.status`, ~lines 447–460)
- **Root Cause:** `ReportComposer.generate(...)` returns `list[GeneratedReport]` (confirm dataclass/object attributes in `asta/reporting.py`, e.g. `format`, `path`, `sha256`, `artifact_id`), NOT a `dict`. Line 527 does `{..., **out}`, raising **`TypeError: 'list' object is not a mapping`** on every `asta_report` MCP call!
- **Exact Fix:**
  - Replace `**out` with structured serialization:
    ```python
    return {
        "ok": True,
        "status": "ok",
        "run_id": summary.get("run_id"),
        "run_name": summary.get("run_name"),
        "reports": [
            {
                "format": getattr(r, "format", None),
                "path": str(getattr(r, "path", "")),
                "sha256": getattr(r, "sha256", None),
                "artifact_id": getattr(r, "artifact_id", None),
            }
            for r in generated
        ],
    }
    ```
    (Verify exact attributes on `GeneratedReport` in `asta/reporting.py` before writing.)
  - In `AstaMCPService.status`: include `"run_name": latest.get("run_name")`, `"plan_revision": latest.get("plan_revision")`, `"plan_name": latest.get("plan_name")`, plus optional `list_runs: bool = False` returning all matching run summaries.
- **Tests (`tests/test_m2c_mcp_server.py`):** Add test calling `service.report(str(proj), run_id=..., report_format="json,markdown")` verifying `ok=True`, non-empty `reports`, valid `sha256`, and no `TypeError`.

### 1.3 Fix Reporting Bugs (HTML `check.domain`, PDF Binary vs Base64, Markdown Security Findings, CSV Columns, JUnit Failure Reasons)
- **File:** [asta/reporting.py](file:///D:/Alabhya/ASTA/asta/reporting.py) & `REPORT_JSON_SCHEMA` (same file)
- **Root Causes:**
  1. `build_report()` (~lines 811–858) omits `"domain"` on `check` dicts, omit `"reason"`/`"junit_valid"`/`"cases"`/`"coverage"`/`"pw_artifacts"`/`"axe_violations"` on `attempt` dicts, and omits `"run_name"` on top-level `report`.
  2. `render_html()` (~lines 1576, 1585, 1608) runs `!check.domain.toLowerCase().includes(search)` in JS, throwing `TypeError` when searching.
  3. `render_markdown()` (~line 1367) filters findings via `if domain is None or any(check["check_id"] == finding["check_id"] for check in checks)`. Because security findings (`line 964`) have `"check_id": None`, `report_security.md` drops all security findings!
  4. `render_csv()` (~lines 1775, 1782) reads `check.get("domain")` and `last_attempt.get("junit_valid")`, producing empty cells.
  5. `render_pdf()` (~lines 1791–1880) returns base64 text (`or` error string) while `generate()` writes it as UTF-8 text to `report.pdf` (check `generate()` ~lines 1245–1270 in `reporting.py` to see exact write call).
  6. `render_junit_xml()` (~lines 1645–1678) emits 1 `<testcase>` per check (not per test case) and reads `attempt.get("reason")` which isn't populated on `attempt`, defaulting to generic `"Test failed"`.
- **Exact Fix:**
  - Read `REPORT_JSON_SCHEMA` + `generate()` (~lines 1–250 & 1200–1300 of `asta/reporting.py`) first to ensure schema compatibility!
  - Populate `"domain": check.get("domain")` cleanly on `build_report()` `check` objects, and add optional `run_name` (if allowed by schema — update `$defs` in `REPORT_JSON_SCHEMA` cleanly so JSON schema validation passes!).
  - Propagate `"reason"` and `"junit_valid"` cleanly onto `attempt` objects in `build_report()` (and include bounded per-case summaries if schema supports them; note keep `actual` error summary concise per user note or attach `attempt.reason` so JUnit/Markdown/HTML show real failure reasons).
  - Fix `render_html()` JS null-safety: `!(check.domain || '').toLowerCase().includes(search)`. Also render `quality_gates` & `findings` / `security_findings` / `per_file` coverage sections in HTML when present!
  - Fix `render_markdown()`: when `domain == "security"` (or `finding.get("kind") == "security_finding"`), include `security_finding` items in security-domain reports! Also render `quality_gates` breakdown table and top/bottom `per_file` coverage rows when present.
  - Fix `render_pdf()` / `generate()`: either have `generate()` base64-decode binary PDF output (`base64.b64decode(pdf_b64)`) and write bytes to `report.pdf` (and omit/skip writing bogus text `.pdf` with informative warning when `reportlab` is not installed!), OR emit real bytes from a helper `render_pdf_bytes()`. Preserve `render_pdf() -> str` return signature if unit tests call `ReportComposer.render_pdf(...)` directly!
- **Tests (`tests/test_reporting_m1c.py`, `tests/test_m2b_coverage_and_gates.py`, `tests/test_m2b_security_scanners.py`):** Assert `render_markdown(domain="security")` includes security findings, HTML has null-safe `check.domain`, `report.json` validates against `REPORT_JSON_SCHEMA`, and JUnit XML preserves actual `attempt.reason`.

### 1.4 Fix `asta diff` Empty-Attempts `IndexError`, Duration Math, & Coverage Deltas
- **File:** [asta/commands/diff.py](file:///D:/Alabhya/ASTA/asta/commands/diff.py) (~lines 196–305)
- **Root Cause:** `sum(c.get("attempts", [{}])[0].get("duration_seconds", 0) ...)` crashes with **`IndexError`** if `"attempts": []` exists on skipped/blocked/cancelled checks, and ignores retries (`attempts[-1]`) vs `_get_check_duration(check)`.
- **Exact Fix:**
  - Replace `attempts[0]` indexing with `_get_check_duration(check)` (`sum(_get_check_duration(c) for c in ...)`). Inspect `_get_check_duration` first (~lines 140–175 of `diff.py`) to confirm it safely returns `0.0` on empty `attempts`.
  - Include `run_a_name` and `run_b_name` in JSON output and text header.
  - Extend `coverage_delta` (~lines 273–295) to also compute `branch_delta` (`branch_rate_b - branch_rate_a` when both present) cleanly without fabricating `0.0` when either is `None`.
- **Tests (`tests/test_reporting_m1c.py` or `tests/test_ux_projects_plans_runs.py`):** Diff two runs where one check has `"attempts": []` and assert exit code `0`, no `IndexError`, and valid JSON with `run_a_name`/`run_b_name`.

### 1.5 Fix `WorkerRunner.rerun_project` (`--flake-check`) & `_resume_paused_run()`
- **File:** [asta/worker/runner.py](file:///D:/Alabhya/ASTA/asta/worker/runner.py) (~lines 1500–1691) & [asta/commands/rerun.py](file:///D:/Alabhya/ASTA/asta/commands/rerun.py)
- **Root Causes:**
  1. `_filter_flaky_checks()` queries `self.state_machine.engine.get_checks_for_run(prior_run_id)` expecting `"state" == "Flaky"`, which never exists in SQLite (`CheckState` has only `completed`, `failed`, etc.). Meanwhile `AttemptState` (or saved `run_<n>.json` summary) records flaky checks!
  2. `rerun_project()` drops its filtered `included_checks` list and calls `self.execute_run(...)` on the whole plan!
  3. Calling `write_run_json_summary()` at `lines 1546` patches `prior_run_id`/`flake_check` *after* reports and snapshots were already written inside `execute_run()`.
  4. `_resume_paused_run()` (`lines 1566–1691`) skips `run_name`, `_prepare_environments`, sidecars (`_start_sidecar`, `service_sidecars`), `credential`, `auth_material`, `timeout_override`, and `keep_artifacts_on_fail`!
- **Exact Fix:**
  - Read `asta/worker/runner.py` lines 740–1085 (`execute_run`) and lines 1500–1710 (`rerun_project` + `_resume_paused_run`) in full before editing!
  - Refactor `execute_run()` to accept optional internal overrides `explicit_check_keys: set[str] | None = None` and `prior_run_id: str | None = None, flake_check: bool = False`:
    - When `explicit_check_keys is not None`, filter the approved plan checks to `c.key in explicit_check_keys` AFTER binding/approval verification (if empty in `flake_check` mode, record/return cleanly with clear status `"No flaky checks found in prior run ..."` instead of running all checks!).
    - Include `prior_run_id` and `flake_check` on `RunExecutionSummary` BEFORE `_finalize_execution_summary()` runs so reports and state snapshots match atomically.
  - Fix `_filter_flaky_checks()`: inspect persisted `run_*.json` summary for `prior_run_id` (`check["status"] == "Flaky"`) AND SQLite attempts (where a check has both failed and passed attempts) so flaky check keys are accurately resolved!
  - Fix `_resume_paused_run()`: reuse the exact same environment prep (`_prepare_environments`), sidecar startup (`_start_sidecar`, `SidecarManager`), credential/auth resolution, `timeout_override`, `keep_artifacts_on_fail`, and `run_name` propagation helper as `execute_run()`!
  - Add `--fail-fast`, `--timeout`, `--keep-artifacts-on-fail` flags to [asta/commands/rerun.py](file:///D:/Alabhya/ASTA/asta/commands/rerun.py) and forward them into `rerun_project()`.
- **Tests (`tests/test_state_machine.py` / `tests/test_execution_e2e.py`):** Test `--flake-check` only re-runs flaky check keys (not passing checks), and test `_resume_paused_run()` wires `env_cache` and `credential`.

### 1.6 Fix `asta run` `--ci-mode` Exit Code & Report Metadata/Canary Preservation
- **Files:** [asta/commands/run.py](file:///D:/Alabhya/ASTA/asta/commands/run.py) (~lines 119–195), [asta/commands/test.py](file:///D:/Alabhya/ASTA/asta/commands/test.py) (~lines 340–355)
- **Root Causes:**
  1. `run.py:180–189` computes `ci_mode` exit code (`0/1/2/3`), then line `191` overwrites `exit_code` with `run_summary_outcome(summary)`!
  2. `run.py:123–128` overwrites `runner.py`-generated reports using truncated `project={"name": project.name, "id": project.id}` and no `extra_canaries`! `test.py:345` regenerates without `extra_canaries` and skips `_generate_failure_bundle()`.
- **Exact Fix:**
  - Remember `runner.py._finalize_execution_summary()` already generates all `ReportComposer` formats cleanly with full `project.to_dict()` + `extra_canaries`! Do NOT overwrite them blindly with missing metadata — only generate if reports weren't generated yet OR pass `project=project.to_dict()` + resolved canaries. In `test.py`, also generate failure bundle on failures when appropriate.
  - Preserve `ci_mode` exit code cleanly: when `ci_mode` is True, compute `ci_exit_code` (preserving quality gate breaches `summary.exit_code == 1` -> exit `1` as well as failed `1`, flaky/error `2`, blocked/unsupported `3`) and do NOT let line `191` overwrite `exit_code` (only take `status, error_message, error_code` from `run_summary_outcome(summary)` or update `run_summary_outcome` cleanly!).
- **Tests (`tests/test_cli.py`, `tests/test_reporting_m1c.py`):** Verify `--ci-mode` returns exit code `3` when checks are blocked/unsupported, and `report.json` keeps full `project.source_path` / `detected_type` and redacts canary secrets after `asta run`.

---

## Wave 2 — Origin-Scoped WebSockets (`ws://`), Interactive Shell / CLI / MCP Parity & Docs Sync

### 2.1 Support Origin-Scoped `ws://` / `wss://` WebSocket Tunnels in Egress Proxy (Locked Decision #3)
- **Files:** [asta/worker/egress.py](file:///D:/Alabhya/ASTA/asta/worker/egress.py), [asta/worker/runner.py](file:///D:/Alabhya/ASTA/asta/worker/runner.py)
- **Root Causes:**
  1. `_AllowlistProxyHandler.do_CONNECT()` (`egress.py:672`) hardcodes `target = f"https://{self.path}"`. Even when `allowed_targets` contains `http://127.0.0.1:3000`, Chromium opens a `CONNECT 127.0.0.1:3000` tunnel for `ws://127.0.0.1:3000/...` (e.g. Vite HMR). `_matches_allowlist_entry()` (`egress.py:292`) rejects scheme mismatch (`https != http`), breaking WebSockets with `403`/`ERR_TUNNEL_CONNECTION_FAILED`.
  2. `parse_and_normalize_url()` (`egress.py:149-151`) rejects `ws`/`wss` outright.
  3. `_forward_http()` (`egress.py:735-750`) strips `upgrade`/`connection` headers and uses buffered HTTP request/response, breaking HTTP `101 Switching Protocols` WebSocket upgrades.
  4. `_start_playwright_egress_proxy()` (`runner.py:1839-1925`) has wrong 5-tuple return type annotation, omits `network_cfg["allowed_hosts"]` from `proxy_policy.json`, and exits proxy port `:8888` readiness loop silently if binding fails after 6s.
- **Exact Fix:**
  - Read `asta/worker/egress.py` lines 140–295 & 620–819 in full before editing!
  - In `parse_and_normalize_url(url, *, allow_websocket_schemes: bool = False)` (or cleanly support `ws`/`wss` mapped to port `80`/`443` when `allow_websocket_schemes=True`): allow `http`/`https` by default, and validate `ws`/`wss` cleanly when validating WebSocket targets.
  - In `do_CONNECT()`: remember HTTP proxy `CONNECT host:port` carries NO scheme (`self.path` is `host:port`, e.g. `127.0.0.1:3000` or `example.com:443`).
    - Parse `host:port` cleanly, validate IP/DNS/SSRF rules (`check_ip_allowed`, `METADATA_IPS`, `allow_loopback_targets`, `allow_private_targets`, `translate_loopback_to_host_gateway`), and match `host` + `port` against **both `https://host:port` AND `http://host:port`** in `allowed_targets` (ONLY when matching an authorized target host & exact port — still block cross-origin hosts and metadata endpoints!). Or pass a helper `controller.validate_connect_target(host_port: str)` that tries `f"https://{host_port}"` then `f"http://{host_port}"` against `allowed_targets`!
  - In `_forward_http()`: if `Upgrade: websocket` and `Connection: upgrade` headers are present on an allowed HTTP/HTTPS URL, upgrade cleanly to bidirectional socket tunnel (mirroring `do_CONNECT` `select.select` relay after validating URL/IP/Host and sending the raw HTTP `101` handshake to the validated pinned IP!). Keep normal HTTP requests unchanged via `request_http_checked()`.
  - Fix `_start_playwright_egress_proxy()` in `runner.py`:
    - Fix return type hint to `tuple[Any, str, Any, Any, str, DockerSandbox]`.
    - Pass `"allowed_hosts": list(network_cfg.get("allowed_hosts") or [])` in `proxy_policy.json`, and merge `allowed_hosts` into `TargetPolicy.allowed_targets` in `egress.__main__` (`egress.py:806-819`) cleanly (note: inspect `allowed_hosts` normalization in `planner_specs.py` so bare hostnames/URLs work strictly without loosening SSRF!).
    - Raise `RuntimeError("Playwright egress proxy failed to bind port 8888 within timeout")` if the readiness probe fails after 30 iterations!
- **Tests (`tests/test_egress_adversarial.py`, `tests/test_black_box_execution.py`):**
  - Test `do_CONNECT` against local proxy with `allowed_targets=("http://127.0.0.1:<port>",)` succeeds for `CONNECT 127.0.0.1:<port>`, while still returning `403` for `169.254.169.254` or unallowlisted ports/hosts!
  - Test `Upgrade: websocket` through `_forward_http` reaches validated upstream and still rejects `Host` header mismatches / outside-allowlist origins.

### 2.2 Complete Interactive Shell & CLI/MCP Parity Fixes
- **Files:** [asta/ui/shell.py](file:///D:/Alabhya/ASTA/asta/ui/shell.py), [asta/commands/cancel.py](file:///D:/Alabhya/ASTA/asta/commands/cancel.py), [asta/commands/status.py](file:///D:/Alabhya/ASTA/asta/commands/status.py), [asta/commands/common.py](file:///D:/Alabhya/ASTA/asta/commands/common.py), [asta/commands/test.py](file:///D:/Alabhya/ASTA/asta/commands/test.py), [asta/mcp_server.py](file:///D:/Alabhya/ASTA/asta/mcp_server.py)
- **Exact Fixes:**
  1. **`_VALUE_OPTIONS` (`shell.py:56-99`):** Remove bogus `"add": {"--name"}` and `"init": {"--types", "--risk-approval"}`; keep verified value options across every command (`project` options like `--name`, `--types`, `--risk-approval`, `--timeout-seconds`, `--max-workers`, `--status`, plus `mcp --workspace`). Fix `/add` & `/project add` active-project extraction using `_VALUE_OPTIONS` so `/add --types unit D:\proj` picks `D:\proj`, not `"unit"`.
  2. **`_inject_project_if_missing` (`shell.py`):** Do NOT blindly inject active project into `report --run-id <...>` when `--run-id` is present (allows viewing reports by run name/ID across projects), or `status --list` when `--list`/`--all` is passed cleanly.
  3. **`_handle_diff` & `_handle_run_or_rerun` (`shell.py`):**
     - In `_handle_diff`: parse `--project=` cleanly and don't treat option tokens (`--json`) as `run_a`.
     - In `_handle_run_or_rerun`: skip prompting `"Optional Run Name label"` when `--json`, `--help`, or `-h` is in `args`; validate retry input cleanly with `validate_run_name_available` in a loop or error cleanly.
     - Route bare `run`, `rerun`, `diff`, `add`, and `plan <name>`/`approve <plan_name>`/`report <run>`/`status <proj>` consistently (make `_looks_like_cli_command` recognize active project's saved plan/run names as CLI commands too, not NL chat!).
     - Preserve `[project_name]` prompt context cleanly in non-TTY fallback `_read_prompt`.
  4. **CLI `cancel` & `status` `--run-id` + `common.py` + `init --format`:**
     - Add optional `--run-id` (accepting run ID, prefix, or `run_name`) to `asta cancel` ([cancel.py](file:///D:/Alabhya/ASTA/asta/commands/cancel.py)) and `asta status` ([status.py](file:///D:/Alabhya/ASTA/asta/commands/status.py)), and include `run_name` in their text & JSON output.
     - Fix `_infer_command_name` in [common.py](file:///D:/Alabhya/ASTA/asta/commands/common.py#L303) for nested Click subcommands (`mcp serve` -> `"mcp.serve"` instead of `"mcp"`).
     - Fix `sta_init --format yaml|json` ([test.py](file:///D:/Alabhya/ASTA/asta/commands/test.py#L465-L505)) so generated YAML/JSON matches Schema v1 (`schema_version: 1`, `project`, `scope`, `execution`) instead of legacy `"version": "1.0"`.
  5. **Full MCP Parity ([mcp_server.py](file:///D:/Alabhya/ASTA/asta/mcp_server.py)):**
     - Add MCP service methods + `@mcp.tool()` wrappers for: `project_add`, `project_list`, `project_update`, `project_archive`, `project_delete`, `init`, `rerun`, `suggest`, `draft`.
     - Expose missing parameters cleanly on existing tools: `asta_inspect` (`crawl`, `max_pages`, `max_depth`), `asta_plan` (`sidecar`, `start_cmd`, `health_url`, `sidecar_port`, `service_sidecars`, `shard`, `import_spec`, `risk_approval` — catching `ProjectConfigurationError` cleanly instead of uncaught tracebacks), `asta_run` (`keep_artifacts_on_fail`, `ci_mode`), `asta_status` (`list_runs`, `run_id`).
- **Tests (`tests/test_interactive_ui.py`, `tests/test_m2c_mcp_server.py`, `tests/test_ux_projects_plans_runs.py`):** Test every new MCP tool, `status --run-id`, `init --format json` valid under `schema.py`, and shell option/bare-command routing.

### 2.3 Sync Documentation & Package Metadata
- **Files:** [pyproject.toml](file:///D:/Alabhya/ASTA/pyproject.toml), [requirements.txt](file:///D:/Alabhya/ASTA/requirements.txt), [docs/reference/README.md](file:///D:/Alabhya/ASTA/docs/reference/README.md), [docs/reference/CLI_USER_GUIDE.md](file:///D:/Alabhya/ASTA/docs/reference/CLI_USER_GUIDE.md), [docs/reference/ASTA_ALL_COMMANDS_REFERENCE.txt](file:///D:/Alabhya/ASTA/docs/reference/ASTA_ALL_COMMANDS_REFERENCE.txt)
- **Exact Fixes:**
  - Create minimal root `README.md` (or update `pyproject.toml` `readme = "docs/reference/README.md"`), sync `click>=8.1.7`, `tomli>=2.0.1; python_version < '3.11'`, and `[project.optional-dependencies].db` between `pyproject.toml` and `requirements.txt`, then run `uv lock` + `uv lock --check` (Note: verify `uv lock --check` works cleanly!).
  - Update `docs/reference/README.md` (`.venv\`, real pytest verified baseline & date, mention `asta/ai/provider.py`, align `apps/mcp/` status, add `v1.3.1`/`v1.3.2` changelog), `CLI_USER_GUIDE.md` (add `asta test --full-suite`/`--shard`, accurate `--ci-mode` behavior, accurate `draft` -> `--import-spec` workflow), and `ASTA_ALL_COMMANDS_REFERENCE.txt` (`max_workers` schema limit note, `asta test` exit code `3`, `asta rerun` requires pre-approved plan).

---

## Wave 3 — M2a / M2b Adapter, Sidecar, Security & Quality-Gate Completion

### 3.1 Quality Gates: Warn/Skip on Unmeasured Coverage/Mutation (Locked Decision #2)
- **Files:** [asta/evaluator.py](file:///D:/Alabhya/ASTA/asta/evaluator.py) (~lines 905–1113), [tests/test_m2b_coverage_and_gates.py](file:///D:/Alabhya/ASTA/tests/test_m2b_coverage_and_gates.py)
- **Exact Fix:**
  - In `_evaluate_coverage_gates()`:
    - When `line_threshold > 0` and `coverage is None`: record `{"gate": "coverage", "threshold": float(line_threshold), "actual": None, "status": "not measured", "passed": True, "skipped": True, "warning": "Coverage not measured; gate skipped"}` and do **NOT** set `passed = False` or `exit_code = 1`. Same for `branch_coverage_threshold` when `coverage is None or coverage.branch_rate is None`, and `mutation_threshold` (`status="not measured"`, `skipped=True`).
    - When actual measurement IS present and `< threshold`, keep `"status": "failed"`, `"passed": False`, `exit_code = 1`!
    - Also fix `fail_on_gate_breach = False` check in caller (`runner.py` / `configuration.py`) if needed so warnings render visibly in CLI & reports (`report_*.md` / `report.json`).
  - Remove or deprecate dead legacy `evaluate_quality_gates()` (`lines 1031–1113`, verify with grep whether any test imports/calls it first!).
  - Update [tests/test_m2b_coverage_and_gates.py](file:///D:/Alabhya/ASTA/tests/test_m2b_coverage_and_gates.py) assertions where unmeasured gates previously expected `exit_code == 1`.

### 3.2 Complete M2a Polyglot Adapters (`jest`, `junit`, `dotnet`, `go`, `playwright`) & `support_state` Honesty
- **Files:** [asta/adapters/jest_adapter.py](file:///D:/Alabhya/ASTA/asta/adapters/jest_adapter.py), [asta/adapters/junit_adapter.py](file:///D:/Alabhya/ASTA/asta/adapters/junit_adapter.py), [asta/adapters/dotnet_test_adapter.py](file:///D:/Alabhya/ASTA/asta/adapters/dotnet_test_adapter.py), [asta/adapters/go_test_adapter.py](file:///D:/Alabhya/ASTA/asta/adapters/go_test_adapter.py), [asta/adapters/playwright_adapter.py](file:///D:/Alabhya/ASTA/asta/adapters/playwright_adapter.py), [asta/adapters/manifest.py](file:///D:/Alabhya/ASTA/asta/adapters/manifest.py), [asta/worker/Dockerfile.java](file:///D:/Alabhya/ASTA/asta/worker/Dockerfile.java), [asta/capability.py](file:///D:/Alabhya/ASTA/asta/capability.py), [asta/planner_specs.py](file:///D:/Alabhya/ASTA/asta/planner_specs.py), [asta/worker/docker_sandbox.py](file:///D:/Alabhya/ASTA/asta/worker/docker_sandbox.py), [asta/worker/runner.py](file:///D:/Alabhya/ASTA/asta/worker/runner.py), [asta/worker/entrypoint.py](file:///D:/Alabhya/ASTA/asta/worker/entrypoint.py)
- **Exact Fixes:**
  1. **Jest (`jest_adapter.py:488–501`):** For `runner == "jest"`, do NOT write Jest `--json` to `/workspace/outputs/junit.xml`! Either pass `--reporters=default --reporters=jest-junit` (with `JEST_JUNIT_OUTPUT_FILE=/workspace/outputs/junit.xml` in `runner.py` env + install `jest-junit` or support Jest JSON parsing fallback in `JestAdapter.parse_output` cleanly when `--json` output is written to `/workspace/outputs/jest_results.json`!). Supporting `--outputFile=/workspace/outputs/jest_results.json` + parsing Jest `--json` in `JestAdapter.parse_output()` avoids requiring external `jest-junit` on target repos AND eliminates `JUnitValidationError` permanently!
  2. **JUnit / Java (`junit_adapter.py`, `Dockerfile.java`, `manifest.py`, `planner_specs.py`, `runner.py`):**
     - Add `gradle` to `ALLOWED_EXECUTABLES` (`manifest.py`) and install Gradle in `Dockerfile.java`. Redirect `GRADLE_USER_HOME` in `docker_sandbox.py` Phase 1 (`gradle dependencies`) to `/workspace/env_cache/gradle`.
     - Fix Maven Phase-2 command in `JUnitAdapter.build_command` + `planner_specs.py`: pass valid Maven Surefire args (`-Dmaven.test.redirectTestOutputToFile=true`, `-DreportsDirectory=/workspace/outputs/surefire-reports` or collect XMLs from `/workspace/outputs/surefire-reports/*.xml` cleanly, and redirect target output dir via `-Dproject.build.directory=/workspace/outputs/target` so `/workspace/source:ro` never hits `EROFS`!). Never pass `"."` as a Maven goal.
     - Register `junit_integration`, `dotnet_integration`, `go_integration` in `capability.py` (or narrow manifests to `*_unit` cleanly — check roadmap whether integration is desired). Also set accurate `support_state` on `AdapterManifest` (`"partial"` for any adapter still missing container build verification).
  3. **.NET (`dotnet_test_adapter.py`):**
     - Fix `build_command()` to redirect build outputs off read-only `/workspace/source` (`-p:BaseIntermediateOutputPath=/workspace/outputs/obj/`, `-p:OutputPath=/workspace/outputs/bin/`, or `--output /workspace/outputs/bin`) alongside `--logger=trx --results-directory=/workspace/outputs`.
     - Fix `parse_trx_xml()`: classify `"timeout"`, `"aborted"`, `"disconnected"` as failures/errors (`error_count` / `failed_count`, NOT `skipped_count`), and add unnamespaced `Message` / `StackTrace` XML fallback. Fix `detect()` parentheses bug `((csproj or sln) and (Tests_cs or Tests_fs))`.
  4. **Go (`go_test_adapter.py:149–152`):**
     - In `parse_go_test_json`: only count `"skip"` events when `if test:` is truthy AND increment `skipped_count += 1` without incrementing `tests_executed` (so all-skipped Go suites cleanly evaluate as `all_skipped` / `Skipped` or `Inconclusive`, never `Passed`!).
  5. **Playwright Repo Mode (`playwright_adapter.py:325–331, 475–511`):**
     - Deduplicate `allowed_flags`, add `--ignore=` to `allowed_flags`, and wire `accessibility` flag cleanly (e.g., pass `--grep` or env `ASTA_PLAYWRIGHT_A11Y=1` when repo accessibility runs, so `build_input`'s `accessibility` field isn't dead).
  6. **Worker Tool Versions (`entrypoint.py:16–36`):**
     - Collect optional versions cleanly when binaries exist on `PATH` (`node --version`, `go version`, `mvn --version`, `dotnet --version`, `semgrep --version`, `bandit --version`, `gitleaks version`, `pip-audit --version`, `osv-scanner --version`) into `worker_meta.json`.

### 3.3 Sidecar Ordering, Stale Config Drift, Monorepo Security & `asta test` Flag Parity
- **Files:** [asta/worker/runner.py](file:///D:/Alabhya/ASTA/asta/worker/runner.py), [asta/commands/common.py](file:///D:/Alabhya/ASTA/asta/commands/common.py), [asta/commands/test.py](file:///D:/Alabhya/ASTA/asta/commands/test.py), [asta/planner_specs.py](file:///D:/Alabhya/ASTA/asta/planner_specs.py), [asta/worker/preflight.py](file:///D:/Alabhya/ASTA/asta/worker/preflight.py), [asta/worker/docker_sandbox.py](file:///D:/Alabhya/ASTA/asta/worker/docker_sandbox.py), [asta/capability.py](file:///D:/Alabhya/ASTA/asta/capability.py)
- **Exact Fixes:**
  1. **Infra Sidecars BEFORE App Sidecar (`runner.py:449, 802–846`):**
     Start `SidecarManager` (`postgres`/`redis`/`mysql`/`kafka`) FIRST and obtain `service_connection_env` (`DATABASE_URL`, `REDIS_URL`, etc.) BEFORE starting `_start_sidecar()`, then pass `service_connection_env` into the app sidecar's `environment` on the shared sidecar network!
  2. **Non-Python Sidecar Health Probe (`runner.py:494`):**
     In `_wait_for_sidecar_health()`, probe using POSIX shell (`curl`/`wget`/Node/Python fallback) OR from a tiny sidecar-network helper container running `self.worker_image` (`curl`/`urllib` to `http://sidecar:<port><health_path>`) instead of requiring `python` inside the target app container image!
  3. **Playwright + `service_sidecars` Network (`runner.py:996–1020, 2078–2080`):**
     Attach the Playwright egress proxy container onto `shared_network_name` (when `service_sidecars` is active without blocking proxy startup) so Playwright can talk BOTH to internal sidecar services AND allowlisted `--target-url`!
  4. **Stale `asta.toml` & `asta test` Plan Reuse Guards (`common.py`, `test.py`):**
     - Store a canonical config digest (`sha256` of `load_project_configuration`) in plan provenance/project metadata and check it inside `prepare_run_scope()` (`common.py:216–226`) so edits to `[quality_gates]`, `[security]`, `[auth]`, `[api]` reliably trigger `"Project configuration changed since the plan was created"`.
     - In `sta_test` (`test.py`): reuse saved plan ONLY when `shard`, `sidecar_port`, `start_cmd`, `health_url`, `target_url`, `openapi_spec`, `import_spec`, and `asta.toml` config digest all match; and resolve `[api]` from `asta.toml` / CLI options even when `--sidecar` is False!
     - Align `network_policy` / `sidecar` bindings for `go_test_adapter` / `junit_adapter` / `dotnet_test_adapter` if `service_sidecars` is passed.
  5. **Security Scanner Subproject Paths & Memory Cap (`planner_specs.py`, `preflight.py`, `docker_sandbox.py`, `capability.py`):**
     - Discover `requirements.txt` and lockfiles in direct subprojects (e.g. `backend/requirements.txt`, `frontend/package-lock.json`, `calculator/go.sum`) safely confined within `/workspace/source/` (validating via `PurePosixPath` / no `..` in `preflight.py`!) instead of hardcoding root `/workspace/source/requirements.txt` only.
     - Align `capability.py:663` security `memory_mb` with `SECURITY_ADAPTER_MANIFEST` (`4096`).

---

## Wave 4 — M2c/M2d Requirement Oracles, Context, Draft/Import-Spec & Playwright Auth (Bridges to M3)

### 4.1 Fix `RequirementOracle` Parsing & Wire `oracles.json` + `ContextBundle` End-to-End
- **Files:** [asta/oracle_extractor.py](file:///D:/Alabhya/ASTA/asta/oracle_extractor.py), [asta/commands/inspect.py](file:///D:/Alabhya/ASTA/asta/commands/inspect.py), [asta/commands/suggest.py](file:///D:/Alabhya/ASTA/asta/commands/suggest.py), [asta/commands/draft.py](file:///D:/Alabhya/ASTA/asta/commands/draft.py), [asta/ai/gap_analysis.py](file:///D:/Alabhya/ASTA/asta/ai/gap_analysis.py), [asta/context_extractor.py](file:///D:/Alabhya/ASTA/asta/context_extractor.py), [asta/inspection.py](file:///D:/Alabhya/ASTA/asta/inspection.py)
- **Exact Fixes:**
  1. **`oracle_extractor.py`:**
     - Do NOT split `AC-*` lines into orphan top-level oracles when inside an active `FR-*` / `US-*` / `REQ-*` / `ASTA-*` block; append `AC-*` items directly to `current_ac`.
     - Check `if current_desc or current_ac:` BEFORE defaulting `desc = current_title` so empty Markdown headings don't emit empty/duplicate oracles.
     - Wire optional `LLMClient` (`asta/ai/provider.py`) into `inspect --spec --ai` / `draft` ONLY when `[ai].enabled = true` (explicit user opt-in, strictly off in evaluator/runner) and log warnings cleanly instead of silent `except Exception: pass`.
  2. **Persist `ContextBundle` & Pass `pages` (`inspect.py`, `inspection.py`, `context_extractor.py`):**
     - Add `save_project_context` / `load_project_context` under `.asta/projects/<id>/context/symbol_context.json` (`inspect --context` persists it when `registered is not None`, and passes `load_page_contexts(...)` into `extract_project_context(..., pages=pages)`).
     - Extend `context_extractor.py` `SUPPORTED_EXTENSIONS` + test filename patterns cleanly to cover Java (`*Test.java`/`*Tests.java`), C# (`*Test.cs`/`*Tests.cs`), and `.ts`/`.py`/`.go`.
  3. **Wire `oracles.json` into `suggest`, `draft`, `plan`, & Reports (`suggest.py`, `gap_analysis.py`):**
     - `sta_suggest`: call `load_project_oracles(workspace_path, project.id)` and `load_project_context(...)` and pass both to `analyze_test_gaps(...)`.
     - `analyze_test_gaps()`: stop generating Python `pytest.skip` stubs for non-Python or black-box projects! Emit language-appropriate gap recommendations/draft templates matching the detected stack or `black_box` web targets, check existing test names/files before flagging uncovered gaps, and skip local-repo CI/config heuristics when `intake_mode == "black_box"`.
     - Fix `_suggest_crawl_playwright_draft()`: emit per-page form/control selectors into THAT page's own `test(...)` block (not dumping all pages' controls into page `idx == 1` only!).

### 4.2 Fix `draft` -> `plan` / `--import-spec` & `black_box_web_worker` Fidelity
- **Files:** [asta/planner_specs.py](file:///D:/Alabhya/ASTA/asta/planner_specs.py), [asta/worker/black_box_web_worker.py](file:///D:/Alabhya/ASTA/asta/worker/black_box_web_worker.py), [asta/adapters/playwright_crawler.py](file:///D:/Alabhya/ASTA/asta/adapters/playwright_crawler.py), [asta/worker/env_prep.py](file:///D:/Alabhya/ASTA/asta/worker/env_prep.py)
- **Exact Fixes:**
  1. **`planner_specs.py` (`use_black_box_web`, line 629–701):**
     - When user explicitly provides `--import-spec` (`bb_exec.get("workspace_specs")`), do NOT silently drop it just because `has_repo_pw` is True! Run or include imported workspace specs reliably.
     - Support `--shard` in `black_box_web` mode (forwarding `shard` cleanly to `black_box_web_worker` when executing imported Playwright specs).
     - Set `expectation_source` honestly using valid `ExpectationSource` values ([evaluator.py](file:///D:/Alabhya/ASTA/asta/evaluator.py#L49-L69)): `"user_criteria"` when `workspace_specs` / `RequirementOracle`s exist, or `"defined_universal_check"` when running built-in deterministic DOM/HTTP/console/WCAG route audits without user specs.
  2. **`black_box_web_worker.py`:**
     - Add `'--disable-dev-shm-usage'` to `makeFallbackSpecUrlConfig` `launchOptions` (`line 70`, matching line 174!).
     - Parse `/workspace/outputs/specs_junit.xml` after running imported specs and merge each individual `<testcase>` (full name, duration, full failure message/stack) directly into `/workspace/outputs/junit.xml` instead of collapsing all specs into 1 synthetic `<testcase>` with a 500-char truncated message!
     - Run `axe-core` audit cleanly when `accessibility=True` even alongside imported specs if `cfg.urls` is configured.
  3. **`playwright_crawler.py`:**
     - In `load_page_contexts()`: construct `CrawledPageContext` directly from stored JSON (`model_validate`) so persisted `captured_at` timestamps are NEVER overwritten!
     - Align `_NODE_CRAWLER_SCRIPT` ARIA label checks with `runDeterministicWcagAudit` (honor `aria-labelledby`, `<label for>`, `<label>` ancestor, `select`, `textarea`, exclude `button`/`submit`/`reset`).
     - Ensure `crawl_black_box_target` cleanup calls `kill()` before `remove(force=True)` and logs warnings if cleanup fails instead of silent swallow.

### 4.3 Fix Playwright `auth_session` Non-Storage-State Modes & `--black-box` Auth Config
- **Files:** [asta/worker/preflight.py](file:///D:/Alabhya/ASTA/asta/worker/preflight.py#L246-L251), [asta/worker/runner.py](file:///D:/Alabhya/ASTA/asta/worker/runner.py), [asta/worker/black_box_web_worker.py](file:///D:/Alabhya/ASTA/asta/worker/black_box_web_worker.py), [asta/commands/project_add.py](file:///D:/Alabhya/ASTA/asta/commands/project_add.py)
- **Exact Fix:**
  - Either enforce cleanly in `preflight.py` that `playwright_adapter` supports `storage_state` + `header_token` / `token_exchange` ONLY when `black_box_web_worker` actually injects `extraHTTPHeaders` (staged ephemerally in container scratch like `storageState.json`, never in command args or env values, unlinked before artifact collection!), OR fail closed in preflight for unsupported `auth_session.mode` on `playwright_adapter`! (Recommended: pass resolved ephemeral auth headers via scratch file `/workspace/outputs/.asta_auth_headers.json` mode `0o600` to Playwright browser context `extraHTTPHeaders` for `header_token`/`token_exchange` + unlink cleanly before cleanup!)
  - Add optional `--storage-state-ref` (or `[auth]` helper flags) cleanly to `project add --black-box` / `project update` so black-box auth doesn't require hand-editing hidden `.asta/projects/<id>/black_box/asta.toml`.

---

## Master Verification Checklist (Run After Each Wave & After Final Wave)

1. **Zero edits in `polycalc/`:** Confirm `git diff polycalc/` is empty.
2. **Lint & Lockfile:**
   - `uv run --no-sync ruff check asta/ tests/` -> `All checks passed!`
   - `uv lock --check` (required if `pyproject.toml` touched in Wave 2.3) -> exits `0`.
   - `uv run --no-sync mypy asta/` (check type annotations on modified/added functions).
3. **Full Test Suite:**
   - `.\.venv\Scripts\python.exe -m pytest -q -o addopts= -p no:cacheprovider --basetemp $env:TEMP\asta-verify-<guid>` -> `0` failures; inspect any skips explicitly (`test_gate_c_docker.py`, `test_m2a_docker_e2e.py`, `test_m2b_docker_e2e.py`, `test_execution_e2e.py`, Windows POSIX skips).
4. **Live Docker E2E (when Docker Desktop is running + images built):**
   - Build any modified worker image (e.g., `docker build -t asta-worker-java:1.1 -f asta/worker/Dockerfile.java .` after Wave 3.2).
   - `.\.venv\Scripts\python.exe -m pytest tests/test_m2a_docker_e2e.py tests/test_m2b_docker_e2e.py tests/test_gate_c_docker.py -vv -o addopts= -p no:cacheprovider --basetemp $env:TEMP\asta-docker-<guid>` -> verify real execution against `polycalc/` (`pytest_unit` + `jest_unit` + `go_unit` all pass cleanly).
5. **Interactive Black-Box Vite HMR Smoke Check (manual):**
   - Start `polycalc/frontend` with `npm run dev -- --host 127.0.0.1` and verify `asta run` on `http://127.0.0.1:3000` cleanly proxies Vite `ws://` HMR without console errors.