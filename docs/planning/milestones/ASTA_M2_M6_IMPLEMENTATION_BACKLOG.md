# ASTA M2–M6 Unified Implementation Plan & Milestone Backlog

**Document status:** Finalized forward-looking roadmap (`v1.0.1` → `v3.0.0`, full application completion)  
**Supersedes:** `ASTA_M2_M3_IMPLEMENTATION_BACKLOG.md` and root scratch proposals `suggested_changes_in_asta.md` / `implementation_plan_for_asta_upgrades.md`  
**Baseline:** `v1.0.0` (M1a–M1d complete; `ASTA_M1_CLI_IMPLEMENTATION_BACKLOG.md`)  
**Sources:** `PRD.md`, `SRS.md`, `TAD.md`, `ADR_REGISTER.md`, `TAXONOMY_AND_ADAPTER_MATRIX.md`, `SECURITY_THREAT_MODEL.md`, `docs/ASTA.txt`, `suggested_changes_in_asta.md`, `implementation_plan_for_asta_upgrades.md`

---

## 1. Purpose & Architectural Guardrails

This document is the single authoritative milestone plan for evolving ASTA from its deterministic Python/OpenAPI CLI foundation (`v1.0.0`) into a complete, all-around autonomous QA testing platform and SaaS product (`M2` → `M6`).

All forward work **must preserve** ASTA’s core safety and determinism invariants:

1. **`asta run` never invokes an LLM and never mutates `/workspace/source`.** AI synthesis, exploration drafts, and test healing occur strictly in pre-approval/drafting stages under `.asta/drafts/<plan_hash>/`.
2. **Authoritative evaluator boundary (`FR-EVAL-003` / `FR-EVAL-004`):** Deterministic code evaluates outputs; AI-only expectations remain `Inconclusive` and can never produce `Passed` or `Failed`.
3. **Local-first AI privacy (`ADR-023`, `ADR-028`, `ADR-030`):** `ai_off = True` remains the default; local Ollama is the primary provider, while remote LLM providers remain opt-in with explicit payload preview and audit logging (`AuditFacade.ai_model_invoked`).
4. **Fail-closed isolation (`FR-EXEC-005`):** Execution runs exclusively inside hardened Docker sandboxes (`read_only=True`, `cap_drop=["ALL"]`, `no-new-privileges`, UID `1000:1000`, deny-by-default egress) until `M6c` introduces hardware-isolated microVMs for untrusted multi-tenant code.

---

## 2. Reconciled Starting State (`v1.0.0` / Post-`M1d-3`)

Before starting M2, note which features already exist in the codebase beyond the original M1 baseline:

| Area | Current State in `v1.0.0` | Action Needed in M2+ |
| :--- | :--- | :--- |
| **CLI Commands** | `asta test`, `asta init`, `asta suggest`, `asta draft` (AI-free), `asta diff`, `--ci-mode` (`pr_summary`, `failure_bundle`) implemented | Fix dropped flags & `_auto_init` (`ASTA-200B`), align `asta init` to `asta.toml`, wire `--changed-since`, add `--ai` / `--service-sidecar` / `asta heal` / `asta explore` / `asta fix` / `asta publish` |
| **Reporting Formats** | `report.json` (`1.0.0`), Markdown, HTML, JUnit XML, SARIF, CSV, PDF implemented | Extend schema for coverage, mutation score, Playwright traces, bug cards, and embedded trace/video replay |
| **Multi-Language Adapters** | `JestAdapter`, `GoTestAdapter`, `JUnitAdapter`, `DotNetTestAdapter`, `PlaywrightAdapter` registered in `AdapterRegistry` | Wire into `CapabilityRegistry`, `LanguageBoundaryEngine`, `WorkerRunner`, and language worker images; add Vitest support |
| **Sidecars & Env Prep** | `SidecarManager` (`asta/worker/sidecars.py`), `WorkerRunner._start_sidecar()`, `DockerSandbox.prepare_env()` exist as partial scaffolds | Fix planner binding, internal network health checks, `read_only` install targets, and persistent env caching |
| **Quality Gates** | `DeterministicEvaluator.evaluate_quality_gates()` implemented but unused; coverage/mutation hardcoded `"not measured"` | Collect real line/branch coverage (`M2b`) and mutation scores (`M5b`) |
| **Demo Target** | `polycalc/` (FastAPI + React/Vitest + Go + `docker-compose.yml`) | Use as primary M2 multi-language & sidecar acceptance target |
| **M2/M4 Placeholders** | `apps/mcp/server.py`, `apps/api/app.py`, `apps/web/package.json` | Implement in `M2c` (MCP) and `M4b` (REST API / Web UI) |

---

## 3. Milestone M2 — Baseline Fixes, Multi-Language Core, QA Oracles & Gated AI (`v1.0.1`–`v1.4.0`)

### M2a-Pre — Baseline Bugfixes & Hygiene Gate (`v1.0.1`)
**Goal:** Resolve defects, dropped CLI flags, lint errors, deprecation warnings, and M1 deferred operational gaps in `v1.0.0` before building M2 features on top.

