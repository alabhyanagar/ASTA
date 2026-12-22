# M2d Implementation Plan (`v1.4.0`) — Single-API AI Agent (`plan` / `draft` / `report`), Hash-Bound Draft Execution & Proof Gate

> **Status:** Executed & Verified at `v1.4.0` (2026-12-18) — Waves 1–4 Complete (`529 passed, 6 skipped, 0 failed`; `0` Docker leaks; [Benchmark Report](../../testing/BUG_GARDEN_BENCHMARK_REPORT.md))  
> **Scope:** `ASTA-230`, `ASTA-231`, `ASTA-232`, `ASTA-233` (`docs/planning/milestones/ASTA_M2_M6_IMPLEMENTATION_BACKLOG.md` lines 89–92), version `1.4.0`.  
> **Single API Scope:** Standardizes on **ONE remote OpenAI-compatible HTTP API** (`POST <endpoint>/chat/completions` with `Authorization: Bearer <key>`) configured once per workspace via `asta ai setup` -> `.asta/ai.toml` (**no local model / Ollama setup in M2d CLI/UX**). Leave existing `ollama`/`anthropic`/`gemini` branches inside `asta/ai/provider.py` intact so existing `tests/test_m2c_ai_gateway.py` unit tests continue to pass.  
> **Guardrails:** Read `.claude/rules/execution-guardrails.md` before each wave. Keep existing session understanding, and verify exact file lines, class signatures, and live test outputs on disk before editing or reporting.

---

## Core Architecture Rules (M2d)

1. **Zero-Flag AI-by-Default (`--ai / --no-ai`, `default=None`):**
   - `ai_enabled is False` (`--no-ai`): deterministic-only, zero LLM calls.
   - `ai_enabled is None` (default): reads merged `.asta/ai.toml` `[ai]` <- project `asta.toml` `[ai]` <- optional `--model`. If `[ai].enabled` is true, runs `LLMClient` automatically; if unconfigured/disabled, silently stays deterministic (zero warnings so unconfigured CI/offline tests never break).
   - `ai_enabled is True` (`--ai` explicit flag): warns cleanly if `[ai]` is missing/disabled, matching existing test expectations.
2. **One-Time Upfront Consent (`asta ai setup`):**
   - Stores `[ai]` in `<workspace>/.asta/ai.toml`: `enabled = true`, `provider = "openai"`, `endpoint`, `model`, `credential_ref`, `allow_remote = true`, `require_preview_confirmation = false` (after disclosing redacted snippet upload once at setup).
   - Never weakens `AIConfig` defaults (`allow_remote=False`, `require_preview_confirmation=True`) in `asta/ai/provider.py`, so M2c gateway security tests stay green.
3. **Deterministic Trust Boundaries Preserved:**
   - **Never modify** `polycalc/`, `apps/api/`, or `apps/web/`.
   - **Verdicts (`asta/evaluator.py`):** 100% tool exit-code + authoritative expectation driven. Unapproved `AI_INFERRED` remains non-authoritative; add `ExpectationSource.AI_DRAFT_HUMAN_APPROVED = "ai_draft_human_approved"` to `AUTHORITATIVE_EXPECTATION_SOURCES` ONLY for SHA-256-verified drafts bound through explicit `asta approve --include-drafts`.
   - **`asta report --replay`:** Forces AI OFF (`ai_enabled=False`) so evidence replay remains strictly deterministic.
   - **Docker Isolation (`DockerSandbox`):** Synthesized drafts execute only from `/workspace/drafts:ro` alongside `/workspace/source:ro` (`PYTHONPATH=/workspace/source`), verified before `approve`, `preflight`, and `sandbox.prepare`.

---

## Wave 1 — Single-API Gateway Upgrades, `PLAN_RECOMMEND`/`REPORT_DIAGNOSE`, Synthetic Data Factory & 4-Step `DraftGenerator`

### 1.1 `asta/ai/provider.py`
- Inspect `AITask` (lines 44–53) and `_dispatch_http()` (lines 439–459) before editing.
- Add `PLAN_RECOMMEND = "plan_recommend"` and `REPORT_DIAGNOSE = "report_diagnose"` to `AITask(StrEnum)`.
- Normalize `provider == "openai"` endpoint: `base = (endpoint or "https://api.openai.com/v1").rstrip("/")`; append `"/chat/completions"` if `not base.endswith("/chat/completions")`.
- If the OpenAI-compatible server returns HTTP `400` or `422` mentioning `response_format` or `json_object`, retry once without `"response_format"` in the JSON payload while still parsing JSON strictly with `_parse_json_candidate` + Pydantic validation.

