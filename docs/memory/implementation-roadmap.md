---
name: implementation-roadmap
description: Roadmap from M0 design freeze through M1 release candidate
metadata:
  type: project
---

# ASTA Implementation Roadmap

## Phase 0: M0 — Design/Contract Freeze

**Entry Criteria** (all must be met):
- All 15 TBD items resolved with owners and evidence
- All P0 backlog items have owners, estimates, and dependency reviews
- M0 decisions recorded as ADRs
- Every in-scope SRS requirement has a work item and verification artifact
- Content baseline updated to approved version
- Stakeholder approval recorded for PRD v0.9, SRS v0.9, TAD v0.9

**Exit Criteria** (Gate A and B pass):
- Requirements/design readiness: requirement IDs mapped; decisions recorded; approved support claims; schema and security boundaries reviewed
- Component contracts: invalid config has no side effects; adapter manifests and input/output schemas validate; approval freshness is enforced; evaluator goldens are deterministic
- Safe execution: deny-by-default network, exact target checks, read-only source, resource limits, no arbitrary commands, scoped secrets, cleanup on all exits, attack fixtures pass
- Release acceptance: full CLI journey; AI-off path; report reconciliation; restart/cancel/rerun; benchmark evidence; documented support and limitations

**Backlog Scope** (from ASTA_M1_CLI_IMPLEMENTATION_BACKLOG.md Section 9):
- ASTA-001–003, ASTA-020, ASTA-021, ASTA-040, ASTA-050, ASTA-060, ASTA-090

**Milestone**: M0 — Design/contract freeze

---

## Phase 1: M1a — Safe Skeleton

**Backlog Scope** (from backlog Section 5, milestone M1a):
- ASTA-010–012, ASTA-020–023, ASTA-030–032, ASTA-040–043, ASTA-050–053

**Goal**: CLI can intake/inspect/plan/review and persist state with AI off; no test project code runs yet. Config errors and missing authority have no side effects.

**Key Deliverables**:
- Supported local development setup (ASTA-010)
- Reproducible dependency and tool inventory (ASTA-011)
- Container image lifecycle and provenance (ASTA-012)
- CLI commands: project add, inspect, plan, approve (ASTA-020–022)
- Multi-channel scope input normalization (ASTA-022)
- CLI confirmation and approval interaction (ASTA-023)
- Local-folder project intake and provenance (ASTA-030)
- Safe static project inspection (ASTA-031)
- Register initial capability set and applicability states (ASTA-032)
- Versioned normalized taxonomy model (ASTA-040)
- Deterministic planner within user-approved scope (ASTA-041)
- Recommendation review and exact approval binding (ASTA-042)
- Language-boundary decision per check (ASTA-043)

**Exit Criteria**: CLI can intake/inspect/plan/review with AI off; no test execution yet

**Milestone**: M1a — Safe skeleton

---

## Phase 2: M1b — Isolated pytest Vertical Slice

**Backlog Scope** (from backlog Section 5, milestone M1b):
- ASTA-060–061, ASTA-063, ASTA-070–074, ASTA-080–081

**Goal**: A known Python fixture can run approved pytest in the worker and produce deterministic statuses; isolation Gate C passes before execution is exposed as supported.

**Key Deliverables**:
- Approve adapter manifest and output schemas (ASTA-060)
- Implement existing pytest execution adapter (ASTA-061)
- Map adapter output into canonical attempt states (ASTA-062)
- Implement disposable isolated execution worker (ASTA-070)
- Implement deny-by-default egress enforcement (ASTA-071)
- Enforce resource and output limits (ASTA-072)
- Verify worker cancellation, timeout, crash recovery, and cleanup (ASTA-073)
- Pass adversarial isolation and target-boundary acceptance suite (ASTA-074)
- Implement deterministic expectation and result evaluator (ASTA-080)
- Implement exact retry/flaky/timeout/overall verdict rules (ASTA-081)

**Exit Criteria**: Known Python fixture runs approved pytest in worker; Gate C (isolation) passes

**Milestone**: M1b — Isolated pytest vertical slice

---

## Phase 3: M1c — API Checks and Reports

**Backlog Scope** (from backlog Section 5, milestone M1c):
- ASTA-062, ASTA-071–072, ASTA-082, ASTA-090–093

