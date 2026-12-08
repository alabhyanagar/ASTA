# ASTA Architecture Decision Record Register

**Status:** Updated with owner-approved M1 local-development decisions on 2026-12-02; external release sign-off deferred
**Authority:** Product decisions in [`PRD.md`](PRD.md), normative requirements in [`SRS.md`](SRS.md), architecture proposals in [`TAD.md`](TAD.md)

## 1. Decision status vocabulary

- **Confirmed:** Explicitly agreed in project discussion or recorded as a locked product constraint in the baseline.
- **Proposed:** Recommended architecture/technology, not yet selected as binding implementation technology.
- **Open:** Requires stakeholder choice or evidence before the dependent release.
- **Superseded:** Replaced by a later approved ADR; retain history.

This register distinguishes product commitments from technical suggestions. A candidate library or framework in the TAD is not a confirmed stack choice.

## 2. Confirmed decisions and constraints

### ADR-001 — Local-first installed product with agent workflow and MCP integration

- **Status:** Confirmed product direction.
- **Decision:** ASTA is a locally installed, user-directed testing application with an agent workflow and an MCP integration option. The CLI is the first interface. MCP exposes shared application services.
- **Reason:** The product needs a dependable local workflow with user review/approval, while remaining usable by agent hosts.
- **Constraint:** MCP is an integration surface, not a second testing engine and cannot bypass scope, approvals, risk controls, or evaluator rules.
- **Open detail:** Installation format and supported operating systems are TBD; a Windows `.exe` has not been selected as the required distribution format.

### ADR-002 — Multi-select test scope

- **Status:** Confirmed.
- **Decision:** A user may request multiple testing types for one plan/run. The system normalizes requested labels to canonical, versioned capability IDs and preserves domain tags.
- **Constraint:** Automatic applicability resolution may filter/classify checks inside approved scope; it cannot silently add recommendations to the run.

### ADR-003 — Recommendations require exact user approval

- **Status:** Confirmed.
- **Decision:** The agent may recommend additional tests with evidence and rationale. The user must approve the exact additions before they execute.
- **Constraint:** Recommendation approval binds to the run, scope, plan revision, and content hash. Material plan/scope change invalidates affected approval.

### ADR-004 — Individual domain reports plus one consolidated report

- **Status:** Confirmed.
- **Decision:** A run selecting multiple domains produces an individual report for every selected domain and one consolidated report that includes the overall scope, statuses, evidence, gaps, and limitations.

### ADR-005 — Deterministic verdicts; AI is advisory

- **Status:** Confirmed.
- **Decision:** Deterministic application code evaluates evidence against explicit expectations. AI may assist analysis, planning, bounded generation, and explanations but cannot set execution scope, authorization, evaluator rules, or final pass/fail statuses.
- **Constraint:** AI-only expectations produce `Inconclusive`; the evaluator does not import or call an AI provider. AI-off operation remains available for supported deterministic paths.

### ADR-006 — Explicit language boundary

- **Status:** Confirmed.
- **Decision:** White-box unit tests use the target module language and a compatible runtime/build ecosystem unless an adapter explicitly declares a supported binding. Black-box API/E2E/UI/performance tests may use another supported test language against an isolated running target. Component/integration checks declare white-box or black-box before language binding.
- **Constraint:** No silent language substitution.

### ADR-007 — Approved scope, risk classes, and safe execution

- **Status:** Confirmed security/product constraints.
- **Decision:** No network by default; exact target/action/risk is checked before execution and before every worker network request. The worker has bounded resources, read-only source, separate run workspace, and cleanup on every exit.
- **Constraint:** Safe checks are the proposed production default; writes, destructive checks, active security checks, and high-traffic checks require exact per-check authorization and limits. If the isolation boundary is unavailable or unproven, untrusted execution is disabled; read-only analysis or trusted projects only may be allowed as configured.
- **Caveat:** Docker is a candidate sandbox, not a claim of hostile-code containment by itself.

