# Current Plan — ASTA (`v1.8.0` Remediation Waves 1–4)

**Baseline:** Commit `e7ad951` (`m1d-3-migration`, `v1.8.0`) — `540 passed, 28 skipped` host, `36 passed, 1 skipped` live Docker E2E + `18 passed` `test_sandbox.py`.  
**Status:** Waves 1–3 committed (`151fdfa`, `05341d7`, `79164f3`); Wave 4 implemented & host-verified (`555 passed, 28 skipped, 2 warnings`; `ruff` clean; `uv lock --check --offline` passed).  
**Source Plan:** Mirrored from approved `remediation_plan_waves_1_4.md` (with finalized defaults below).  
**Last Feature Milestone:** [executed-plans/m3d-v1.8.0-plan.md](executed-plans/m3d-v1.8.0-plan.md) (`M1 + M2a–M2d + M3a–M3d`).  
**Invariants:** Deterministic AI-free verdicts, `DockerSandbox`-only target execution, `:ro` source/draft mounts, zero edits to `polycalc/`, `apps/api/`, or `apps/web/`.

## Finalized Decisions

1. **`asta ai setup` remote consent (Wave 2.5):**
   - Loopback `ollama`: `allow_remote = false`, `require_preview_confirmation = true`.
   - Remote providers (`openai`, `anthropic`, `gemini`, non-loopback `ollama`): require explicit `--allow-remote` (or interactive prompt) to set `allow_remote = true`; default `require_preview_confirmation = true` unless `--no-preview-confirm` is explicitly passed.
2. **`fixer.py` `repo_copy` cleanup (Wave 1.2):** Delete `.asta/fixes/<fix_id>/repo_copy` automatically on terminal failure (`PATCH_REJECTED`, `NO_CHANGES`, `DOCKER_UNAVAILABLE`, `REGRESSION_FAILED`); retain only on `VERIFIED_READY`.
3. **`draft.py` `ai_sub_dir` drift (Wave 3.4):** Set `ai_sub_dir=bool((effective_ai or focus is not None or model_override is not None) and output_dir is None)` so `--focus`/`--model` with AI disabled also writes into `.asta/drafts/<plan_hash>/`.

## Wave Plan

- **Wave 1 — Critical Execution, Mutation & Prompt-Injection Blockers**
  - 1.1 `runner.py`: `execute_source_fix_regression` prepares env on `primary_path` (not `iso_path`), rejects `iso_path.is_relative_to(primary_path)`, and enforces strict deterministic `PytestExecutionOutput` pass gate (`raw_outcome == "passed"`, `junit_valid`, `tests_executed > 0`, `failed_count == 0`, `error_count == 0`, dict `"outcome"` check).
  - 1.2 `fixer.py`, `fix.py`, `mcp_server.py`: expand protected blocklist + source-extension/ADS allowlist, reuse `runner.compute_source_tree_hash`, symlink-safe copy (ignoring secrets & external symlinks), guard `bug_card.file_path`, confine `export_fix_patch` (`allowed_roots`, no symlinks/protected paths), patch bounds (`<=10` files, `<=200_000` bytes), redact diagnosis/exceptions & reject newly introduced secrets, fix `_is_test_file_path`, catch `ManifestValidationError`, `actor_id`/`actor_source` plumbing, `ensure_project_mutable`, delete `repo_copy` on terminal failure.
  - 1.3 `explore.py`, `credentials.py`, `explorer.py`: origin allowlist + fail-closed `storage_state_ref` binding, explicit `--allow-loopback` (default `False`), sidecar-origin-scoped `allow_private_targets`, MCP `start_cmd` guard, `ensure_project_mutable`, sanitize `focus` comment, neutralize `//`/`/\` `priority_paths`, canary propagation + stderr redaction, `stepFindings` & PNG/trace caps (`5 MiB` PNG, `25 MiB` trace, max `30` shots, `50 MiB` total), preserve `https://` scheme.
  - 1.4 `provider.py`, `prompts.py`, `gap_analysis.py`, `data_factory.py`: neutralize `<untrusted_context>` / `</untrusted_context>` tags, move `focus` / raw context bundle / `field_summary` strictly into `untrusted_context`.

- **Wave 2 — Reporting, Triage, Redaction, XSS & AI Consent**
  - 2.1 `reporting.py`: redact before `build_triage_report`, deterministic-only `ai_triage` explanation merge with verified citation check + `integrity_issues` on invalid payload, ingest nested check `findings`, fix `escapeHtml` DOM XSS (`"`, `'`, `\u2028`, `\u2029`), single-pass multi-format build.
  - 2.2 `ai/triage.py`: fail-closed `_index_verified_evidence`, escape Bug Card Markdown, tighten `explain_triage_with_ai` citation IDs & worst-status cluster merging, tighten `503` sidecar match.
  - 2.3 `audit.py`, `runner.py`: add `AKIA`/`AIza`/PEM regexes, delegate `SecretRedactor.redact()` string leaves to `redact_text()`, clear transient run canaries in `_finalize_execution_summary` `finally:`.
  - 2.4 `status.py`: build canonical report via `ReportComposer.build_report` before `build_triage_report`.
  - 2.5 `commands/ai.py`: `--allow-remote`, `--no-preview-confirm`, loopback `ollama` safe default, drop stale `task_routing`, `ai status` project-name & config error handling.