**Goal**: Authorized OpenAPI API check runs through approved target policy; Markdown/JSON domain and consolidated reports validate and redact data.

**Key Deliverables**:
- Implement OpenAPI API-check adapter (ASTA-062)
- Enforce deny-by-default egress (ASTA-071)
- Enforce resource and output limits (ASTA-072)
- Approve report JSON schema and artifact contract (ASTA-090)
- Compose one report for each selected domain and one consolidated report (ASTA-091)
- Write Markdown and versioned JSON reports safely (ASTA-092)
- Add conditional JUnit XML output for pytest-compatible CI use (ASTA-093)

**Exit Criteria**: Authorized OpenAPI API check runs through approved target policy; reports validate and redact data

**Milestone**: M1c — API checks and reports

---

## Phase 4: M1d — M1 Release Candidate

**Backlog Scope** (from backlog Section 5, milestone M1d):
- ASTA-100–113

**Goal**: Full journey and reliability/security/compatibility evidence passes; M1 support matrix, install guide, limitations, and release claims approved.

**Key Deliverables**:
- Ensure complete AI-off workflow (ASTA-100)
- Add bounded local-model gateway after provider configured (ASTA-101)
- Implement natural-language selection normalization and confirmation (ASTA-102)
- Build representative Python/API bug-garden fixtures (ASTA-110)
- Run full M1 CLI acceptance journey (ASTA-111)
- Close M1 quality, security, compatibility, privacy, and license evidence (ASTA-112)
- Define release install/upgrade/uninstall and data-retention instructions (ASTA-113)

**Exit Criteria**: Full journey succeeds AI-off; M1 support matrix, install guide, limitations, and release claims approved

**Milestone**: M1d — M1 release candidate

---

## Release Gate (M1)

**Release Rule** (from backlog Section 5, item 178):
> If the execution isolation/egress gate fails, do not ship project-code execution as enabled. Ship only a clearly labeled read-only analysis/plan/report capability if that mode independently meets its acceptance criteria; otherwise block M1 release.

**M1 Release Status (`v1.0.0`)**:
- M1a–M1d core CLI, Docker isolation, API checks, and reporting completed (`ADR-035`)
- Extra M1d+ items landed in `v1.0.0`: `asta test`, `asta init`, `asta suggest`, `asta draft` (AI-free), `asta diff`, HTML/JUnit/SARIF/CSV/PDF exports, `--ci-mode`, and `polycalc/` demo
- Unwired scaffolds awaiting M2a: `SidecarManager`, 5 multi-language adapters (`jest`, `go_test`, `junit`, `dotnet_test`, `playwright`), and `evaluate_quality_gates()`
- Baseline hygiene/defect snapshot to clear in `M2a-Pre`: non-Docker suite `270 passed, 5 skipped`, `51` ruff diagnostics (including `runner.py` `progress_cb` `NameError`, `F811`/`F822`/`F821`), `2,029` pytest warnings, and `asta test`/`run`/`init` flag & `asta.toml` fixes

---

## Phase 5: M2 — Baseline Stabilization, Multi-Language Core, QA Oracles & Gated AI (`v1.0.1`–`v1.4.0`)

**Authoritative Backlog:** [`docs/planning/milestones/ASTA_M2_M6_IMPLEMENTATION_BACKLOG.md`](../planning/milestones/ASTA_M2_M6_IMPLEMENTATION_BACKLOG.md)

### M2a-Pre (`v1.0.1`) — Baseline Bugfixes & Hygiene Gate (`ASTA-200A`–`ASTA-200D`)
- Fix sidecar cleanup `progress_cb` `NameError` in `asta/worker/runner.py`
- Fix `asta test` / `asta run` dropped flags (`--fail-fast`, `--timeout`, `--keep-artifacts-on-fail`), `_auto_init()` ownership handling, full report project metadata, and align `asta init` to emit schema-v1 `asta.toml`
- Clear all 51 `ruff` diagnostics (`AstaGroup` duplicate, `manifest.py` `__all__`, adapter `Path`/`Dict` imports, bare `except:`)
- Eliminate 2,029 pytest deprecation/collection warnings and close `D-11` automated 7-day backup pruning + live Windows keyring test (`NFR-SEC-003`)