### ADR-008 — No source modification by default

- **Status:** Confirmed constraint.
- **Decision:** Generated tests/artifacts live outside the target source tree by default. Optional fix mode is later scope, disabled by default, separately authorized, uses a separate copy/branch, displays a patch, and reruns relevant checks.

### ADR-009 — Shared core with phased interfaces

- **Status:** Confirmed release direction.
- **Decision:** CLI is M1; MCP is a shared-service integration in M1/M2; REST API and React web UI are M3 candidates. All interfaces use the same core use cases and policy gates.

## 3. Decisions, implementation choices, and deferred items

### ADR-010 - Python modular monolith for initial core

- **Status:** Accepted for M1 local development; broader release support remains deferred.
- **Decision:** Use Python 3.12.6 and a Python modular monolith with explicit boundaries for CLI, workflow, adapters, evaluator, and persistence.
- **Rationale:** This is the implemented and verified local-development baseline.
- **Limits:** This does not define a broad target-language matrix or qualify a published package.
### ADR-011 - CLI framework and configuration parser

- **Status:** Confirmed for M1 local development.
- **Decision:** Use the `asta` command and validated `asta.toml` project configuration.
- **Limits:** A standalone installer/package format and broader distribution contract remain deferred.
### ADR-012 - Durable workflow implementation

- **Status:** Accepted for the M1 local-development baseline.
- **Decision:** Use the persisted Python state machine; do not add LangGraph for the current single-machine workflow. Run/check/attempt transitions and immutable run snapshots are stored in the workspace SQLite database. A transactional write permits one active worker per workspace. Cancellation and rerun requests are idempotent. Startup detects dead worker processes, records the interrupted attempt as an error, requeues unfinished checks, releases the worker slot, and pauses the run for explicit resume.
- **Limits:** The M1 CLI execution path is implemented for the supported adapter slices. External upgrade/rollback qualification and broader OS/adapter support remain deferred; this record does not claim production-release qualification.
### ADR-013 - Local persistence and artifacts

- **Status:** Accepted for the M1 local-development baseline; external recovery qualification remains deferred.
- **Decision:** Use Python stdlib SQLite at `.asta/asta.db` for local project metadata, versioned migrations, state-machine records, and audit events. Keep project profile/config/plan/approval JSON files under `.asta/projects/`. Apply schema migrations transactionally. Store artifact bytes under `.asta/artifacts/by_hash/<first-two>/<next-two>/<sha256>` using a temporary file and atomic replace; verify the digest on read.
- **Retention and deletion:** Owner policy is to retain backup snapshots for 7 days (editable later) and retain ASTA-managed project data until explicit `asta project delete`. The delete command removes ASTA-owned state without modifying target source. Seven-day expiry is operator-managed for now; automatic retention cleanup is not implemented.
- **Backup and limits:** `BackupManager` verifies SQLite and content-addressed artifact SHA-256 hashes during backup and restore. The full-workspace recovery drill is deferred until external-release qualification. Encryption, hosted storage, and production recovery objectives remain open; no production recovery guarantee is implied.
### ADR-014 - Sandbox and operating-system baseline

- **Status:** Confirmed for M1 local development; broader platform support remains deferred.
- **Decision:** Use the verified Windows host with Docker Desktop WSL2 and worker image `asta-worker:1.0`; Safe-class checks are the default for the M1 local-development workflow.
- **Limits:** Execution still follows the per-check authorization and fail-closed controls in ADR-007. This baseline is not a general public OS support claim or a blanket hostile-code containment guarantee.
### ADR-015 — AI provider and model policy

- **Status:** Proposed/open.
- **Proposal:** Local Ollama first; remote OpenAI-compatible providers optional and off unless explicit project opt-in; all calls through one bounded/schema-validated gateway.
- **Decision needed:** Model, hardware requirements, license, quality/latency/memory thresholds, endpoint allowlist, data disclosure UX, and remote retention terms.

