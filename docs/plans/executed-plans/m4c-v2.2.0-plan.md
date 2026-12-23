# Executed Plan — ASTA M4c PR Comments & Issue-Tracker Sync (`v2.2.0`)

**Status:** Executed, Audited (M4a–M4c), & Verified (Host non-Docker regression + offline MockTransport contract tests + React build/tests + live Docker E2E; live external provider API calls not run, `test_m4b_web_e2e.py` skipped due to absent `playwright` Python package in `.venv`)  
**Spec:** `ASTA-405`, `ASTA-406`  
**Version:** `v2.1.0` → `v2.2.0`

## Waves Delivered
1. **Wave 1 — Policy, Redaction, Credential Purpose, Schema & Ledger:**
   - Added `CredentialPurpose.INTEGRATION_TOKEN` in `asta/credentials.py`.
   - Added optional `[integrations]` section in `asta/schema.py` (`allowed_repos`, `allowed_issue_projects`, `github_api_base`, `gitlab_api_base`, `jira_base_url`, `linear_api_base`, `credential_ref`, zero secret fields).
   - Added `AuditEventType.INTEGRATION_PUBLISHED` in `asta/audit.py`.
   - Created `asta/integrations/{__init__,redaction,policy,ledger}.py`: bearer/basic-first + `SecretRedactor` outbound redaction, repo-relative path traversal sanitizer, allowlist & HTTPS-only URL policy (blocking link-local metadata), `httpx.Client(follow_redirects=False)`, bounded `429`/`5xx` retries, `resolve_integration_token(...)`, and WAL SQLite `published_records` ledger.
2. **Wave 2 — GitHub & GitLab PR Publishing (`ASTA-405`):**
   - Created `asta/integrations/git_pr.py`: deterministic `<!-- asta-pr-summary:... -->` deduplication (ledger + remote marker scan → `PATCH`/`PUT`), repo-relative inline file/line annotations with graceful diff fallback, and deterministic verdict commit status gates (`GitHubPrPublisher`, `GitLabPrPublisher`, `publish_pr_feedback`).
3. **Wave 3 — Jira, GitHub Issues & Linear Sync (`ASTA-406`):**
   - Created `asta/integrations/issues.py`: deterministic `bug_fingerprint` deduplication, redacted Markdown/ADF bodies distinguishing deterministic evidence vs non-authoritative `ai_explanation`, ledger-first + remote label/JQL/GraphQL lookup, and `skipped_closed` default unless `--reopen` is passed (`sync_bug_cards`).
4. **Wave 4 — CLI, `run --ci-mode`, Tests & `v2.2.0` Docs Sync:**
   - Created `asta/commands/publish.py` (`asta publish pr` & `asta publish issues`) registered in `asta/cli.py` and `asta/commands/__init__.py`.
   - Hardened `asta/commands/run.py` `_generate_pr_summary` with `redact_pr_summary` / `redact_outbound_text` and added opt-in `--publish*` flags active only with `--ci-mode --publish`.
   - Added `tests/test_integrations_policy_and_redaction.py`, `tests/test_integrations_git_pr.py`, `tests/test_integrations_issues.py`, and `tests/test_publish_cli.py`.
   - Bumped `v2.2.0` across `pyproject.toml`, `asta/__init__.py`, `apps/web/package.json`, `uv.lock`, `tests/test_ux_projects_plans_runs.py`, `README.md`, `CLI_USER_GUIDE.md`, and `ASTA_ALL_COMMANDS_REFERENCE.txt`.

## Observed Verification Output
- Full non-Docker regression suite (7 Docker E2E files excluded): `602 passed, 11 skipped, 2 warnings in 134.29s (0:02:14)`.
- Live Docker E2E (all 7 suites: `test_gate_c_docker.py`, `test_m2a_docker_e2e.py`, `test_m2b_docker_e2e.py`, `test_m3a_docker_e2e.py`, `test_m4a_docker_e2e.py`, `test_execution_e2e.py`, `test_m1_bug_garden_e2e.py`): `21 passed in 674.01s (0:11:14)`, `0` leftover `asta-` networks.
- `apps/web` build (`tsc --noEmit && vite build`): passed (`727ms`, `dist/assets/index-C80FP6zG.js 214.05 kB`); Vitest: `4 passed (4)` test files, `4 passed (4)` tests (`2.79s`).
- Ruff lint (`uv run --no-sync ruff check asta/ tests/ apps/api/app.py`): `All checks passed!`.
- Lockfile (`uv lock --offline` & `uv lock --check --offline`): `Updated asta v2.1.0 -> v2.2.0`, `Resolved 81 packages in 1ms`.
- `polycalc/` untouched.
- Unverified / skipped: external GitHub/GitLab/Jira/Linear calls are tested offline via `httpx.MockTransport`; `tests/test_m4b_web_e2e.py` skipped (`playwright` absent in `.venv`); Windows symlink/sandbox platform skips included in the 11 non-Docker skips.
