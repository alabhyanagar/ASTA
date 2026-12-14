# Executed Plan — Pre-M2c Cleanup & Milestone M2c (`v1.3.0`)

**Status:** Executed & Verified on 2026-12-14.

## Summary of Implemented Scope

### Stage 0: M2b Fix Commit & Pre-M2c Structural Refactor
- Committed and pushed verified `M2b` review fixes (`d2d0ff8`) and restored `polycalc/pyproject.toml` / cleaned temporary drift.
- Decomposed [runner.py](file:///D:/Alabhya/ASTA/asta/worker/runner.py) into focused helper modules:
  - [preflight.py](file:///D:/Alabhya/ASTA/asta/worker/preflight.py)
  - [auth_session.py](file:///D:/Alabhya/ASTA/asta/worker/auth_session.py)
  - [env_prep.py](file:///D:/Alabhya/ASTA/asta/worker/env_prep.py)
  - [result_parser.py](file:///D:/Alabhya/ASTA/asta/worker/result_parser.py)
- Decomposed [planner.py](file:///D:/Alabhya/ASTA/asta/planner.py) into:
  - [planner_selectors.py](file:///D:/Alabhya/ASTA/asta/planner_selectors.py)
  - [planner_specs.py](file:///D:/Alabhya/ASTA/asta/planner_specs.py)

### Stage 1–6: Milestone `M2c` (`v1.3.0`)
- **`ASTA-220` (`SymbolContextExtractor`):** Added [context_extractor.py](file:///D:/Alabhya/ASTA/asta/context_extractor.py) + `extract_project_context()` in [inspection.py](file:///D:/Alabhya/ASTA/asta/inspection.py) + `--context` on `asta inspect`.
- **`ASTA-221` (Tiered `LLMClient` Gateway):** Added `[ai]` schema to [schema.py](file:///D:/Alabhya/ASTA/asta/schema.py) and implemented [provider.py](file:///D:/Alabhya/ASTA/asta/ai/provider.py) (Ollama-first, disabled by default, remote opt-in + payload preview, secret redaction, `<untrusted_context>` fencing, schema validation + bounded retries, `AuditFacade` tracking).
- **`ASTA-225` (Requirement Oracles):** Added [oracle_extractor.py](file:///D:/Alabhya/ASTA/asta/oracle_extractor.py) (`RequirementOracle` with `ExpectationSource.USER_CRITERIA`) + `--spec` on `asta inspect` & `asta draft` + gap stubs in [gap_analysis.py](file:///D:/Alabhya/ASTA/asta/ai/gap_analysis.py).
- **`ASTA-222` (NL Scope Normalization):** Expanded deterministic rules in [taxonomy.py](file:///D:/Alabhya/ASTA/asta/taxonomy.py), added `propose_scope_from_nl` in [scope.py](file:///D:/Alabhya/ASTA/asta/scope.py), and wired `--nl` + `--confirm-scope` confirmation gate into [plan.py](file:///D:/Alabhya/ASTA/asta/commands/plan.py).
- **`ASTA-224` (URL-Only Black-Box Intake + Sandboxed DOM Crawler):** Expanded [models.py](file:///D:/Alabhya/ASTA/asta/models.py) & [project_add.py](file:///D:/Alabhya/ASTA/asta/commands/project_add.py) for non-executing `--black-box` URL registration, added [playwright_crawler.py](file:///D:/Alabhya/ASTA/asta/adapters/playwright_crawler.py), and wired `--crawl`, `--max-pages`, `--max-depth` onto [inspect.py](file:///D:/Alabhya/ASTA/asta/commands/inspect.py).
- **`ASTA-223` (Phase 2 MCP Server):** Added `mcp>=1.2.0` (`mcp==2.3.0` locked), [mcp_server.py](file:///D:/Alabhya/ASTA/asta/mcp_server.py), [mcp.py](file:///D:/Alabhya/ASTA/asta/commands/mcp.py), [apps/mcp/server.py](file:///D:/Alabhya/ASTA/apps/mcp/server.py), and `asta mcp serve`.

## Verification Observed
- `ruff check --no-cache asta/ apps/mcp/ tests/`: `All checks passed!`
- `uv lock --check`: `Resolved 78 packages in 3ms`
- `pytest` (`test_m2c_*.py`): `18 passed in 5.65s`
- Full suite: `474 passed, 5 skipped`, `1 failed` (`tests/test_m2a_docker_e2e.py::test_polycalc_multi_language_docker_e2e_and_warm_cache` returned `exit_code=2` due to pre-existing `polycalc` `jest_unit:Error` / `go_unit:Inconclusive` run outcome surfaced after `d2d0ff8` removed `sta_test`'s hardcoded `EXIT_SUCCESS`).