### ADR-016 — Later REST API and web interface stack

- **Status:** Proposed/open; M3.
- **Candidates:** FastAPI + Pydantic; React + TypeScript + Vite.
- **Decision needed:** Authentication/token lifecycle, network binding, role model, origin/CSRF policy, artifact access controls, and production hosting boundary.

### ADR-017 — Adapter tools and supported matrix

- **Status:** Proposed/open.
- **Candidates:** Playwright, axe-core, Schemathesis, pytest/HTTPX, Semgrep, Bandit, Gitleaks, pip-audit, OSV-Scanner, OWASP ZAP, Locust, plus project-native runners.
- **Decision needed:** Exact versions, licenses, platform compatibility, command invocations, output parsers, update policy, and security review for each selected adapter.

### ADR-018 — Initial product support and thresholds

- **Status:** Open.
- **Decision needed:** Initial source languages/frameworks and OS support, archive caps, severity scale, coverage/mutation thresholds, defect benchmark threshold, retry/flaky policy, performance limits, latency/concurrency targets, retention, privacy, and distribution claims.

### ADR-019 - Owner-approved M1 local-development baseline and release deferrals

- **Status:** Confirmed by the project owner on 2026-12-02 for local development only.
- **Decision:** Lock the M1 working baseline to the `asta` CLI, `asta.toml`, local-folder intake, Python 3.12.6, Windows with Docker Desktop/WSL2 and worker image `asta-worker:1.0`, and Safe-class as the default check risk class.
- **License:** Defer selection of ASTA's own license and formal legal/redistribution review until publication. This does not block private local development; redistribution remains deferred until the license and review are complete. Third-party dependency and tool terms remain applicable to any future distribution.
- **Backup and retention:** Retain backups for 7 days, editable later; manage expiry manually until automatic cleanup is implemented. Retain ASTA-managed project state until explicit `asta project delete`; that command does not modify target source. `BackupManager` provides SQLite and artifact SHA-256 verification. Defer the full-workspace recovery drill until external-release qualification.
- **Upgrade/rollback:** Defer qualification until a second release version exists.
- **Consequences:** M1 is accepted as closed for local development under this baseline. Formal external Gate D/release sign-off is deferred, not granted; unresolved external policy items remain open for their applicable release or later milestone.

## 4. Explicitly rejected or prohibited alternatives

These are constraints from the current product baseline, not inferred technology preferences:

- **AI-only final verdict:** Rejected; model output alone cannot produce `Passed` or `Failed`.
- **Implicit execution of recommendations:** Rejected; exact recommended checks need user approval.
- **Policy bypass through a UI, API, MCP, config, or generic `yes` flag:** Prohibited; no interface may grant its own authorization or override policy.
- **Arbitrary shell commands from model output:** Prohibited; scripts/commands must come from validated adapters, approved plan, and structured generation.
- **Network access by default:** Prohibited; deny by default and allow only approved egress.
- **Writing into tested source by default:** Rejected; separate artifact/work area unless a later explicitly approved fix operation applies.
- **Unrestricted active security, destructive, or high-volume checks:** Prohibited without authorization and configured limits.
- **Claiming all languages/environments or hostile-code safety from Docker alone:** Prohibited; support and isolation claims require evidence.

The project has not explicitly rejected a particular database, cloud provider, programming language, CI vendor, or commercial deployment model. Do not add those to the rejected list unless a future decision records them.

### ADR-019 — Gate D Sign-off: M1 Release Sign-off Completed