| ID | Priority | Work Item | Key Files & Technical Details | Acceptance Criteria |
| :--- | :--- | :--- | :--- | :--- |
| **ASTA-200A** | P0 | **Fix sidecar cleanup `NameError` in `WorkerRunner`** | `asta/worker/runner.py:1571-1574`. Bind or pass `progress_cb` safely in the `finally:` block of `execute_run()` so sidecar teardown never raises `NameError`. | Sidecar teardown succeeds with and without `progress_cb` on pass, failure, timeout, and error exits. |
| **ASTA-200B** | P0 | **Fix dropped CLI flags, `_auto_init`, and `asta init` mismatch** | `asta/commands/test.py`, `asta/commands/run.py`. Forward `fail_fast` and `timeout` from `sta_test` to `runner.execute_run()`; implement or wire `keep_artifacts_on_fail` in `sta_test` & `sta_run`; pass full `project.to_dict()` to `ReportComposer.generate()`; fix `_auto_init()` ownership confirmation; update `asta init` to emit valid schema-v1 `asta.toml` by default (`ADR-013`, with optional `--format yaml` legacy support). | `asta test --fail-fast --timeout 30` enforces limits; `asta test` on an uninitialized folder handles ownership cleanly; `asta init` writes a `load_project_configuration()`-valid `asta.toml`. |
| **ASTA-200C** | P0 | **Clear all 51 `ruff` diagnostics & broken exports** | `asta/commands/common.py` (remove duplicate unused `AstaGroup` at line 26, `F811`), `asta/adapters/manifest.py` (fix `__all__` exports, `F822`), `asta/adapters/*_adapter.py` (import `Path`/`Dict`, `F821`), `asta/ai/gap_analysis.py:236` (replace bare `except:`, `E722`), and resolve remaining `E402`/`F841`/`F401`/`B027`/`UP035`/`UP006`/`I001`. | `ruff check asta/ tests/` exits `0` with zero diagnostics; `from asta.adapters.manifest import *` succeeds. |
| **ASTA-200D** | P1 | **Eliminate pytest warnings & close M1 deferred operational gaps** | Replace `datetime.utcnow()` across `persistence.py`, `models.py`, `audit.py`, `capability.py`, `recommendation.py`, `state_machine.py`, `planner.py` with `datetime.now(UTC)`; add `__test__ = False` on `TestLanguage`/`TestLevel` (eliminating 2,029 warnings); implement automated 7-day backup pruning (`D-11`) and live Windows keyring round-trip test coverage (`NFR-SEC-003`). | `pytest` runs with zero `DeprecationWarning`/`PytestCollectionWarning` from `asta/`; automated 7-day backup pruning and keyring tests pass. |

### M2a — Plumbing, Infra Sidecars, Dependency Cache & Multi-Language Execution (`v1.1.0`)
**Goal:** Fix disconnected internal plumbing and unlock multi-language sandboxed execution without LLM dependencies.

| ID | Priority | Work Item | Key Files & Technical Details | Acceptance Criteria |
| :--- | :--- | :--- | :--- | :--- |
| **ASTA-201** | P0 | **Fix & wire app sidecar lifecycle** | `asta/planner.py`, `asta/commands/plan.py`, `asta/worker/runner.py`. Fix schema mismatch (`runner.py` expects `api_execution.sidecar` while `_bind_execution_specs()` writes top-level keys); include `sidecar` config (`start_cmd`, `health_url`, `env`, `timeout`) in `compute_plan_content_hash()`; attach test sandbox container to `asta-sidecar-<run_id>`; replace host `requests.get()` in `_wait_for_sidecar_health()` with container-internal / Docker exec health probing; update `validate_approval_and_execution_bindings()` origin check for sidecar targets. | `asta plan --sidecar` / `asta test --sidecar` starts app sidecar on an internal Docker network, passes health probe, executes API checks against it, and invalidates approval if `--start-cmd` changes. |
| **ASTA-202** | P0 | **Wire `SidecarManager` for integration tests** | `asta/worker/sidecars.py`, `asta/commands/plan.py`, `asta/commands/test.py`, `asta/planner.py`, `asta/worker/runner.py`. Expose repeatable `--service-sidecar` (`postgres`, `redis`, `mysql`, `kafka`) validated against `SIDECAR_REGISTRY`; bind into `pytest_integration` `execution_spec["service_sidecars"]`; attach ephemeral writable `tmpfs`/volume mounts for DB data dirs (keeping rootfs hardened); inject `DATABASE_URL` / `REDIS_URL` into allowlisted container env; call `reset_sidecar()` between checks and clean up on all exits. | Integration tests in `pytest_integration` execute against ephemeral `postgres:16-alpine` and `redis:7-alpine` on an `internal=True` network with full cleanup verified. |
| **ASTA-203** | P0 | **Persist project-scoped dependency caches** | `asta/worker/docker_sandbox.py`, `asta/worker/runner.py`. Fix `prepare_env()` failing under `read_only=True` by installing into a writable project-scoped host cache `.asta/env_cache/<project_id>/<cache_key>/` (`--target` / `.venv` / `--prefix`), where `cache_key` hashes `(lockfiles + worker_image_id + target_arch)`. Mount cache `:ro` during test execution and prepend `bin` / `node_modules/.bin` to `PATH` and `PYTHONPATH`; update `_validate_mounts()` safely. | Third-party dependencies install once per lockfile+image tuple and execute cleanly across subsequent `asta run` invocations with `/workspace/source` and rootfs `:ro`. |
| **ASTA-204** | P0 | **Enable multi-language adapters, Playwright egress & Vitest support** | `asta/capability.py`, `asta/language_boundary.py`, `asta/planner.py`, `asta/worker/runner.py`, `asta/worker/docker_sandbox.py`, `asta/adapters/jest_adapter.py`, `asta/worker/Dockerfile*`. Register `jest_unit`/`jest_integration`, `go_unit`, `junit_unit`, `dotnet_unit`, `playwright_ui`/`playwright_accessibility` in `CapabilityRegistry`; expand `M1_SUPPORTED_TEST_LANGUAGES` & `M1_SUPPORTED_TARGET_LANGUAGES`; update adapter allowlist in `validate_approval_and_execution_bindings()`. Build thin ASTA-hardened language worker images (retaining UID `1000:1000` and `/usr/local/bin/asta-worker-entrypoint`). Update `DockerSandbox._setup_network()` (`docker_sandbox.py:675-687`) so `PlaywrightAdapter` can use a target-scoped browser egress proxy rather than being blocked by the `api_worker`-only check. Add Vitest runner mode to `JestAdapter`. | `asta test` executes Python, JS/TS (Jest + Vitest), and Go checks end-to-end against `polycalc/` inside isolated language worker containers; Playwright reaches allowlisted targets via scoped egress proxy. |

### M2b — Coverage, E2E Media Artifacts, Diff Scoping, Auth Sessions & Scanners (`v1.2.0`)
**Goal:** Deliver real coverage deltas, browser evidence, targeted regression scoping, authenticated sessions, and M2 security/dependency scanners.