### 1.2 `asta/commands/common.py`
- Inspect `maybe_init_llm_client` (lines 453–505) before editing.
- Add:
  - `workspace_ai_config_path(workspace_path: Path) -> Path` (`workspace_path / ".asta" / "ai.toml"`).
  - `load_effective_ai_dict(workspace_path: Path, project_path: Path | None = None, *, model_override: str | None = None) -> dict[str, Any]` merging workspace `.asta/ai.toml` `[ai]` <- project `asta.toml` `[ai]` <- optional `model_override`.
- Update `maybe_init_llm_client(workspace_path, project_path=None, *, ai_enabled: bool | None = None, model_override: str | None = None, json_mode: bool = False, purpose: str = "AI enhancement") -> tuple[Any | None, bool, Callable[[Any], bool]]`:
  - Handle `False` (`--no-ai`), `None` (auto-detect configured `[ai]` silently), and `True` (explicit `--ai` with warning if unconfigured).
  - Return a real `confirm_remote_cb(preview)` callback (returns `False` in `--json` if `require_preview_confirmation=True`, prompts via `click.confirm` with redacted summary in interactive TTY).

### 1.3 `asta/ai/data_factory.py` (NEW)
- Strict Pydantic models (`ConfigDict(extra="forbid")`): `SyntheticFieldSpec`, `SyntheticDataRow`, `SyntheticDataset(schema_version="1.0", target_name, focus=None, synthetic=True, schema_source, rows)`.
- `fields_from_context_schema(schema)` and `fields_from_openapi_schema(schema_obj)`.
- `generate_synthetic_matrix(...)`: deterministic synthesis covering all 6 required categories (`happy_path`, `boundary`, `empty_null`, `unicode` including `"café-🚀-тест"`, `invalid_auth` using `"SYNTHETIC_INVALID_BEARER_TOKEN"`, `malformed`), schema validation (`validate_row_against_fields`), `SecretRedactor.redact_json_text` scrubbing, and optional AI enrichment (`AITask.DRAFT_SCENARIOS` inside `<untrusted_context>`, falling back cleanly on error).
- Parametrization helpers `render_pytest_parametrize_block(dataset)` and `render_playwright_data_rows(dataset)`.

### 1.4 `asta/ai/prompts.py` & `asta/ai/advisor.py` (NEW)
- `prompts.py`: `ConfigDict(extra="forbid")` schemas (`ScenarioItem`, `ScenarioMatrixPayload`, `SynthesizedTestFile`, `SynthesizedDraftPayload`, `PlanRecommendationItem`, `PlanAdvisoryPayload`, `CheckDiagnosisItem`, `ReportDiagnosisPayload`) + prompt builders placing code/specs/DOM/logs strictly in `untrusted_context`.
- `advisor.py`:
  - `recommend_plan_with_ai(...) -> PlanAdvisoryPayload | None` (`AITask.PLAN_RECOMMEND`): summarizes code context, oracles, gaps, and latest failures; never alters allowlisted container commands; returns `None` cleanly on error/offline (`UC-06`).
  - `diagnose_report_with_ai(report_dict, ...) -> ReportDiagnosisPayload | None` (`AITask.REPORT_DIAGNOSE`): summarizes failures/root causes/next steps and filters `cited_evidence_ids` against real IDs in `report_dict`; returns `None` cleanly on error/offline (`UC-06`).

