# Last Executed Plan — ASTA M2a–M2c Complete Remediation & Hardening (`v1.3.2`)

**Status:** Executed & Verified  
**Archived Copy:** [m2a-m2c-remediation-plan.md](file:///D:/Alabhya/ASTA/docs/plans/executed-plans/m2a-m2c-remediation-plan.md)  
**Baseline Version:** `v1.3.2`  
**Date:** 2026-12-17

Completed Waves 1–4 across core CLI/MCP/reporting/diff/runner integrity fixes, origin-scoped `ws://`/`wss://` WebSocket egress proxying, interactive shell parity and packaging/docs sync, M2a–M2b polyglot adapter & security/sidecar/quality-gate fixes (including `DockerSandbox.prepare_env()` network cleanup and Node 22 / elevated process limits), and M2c/M2d `RequirementOracle` parsing, Java/C# `SymbolContextExtractor` + `symbol_context.json`, multi-language `gap_analysis`, `--import-spec` + `--shard` + JUnit merging in `black_box_web_worker`, crawler `captured_at`/ARIA parity, ephemeral Playwright `header_token`/`token_exchange`, and `--storage-state-ref` CLI/MCP support. Verified with `495 passed, 22 skipped` (sandboxed full suite), `17 passed, 0 skipped` (all 5 live Docker E2E suites), `0` leaked Docker networks, `ruff check`, `uv lock --check`, and manual Vite HMR black-box smoke check.