| ID | Priority | Work Item | Key Files & Technical Details | Acceptance Criteria |
| :--- | :--- | :--- | :--- | :--- |
| **ASTA-210** | P0 | **Measure line/branch coverage & coverage diffs** | `asta/worker/Dockerfile` (add `pytest-cov`), `asta/adapters/pytest_adapter.py`, `jest_adapter.py`, `go_test_adapter.py`, `asta/evaluator.py`, `asta/reporting.py`, `asta/commands/diff.py`. Allowlist coverage flags; write coverage artifact to `/workspace/outputs/coverage.json`; parse `line_rate`, `branch_rate`, and per-file coverage in `DeterministicEvaluator`; persist in SQLite; extend `REPORT_JSON_SCHEMA` (`ADR-038` additive `coverage` object, removing `"coverage"` from `unmeasured_metrics` only when measured); wire `evaluate_quality_gates()`; render deltas in reports and `asta diff`. | `report.json` passes Draft 2020-12 validation with real coverage metrics when measured (and `"not measured"` when unmeasured); `asta diff` displays coverage deltas. |
| **ASTA-211** | P1 | **Playwright E2E, `axe-core`, trace/screenshot ingestion & batching** | `asta/adapters/playwright_adapter.py`, `asta/worker/runner.py`, `asta/persistence.py`, `asta/reporting.py`. Route failure screenshots (`.png`) and Playwright traces (`.zip`) to `/workspace/outputs/pw_artifacts/`; store in `.asta/artifacts/by_hash/` (`ArtifactKind.SCREENSHOT`, `ArtifactKind.TRACE`); wire `axe-core` accessibility findings; support sharded/batched browser check timeouts; link media artifacts in `failure_bundle.json` and `report.html`. | Failing Playwright/a11y check preserves redacted screenshots and `.zip` trace artifacts referenced by SHA-256 in `report.html` and `failure_bundle.json`. |
| **ASTA-212** | P1 | **Activate `--changed-since` regression scoping** | `asta/inspection.py`, `asta/commands/plan.py`, `asta/commands/test.py`, `asta/planner.py`. Implement read-only `inspect_git_diff(source_root, base_ref)` with strict ref sanitization (`FR-INS-007`); map changed files to impacted modules/test selectors via import graph + naming conventions, with explicit `--full-suite` fallback when mapping is uncertain; wire `--changed-since` in `sta_test` and `sta_plan`. | Modifying a single module causes `asta plan --changed-since HEAD~1` to select only impacted tests and record impacted/uncertain mapping provenance. |
| **ASTA-213** | P1 | **Static SAST, secrets & dependency vulnerability scanners** | New/existing adapters for `Semgrep`, `Bandit`, `Gitleaks`, `pip-audit`, and `OSV-Scanner` (`PRD.md` M2, `ADR-DEP-VULN`). Enforce static-only execution (`network_mode="none"` for SAST/secrets), secret redaction on findings, and severity mapping (`Critical`/`High`/`Medium`/`Low`/`Informational`). | Scanners run in isolated workers on source copy, emit schema-validated findings in `report.sarif` / `report.json`, and block/warn per `ADR-DEP-VULN`. |
| **ASTA-214** | P1 | **Authenticated session / Playwright `storageState` handoff** | `asta/credentials.py`, `asta/worker/runner.py`, `asta/adapters/playwright_adapter.py`. Add sandboxed login-session bootstrap (Playwright `storageState` / cookie-jar and dynamic token-exchange hooks extending `CredentialResolver`) so multi-component tests reuse authenticated sessions across protected pages/endpoints without persisting raw session tokens. | Authenticated checks execute against protected routes via ephemeral `storageState` or dynamic token exchange with zero secret leaks in logs/artifacts. |

### M2c — Code Context, URL/PRD Oracles, Tiered AI Gateway & MCP Server (`v1.3.0`)
**Goal:** Build the code/live-DOM/requirements context pipeline, policy-compliant tiered AI gateway, and M2 MCP interface.

| ID | Priority | Work Item | Key Files & Technical Details | Acceptance Criteria |
| :--- | :--- | :--- | :--- | :--- |
| **ASTA-220** | P0 | **Build deterministic `SymbolContextExtractor`** | New `asta/context_extractor.py`, `asta/inspection.py`. Extract `ModuleContext` JSON slices (file path, language, public functions/classes, signatures, type hints, docstrings, HTTP routes, Pydantic/OpenAPI schemas, 1-hop internal imports, nearest existing test snippet) under a strict token/character budget. Use Python stdlib `ast` + lightweight JS/Go regex extractors first; keep `tree-sitter` optional pending `ADR-025` license review. | Snapshot tests on `polycalc/` produce compact, deterministic `ModuleContext` bundles without executing target code or reading ignored dirs. |
| **ASTA-221** | P0 | **Implement policy-compliant tiered `LLMClient` gateway** | New `asta/ai/provider.py`, `asta/schema.py`, `asta/configuration.py`, `asta/audit.py`. Add `[ai]` section to `ASTA_TOML_SCHEMA` (`enabled`, `provider`, `model`, `endpoint`, `credential_ref`, `max_tokens_per_run`, `allow_remote`, task routing). Implement `LLMClient` via `httpx.Client` + `CredentialResolver`. Enforce **Ollama-first (`ADR-023`)** using `qwen2.5-coder` (code/healing) and optional `qwen2.5vl` (offline vision); keep remote frontier providers (Claude, Gemini, GPT) **off by default** requiring explicit opt-in + payload preview (`ADR-028`/`ADR-030`). Enforce JSON-schema validation, bounded retries (`FR-AI-004`), secret redaction, and `AuditFacade.ai_model_invoked()` logging. | AI-off mode works identically when unconfigured; remote calls block without opt-in + preview; mocked schema-invalid responses retry and degrade safely. |
| **ASTA-222** | P1 | **Natural-language scope selection normalization** | `asta/scope.py`, `asta/taxonomy.py`, `asta/commands/plan.py` (`ASTA-102`). Map natural-language test requests into proposed `CanonicalCheckID` selections via deterministic rules first, optional `LLMClient` second, requiring explicit clarification/user confirmation before execution. | Natural-language scope strings resolve to canonical checks or ask clarification without expanding policy or auto-approving. |
| **ASTA-223** | P1 | **Implement Phase 2 MCP Server** | `apps/mcp/server.py` (`IF-MCP-001`, `TAD.md` §7). Expose shared core operations (`inspect`, `plan`, `approve` subject to explicit confirmation, `run`, `status`, `report`, `diff`) via MCP without creating a second execution engine or bypassing `ApprovalBinding`. | Equivalent CLI and MCP invocations produce identical plans, approval requirements, and deterministic evaluations. |
| **ASTA-224** | P0 | **URL-only black-box intake + live DOM/form crawler** | `asta/models.py`, `asta/commands/project_add.py`, `asta/context_extractor.py`, `asta/adapters/playwright_adapter.py`. Allow `asta project add <url> --black-box` (expanding `FR-PROJ-001`) and add a read-only sandboxed Playwright DOM/form/ARIA/route crawler producing `PageContext` bundles alongside `SymbolContextExtractor`. | Black-box staging URL intake works without local source code and extracts form fields, buttons, ARIA roles, and routes into a bounded `PageContext` bundle. |
| **ASTA-225** | P0 | **Requirements / spec / ticket oracle ingestion** | New `asta/oracle_extractor.py`, `asta/commands/inspect.py`, `asta/commands/draft.py`. Add `--spec <file>` (`PRD.md`, user stories, Jira JSON, acceptance criteria) to parse expected behaviors into structured `RequirementOracle` entries (`ExpectationSource.USER_CRITERIA`) so AI test drafting validates intended product behavior rather than trusting buggy source code. | Ingesting a spec fixture emits traceable `RequirementOracle` entries consumed by `asta draft --ai`. |