### 1.5 `asta/ai/generator.py` (NEW)
- `DRAFT_MANIFEST_FILENAME = "draft_manifest.json"`, `DraftFileEntry`, `DraftManifest`.
- `compute_draft_dir_hashes(draft_dir: Path) -> tuple[dict[str, str], str]`: walks sorted regular non-symlink files excluding `draft_manifest.json`, rejecting symlinks cleanly.
- `load_and_verify_draft_dir(draft_dir: Path, *, expected_hashes=None, expected_bundle_sha256=None) -> DraftManifest`: fail closed on missing files, extra unmanifested files, symlinks, or hash mismatches.
- `validate_generated_draft(rel_path, content, *, stack, allowed_targets=None, is_ai_generated=False)` (`FR-GEN-003`): Python `ast.parse` + assertion/pass-only/scope check; balanced braces + assertions + out-of-scope URL guard for JS/TS/Playwright, Go, Java, C#. Reject path traversal / leading `/`.
- `DraftGenerator.run_four_step_pipeline(...)`:
  - Steps: (1) Context + Synthetic Data -> (2) `AITask.DRAFT_SCENARIOS` -> (3) `AITask.DRAFT_CODE` parametrized drafts -> (4) `FR-GEN-003` validation + `SecretRedactor.redact_text()` -> `draft_manifest.json`.
  - Write `.asta/drafts/<plan_hash>/` when AI is active or `--focus` / `--model` / `--generate-drafts` is passed; deterministic mode without `--focus`/`--model` writes into `<effective_out>/` + `draft_manifest.json` so existing `v1.3.2` tests stay green.
  - AI-off fallback (`FR-AI-004` / `UC-06`): falls back cleanly to deterministic parametrized templates backed by `data_factory.py` + `gap_analysis.py`.

**Wave 1 Exit Gate:** Create/update unit tests for Wave 1 (`provider.py`, `common.py`, `data_factory.py`, `prompts.py`, `advisor.py`, `generator.py`), run `git diff --name-only`, pytest, `uv run --no-sync ruff check asta/ tests/`, `git status -s polycalc/ apps/`.

---

## Wave 2 — Hash-Bound Draft Approval & `/workspace/drafts:ro` Docker Execution (`ASTA-231`)

### 2.1 `asta/evaluator.py`
- Inspect lines 49–98 & 467–565 first.
- Add `AI_DRAFT_HUMAN_APPROVED = "ai_draft_human_approved"` to `ExpectationSource`, `AUTHORITATIVE_EXPECTATION_SOURCES`, and `_EXPECTATION_ALIASES`. Keep `AI_INFERRED` non-authoritative.
- Extend `analyze_executed_pytest_assertions(source_path, cases, *, extra_roots: Sequence[str | Path] = ())` so AST assertion scanning checks `extra_roots` (`draft_dir`).

### 2.2 `asta/adapters/manifest.py`, `pytest_adapter.py`, `jest_adapter.py`, `playwright_adapter.py`
- Add `validate_draft_selector(raw: str) -> str`: allows only `/workspace/drafts` or `/workspace/drafts/<clean_rel>` normalized via `posixpath.normpath` (rejects `..`, shell chars, or other `/...`).
- Add `allow_draft_selectors: bool = False` on `validate_command_args(manifest, argv, ...)` and thread cleanly through `pytest_adapter.py`, `jest_adapter.py`, `playwright_adapter.py`.

### 2.3 `asta/planner.py`, `asta/planner_specs.py`, `asta/recommendation.py`
- Inspect exact lines of `PlanProvenance`, `compute_plan_content_hash`, `create_plan`, `bind_plan_execution_specs`, `approve_command`, `approve_command_impl` before editing.
- Add `draft_dir: str | None = None`, `draft_bundle_sha256: str | None = None`, `ai_advisory_used: bool = False` to `PlanProvenance`; include `ai_off`, `draft_dir`, `draft_bundle_sha256` in `compute_plan_content_hash()`.
- When `authorization_manifest.get("include_drafts")` is set:
  - Verify `load_and_verify_draft_dir(draft_dir)`.
  - Promote zero-test capabilities (`pytest_unit`, `jest_unit`, `playwright_ui`) covered by validated drafts from `"not_applicable"` to `"included"`.
  - Append `/workspace/drafts/<rel>` selectors (or `draft_specs` for Playwright), bind `draft_dir`, `draft_file_hashes`, `draft_bundle_sha256`, `expectation_source = "ai_draft_human_approved"`, set `PlanProvenance.ai_off = False` and `Plan.ai_off = False`.
- `recommendation.py`: add `include_drafts` param on `approve_command` / `approve_command_impl`, confirm exact match with active plan, re-verify hashes before storing `ApprovalBinding`, and display `AI Draft Bundle` line in `_say`.