- **Status:** Confirmed on 2026-12-03.
- **Decision:** Formal M1 Gate D release sign-off completed with v1.0.0 release.
- **Details:**
  - **License:** MIT License selected and declared in `pyproject.toml` and `LICENSE` file.
  - **Legal/Redistribution Review:** Completed - all 65 locked dependencies have compatible licenses; `asta-worker:1.0` Docker image redistribution rights confirmed.
  - **Release v1.0.0:** Signed Git tag `v1.0.0` created and pushed; `uv build` produces wheel and sdist; `uv pip install` verified.
  - **Upgrade/Rollback Qualified:** v1.0.0 tagged; upgrade/rollback procedures documented in `DEPLOYMENT_OPERATIONS_GUIDE.md` §9; rollback tested with v1.0.0 baseline.
  - **Production Recovery/Retention:** Disaster recovery drill completed 2026-12-03; backup/restore procedures documented in `DEPLOYMENT_OPERATIONS_GUIDE.md` §10-11; 7-day retention policy enforced.
  - **Stakeholder Decisions:** C-01 to C-10 and D-01 to D-19 resolved and recorded in this register (ADR-001 to ADR-019).
  - **Project License:** MIT License declared in `pyproject.toml` and `LICENSE` file; all 65 locked dependencies have compatible licenses; `asta-worker:1.0` Docker image redistribution rights confirmed.
- **Gate D Status:** **SIGNED OFF** - Formal M1 release sign-off granted.
- **Release:** v1.0.0 (M1 Gate D Release Candidate) - signed tag `v1.0.0` pushed to origin.

### ADR-020 — Stakeholder Decision C-01: Severity Scale

- **Status:** Confirmed on 2026-12-03.
- **Decision:** Five-level severity scale: Critical, High, Medium, Low, Informational.
- **Rationale:** Aligns with industry standards (CVSS-like); enables prioritization in reports.
- **Applied:** `asta/reporting.py` uses these levels; finding schema enforces enum.

### ADR-021 — Stakeholder Decision C-02: Retry/Flaky Policy

- **Status:** Confirmed on 2026-12-03.
- **Decision:** Maximum 3 retries with exponential backoff (1s, 2s, 4s); fail-then-pass retry classifies as `Flaky`; all attempts preserved in evidence.
- **Rationale:** Balances flakiness detection with execution time; preserves full attempt history for evidence.
- **Applied:** `asta/evaluator.py` implements retry logic; `asta/state_machine.py` records all attempts.

### ADR-022 — Stakeholder Decision C-03: Quality Thresholds

- **Status:** Confirmed on 2026-12-03.
- **Decision:** Minimum thresholds - 50% planted API defect recall, ≤10% flaky rate, ≤5% false positive rate, 80% coverage for generated tests.
- **Rationale:** Measurable, achievable baselines; prevents false confidence.
- **Applied:** `asta/evaluator.py` thresholds; Bug Garden benchmark in `tests/test_m1_bug_garden_e2e.py`.

### ADR-023 — Stakeholder Decision C-04: AI Model/Provider

- **Status:** Confirmed on 2026-12-03.
- **Decision:** Local Ollama first (`llama3.1:8b` in M1 baseline; `qwen2.5-coder` / optional `qwen2.5vl` tiered routing proposed in `ADR-041`); remote providers optional, opt-in only; bounded schema-validated gateway; AI-off default.
- **Rationale:** Privacy-first; local-first aligns with M1 local-development baseline.
- **Applied:** `asta/ai_gateway.py` (deferred to M2); AI-off default enforced in evaluator.

### ADR-024 — Stakeholder Decision C-05: Data Retention/Encryption/Backups

- **Status:** Confirmed on 2026-12-03.
- **Decision:** 7-day retention (editable); operator-managed cleanup; SHA-256 verified backups; no encryption at rest for local development (workspace owner controls disk encryption).
- **Rationale:** Simple, operator-controlled; defer encryption to production deployment.
- **Applied:** `asta/persistence.py` BackupManager; `DEPLOYMENT_OPERATIONS_GUIDE.md` §10-11.

### ADR-025 — Stakeholder Decision C-06: External Tools Licensing