### M2d — 4-Step AI Test Case Creation & M2 Proof Gate (`v1.4.0`)
**Goal:** Enable LLM-driven test case creation isolated to `.asta/drafts/` and pass M2 verification benchmarks.

| ID | Priority | Work Item | Key Files & Technical Details | Acceptance Criteria |
| :--- | :--- | :--- | :--- | :--- |
| **ASTA-230** | P0 | **LLM-driven 4-step test case creation (`asta draft --ai`)** | New `asta/ai/generator.py`, `asta/ai/prompts.py`; update `asta/commands/draft.py`, `asta/commands/test.py`. Add `--ai`, `--model`, `--max-files`, `--focus <route_or_component>`, and `--spec` to `asta draft` (and `--generate-drafts` to `asta test`). Execute a 4-step pipeline: (1) gather `SymbolContext` / `PageContext` / `RequirementOracle`; (2) prompt `LLMClient` for a JSON-schema-validated test scenario matrix (happy paths, boundaries, invalid inputs, error/auth/a11y cases); (3) synthesize executable parametrized unit, integration, API, and Playwright test cases into `.asta/drafts/<plan_hash>/` with `draft_manifest.json` (`FR-GEN-002`); (4) validate syntax and assertion presence (`FR-GEN-003`). | Mocked `LLMClient` produces valid scenario matrices and pytest/Vitest/Playwright test cases strictly under `.asta/drafts/<plan_hash>/` without touching `/workspace/source`, logging `AI_MODEL_INVOKED`. |
| **ASTA-231** | P0 | **Hash-bound draft execution & approval gate** | `asta/planner.py`, `asta/recommendation.py`, `asta/worker/docker_sandbox.py`, `asta/worker/runner.py`, `asta/commands/test.py`. Add `--include-drafts <draft_dir>` to `asta plan` and `asta approve`; hash every file in `<draft_dir>` into `ApprovalBinding`; mount `<draft_dir>` as `/workspace/drafts:ro` in `DockerSandbox`; set `PlanProvenance.ai_off = False` and `expectation_source = "ai_draft_human_approved"`. **Safety guard:** `asta test` (`confirm_all=True`) must **never** execute AI drafts unless `--allow-ai-drafts` is explicitly passed. | Tampering with a draft after `asta approve` blocks `asta run`; `asta test` refuses unapproved AI drafts without `--allow-ai-drafts`; `/workspace/source` hash stays unchanged. |
| **ASTA-232** | P0 | **M2 Proof & Benchmark Gate** | `tests/`, `docs/testing/BUG_GARDEN_BENCHMARK_REPORT.md`. Run prompt-injection fixtures (`FR-AI-005`), AI-unavailable degradation (`UC-06`), local Ollama latency/memory benchmark, and AI-on vs. AI-off recall/false-positive comparison (`TAD.md` §15). | All isolation, prompt-injection, AI-off parity, and benchmark thresholds pass before M2 release sign-off. |
| **ASTA-233** | P1 | **Synthetic data & parametrized matrix generator (`FR-GEN-005`)** | `asta/ai/data_factory.py`, `asta/ai/generator.py`. Generate deterministic synthetic test-data tables (boundary lengths, empty/null/Unicode, invalid auth, malformed payloads) paired with `@pytest.mark.parametrize` and Playwright data-driven templates scoped per component (`--focus`). | Generated data matrices validate against schemas, remain labeled synthetic, and scale test case coverage cleanly without bloating LLM code output. |

---

## 4. Milestone M3 — Autonomous QA Agent Loops (`v1.5.0`–`v1.8.0`)

### M3a — Bounded Self-Healing Loop (`v1.5.0`)
**Goal:** Automatically repair broken imports, syntax, and fixture wiring in AI-drafted tests without enabling fake-pass assertion tampering.

| ID | Priority | Work Item | Key Files & Technical Details | Acceptance Criteria |
| :--- | :--- | :--- | :--- | :--- |
| **ASTA-301** | P0 | **Implement `SelfHealingEngine` (`asta heal`)** | New `asta/ai/healer.py`, `asta/commands/heal.py`; update `asta/cli.py`. Add `asta heal <path> --draft-dir <dir> --max-attempts 3` (and opt-in `--auto-heal` on `asta draft --ai`). Run drafted tests in `DockerSandbox`; on failure, inspect `stderr`, `stdout`, and JUnit XML. **Scope rule:** Default Phase 1 healing only patches `AttemptStatus.ERROR` (collection, syntax, `ImportError`, `ModuleNotFoundError`, missing fixture/mock setup). Classify `APP_BUG` vs `TEST_DEFECT` and halt without altering assertions on `APP_BUG`. | Simulated broken-import draft converges to `Passed` within `max_attempts <= 3` under a hard token & wall-clock budget; `APP_BUG` records a finding and leaves assertions intact. |
| **ASTA-302** | P0 | **Assertion-integrity & anti-mocking guardrail** | `asta/evaluator.py`, `asta/ai/healer.py`. After every heal patch: (1) run `analyze_executed_pytest_assertions()` and reject `assertion_free` / `uncertain` patches; (2) verify AST assertion count and expected status/value checks did not weaken (block `assert True`, `is not None` downgrades); (3) **reject patches that introduce new `unittest.mock.patch` / `monkeypatch` targeting the system-under-test module** unless `--allow-assertion-update` is explicitly passed. | Negative tests confirm attempts by an LLM to replace failing assertions with `assert True` or mock out the target function are rejected by the guardrail gate. |

