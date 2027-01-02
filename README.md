# ASTA — Autonomous Software Testing Platform (`v2.6.0` candidate)

ASTA is a local-first, user-directed testing platform that inspects projects statically, generates deterministic reviewable test plans, executes approved checks inside isolated Docker containers, evaluates results without AI verdicts, and produces evidence-backed reports.

- **Current Version:** `2.6.0` candidate (Milestones **M1 + M2a–M2d + M3a–M3d + M4a–M4c + M5a** implemented; **G1–G4 + M5b + M5c + M5d** merged; **M6a** mobile (Android emulator/Maestro + iOS host gate) and `asta doctor`/wheel thin slice implemented on `feat/m6a-mobile-doctor`, unmerged pending manual verification; Android emulator **not live-verified** until the M6a manual test, iOS unsupported without macOS + Xcode)
- **Runtime Baseline:** Windows 11 · Python `>= 3.12` (`.venv\`) · Docker Desktop / Linux containers (WSL2) · Node `>= 20` (optional for Web UI dev/build)
- **Documentation:** [Full Reference Overview](docs/reference/README.md) · [CLI User Guide (`v2.3.1`)](docs/reference/CLI_USER_GUIDE.md) · [All Commands Reference](docs/reference/ASTA_ALL_COMMANDS_REFERENCE.txt)
- **Agent Guides:** [CLAUDE.md](CLAUDE.md) · [AGENTS.md](AGENTS.md)

---

## Key Capabilities (`v2.3.1`)

- **Codebase Understanding (G1):** `asta understand` indexes the codebase (modules, symbols, routes, schemas, import/call graph, existing-test coverage; incremental, never executes target code, never writes into the repo) and extracts evidence-cited use cases (`file:line` citations + confidence; uncited = inferred). Deterministic candidates first, optional AI enrichment (citation-enforced), review via `asta usecases --show/--approve/--reject/--edit/--approve-all`, Web UI Use Cases page, API and MCP (`asta_understand`, `asta_list_use_cases`). Only approved use cases feed later test design (G2).
- **Test-Case Design (G2):** `asta cases` designs structured test cases (id, use case, type, level, technique — equivalence/boundary/decision-table/state-transition/error-guessing/checklist — steps/input, expected result, manual vs automated, evidence) from approved use cases only. User selects type/level/technique or accepts ASTA's proposed selection with reasons; invalid combinations are rejected with the rule named. Expected results trace to evidence/spec or are flagged inferred. Review via `asta cases --show/--approve/--reject/--edit/--approve-all/--export csv|md`, `asta plan --from-cases` (cases lead, checks are execution detail, approval hash covers case payload), Web UI Test Cases page, API and MCP (`asta_list_cases`, `asta_generate_cases`). Manual cases are a checklist, never fake-automated.
- **Test Code Generation + Approved Write-Back (G3):** `asta codegen` turns **approved** structured cases into executable pytest code (deterministic templates first for Python api/unit cases — FastAPI `TestClient` / indexed symbols and schemas; opt-in AI generation only for template-declined cases, symbol- and assertion-strength-validated with labelled fallback). Generation writes only under `.asta/projects/<id>/codegen/`. Inferred expected results get weak, labelled assertions only (status class / no-5xx / shape / finite result — never an invented result value); `asta cases --edit TC-xxx --expected "..." --confirm-expected` vouches for an expected result and unlocks concrete assertions. Review with `--list/--show/--diff/--approve/--reject/--approve-all/--export patch` (approval binds to the bundle content hash), preview-run in the Docker sandbox with `--run`, then `--apply` writes the approved **new files only** on a new `asta/generated-tests-<date>-<hash>` branch in the target repo (never the current branch, dirty/conflicting paths refuse, original branch restored, re-apply is a no-op); `--apply --pr` additionally pushes and opens a PR through the integrations allowlist policy (no auto-merge). `asta plan --from-cases` then maps cases to their generated `file::test_name` nodes (bound into the plan approval hash) and `asta run` reports per-case results. Manual/rejected/proposed/stale cases never generate code. Web UI **Generated Tests** page (diff + approve/reject + explicit-confirm apply), API `/api/v1/projects/{id}/codegen…` (deterministic generation; apply requires `{"confirm": true, "content_hash": …}`), MCP `asta_list_generated`/`asta_generate_code` (list/generate only — apply is never MCP-autonomous), shell `/codegen`.
- **Per-Test-Case Reporting, Defects, Retest/Regression (G4):** runs of a `--from-cases` plan produce a per-test-case report section (HTML + Markdown + JSON; CSV/JUnit/SARIF/PDF unchanged, JUnit stays the machine record) listing **every** approved case exactly once — title, use case, type/level/technique, preconditions, steps + inputs, expected result (flagged weak/`inferred` or user-confirmed), actual result, verdict (`passed`/`failed`/`error`/`skipped`/`manual`/`pending`/`not_executed`/`not_selected`), duration, failure detail, and evidence (node, check, citations). Pending/declined/manual/not-selected cases appear **with reasons**, never dropped; detail comes from the hash-bound plan snapshot (pre-G4 plans fall back to the current bundle and are labelled as such). Optional AI narrative (`asta report --ai`) is labelled advisory, grounded only in the deterministic rows, and dropped on any number mismatch. Failed/error cases deterministically create case-linked **defects** (`DEF-###`, deduped across runs, history preserved) via `asta defects` (`--list/--show/--export md/--close/--severity/--status/--run-id`; severity is a labelled suggestion until the user confirms it, `closed` is user-only, a later pass never auto-closes). `asta retest` reruns only the failed/error cases of a run (or one `--defect`), records `retest_passed`/`still_failing` + history, and refuses stale generated code with a re-plan notice. `asta plan --from-cases --regression --changed-since <ref>` (explicit ref required) selects changed-file-impacted + previously failed + open-defect cases with per-case reasons, lists unselected cases with reasons, and falls back to the full approved set with the reason stated on uncertainty. Surfaces: shell `/defects` + `/retest`, API `GET /api/v1/projects/{id}/runs/{run_id}/cases`, `GET /api/v1/projects/{id}/defects[/{defect_id}]`, `POST …/defects/{defect_id}/close|severity` (write scope; read-only tokens never mutate), Web UI RunDetail **Test Cases** table + **Defects** page (detail, Markdown export, severity confirm, close), MCP `asta_list_defects` / `asta_case_report` (read-only — close/severity/retest stay CLI/UI). No surface can change a verdict; G4 writes nothing into the target repo.
- **Mutation Testing + Service-Mock Sidecars (M5b, unmerged):** opt-in mutation technique (`asta plan --types unit --techniques mutation --mutation-paths backend/app.py --mutation-max-mutants 200 --mutation-timeout-seconds 600 --mutation-per-mutant-timeout-seconds 60`) runs mutmut (Python) / StrykerJS (JS/TS, capability-gated) inside the Docker sandbox on a copy — source tree unchanged, scope/caps hash-bound. A real run replaces `mutation_score=not measured` with `killed/(killed+survived)` (timeouts/no-coverage reported separately, never folded in), enforces the `[quality_gates] mutation_threshold` gate, lists survivors with diffs in HTML/Markdown/JSON reports, and proposes a suggested test case per survivor (expected flagged inferred; survivor ≠ product defect, no auto-defects). `asta mocks generate|list|show|approve|reject|edit` proposes deterministic HTTP stubs from G1 routes/OpenAPI (inferred bodies flagged, secrets scanned/redacted, user decisions preserved on regeneration); approved stubs run as `http_mock` sidecars (built-in stdlib stub server in `asta-worker:1.0`, optional labelled WireMock opt-in) on the isolated sandbox network only, injected as `ASTA_MOCK_<SERVICE>_URL`, bound into integration/API plans with `--requires-mocks <service> --mock-expect "GET /health"` (hash-bound, external/production targets rejected, egress disabled). The request journal is verified after the run: unstubbed or unmet expected calls fail the verdict, never silently pass; sidecars are cleaned up in `finally`. Surfaces: API mutation/mocks endpoints (write scope for mock review; read-only never mutates), Web UI run-detail Mutation + Mocks panels, Mocks page, plan-form options, MCP read-only `asta_mutation_results`/`asta_list_mocks`, shell `/mutation` + `/mocks`. Manual script: `docs/manual-test-script-m5b.md`. Rebuild worker images after upgrading (`docker build -t asta-worker:1.0 -f asta/worker/Dockerfile .`).
- **Mobile Testing + Doctor (M6a, unmerged):** opt-in approved spec files (`asta plan --mobile-check specs/mobile.json`, hash-bound spec + APK, caps steps<=200/timeout<=600s/screenshots<=50, credential references only, inferred cannot pass/fail) run Android Maestro journeys (launch/tap/input/swipe/assert/permission/airplane-mode/screenshot) on a headless emulator in `asta-worker-android:1.0` (pinned Android API 34 + Maestro 2.14.0, never a host/personal device, network isolated unless a declared sidecar), with screenshots + redacted logcat evidence, defects/retest via case_id, and environment failures labelled Error (not Failed). iOS checks report **unsupported** without macOS + Xcode simulator (never fake-passed). `asta doctor` checks Python/Docker/images/ports/disk/KVM/iOS gate with exact fix commands; `asta doctor --wheel` runs the wheel build smoke. Surfaces: API `/api/v1/projects/{id}/mobile` + `/api/v1/runs/{id}/mobile`, Web UI run-detail Mobile panel, MCP `asta_mobile_results` (read-only) + plan `mobile_checks`, shell `/mobile`. Manual script: `docs/manual-test-script-m6a.md`.
- **Project Intake & Discovery:** Local project folders (`--confirm-ownership`) and live URLs (`--black-box`); static language/framework/route/symbol extraction (`asta inspect --context`, `--spec`, `--crawl`) with `.asta.toml` schema v1 config.
- **Single-API AI, Self-Healing, Exploratory, Triage & Isolated Fix (`M2d`–`M3d`):** Optional `asta ai setup` configures `.asta/ai.toml` for zero-flag `inspect`, `suggest`, `draft` (4-step pipeline + 6-category synthetic data factory + `--auto-heal`), `heal` (`ERROR`-only bounded repair in Docker with AST assertion-integrity and anti-mocking guardrails, halting immediately on `APP_BUG`), `explore` (bounded Docker Playwright explorer capturing findings, traces, and signed candidate `.spec.ts` drafts with `Inconclusive` verdict), `plan --propose-next` (proposing follow-up checks strictly as `Pending` recommendations until `--approve-recommendation`), `report` (cross-layer root-cause triage clusters, per-bug `bug-cards` Markdown/JSON exports, and evidence-cited `inferred` explanations that reject nonexistent artifact IDs), and opt-in `fix --allow-source-fix` (branch-isolated `app_bug` patches leaving the primary checkout untouched with Docker regression-gated `--export`), with `--no-ai` opt-out and `--replay` AI bypass.
- **Plan & Approval Binding:** Scope-, `--changed-since`-, and `--include-drafts`-filtered plans with revision, SHA-256 content & draft bundle hashes, and exact human approval binding (`asta plan`, `asta approve`, `asta test --allow-ai-drafts`), plus named plans.
- **Docker-Isolated Execution (`asta run`, `asta test`, `asta rerun`):**
  - Python (`pytest`), OpenAPI (`schemathesis`), HTTP assertions (`httpx`)
  - Polyglot support: JS/TS (`vitest`/`jest` with `:ro` preload), Go (`go test`), Java (`junit`), .NET (`dotnet test`)
  - Security scanners (`semgrep`, `bandit`, `gitleaks`, `pip-audit`, `osv-scanner`), Playwright cross-browser UI/accessibility (`chromium`, `firefox`, `webkit`, `axe-core`) & black-box auditing, deterministic multi-viewport responsive layout audit (`--responsive`, `--viewports`, `--themes`) & visual regression diffing (`--visual`, `--visual-threshold`, `[visual]`, `asta baseline list|approve|delete`), app + infra service sidecars, line/branch coverage & `[quality_gates]`
- **Deterministic Evaluation, Reporting & Interfaces:** AI-free verdicts (`asta/evaluator.py`), SHA-256 content-addressed artifacts + `--replay` (`json`, `markdown`, `html` with embedded offline Playwright screenshot/video/trace timeline viewer and Baseline/Actual/Diff visual regression viewer, `junit`, `sarif`, `csv`, `pdf`), run diffs (`asta diff`), interactive Rich/`prompt_toolkit` shell (`asta` / `asta ui`), Phase 2 MCP stdio server (`asta mcp serve` / `apps/mcp/server.py`), local FastAPI `/api/v1/*` REST API + React/TypeScript/Vite Web UI (`asta serve` or `uvicorn apps.api.app:app` + `apps/web/`, HS256 JWT auth, project-scoped artifact ACLs, SSE live progress), and explicit opt-in CI/CD publishing (`asta publish pr` / `asta publish issues` for deduplicated GitHub/GitLab PR comments, annotations, commit status gates, and Jira/GitHub Issues/Linear bug-ticket sync via `CredentialResolver` + `SecretRedactor`).

---

## Quickstart (Windows PowerShell)

```powershell
uv sync --extra dev --extra api
# Note: a uv-managed .venv has no pip — always install via `uv sync`,
# never `python -m pip install` (fails with "No module named pip").

docker build -t asta-worker:1.0 -f asta/worker/Dockerfile .
.\.venv\Scripts\python.exe -m asta.cli --help
```

Optional REST API & Web UI (`M4b`):

```powershell
uv sync --extra api
cd apps\web; npm install; npm run build; cd ..\..

# Single-process (serves /api/v1/* and built apps/web/dist/ on 127.0.0.1:8000):
.\.venv\Scripts\python.exe -m asta.cli serve

# Or split dev servers:
.\.venv\Scripts\python.exe -m uvicorn apps.api.app:app --host 127.0.0.1 --port 8000 --reload
cd apps\web; npm run dev
```

Run tests and lint from repo root:

```powershell
$testBase = Join-Path $env:TEMP ("asta-tests-" + [guid]::NewGuid().ToString("N"))
.\.venv\Scripts\python.exe -m pytest -q -o addopts= -p no:cacheprovider --basetemp $testBase
uv run --no-sync ruff check asta/ tests/
```

### Manual-testing notes (Windows)

- **PowerShell comma trap:** quote comma-separated lists — `--types "unit,integration"`.
  Unquoted, PowerShell splits them into separate arguments and the CLI errors.
- **Inspect context flag** is `asta inspect <path> --context` (not `--include-context`).
- **PolyCalc black-box target:** Vite binds `localhost` (IPv6 `::1`) by default, so
  `http://127.0.0.1:3000` refuses connections. Start it pinned to IPv4:
  `cd polycalc\frontend; npm run dev -- --host 127.0.0.1`.
- **Gemini models:** older models (e.g. `gemini-2.5-flash`) may be listed by the API
  but discontinued for `generateContent` (404). Use a current model such as
  `gemini-3.5-flash` and verify with `asta ai setup ... --verify`.

See [docs/reference/README.md](docs/reference/README.md) and [docs/reference/CLI_USER_GUIDE.md](docs/reference/CLI_USER_GUIDE.md) for full setup, worker Dockerfiles, and CLI examples.