### 2.4 `asta/worker/preflight.py`, `asta/worker/docker_sandbox.py`, `asta/worker/runner.py`
- `preflight.py`: re-verify `draft_file_hashes` + `draft_bundle_sha256` via `load_and_verify_draft_dir`, enable `allow_draft_selectors=True`, verify `/workspace/drafts/<rel>` selectors against `spec["draft_dir"]`.
- `docker_sandbox.py` (`_validate_mounts`): enforce `mount.read_only is True` and non-symlink `is_dir()` on `/workspace/drafts`.
- `runner.py`: re-verify `load_and_verify_draft_dir` immediately before `sandbox.prepare(req)`, attach `MountSpec(source=..., target="/workspace/drafts", read_only=True)`, ensure `PYTHONPATH` includes `/workspace/source` cleanly without duplication, copy verified drafted `.spec.ts`/`.spec.js` into `bb_specs` for Playwright `black_box_web`, and pass `extra_roots=[spec["draft_dir"]]` to `analyze_executed_pytest_assertions`.

**Wave 2 Exit Gate:** Verify end-to-end plan/approve/preflight/runner tamper refusal + `/workspace/drafts:ro` mounts + Docker `asta-worker:1.0` smoke test + ruff + protected paths check.

---

## Wave 3 — `asta ai setup`, Zero-Flag AI Commands, HTML/MD Report Diagnosis, Shell & MCP Parity

### 3.1 `asta/commands/ai.py` (NEW) & `asta/cli.py`
- Register `asta ai` group (`setup`, `status`, `disable`):
  - `asta ai setup` (`--endpoint`, `--model`, `--api-key-env` default `ASTA_AI_API_KEY`, `--yes`, optional `--verify` ping) writes `<workspace>/.asta/ai.toml` with `[ai]` (`enabled = true`, `provider = "openai"`, `allow_remote = true`, `require_preview_confirmation = false`).
  - `asta ai status` prints current effective config (endpoint, model, credential_ref without leaking secret value, enabled flag).
  - `asta ai disable` disables AI cleanly in `.asta/ai.toml`.

### 3.2 `inspect.py`, `suggest.py`, `draft.py`, `plan.py`, `approve.py`, `report.py`, `reporting.py`, `test.py`
- Change `--ai` -> **`--ai / --no-ai` (`default=None`)** + optional `--model` across `inspect`, `suggest`, `draft`, `plan`, `report`, `test` (updating `maybe_init_llm_client` callers to unpack 3-tuple `(llm_client, effective_ai, confirm_remote_cb)`!).
- **`suggest.py`:** Wire `llm_client`, `ai_enabled=effective_ai`, `confirm_remote_cb` into `analyze_test_gaps(...)`.
- **`draft.py`:** Add `--max-files` (`default=5`, `IntRange(1, 50)`) and `--focus`; route through `DraftGenerator.run_four_step_pipeline`.
- **`plan.py`:** Run `recommend_plan_with_ai(...)` automatically when `effective_ai=True` (unless `--list`/`--select`), printing `--- AI Plan Advisory (Inferred) ---` & adding `"ai_advisory"` to JSON without changing deterministic container commands; support `--include-drafts`; wire updated `maybe_init_llm_client` into `--nl`.
- **`approve.py`:** Add `--include-drafts` forwarded to `approve_command`.
- **`report.py` & `reporting.py`:**
  - Read `REPORT_JSON_SCHEMA` (`asta/reporting.py`) before editing so schema accepts optional `"ai_diagnosis"` cleanly without breaking `validate_report_json`.
  - When `replay=False` and `effective_ai=True` and failed/flaky/blocked/error checks exist, invoke `diagnose_report_with_ai(report_dict, ...)` -> attach `report["ai_diagnosis"]` (`advisory_only=True`, `executive_summary`, `likely_root_causes`, `next_actions`, `cited_evidence_ids`, `model`).
  - Render **AI Failure Diagnosis (Inferred — Non-Authoritative)** cleanly in `render_markdown` and styled `.ai-diagnosis-card` panel in `render_html` (all text `html.escape`-d; never alters `checksData` deterministic verdicts).
  - When `replay=True`: force AI OFF (`ai_enabled=False`) unconditionally!