- **Wave 3 — MCP Guards, Healer, Generator, Planner, Sandbox & Shell**
  - 3.1 `mcp_server.py`: `asta_test` hash confirmation gate, `asta_project_add` default `confirm_ownership=False`, `asta_project_delete` `confirm_delete=False`, path confinement, `asta_project_update`/`archive`/`diff`/`plan`/`inspect`/`approve`/`run`/`rerun`/`status`/`cancel` parity.
  - 3.2 `runner.py`: fix `rerun_project` forwarding (`explicit_check_keys`, `prior_run_id`, `flake_check`, kwargs).
  - 3.3 `evaluator.py`, `healer.py`: tighten `validate_heal_patch_ast` (skip/xfail, `or True`, self-compare, `try/except`, SUT mocks across helpers/fixtures/aliases/`sys.modules`/`setattr`, fail-closed baseline `SyntaxError`), prevent unconverged in-place `raw_draft` overwrite, confine `_write_bundle_copy` `rmtree`.
  - 3.4 `docker_sandbox.py`, `draft_manifest.py`, `preflight.py`, `generator.py`, `planner.py`, `recommendation.py`, `draft.py`: `/workspace/drafts/<subpath>` `read_only`, fail-closed empty `bundle_sha256`, preflight bare path & `is_relative_to`, `FR-GEN-003` tautology/comment/empty-test/origin/redaction/`confirm_remote_cb` fixes, `draft.py:204` `ai_sub_dir`, planner `draft_binding`/rebind fidelity/`upsert_pending_recommendations`/stale hash/substring fixes.
  - 3.5 `shell.py`: `/diff` flags, `/runs` forwarding, retry run-name validation, bare-token dispatch, Rich escaping, add `/init` & `/mcp`.

- **Wave 4 — Benchmark/Docs Accuracy, AI-Free Boundary, Dead Code & Cleanup** *(host-verified: `555 passed, 28 skipped, 2 warnings`; Docker-gated tests last run on Wave 3 `79164f3` at `57 passed, 1 skipped`, `0` leaked `asta-` networks)*
  - 4.1 Extract AI-free `asta/triage.py` from `asta/ai/triage.py`; update deterministic callers (`planner.py`, `recommendation.py`, `commands/status.py`, `commands/report.py`, `reporting.py`). Verified `asta.triage`, `asta.reporting`, `asta.commands.common`, and `asta.commands.report --replay` do not import `asta.ai.provider` or `asta.ai.triage` (`asta.cli` still eagerly imports `draft`/`explore`/`fix`/`heal` via `asta/commands/__init__.py`).
  - 4.2 Fix `gap_analysis.py` dead checks/pruned walks/`@pytest.mark.asyncio`, unpruned `rglob`s (`planner_specs.py`, `evaluator.py`), `advisor.py` `"critical"`, `commands/test.py` `scoping_mode == "full"` reuse & non-persisting `--dry-run`, `reporting.py` CSV/JUnit/PDF, `egress.py` `Content-Length` `400`/`413` caps, `models.py` `schemathesis>=4.0.0` (`asta.models.Plan` retained because `preflight.py` and `runner.py` import it), dead `tomli` dropped from `pyproject.toml`/`requirements.txt`/`uv.lock`, `AITask.FIX_SOURCE` added and wired in `fixer.py`.
  - 4.3 Align `BUG_GARDEN_BENCHMARK_REPORT.md` §6 (manual live run vs. mocked `test_m2d_proof_benchmark_gate.py`), `AGENTS.md`, `docs/reference/*`, and `m3a-v1.5.0-plan.md`.

- **Post-Wave-4 Audit Fix Pass** *(host-verified: `560 passed, 28 skipped, 2 warnings`; `ruff` clean; `uv lock --check --offline` passed)*
  - `egress.py`: `wss://` default port `443` + TLS upstream wrapping, strict scheme-matched WS validation with full path/query, `Transfer-Encoding` `501` rejection, duplicate/comma `Content-Length` `400` rejection, unified `allow_websocket_schemes=True` URL parse so `Host`-mismatch checks apply to WS/WSS upgrades and malformed URLs return `400`.
  - `fixer.py`: import `BugCard`/`build_triage_report` from `asta.triage`; derive bug cards from canonical redacted `ReportComposer.build_report(...)`; pruned `os.walk` in `_collect_source_context`.
  - `gap_analysis.py`: switched `_suggest_python_integration_tests` to synchronous `httpx.Client` (matching `asta-worker:1.0`, no `pytest-asyncio` dependency).
  - `commands/test.py`: skip draft file generation when `--dry-run --generate-drafts` is set (`drafts_skipped_dry_run: true`).
  - `mcp_server.py`: import `build_triage_report` from `asta.triage`, lazy-import `explain_triage_with_ai` only when AI runs.
  - `commands/report.py`: reuse `report_for_generation` via `prebuilt_report` to avoid redundant `build_report` pass.
  - `fs_utils.py` + `inspection.py` + `context_extractor.py` + `planner_selectors.py` + `adapters/{dotnet_test,go_test,playwright,security}_adapter.py`: replaced remaining target-repo unpruned `.rglob()` scans with pruned `iter_pruned_files`/`has_pruned_file`.
  - `CLAUDE.md` & `docs/reference/README.md`: updated host test count to `560 passed, 28 skipped`.

## Deferred Follow-Ups

- Refactor-only PR: split oversized modules (`runner.py`, `reporting.py`, `mcp_server.py`, `evaluator.py`, `explorer.py`) and switch `asta/commands/__init__.py` to lazy command loading so bare `asta report --replay` avoids importing `draft`/`explore`/`fix`/`heal` at CLI startup.
- Re-run the 22 Docker-gated E2E tests against Wave 4 HEAD when Docker Desktop is running (not re-run inside Wave 4 sandbox).
