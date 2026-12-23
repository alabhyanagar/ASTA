# Last Executed Plan — ASTA M4c PR Comments & Issue-Tracker Sync (`v2.2.0`)

**Status:** Executed & Verified (Host non-Docker regression + offline `httpx.MockTransport` contract tests)  
**Archived Copy:** [m4c-v2.2.0-plan.md](m4c-v2.2.0-plan.md)  
**Baseline Version:** `v2.2.0`  

Implemented M4c (`ASTA-405`, `ASTA-406`) across Waves 1–4:
- **Wave 1 (`asta/credentials.py`, `asta/schema.py`, `asta/audit.py`, `asta/integrations/{redaction,policy,ledger}.py`):** Added `CredentialPurpose.INTEGRATION_TOKEN`, optional `[integrations]` schema allowlist config, `AuditEventType.INTEGRATION_PUBLISHED`, bearer/basic-first + `SecretRedactor` outbound redaction, repo-relative path sanitization, HTTPS-only URL policy (`follow_redirects=False`, link-local blocked), `resolve_integration_token(...)`, and WAL SQLite `published_records` ledger.
- **Wave 2 (`asta/integrations/git_pr.py`):** GitHub & GitLab deduplicated PR summary comments (`<!-- asta-pr-summary:... -->`), inline repo-relative file/line annotations with graceful diff fallback, and deterministic verdict commit status gates.
- **Wave 3 (`asta/integrations/issues.py`):** Jira, GitHub Issues, and Linear deduplicated bug-ticket sync from `ASTA-306` `BugCard`s with `bug_fingerprint`, `FR-REP-006` deterministic-vs-AI labeling, ledger-first + remote fallback lookup, and `skipped_closed` default unless `--reopen`.
- **Wave 4 (`asta/commands/publish.py`, `asta/commands/run.py`, `asta/cli.py`, tests, docs):** Added `asta publish pr|issues` (explicit `--publish` / `--dry-run`), redacted `_generate_pr_summary` + opt-in `--ci-mode --publish` flags, 4 offline test suites, and bumped `v2.2.0` across packaging & docs.
- **Verification (Post M4a–M4c Audit Fixes):** Full non-Docker suite `602 passed, 11 skipped, 2 warnings in 134.29s (0:02:14)`, live Docker E2E (all 7 suites) `21 passed in 674.01s (0:11:14)` (`0` leftover `asta-` networks), `apps/web` `tsc --noEmit && vite build` passed (`727ms`) + Vitest `4 passed (4)`, `ruff` `All checks passed!`, `uv lock --check --offline` `Resolved 81 packages in 1ms`, `polycalc/` untouched. (`test_m4b_web_e2e.py` remains skipped — `playwright` Python package absent in `.venv`.)