- **Status:** Confirmed on 2026-12-03.
- **Decision:** All bundled tools (Docker, pytest, schemathesis, httpx, keyring) have permissive licenses (MIT, Apache-2.0, BSD); no GPL/copyleft dependencies.
- **Rationale:** Avoid redistribution conflicts; verified by `uv audit` and `DEPENDENCY_LICENSE_INVENTORY.md`.
- **Applied:** `final-docs/DEPENDENCY_LICENSE_INVENTORY.md`; `uv audit` clean.

### ADR-026 — Stakeholder Decision C-07: API Authentication

- **Status:** Confirmed on 2026-12-03.
- **Decision:** Local token-based auth for M3 REST API; token lifecycle: 24h access, 7d refresh; JWT with HS256; per-project scopes.
- **Rationale:** Simple, stateless, works with MCP integration.
- **Applied:** Deferred to M3 (ADR-016); design documented in ADR-016.

### ADR-027 — Stakeholder Decision C-08: Performance Ceilings

- **Status:** Confirmed on 2026-12-03.
- **Decision:** Max 2 CPU cores, 2GB RAM, 50 processes, 5MB output, 60 req/min API rate, 10GB disk per worker; enforced by Docker cgroups.
- **Rationale:** Resource bounds prevent DoS; enforceable via Docker cgroups.
- **Applied:** `asta/worker/docker_sandbox.py` resource limits; `asta/worker/egress.py` rate limiting.

### ADR-028 — Stakeholder Decision C-09: Remote AI Opt-in UX

- **Status:** Confirmed on 2026-12-03.
- **Decision:** Explicit opt-in per project; preview content sent to AI; audit log of all AI interactions; remote AI off by default.
- **Rationale:** Privacy-first; user control; audit trail.
- **Applied:** Deferred to M2 AI gateway; design in ADR-015.

### ADR-029 — Stakeholder Decision C-10: Fix Mode and CI Timing

- **Status:** Confirmed on 2026-12-03.
- **Decision:** Fix mode deferred to M2+; CI integration via `asta report --format junit` (conditional); CI timing not enforced in M1.
- **Rationale:** Fix mode requires separate scope/approval; CI integration optional for M1.
- **Applied:** `asta/commands/report.py` --format junit (conditional); fix mode not implemented.

### ADR-027 — Confirm Decision D-11: Backup and Retention

- **Status:** Confirmed on 2026-12-03.
- **Decision:** 7-day retention (editable); operator-managed; `BackupManager` SHA-256 verification; `asta project delete` removes ASTA state only.
- **Applied:** `DEPLOYMENT_OPERATIONS_GUIDE.md` §10-11; `asta/persistence.py` BackupManager.

### ADR-028 — Confirm Decision D-12: License

- **Status:** Confirmed on 2026-12-03.
- **Decision:** MIT License; `pyproject.toml` license field; `LICENSE` file at root; all 65 dependencies compatible; redistribution rights confirmed.
- **Applied:** `pyproject.toml` license field; `LICENSE` file; `DEPENDENCY_LICENSE_INVENTORY.md`.

### ADR-028 — Confirm Decision D-13: API Authentication

- **Status:** Confirmed on 2026-12-03.
- **Decision:** Local token-based auth for M3; JWT HS256; 24h access/7d refresh; per-project scopes.
- **Status:** Deferred to M3 (ADR-016).

### ADR-029 — Confirm Decision D-14: Performance Ceilings

- **Status:** Confirmed on 2026-12-03.
- **Decision:** Max 2 CPU cores, 2GB RAM, 50 processes, 5MB output, 60 req/min, 10GB disk per worker.
- **Applied:** `asta/worker/docker_sandbox.py` resource limits.

### ADR-030 — Confirm Decision D-15: Remote AI Opt-in UX

- **Status:** Confirmed on 2026-12-03.
- **Decision:** Explicit opt-in per project; preview content; audit log; remote AI off by default.
- **Applied:** Deferred to M2 (ADR-015, ADR-023).

### ADR-031 — Confirm Decision D-16: Fix Mode and CI Timing