### M3b — Exploratory Browser Agent & Iterative Follow-Up Loop (`v1.6.0`)
**Goal:** Enable autonomous exploratory UI testing and iterative `Observe → Propose Next Plan` test loops.

| ID | Priority | Work Item | Key Files & Technical Details | Acceptance Criteria |
| :--- | :--- | :--- | :--- | :--- |
| **ASTA-303** | P1 | **Bounded exploratory browser agent (`asta explore`)** | New `asta/ai/explorer.py`, `asta/commands/explore.py`; update `asta/cli.py`, `asta/adapters/playwright_adapter.py`. Run a sandboxed Playwright exploratory loop (`--max-steps`, `--focus`, allowlisted target only) navigating links/forms, recording console errors, 4xx/5xx network responses, broken assets, layout overflows, and `axe-core` findings, and synthesizing candidate Playwright regression test drafts into `.asta/drafts/` for human approval (never assigning `Passed`/`Failed` without an explicit oracle). | Exploratory run stays strictly within target allowlist and `--max-steps` ceiling, captures screenshots/traces/findings, and emits valid draft Playwright tests into `.asta/drafts/`. |
| **ASTA-304** | P1 | **Iterative `Observe → Propose Next Plan` agent loop** | `asta/planner.py`, `asta/recommendation.py`, `asta/commands/plan.py`. Analyze completed run findings, uncovered routes/branches, and 5xx endpoints to propose follow-up checks as `Pending` recommendations requiring explicit user approval before execution. | Follow-up proposals appear strictly as `Pending` recommendations with rationale/evidence links and never auto-execute. |

### M3c — Root-Cause Failure Triage, Bug Cards & Evidence-Cited Explanations (`v1.7.0`)
**Goal:** Group cascading failures into root causes and generate submittable per-bug reports backed by verified evidence.

| ID | Priority | Work Item | Key Files & Technical Details | Acceptance Criteria |
| :--- | :--- | :--- | :--- | :--- |
| **ASTA-305** | P1 | **Cross-layer root-cause triage & finding clustering (`FR-AN-001`)** | `asta/reporting.py`, `asta/ai/triage.py`. Deduplicate and cluster cascading failures across unit/integration/API/UI/scanner outputs (distinguishing shared sidecar crash vs. app bug vs. selector flake) while retaining every contributing check/attempt artifact ref. | Multi-failure runs collapse duplicate symptoms under one root-cause cluster while preserving 100% of raw evidence links. |
| **ASTA-306** | P1 | **Per-bug issue cards & evidence-cited AI explanations (`FR-AI-007`)** | `asta/reporting.py`, `asta/ai/triage.py`. Emit structured per-bug Markdown/JSON issue cards (reproduction steps, expected vs. actual, linked screenshot/trace hashes) and AI root-cause summaries strictly citing verified evidence IDs and labeled `inferred` with confidence. | Every generated issue card resolves all evidence hashes; AI summaries referencing nonexistent evidence IDs are rejected/omitted. |

### M3d — Branch-Isolated Source Fix Mode (`v1.8.0`)
**Goal:** Allow optional, approval-gated application source patches on an isolated branch copy (`FR-CONF-003`, `FR-CONF-004`).

| ID | Priority | Work Item | Key Files & Technical Details | Acceptance Criteria |
| :--- | :--- | :--- | :--- | :--- |
| **ASTA-307** | P2 | **Opt-in branch-isolated `asta fix` engine** | New `asta/ai/fixer.py`, `asta/commands/fix.py`; update `asta/cli.py`. Disabled by default; requires explicit user enablement; clones/worktrees target repo into an isolated temporary branch (leaving original checkout untouched) and drafts minimal source patches for confirmed `APP_BUG` findings. | `asta fix` refuses to run without explicit opt-in, leaves the primary source checkout hash unchanged, and writes diffs to `.asta/fixes/`. |
| **ASTA-308** | P2 | **Patch regression gate & approval export** | `asta/commands/fix.py`, `asta/worker/runner.py`. Re-run impacted checks inside `DockerSandbox` against the patched branch copy and display unified diff + test proof before allowing patch export/commit. | Patch export is blocked if regression checks fail or original failing test does not pass cleanly. |

---

## 5. Milestone M4 — Platform Scale, Interfaces & Team Integrations (`v2.0.0`–`v2.2.0`)

### M4a — Parallel Single-Host Worker Pool (`v2.0.0`)
**Goal:** Lift single-worker bottleneck (`max_workers = 1`) so large browser and multi-language suites execute concurrently (`NFR-SCALE-002`).

| ID | Priority | Work Item | Key Files & Technical Details | Acceptance Criteria |
| :--- | :--- | :--- | :--- | :--- |
| **ASTA-401** | P1 | **Per-check worker lease scheduler** | `asta/schema.py`, `asta/state_machine.py`, `asta/worker/runner.py`. Replace single global `active_worker` lock with per-check worker leases and configurable `--max-workers N` ceiling in `asta.toml` / CLI. | Scheduler dispatches independent checks concurrently up to `N` workers without race conditions in SQLite state transitions. |
| **ASTA-402** | P1 | **Isolated concurrent scratch dirs, dynamic ports & cleanup** | `asta/worker/docker_sandbox.py`, `asta/worker/sidecars.py`. Assign unique scratch dirs, Docker networks, and dynamic host/internal ports per worker lease, guaranteeing leak-free teardown across concurrent cancel/timeout events. | Parallel stress tests verify zero port/artifact collisions and 100% container/network cleanup on cancellation. |

### M4b — FastAPI REST API & React/Vite Web UI (`v2.1.0`)
**Goal:** Deliver M4 HTTP API and Web Dashboard over ASTA’s shared core services (`IF-API-001`, `IF-UI-001`).