### M2a (`v1.1.0`) — Plumbing, Infra Sidecars, Dependency Cache & Multi-Language (`ASTA-201`–`ASTA-204`)
- Fix & wire app sidecar config, internal network attachment, and container-internal health probing
- Wire `SidecarManager` (`postgres`, `redis`, `mysql`, `kafka`) with `--service-sidecar` and ephemeral writable DB mounts
- Persist project-scoped dependency caches (`.asta/env_cache/`) mounted `:ro` during execution
- Enable Jest/Vitest, Go, JUnit, .NET, and Playwright adapters with ASTA-hardened language worker images + scoped Playwright browser egress proxy; verify end-to-end on `polycalc/`

### M2b (`v1.2.0`) — Coverage, E2E Media, Diff Scoping, Auth Sessions & Scanners (`ASTA-210`–`ASTA-214`)
- Collect real line/branch coverage (`pytest-cov`, Jest/Vitest/Go/JaCoCo/.NET) and render coverage deltas in `report.json` / `asta diff`
- Ingest Playwright failure screenshots, traces, and `axe-core` accessibility results into `.asta/artifacts/by_hash/` and `report.html`
- Activate `--changed-since` git-diff regression scoping (`FR-INS-007`) with `--full-suite` fallback
- Wire static SAST, secrets, and dependency vulnerability scanners (`Semgrep`, `Bandit`, `Gitleaks`, `pip-audit`, `OSV-Scanner`)
- Add authenticated session / Playwright `storageState` and dynamic token-exchange handoff (`ASTA-214`)

### M2c (`v1.3.0`) — Context/Oracle Ingestion, Tiered AI Gateway & MCP (`ASTA-220`–`ASTA-225`)
- Build deterministic `SymbolContextExtractor` (Python `ast` first; optional `tree-sitter` later)
- Add URL-only black-box intake (`asta project add <url> --black-box`) and live Playwright DOM/form/ARIA crawler (`ASTA-224`)
- Add PRD/ticket/acceptance-criteria ingestion (`RequirementOracle`, `ASTA-225`)
- Implement tiered `LLMClient` (`httpx` + `CredentialResolver` + `AuditFacade.ai_model_invoked`), Ollama-first (`qwen2.5-coder` / optional `qwen2.5vl`) with remote frontier models off by default and opt-in payload preview (`ADR-028`/`ADR-030`)
- Add natural-language scope selection normalization (`ASTA-102`) and Phase 2 MCP server (`apps/mcp/server.py`, `IF-MCP-001`)

### M2d (`v1.4.0`) — 4-Step AI Test Case Creation & M2 Proof Gate (`ASTA-230`–`ASTA-233`)
- Implement 4-step `asta draft --ai` pipeline (context + oracles -> JSON scenario matrix -> parametrized pytest/Vitest/Playwright test cases + synthetic data matrices under `--focus` -> syntax/assertion gate) writing strictly to `.asta/drafts/<plan_hash>/`
- Bind draft file SHA-256 hashes in `ApprovalBinding`, mount `/workspace/drafts:ro`, and require explicit `--allow-ai-drafts` on `asta test`
- Pass prompt-injection, AI-off parity, and AI-on vs. AI-off benchmark gates

---

## Phase 6: M3 — Autonomous QA Agent Loops (`v1.5.0`–`v1.8.0`)

### M3a (`v1.5.0`) — Bounded Self-Healing Loop (`ASTA-301`–`ASTA-302`)
- Implement `asta heal` (`SelfHealingEngine`) bounded by `max_attempts=3`, wall-clock, and token budget, scoped by default to `AttemptStatus.ERROR` (imports, syntax, fixtures) inside `.asta/drafts/`
- Enforce AST assertion-integrity and anti-mocking guardrails (block assertion weakening or mocking out target modules unless `--allow-assertion-update` is passed)

### M3b (`v1.6.0`) — Exploratory Browser Agent & Follow-Up Loop (`ASTA-303`–`ASTA-304`)
- Add bounded exploratory browser agent (`asta explore`) capturing console/network/a11y/layout issues and emitting candidate Playwright regression tests into `.asta/drafts/`
- Implement iterative `Observe → Propose Next Plan` recommendation proposals requiring explicit approval