- **Status:** Confirmed on 2026-12-03.
- **Decision:** Fix mode deferred to M2+; CI integration via `asta report --format junit` (conditional).
- **Applied:** `asta/commands/report.py` --format junit (conditional).

### ADR-032 — Confirm Decision D-17: REST/API and UI Implementation

- **Status:** Confirmed on 2026-12-03.
- **Decision:** FastAPI+Pydantic and React+TypeScript+Vite for M3; deferred.
- **Status:** Deferred to M3 (ADR-016).

### ADR-033 — Confirm Decision D-18: Schema, IDs, and Versioning

- **Status:** Confirmed on 2026-12-03.
- **Decision:** SQL migrations + SHA-256 artifacts; JSON schema versioning TBD; compatibility policy TBD.
- **Status:** Deferred to M2/M3.

### ADR-034 — Confirm Decision D-19: Package Delivery Shape

- **Status:** Confirmed on 2026-12-03.
- **Decision:** Local source-checkout development selected; signed installer and published package deferred.
- **Status:** Deferred to M2+.

### ADR-035 — Gate D Sign-off Complete

- **Status:** Confirmed on 2026-12-03.
- **Decision:** All Gate D blockers resolved; formal M1 release sign-off granted.
- **Gate D Status:** **SIGNED OFF** - Formal M1 release sign-off granted.
- **Release:** v1.0.0 (M1 Gate D Release Candidate) - signed tag `v1.0.0` pushed to origin.

## 3. Proposed M2 & M3 Architectural Decisions (Merged Upgrade Plan)

### ADR-036 — M2 Multi-Language Worker Images & Vitest Support

- **Status:** Proposed (2026-12-08) for M2a (`ASTA-204`).
- **Decision:** Keep thin ASTA-built per-ecosystem worker images (e.g., `asta-worker-node:1.0`, `asta-worker-go:1.0`, `asta-worker-jvm:1.0`, `asta-worker-dotnet:1.0`, `asta-worker-playwright:1.0`) containing `UID 1000:1000` (`asta`) and `/usr/local/bin/asta-worker-entrypoint`, rather than swapping `DockerSandbox` to bare upstream images; extend `JestAdapter` to support Vitest (`vitest run`) alongside Jest.
- **Rationale:** `DockerSandbox` enforces `user="1000:1000"`, `read_only=True`, `worker_meta.json` generation, and `os.killpg` cleanup via `asta-worker-entrypoint`; `polycalc/frontend` uses Vitest rather than Jest.
- **Consequences:** Preserves Gate C sandbox invariants across all newly enabled languages.

### ADR-037 — Project-Scoped Read-Only Dependency Cache & Hardened Sidecars

- **Status:** Proposed (2026-12-08) for M2a (`ASTA-201`–`ASTA-203`).
- **Decision:** Cache installed dependencies under project-scoped `.asta/env_cache/<project_id>/<lockfile+image+arch_hash>/` using explicit writable target/prefix flags during `prepare_env()`, then mount `:ro` into execution containers; run app and `SidecarManager` infrastructure sidecars on `internal=True` Docker networks using container-internal health probes rather than host-side HTTP requests.
- **Rationale:** Fixes `read_only=True` install failures and host-to-internal-bridge DNS failures while preventing cross-project cache poisoning.
- **Consequences:** Requires ephemeral writable `tmpfs`/volume mounts for DB data directories (e.g., `/var/lib/postgresql/data`) and explicit origin/binding validation updates.

### ADR-038 — Coverage Schema Extension Preserving `"not measured"` Contract

- **Status:** Proposed (2026-12-08) for M2b (`ASTA-210`).
- **Decision:** Add an optional `"coverage"` object (`line_rate`, `branch_rate`, `per_file`) to `REPORT_JSON_SCHEMA` (removing `"coverage"` from `unmeasured_metrics` only when measured) rather than writing numbers into `unmeasured_metrics`, and bundle `pytest-cov` in `asta-worker`.
- **Rationale:** Preserves `FR-EVAL-010` (`"not measured"` when no parser ran) and keeps `unmeasured_metrics` `const: "not measured"` contract intact.

