# Executed Plan — Black-Box Web/API Execution, Loopback Host Reachability & Manual Spec Import (`v1.3.2`)

**Status:** Executed & Verified  
**Release / Baseline:** `v1.3.2` (Black-Box Execution & Web-Page Testing Upgrade)  
**Date:** 2026-12-15

## Approved Decisions (Option A)
1. **Host-Gateway Reachability Inside Docker:** Explicitly authorized `localhost` / `127.0.0.1` / `[::1]` targets enable `extra_hosts={"host.docker.internal": "host-gateway"}` and loopback-to-host-gateway translation (`translate_loopback_to_host_gateway=True`) inside containers/proxy while leaving `EgressPolicyValidator` host defaults unchanged and keeping cloud metadata IPs (`169.254.169.254`) permanently blocked.
2. **Remote & `auto` OpenAPI Resolution:** `--openapi-spec` supports local relative OpenAPI `3.0.x`/`3.1.x` files (`<= 2 MiB`), remote same-origin `http(s)://...` URLs, and `auto` probing `/openapi.json`, `/openapi.yaml`, `/swagger.json`, `/v3/api-docs`, persisting SHA-256 cached JSON snapshots under `.asta/projects/<id>/runs/openapi_cached_<sha12>.json` and verifying before mounting `/workspace/outputs/openapi_cached.json`.
3. **Black-Box Web UI & Accessibility Worker:** `--black-box` projects and imported workspace `.spec.ts`/`.spec.js`/`.spec.mjs` specs bind `execution_mode = "black_box_web"` in `asta-worker-playwright:1.1`, running [black_box_web_worker.py](file:///D:/Alabhya/ASTA/asta/worker/black_box_web_worker.py) across crawled routes + imported Playwright specs + deterministic DOM/ARIA/`axe-core` checks into canonical JUnit XML + `pw_artifacts/axe_results.json`.
4. **Crawl-to-Draft & Manual Spec Import (`--import-spec`):** `asta inspect <url> --crawl` outputs (`context/page_contexts.json`) feed `asta suggest` and `asta draft` to generate `tests/e2e/crawled_web.spec.ts`, while `asta draft|plan --import-spec` imports manual `playwright codegen` specs into `.asta/projects/<id>/specs/` with SHA-256 approval binding.

## Implemented Components
- **Host-Gateway, Egress & Crawler Support:** [sandbox.py](file:///D:/Alabhya/ASTA/asta/worker/sandbox.py), [docker_sandbox.py](file:///D:/Alabhya/ASTA/asta/worker/docker_sandbox.py), [egress.py](file:///D:/Alabhya/ASTA/asta/worker/egress.py), [playwright_crawler.py](file:///D:/Alabhya/ASTA/asta/adapters/playwright_crawler.py).
- **Remote/Auto OpenAPI & API Staging:** [plan.py](file:///D:/Alabhya/ASTA/asta/commands/plan.py), [mcp_server.py](file:///D:/Alabhya/ASTA/asta/mcp_server.py), [api_worker.py](file:///D:/Alabhya/ASTA/asta/worker/api_worker.py), [planner_specs.py](file:///D:/Alabhya/ASTA/asta/planner_specs.py).
- **Black-Box Web Worker, Capability, Preflight & Runner:** [black_box_web_worker.py](file:///D:/Alabhya/ASTA/asta/worker/black_box_web_worker.py), [capability.py](file:///D:/Alabhya/ASTA/asta/capability.py), [preflight.py](file:///D:/Alabhya/ASTA/asta/worker/preflight.py), [env_prep.py](file:///D:/Alabhya/ASTA/asta/worker/env_prep.py), [runner.py](file:///D:/Alabhya/ASTA/asta/worker/runner.py), [Dockerfile.playwright](file:///D:/Alabhya/ASTA/asta/worker/Dockerfile.playwright).
- **Suggest / Draft / Interactive Shell & Version Metadata:** [gap_analysis.py](file:///D:/Alabhya/ASTA/asta/ai/gap_analysis.py), [suggest.py](file:///D:/Alabhya/ASTA/asta/commands/suggest.py), [draft.py](file:///D:/Alabhya/ASTA/asta/commands/draft.py), [shell.py](file:///D:/Alabhya/ASTA/asta/ui/shell.py), [pyproject.toml](file:///D:/Alabhya/ASTA/pyproject.toml), [__init__.py](file:///D:/Alabhya/ASTA/asta/__init__.py), [uv.lock](file:///D:/Alabhya/ASTA/uv.lock).
- **Docs & Tests:** [CLI_USER_GUIDE.md](file:///D:/Alabhya/ASTA/docs/reference/CLI_USER_GUIDE.md), [ASTA_ALL_COMMANDS_REFERENCE.txt](file:///D:/Alabhya/ASTA/docs/reference/ASTA_ALL_COMMANDS_REFERENCE.txt), [test_black_box_execution.py](file:///D:/Alabhya/ASTA/tests/test_black_box_execution.py), [test_ux_projects_plans_runs.py](file:///D:/Alabhya/ASTA/tests/test_ux_projects_plans_runs.py), [test_interactive_ui.py](file:///D:/Alabhya/ASTA/tests/test_interactive_ui.py).

## Verification
- `uv lock --check`: `Resolved 80 packages in 3ms`
- `uv run --no-sync ruff check --no-cache asta/ apps/mcp/ tests/`: `All checks passed!`
- `node --check` on `_NODE_BLACKBOX_AUDIT_SCRIPT`: `NODE_CHECK_OK`
- `tests/test_m2c_oracle_extractor.py`: `3 passed in 4.03s`
- Full pytest suite (`.\.venv\Scripts\python.exe -m pytest -q -o addopts= -p no:cacheprovider --basetemp ...`): `475 passed, 22 skipped, 1 warning in 252.31s` (Docker-gated and Windows/POSIX environment tests skipped cleanly without daemon execution).