| ID | Priority | Work Item | Key Files & Technical Details | Acceptance Criteria |
| :--- | :--- | :--- | :--- | :--- |
| **ASTA-403** | P1 | **FastAPI REST API with local JWT auth** | `apps/api/app.py`, `asta/` shared services (`IF-API-001`, `IF-API-002`, `FR-REP-009`, `ADR-026`/`ADR-032`). Expose versioned `/api/v1/*` endpoints for projects, inspections, plans, approvals, runs, cancel/rerun, findings, and artifact downloads with local HS256 JWT auth. | Contract tests verify OpenAPI schemas, auth enforcement, artifact download ACLs, and zero side effects on invalid payloads. |
| **ASTA-404** | P1 | **React/TypeScript/Vite Web UI & embedded trace/video viewer** | `apps/web/`, `asta/reporting.py`. Build dashboard for intake, plan review/approval, live SSE/WebSocket progress, cancel/rerun, run diffs, bug cards, and interactive Playwright trace/video playback embedded in both `report.html` and the Web UI. | Browser E2E acceptance suite completes an intake → plan → approve → run → report/trace replay journey through the Web UI. |

### M4c — PR Comments & Issue-Tracker Sync (`v2.2.0`)
**Goal:** Close the team CI/CD feedback loop via explicit opt-in PR and issue-tracker publishing (`asta publish`).

| ID | Priority | Work Item | Key Files & Technical Details | Acceptance Criteria |
| :--- | :--- | :--- | :--- | :--- |
| **ASTA-405** | P1 | **GitHub/GitLab PR comments & status gates** | New `asta/integrations/git_pr.py`, `asta/commands/run.py`. Extend `--ci-mode` / `asta publish` to post deduplicated PR summary comments, inline file/line annotations, and merge-gate statuses using `CredentialResolver`. | Mocked GitHub/GitLab tests post secret-redacted PR comments/checks only when target repo integration is explicitly authorized. |
| **ASTA-406** | P1 | **Jira / GitHub Issues / Linear deduplicated ticket sync** | New `asta/integrations/issues.py`, `asta/commands/publish.py`; update `asta/cli.py`. File and update deduplicated bug tickets from `ASTA-306` issue cards (attaching redacted repro steps and screenshot links) gated behind explicit `--publish` allowlist opt-in. | Repeated runs update existing open bug tickets instead of creating duplicates; blocked when `--publish` or credentials are absent. |

---

## 6. Milestone M5 — Full QA Domain & Protocol Coverage (`v2.3.0`–`v2.6.0`)

### M5a — Visual Regression & Cross-Browser Matrix (`v2.3.0`)
**Goal:** Catch visual/CSS regressions and layout defects across viewports, themes, and browser engines.

| ID | Priority | Work Item | Key Files & Technical Details | Acceptance Criteria |
| :--- | :--- | :--- | :--- | :--- |
| **ASTA-501** | P1 | **Responsive layout & overflow assertions** | `asta/adapters/playwright_adapter.py`, `asta/ai/explorer.py`. Verify mobile/tablet/desktop viewports, overlapping elements, clipped text, horizontal overflow, and light/dark theme contrast. | Layout fixture detects injected CSS overlap/overflow across desktop and mobile viewports. |
| **ASTA-502** | P1 | **Visual baseline diffing & cross-browser matrix** | `asta/adapters/playwright_adapter.py`, `asta/persistence.py`, `asta/reporting.py`. Support approved visual baseline snapshots (`by_hash`), pixel/DOM diff artifacts, and Chromium/Firefox/WebKit matrix execution in Playwright worker images. | Intentional visual change flags diff artifact in `report.html`; browser engine tags preserve provenance per check. |

### M5b — Mutation Testing & Sandboxed Service Mocks (`v2.4.0`)
**Goal:** Verify test-suite assertion strength via mutation testing and enable offline mocking of third-party APIs.

| ID | Priority | Work Item | Key Files & Technical Details | Acceptance Criteria |
| :--- | :--- | :--- | :--- | :--- |
| **ASTA-503** | P1 | **Controlled mutation testing (`mutmut` / `Stryker`)** | New `asta/adapters/mutation_adapter.py`, `asta/evaluator.py`, `asta/reporting.py`. Run bounded mutation testing on ephemeral copies outside `/workspace/source` (`ADR-022`), populating real `mutation_score` in `REPORT_JSON_SCHEMA` and `evaluate_quality_gates()`. | Mutation run computes deterministic killed/survived counts without mutating source and updates `mutation_score` from `"not measured"`. |
| **ASTA-504** | P1 | **Sandboxed external service mock sidecars** | `asta/worker/sidecars.py`, `asta/worker/runner.py`. Add `Mailpit` (SMTP/email capture), `WireMock` (Stripe/OAuth/REST stubs), and webhook sink sidecars to `SIDECAR_REGISTRY` on `internal=True` Docker networks. | Offline integration tests send emails/webhooks/stubbed OAuth calls through local sidecars with zero internet egress. |

### M5c — Non-REST Protocols & Async Workers (`v2.5.0`)
**Goal:** Expand API/backend testing beyond REST to GraphQL, streaming, RPC, and async job queues.

| ID | Priority | Work Item | Key Files & Technical Details | Acceptance Criteria |
| :--- | :--- | :--- | :--- | :--- |
| **ASTA-505** | P2 | **GraphQL, WebSocket, SOAP & gRPC adapters** | New adapters in `asta/adapters/`, `asta/capability.py`, `asta/worker/api_worker.py`. Support schema introspection/contract checks and bounded payload testing across GraphQL, WebSocket, SOAP, and gRPC endpoints via allowlisted egress. | Protocol adapters validate schemas/responses and enforce target allowlists identically to HTTPX/Schemathesis. |
| **ASTA-506** | P2 | **Async job, queue & cron worker verification** | `asta/adapters/`, `asta/worker/sidecars.py`. Verify Celery/Redis Streams/Kafka background consumers and scheduled worker tasks with deterministic completion polling and dead-letter assertions. | Sample async worker fixture verifies message enqueue → job processing → DB/sidecar outcome inside isolated containers. |

### M5d — Database Integrity, Multi-Role AuthZ, Load, DAST & Infrastructure (`v2.6.0`)
**Goal:** Deliver deep database, authorization security, load/DAST, and infrastructure/Kubernetes testing.