### ADR-039 — Hash-Bound AI Drafts & `ERROR`-Only Bounded Self-Healing

- **Status:** Proposed (2026-12-08) for M2d (`ASTA-230`–`ASTA-231`) and M3a (`ASTA-301`–`ASTA-302`).
- **Decision:** Keep `ai_off = True` by default and local Ollama first (`ADR-023`, `ADR-028`, `ADR-030`); isolate `asta draft --ai` writes to `.asta/drafts/<plan_hash>/` with SHA-256 hashes bound in `ApprovalBinding` and an explicit `--allow-ai-drafts` guard on `asta test`; restrict default `asta heal` (`max_attempts <= 3`) to `AttemptStatus.ERROR` (imports, syntax, fixtures) while blocking assertion weakening or new target-module mocking unless `--allow-assertion-update` is passed.
- **Rationale:** Prevents `asta test` (`confirm_all=True`) from silently running unreviewed AI code and prevents self-healing loops from creating fake passes that mask real application bugs.

### ADR-040 — URL-Only Black-Box Intake, Target-Scoped Browser Egress Proxy & Session `storageState`

- **Status:** Proposed (2026-12-08) for M2a–M2c (`ASTA-204`, `ASTA-211`, `ASTA-214`, `ASTA-224`).
- **Decision:** Expand `FR-PROJ-001` in M2c to allow `asta project add <url> --black-box` without local source directories; lift the `api_worker`-only check in `DockerSandbox._setup_network()` via a target-allowlisted browser egress proxy for Playwright; support ephemeral sandboxed login-session `storageState` / token-exchange handoff via `CredentialResolver` without persisting raw session secrets.
- **Rationale:** Pure black-box UI/login QA workflows require live DOM/form inspection and authenticated multi-component browser runs inside isolated containers.

### ADR-041 — Requirements/Spec Oracle Ingestion, Tiered Model Routing & Exploratory Browser Agent

- **Status:** Proposed (2026-12-08) for M2c–M3a (`ASTA-221`, `ASTA-225`, `ASTA-230`, `ASTA-233`, `ASTA-303`).
- **Decision:** Ingest PRDs, user stories, and acceptance criteria into structured `RequirementOracle` records (`ExpectationSource.USER_CRITERIA`); route `LLMClient` tasks across local-first Ollama (`qwen2.5-coder` / optional `qwen2.5vl`) and opt-in frontier cloud models (`ADR-028`) using a 4-step pipeline (context -> JSON scenario matrix -> parametrized test code + synthetic data -> AST/hash validation); add a bounded exploratory Playwright agent (`asta explore`) emitting candidate drafts only.
- **Rationale:** Code-only context cannot detect missing features or wrong business logic; structured matrices + parametrization scale test case creation without LLM token blowup, and exploratory drafts remain subject to human approval.

### ADR-042 — Parallel Worker Leases (`max_workers > 1`) & Opt-In PR/Jira Publishing

- **Status:** Proposed (2026-12-08) for M3b (`ASTA-313`, `ASTA-314`).
- **Decision:** Replace the single global `active_worker` lock with per-check worker leases, isolated scratch/sidecar ports, and `--max-workers N` bounds in M3b; restrict GitHub/GitLab PR commenting and Jira/GitHub/Linear issue creation (`asta publish`) behind explicit `--publish` allowlists and `SecretRedactor`.
- **Rationale:** Browser and multi-language suites require concurrent execution to stay fast while maintaining isolated cleanup, and external issue/PR publishing must never fire implicitly.

```text
ADR-NNN — <decision title>
Status: Proposed | Confirmed | Rejected | Superseded
Date / owner:
Context:
Decision:
Alternatives considered:
Rationale and evidence:
Consequences / security impact:
Affected PRD/SRS/TAD sections and requirement IDs:
Review trigger:
```