### M3c (`v1.7.0`) — Root-Cause Failure Triage, Bug Cards & Explanations (`ASTA-305`–`ASTA-306`)
- Group cascading cross-layer failures into root causes while retaining 100% of raw evidence links (`FR-AN-001`)
- Emit per-bug Markdown/JSON issue cards and evidence-cited AI explanations (`FR-AI-007`)

### M3d (`v1.8.0`) — Branch-Isolated Source Fix Mode (`ASTA-307`–`ASTA-308`)
- Add opt-in branch-isolated `asta fix` (`FR-CONF-003`/`004`) patching confirmed app bugs in a separate worktree/branch and re-running impacted checks in `DockerSandbox`

---

## Phase 7: M4 — Platform Scale, Interfaces & Team Integrations (`v2.0.0`–`v2.2.0`)

### M4a (`v2.0.0`) — Parallel Single-Host Worker Pool (`ASTA-401`–`ASTA-402`)
- Lift `max_workers = 1` with per-check worker leases, isolated scratch dirs, dynamic sidecar ports, and leak-free concurrent cleanup

### M4b (`v2.1.0`) — FastAPI REST API & React/Vite Web UI (`ASTA-403`–`ASTA-404`)
- Implement FastAPI REST API (`/api/v1/*`, local JWT auth) and React/TypeScript/Vite Web UI + embedded Playwright trace/video playback

### M4c (`v2.2.0`) — PR Comments & Jira/GitHub/Linear Sync (`ASTA-405`–`ASTA-406`)
- Add opt-in GitHub/GitLab PR comments/checks (`--ci-mode`) and deduplicated Jira/GitHub/Linear bug ticket sync (`asta publish`)

---

## Phase 8: M5 — Full QA Domain & Protocol Coverage (`v2.3.0`–`v2.6.0`)

### M5a (`v2.3.0`) — Visual Regression & Cross-Browser Matrix (`ASTA-501`–`ASTA-502`)
- Responsive layout/overflow checks, visual baseline diffing, and Chromium/Firefox/WebKit cross-browser execution

### M5b (`v2.4.0`) — Mutation Testing & Service Mocks (`ASTA-503`–`ASTA-504`)
- Controlled mutation testing (`mutmut`/`Stryker`, real `mutation_score`) and sandboxed SMTP/WireMock/webhook stub sidecars

### M5c (`v2.5.0`) — Non-REST Protocols & Async Workers (`ASTA-505`–`ASTA-506`)
- GraphQL, WebSocket, SOAP, and gRPC adapters plus background queue/cron worker verification

### M5d (`v2.6.0`) — DB Integrity, AuthZ Security, Load, DAST & IaC (`ASTA-507`–`ASTA-510`)
- DB migration/rollback & multi-persona seeds, IDOR/BOLA AuthZ matrices, bounded `Locust` & `OWASP ZAP`, and K8s/Helm/Terraform/Dockerfile policy checks

---

## Phase 9: M6 — Mobile, Packaging & Multi-Tenant SaaS Completion (`v2.7.0`–`v3.0.0`)

### M6a (`v2.7.0`) — Mobile Device & Emulator Testing (`ASTA-601`–`ASTA-602`)
- Android emulator/ADB/Maestro-Appium adapter and macOS-gated iOS simulator harness

### M6b (`v2.8.0`) — Distribution Packaging & Upgrade Qualification (`ASTA-603`–`ASTA-604`)
- Signed installer/PyPI/multi-arch worker images + legal sign-off (`D-12`) + real upgrade/rollback & disaster-recovery drills

### M6c (`v2.9.0`) — Multi-Tenant Cloud Control Plane & MicroVM Isolation (`ASTA-605`–`ASTA-608`)
- `Firecracker`/`Kata` microVMs (`R-01`), PostgreSQL + S3/Blob `by_hash` + distributed queue, multi-tenant OAuth/RBAC/encryption, Git OAuth intake, and Cloud KMS/Vault

### M6d (`v3.0.0`) — Hybrid Runner, Hosted AI Pool & SaaS Launch (`ASTA-609`–`ASTA-610`)
- Hybrid self-hosted runner agent / private staging tunnel + hosted/BYOK GPU inference pool & tenant metering/billing hooks

---

*Roadmap updated to unify M0–M1d baseline with finalized M2–M6 (`a/b/c/d`) completion plan.*

---

*Roadmap updated to unify M0–M1d baseline with finalized M2–M3 execution plan.*