| ID | Priority | Work Item | Key Files & Technical Details | Acceptance Criteria |
| :--- | :--- | :--- | :--- | :--- |
| **ASTA-507** | P1 | **Database migrations, rollback & seed snapshots** | `asta/worker/sidecars.py`, new `asta/adapters/db_adapter.py`. Test up/down migrations, schema constraints, and multi-persona DB seed snapshots (e.g., Admin, Standard, Empty, High-Volume) inside disposable DB sidecars. | Broken migration or failed rollback check fails deterministically and resets cleanly between checks. |
| **ASTA-508** | P1 | **Multi-role AuthZ security testing (IDOR / BOLA)** | `asta/ai/generator.py`, `asta/adapters/httpx_adapter.py`, `playwright_adapter.py`. Cross-test authenticated persona sessions (`Admin`, `User A`, `User B`, `Anon`) to detect cross-tenant data leaks and privilege escalation (`401`/`403` enforcement). | AuthZ matrix fixture catches an intentional IDOR endpoint (`User A` reading `User B` record) as a High/Critical security finding. |
| **ASTA-509** | P2 | **Bounded Performance (`Locust`) & DAST (`OWASP ZAP`)** | `asta/adapters/`, `asta/capability.py`, `asta/worker/egress.py` (`PRD.md` M3, `TAXONOMY_AND_ADAPTER_MATRIX.md` §4). Enforce workload/rate/concurrency/duration ceilings, distinct passive vs. active scan modes, and per-check `high`/`active_security` authorization gates. | Risk gates block unapproved load/active scans; authorized bounded runs record exact environment and workload caveats. |
| **ASTA-510** | P2 | **Kubernetes, Helm, Terraform & container config checks** | New `asta/adapters/iac_adapter.py`, `asta/capability.py`. Run static and dry-run policy validation against Dockerfiles, Compose, Helm charts, Kubernetes manifests, and Terraform without cluster mutation. | IaC fixtures catch insecure container/K8s configs (`privileged`, `latest` tags, exposed secrets) in `report.sarif`. |

---

## 7. Milestone M6 — Mobile, Packaging & Multi-Tenant SaaS Completion (`v2.7.0`–`v3.0.0`)

### M6a — Mobile Device & Emulator Testing (`v2.7.0`)
**Goal:** Extend ASTA’s adapter model to mobile applications.

| ID | Priority | Work Item | Key Files & Technical Details | Acceptance Criteria |
| :--- | :--- | :--- | :--- | :--- |
| **ASTA-601** | P2 | **Android emulator / ADB / Maestro-Appium adapter** | New `asta/adapters/android_adapter.py`, `asta/capability.py`. Orchestrate headless Android emulator tests covering UI journeys, network/permission checks, and logcat/screenshot evidence capture. | Android sample fixture executes inside isolated emulator runner and attaches screenshots/logcat to `report.html`. |
| **ASTA-602** | P2 | **iOS simulator harness & host capability gate** | New `asta/adapters/ios_adapter.py`. Support macOS Xcode simulator execution on capable hosts while returning `Unsupported` fail-closed on Windows/Linux hosts. | Windows/Linux hosts report clear `Unsupported` reason; macOS CI runner executes sample iOS test flow. |

### M6b — Distribution Packaging & Upgrade Qualification (`v2.8.0`)
**Goal:** Close `ADR-034`, `D-11`, `D-12`, and `D-19` for external public/enterprise distribution.

| ID | Priority | Work Item | Key Files & Technical Details | Acceptance Criteria |
| :--- | :--- | :--- | :--- | :--- |
| **ASTA-603** | P1 | **Signed installer, PyPI distribution & multi-arch worker images** | `pyproject.toml`, `.github/workflows/`, `asta/worker/Dockerfile*`. Publish signed wheel/standalone CLI bundle, multi-arch (`amd64`/`arm64`) worker images with SBOM/provenance, and complete legal/redistribution sign-off (`D-12`). | Clean-machine install, signature verification, and `asta --help` smoke run pass across Windows, WSL2, macOS, and Linux. |
| **ASTA-604** | P1 | **Upgrade/rollback & disaster recovery qualification** | `asta/persistence.py`, `tests/`. Qualify schema/data migration upgrades and rollbacks across tagged releases and execute the full-workspace backup/restore recovery drill (`D-11`). | Live upgrade + rollback + full-workspace restore tests pass with SHA-256 integrity verification. |

### M6c — Multi-Tenant Cloud Control Plane & MicroVM Isolation (`v2.9.0`)
**Goal:** Replace single-user local primitives (`Docker`, `SQLite`, `os-keyring`, local folders) with multi-tenant SaaS infrastructure.

| ID | Priority | Work Item | Key Files & Technical Details | Acceptance Criteria |
| :--- | :--- | :--- | :--- | :--- |
| **ASTA-605** | P1 | **MicroVM / hardware-isolated sandbox backend (`R-01`)** | New `asta/worker/microvm_sandbox.py`, `asta/worker/sandbox.py`. Implement `Firecracker` / `Kata Containers` / ephemeral cloud VM runner backend via `BaseSandbox` so untrusted multi-tenant code never shares a host kernel. | Adversarial containment suite passes inside microVM isolation boundary with zero host kernel/tenant escapes. |
| **ASTA-606** | P1 | **PostgreSQL, S3/Blob artifact store & distributed queue** | `asta/persistence.py`, `asta/state_machine.py`, `apps/api/`. Migrate local SQLite to PostgreSQL, `.asta/artifacts/by_hash/` to S3/GCS/Blob object storage, and single-host scheduler to a distributed job queue (Temporal/Celery/BullMQ). | Concurrent multi-node runs persist runs/artifacts across API and worker pods with zero local-disk coupling. |
| **ASTA-607** | P1 | **Multi-tenancy, OAuth/SSO, RBAC & encryption at rest** | `apps/api/`, `apps/web/`, `asta/persistence.py` (`FR-CONF-005`, `FR-REP-009`, `NFR-SEC-003`). Enforce `tenant_id`/`org_id` isolation across every DB query, object prefix, and queue message; add OAuth/SSO, RBAC roles, and encrypted storage at rest. | Cross-tenant isolation tests verify Tenant A cannot query, download, or cancel Tenant B projects, artifacts, or runs. |
| **ASTA-608** | P1 | **Remote Git OAuth intake & Cloud KMS/Vault** | `asta/models.py`, `asta/credentials.py`, `apps/api/` (`FR-PROJ-005`). Support authenticated GitHub/GitLab/Bitbucket repo cloning and cloud KMS/Vault secret backends replacing host `os-keyring`. | Remote private repo intake runs end-to-end with zero plaintext secrets persisted in DB or artifacts. |

