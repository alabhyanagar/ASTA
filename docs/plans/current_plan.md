# Current Plan — ASTA (`v2.2.0`, M5a Next)

**Baseline:** M1–M3d + M4a (`v2.0.0`) + M4b (`v2.1.0`, commit `3af98eb`) + M4c (`v2.2.0`, `ASTA-405` & `ASTA-406`) + M4a–M4c audit stabilization implemented and verified (host + live Docker E2E). (Note: M4 ends at M4c in `ASTA_M2_M6_IMPLEMENTATION_BACKLOG.md`; there is no M4d.)  
**Last Executed Plan:** [executed-plans/last-implemented-plan.md](executed-plans/last-implemented-plan.md) ([m4c-v2.2.0-plan.md](executed-plans/m4c-v2.2.0-plan.md)).  
**Verification (`v2.2.0` M4c + M4a–M4c Audit Fixes):** Full non-Docker regression suite `602 passed, 11 skipped, 2 warnings in 134.29s (0:02:14)`; live Docker E2E (all 7 suites) `21 passed in 674.01s (0:11:14)`, `0` leftover `asta-` networks; `apps/web` `tsc --noEmit && vite build` passed (`727ms`, `dist/assets/index-C80FP6zG.js 214.05 kB`) and Vitest `4 passed (4)` test files / `4 passed (4)` tests; `ruff check asta/ tests/ apps/api/app.py` `All checks passed!`; `uv lock --check --offline` `Resolved 81 packages in 1ms`; `polycalc/` untouched. (`tests/test_m4b_web_e2e.py` remains skipped/unverified — `playwright` Python package absent in `.venv`.)

## Completed in M4c (`v2.2.0`)

- `asta/integrations/{redaction,policy,ledger}.py`: bearer-first + `SecretRedactor` outbound redaction, repo-relative path sanitizer, HTTPS-only URL policy (`follow_redirects=False`, link-local blocked), `CredentialResolver` integration helper, and WAL SQLite `published_records` ledger.
- `asta/integrations/git_pr.py`: GitHub & GitLab deduplicated PR summary comments, inline annotations, and deterministic verdict commit status gates (`ASTA-405`).
- `asta/integrations/issues.py`: GitHub Issues, Jira, and Linear deduplicated bug-ticket sync from `ASTA-306` `BugCard`s with `skipped_closed` default unless `--reopen` (`ASTA-406`).
- `asta/commands/publish.py` (`asta publish pr|issues`), redacted `asta/commands/run.py` `_generate_pr_summary` + opt-in `--ci-mode --publish` flags, optional `[integrations]` schema section, and `v2.2.0` docs/version bump.

## Next Milestone — M5a (`v2.3.0`): Visual Regression & Cross-Browser Matrix

- **`ASTA-501` (P1):** Responsive layout & overflow assertions (`asta/adapters/playwright_adapter.py`, `asta/ai/explorer.py`).
- **`ASTA-502` (P1):** Visual baseline diffing & cross-browser matrix (`asta/adapters/playwright_adapter.py`, `asta/persistence.py`, `asta/reporting.py`).
- Deferred refactor-only PR (non-blocking): split oversized modules (`runner.py`, `reporting.py`, `mcp_server.py`, `evaluator.py`, `explorer.py`) and lazy-load commands in `asta/commands/__init__.py`.