- **`test.py`:** Add `--generate-drafts`, `--allow-ai-drafts`, `--include-drafts`, `--focus`, `--max-files`, `--model`, `--no-ai`:
  - `--include-drafts` without `--allow-ai-drafts` -> `AstaCliError(..., exit_code=EXIT_BLOCKED_OR_INVALID, status="blocked", error_code="ai_draft_approval_required")`.
  - `--generate-drafts` without `--allow-ai-drafts` -> generates drafts into `.asta/drafts/<plan_hash>/`, warns clearly, runs only deterministic repo checks (or exits cleanly with `drafts_generated` metadata if repo has no existing tests).
  - Both + `--allow-ai-drafts` -> binds drafts into approved plan and runs in `/workspace/drafts:ro`.

### 3.3 `shell.py`, `mcp_server.py`, Version & Docs Sync
- `shell.py`: add `--model`, `--focus`, `--max-files`, `--include-drafts` to `_VALUE_OPTIONS` on relevant commands; support `/ai` or `ai setup` / `ai status` / `ai disable` cleanly.
- `mcp_server.py`: expose `no_ai`, `model`, `focus`, `max_files`, `include_drafts`, `generate_drafts`, `allow_ai_drafts` across `asta_inspect`, `asta_suggest`, `asta_draft`, `asta_plan`, `asta_approve`, `asta_report`, `asta_test` preserving all safety guards.
- Bump `"1.3.2"` -> `"1.4.0"` in `pyproject.toml` and `asta/__init__.py` (`uv lock --check`), and update `docs/reference/CLI_USER_GUIDE.md`, `docs/reference/ASTA_ALL_COMMANDS_REFERENCE.txt`, and `docs/reference/README.md`.

**Wave 3 Exit Gate:** Verify CLI/Shell/MCP parity tests, `uv lock --check`, ruff, and protected paths.

---

## Wave 4 — M2 Proof & Benchmark Gate + End-to-End Verification (`ASTA-232`)

- Add `tests/test_m2d_ai_draft_pipeline.py`, `tests/test_m2d_draft_approval_and_execution.py`, `tests/test_m2d_proof_benchmark_gate.py`.
- Verify:
  - Single-API `.asta/ai.toml` zero-flag auto-AI + `--no-ai` opt-out + OpenAI URL/`response_format` fallback
  - 6-category synthetic data (`ASTA-233`), 4-step `DraftGenerator` (`ASTA-230`), `FR-GEN-003` invalid/out-of-scope rejection
  - Hash-bound `--include-drafts` (`ASTA-231`), tamper fail-closed (exit `2`), `/workspace/drafts:ro` mount invariant, `asta test --allow-ai-drafts` guard, `report` AI diagnosis Markdown + HTML + `--replay` AI bypass, Docker `asta-worker:1.0` draft smoke run
  - Prompt injection immunity (`FR-AI-005`), `UC-06` unreachable remote API fallback across all 5 commands, deterministic vs mocked AI benchmark on `passing_python`, `controlled_failure_python`, Bug Garden fixture
- Append strictly observed measurements to `docs/testing/BUG_GARDEN_BENCHMARK_REPORT.md` **Section 6: M2d Proof & Benchmark Gate Evidence (`v1.4.0`)**.

---

## Verification Commands (PowerShell 5.1)

```powershell
# Targeted M2c + M2d checks
.\.venv\Scripts\python.exe -m pytest tests/test_m2d_ai_draft_pipeline.py tests/test_m2d_draft_approval_and_execution.py tests/test_m2d_proof_benchmark_gate.py tests/test_m2c_ai_gateway.py tests/test_m2c_oracle_extractor.py tests/test_m2c_mcp_server.py -rs -q -o addopts= -p no:cacheprovider --basetemp $env:TEMP\asta-m2d-w

# Full host verification suite
$testBase = Join-Path $env:TEMP ("asta-m2d-full-" + [guid]::NewGuid().ToString("N"))
.\.venv\Scripts\python.exe -m pytest -rs -q -o addopts= -p no:cacheprovider --basetemp $testBase

# Live Docker E2E suites (when Docker Desktop is running)
.\.venv\Scripts\python.exe -m pytest tests/test_gate_c_docker.py tests/test_m2a_docker_e2e.py tests/test_m2b_docker_e2e.py tests/test_execution_e2e.py tests/test_m1_bug_garden_e2e.py tests/test_m2d_draft_approval_and_execution.py -rs -q -o addopts= -p no:cacheprovider --basetemp $env:TEMP\asta-m2d-docker

# Lint, lockfile & protected paths
uv run --no-sync ruff check asta/ tests/
uv lock --check
git status -s polycalc/ apps/
```