### M6d — Hybrid Runner, Hosted AI Pool & SaaS Launch Completion (`v3.0.0`)
**Goal:** Complete commercial SaaS readiness with private-network customer runners, scalable AI inference, and metering/billing.

| ID | Priority | Work Item | Key Files & Technical Details | Acceptance Criteria |
| :--- | :--- | :--- | :--- | :--- |
| **ASTA-609** | P1 | **Hybrid self-hosted runner agent & private staging tunnel** | New `apps/runner-agent/`, `asta/worker/`. Package an outbound-polling customer runner agent / VPC tunnel so organizations run `DockerSandbox` / `MicroVMSandbox` inside their own private network while streaming redacted results to the SaaS control plane. | Customer-hosted runner executes checks against an internal private-IP staging app and streams signed results to the SaaS UI without inbound firewall holes. |
| **ASTA-610** | P1 | **Hosted / BYOK GPU AI pool & tenant metering/billing** | `asta/ai/provider.py`, `apps/api/`. Add managed GPU inference routing / zero-retention BYOK enterprise LLM config plus per-tenant compute-minute & LLM-token quotas, usage metering, and billing webhooks. | Quotas enforce hard spend/compute ceilings per tenant and emit accurate usage events for every worker run and LLM call. |

---

## 8. Complete Milestone Execution Sequence (`M0` → `M6d`)

| Milestone | Scope IDs | Release Target | Exit Gate |
| :--- | :--- | :--- | :--- |
| **M0–M1d** | `ASTA-001`–`ASTA-113` | `v1.0.0` *(Done)* | Local Python/pytest + OpenAPI/HTTPX CLI, Docker Gate C, deterministic evaluator & multi-format reports. |
| **M2a-Pre** | `ASTA-200A`–`ASTA-200D` | `v1.0.1` | Sidecar `NameError` fixed, `asta test`/`run`/`init` flags & `asta.toml` fixed, `ruff` 0 errors, pytest warnings cleared, 7-day backup pruning + keyring verified. |
| **M2a** | `ASTA-201`–`ASTA-204` | `v1.1.0` | `polycalc/` (Python + Vitest + Go) & Postgres/Redis sidecars pass in hardened language workers with persistent env cache & Playwright scoped egress. |
| **M2b** | `ASTA-210`–`ASTA-214` | `v1.2.0` | Line/branch coverage + `asta diff` deltas; Playwright traces/a11y; `--changed-since`; SAST/secrets/SCA scanners; authenticated `storageState` handoff. |
| **M2c** | `ASTA-220`–`ASTA-225` | `v1.3.0` | `SymbolContextExtractor`, URL black-box + DOM crawler, `RequirementOracle` ingestion, tiered `LLMClient`, NL scope normalization, and MCP server. |
| **M2d** | `ASTA-230`–`ASTA-233` | `v1.4.0` | 4-step `asta draft --ai` + parametrized synthetic matrices, hash-bound execution (`--allow-ai-drafts`), and M2 prompt-injection & AI-on/off benchmark gate. |
| **M3a** | `ASTA-301`–`ASTA-302` | `v1.5.0` | Bounded `ERROR`-only `asta heal` with AST assertion-integrity & anti-mocking guardrails verified. |
| **M3b** | `ASTA-303`–`ASTA-304` | `v1.6.0` | Sandboxed `asta explore` browser agent + iterative `Observe → Propose Next Plan` recommendation loop. |
| **M3c** | `ASTA-305`–`ASTA-306` | `v1.7.0` | Cross-layer root-cause triage, finding clustering, per-bug issue cards, and evidence-cited AI explanations. |
| **M3d** | `ASTA-307`–`ASTA-308` | `v1.8.0` | Opt-in branch-isolated `asta fix` source patching + regression verification gate. |
| **M4a** | `ASTA-401`–`ASTA-402` | `v2.0.0` | Parallel single-host worker pool (`max_workers > 1`) with per-check leases, dynamic ports, and leak-free cleanup. |
| **M4b** | `ASTA-403`–`ASTA-404` | `v2.1.0` | FastAPI REST API (`/api/v1/*`, JWT auth) + React/Vite Web UI + embedded Playwright trace/video playback. |
| **M4c** | `ASTA-405`–`ASTA-406` | `v2.2.0` | Opt-in GitHub/GitLab PR comments/checks + deduplicated Jira/GitHub/Linear bug ticket sync (`asta publish`). |
| **M5a** | `ASTA-501`–`ASTA-502` | `v2.3.0` | Responsive layout assertions, visual baseline diffs, and Chromium/Firefox/WebKit cross-browser matrix. |
| **M5b** | `ASTA-503`–`ASTA-504` | `v2.4.0` | Controlled mutation testing (`mutmut`/`Stryker`, real `mutation_score`) + sandboxed SMTP/WireMock/webhook service mocks. |
| **M5c** | `ASTA-505`–`ASTA-506` | `v2.5.0` | GraphQL, WebSocket, SOAP, gRPC adapters + async background job/queue consumer verification. |
| **M5d** | `ASTA-507`–`ASTA-510` | `v2.6.0` | DB migration/rollback & multi-persona seeds, IDOR/BOLA AuthZ matrices, bounded Locust & OWASP ZAP, and K8s/IaC policy checks. |
| **M6a** | `ASTA-601`–`ASTA-602` | `v2.7.0` | Android emulator & iOS simulator adapters with host capability fail-closed checks. |
| **M6b** | `ASTA-603`–`ASTA-604` | `v2.8.0` | Signed installer/PyPI/multi-arch worker distribution + legal sign-off + real upgrade/rollback & disaster-recovery drills. |
| **M6c** | `ASTA-605`–`ASTA-608` | `v2.9.0` | MicroVM isolation, PostgreSQL + S3 + distributed queue, multi-tenant OAuth/RBAC/encryption, Git OAuth intake, and Cloud KMS. |
| **M6d** | `ASTA-609`–`ASTA-610` | `v3.0.0` | Hybrid self-hosted runner / private staging tunnel + hosted/BYOK AI inference pool & tenant quota/billing launch readiness. |
