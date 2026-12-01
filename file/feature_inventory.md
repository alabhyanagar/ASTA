# Autonomous Software Testing Agent — Feature Inventory

**Status:** Product scope inventory; implementation has not started.  
**Date:** 2026-11-18

This list consolidates the accepted project features and the two testing-taxonomy diagrams. “Must-Have” describes the core product contract; it does not mean every adapter ships in the first MVP. “Later” features are accepted for phased development. A feature is available only when its required target, adapter, and execution capability are supported.

## 1. Product interaction and test scope

### Must-Have

- Multi-select testing domains and individual test types in a single run.
- Select tests through CLI flags, `.testagent.yaml`, or natural-language requests.
- Resolve all selection methods into one canonical, versioned scope.
- Allow per-type options, include/exclude rules, and reusable profiles.
- Show detected prerequisites and whether each selection is supported, partially supported, or unsupported.
- Explain unsupported selections; never silently omit or substitute them.
- Recommend additional test types with rationale, evidence, risk/cost, prerequisites, and expected evidence.
- Require explicit user approval before executing recommended scope additions.
- Keep the approved scope bound to the exact run and approved type IDs.
- Show natural-language interpretation and ask for confirmation when intent is ambiguous or scope changes.
- Respect runtime safety policy as the hard ceiling over CLI/config/profile preferences.
- Support interactive and non-interactive workflows; policy-required approvals cannot be bypassed by a generic yes flag.

### Later

- Web dashboard for selection, plan review, execution monitoring, and reports.
- Reusable team profiles and richer policy management.
- Git provider integrations and richer monorepo support.
- Requirement and issue tracker imports.

## 2. Repository understanding and change analysis

### Must-Have

- Local repository/project intake and root detection.
- Detect languages, frameworks, build systems, package manifests, dependencies, and existing test suites.
- Read-only static repository analysis; do not execute application code during analysis.
- Parse source structure, symbols, signatures, imports, calls, routes, and relationships using Tree-sitter/AST or native parsers.
- Build dependency/reference graph and ranked RepoMap for relevant context selection.
- Discover API specifications/routes, database schemas/migrations, and CI configuration where available.
- Use bounded, token-aware context assembly with source evidence references; do not dump the entire repository.
- Exclude configured paths, VCS internals, binaries, generated outputs, and secrets from analysis/context.
- Handle malformed files and incomplete analysis with explicit partial status.
- Detect existing tests and avoid unnecessary duplicates.

### Accepted later capabilities

- Change-aware testing from Git diffs to affected symbols, callers, and tests.
- Regression impact analysis with confidence/rationale and full-suite option.
- Historical failure learning to prioritize tests, conditioned on compatible revision/environment evidence.
- Supplemental semantic retrieval/vector search; structural analysis remains the primary source of truth.
- Richer cross-repository and monorepo dependency analysis.

## 3. Taxonomy and testing catalogue

### Canonical testing domains and types

| Domain | Feature types included |
|---|---|
| Functional and behavior | Unit, component, integration, system, end-to-end (E2E), UI, acceptance/UAT, alpha, beta, exploratory support, installation, configuration, smoke, sanity, regression, user journey, business flow, release validation. |
| Frontend and experience | UI, component, visual, accessibility, usability, responsive, cross-browser/browser compatibility, user interaction, form validation, navigation, session, frontend security, frontend performance. |
| API and service | API behavior, REST, GraphQL, SOAP, WebSocket, schema validation, contract, authentication, authorization, API security, API performance, API regression. |
| Data and database | Data validation, data integrity, data consistency, schema, stored procedure, trigger, ETL, migration, backup, recovery, database performance. |
| Security | Vulnerability assessment, authorized penetration testing, authentication, authorization, dependency scanning, secrets scanning, network security, source-code security, API security, compliance checks, SAST, DAST. |
| Performance and capacity | Load, stress, spike, endurance, scalability, volume, concurrency, capacity, benchmark. |
| Reliability, resilience, compatibility | Reliability, availability, failover, recovery, disaster recovery, maintainability, OS compatibility, device compatibility, localization, internationalization. |
| Mobile | Android, iOS, device, network, notification, battery, permission. |
| Code quality | Static code analysis, code quality scanning, technical debt analysis, security code scanning, linting. |
| DevOps and delivery | Build validation, deployment testing, infrastructure testing, container testing, Kubernetes testing, CI/CD validation. |
| Test suite quality (cross-cutting) | Coverage, mutation testing, flakiness/repeatability, duplicate detection, assertion/oracle review, test maintenance. |

### Taxonomy rules

- One canonical test type may carry multiple domain tags; duplicated labels such as component, visual, recovery, device, API security, and authentication are not duplicated implementations.
- Protocols (REST/GraphQL/SOAP/WebSocket), platforms (Android/iOS), and techniques/tools (SAST/DAST/scanners) are dimensions/adapters, not test levels.
- Regression is a testing strategy that reuses underlying suites, not a separate runner.
- Smoke, sanity, release, UAT, alpha, and beta express validation intent/context and map to executable scenarios.
- Exploratory testing provides assisted session planning and evidence capture; it is not only a deterministic assertion suite.
- “Automated bug creation” from the diagram means controlled mutation/fault injection in an isolated copy, never creating defects in the real application or production.

## 4. Test planning, traceability, and approvals

### Must-Have

- Produce a language-neutral structured test plan before generating test code.
- Include stable scenario IDs, target symbol/endpoint/workflow/schema, objective, source evidence, preconditions, data/fixture needs, edge cases, priority/risk, dependencies, and expected outcomes/assertion intent.
- Let a human inspect and edit/approve the plan before generation/execution by default.
- Bind approval to run ID, scope revision, plan revision, and content hash; material edits invalidate approval.
- Preserve traceability: `requirement/change/source evidence → target → scenario → generated test → execution/result → report evidence`.
- Record approvals, policy decisions, revisions, adapter identity, command identity, and repair patch hashes in run history.
- Support cancellation and durable resume without duplicating side effects.

### Accepted later capabilities

- Requirement analysis and requirement/issue-to-test traceability.
- Risk-based prioritization and coverage-gap analysis.
- Test suite maintenance and historical result linkage.

## 5. Test generation and language/framework adapters

### Must-Have

- Shared planning and generation interfaces with a pluggable adapter registry.
- Generate only from approved scenarios and preserve scenario IDs in generated test names/metadata.
- Write generated tests as reviewable artifacts/patches.
- Validate generated paths and diff scope before execution.
- Distinguish source language from test language.
- Enforce the language-boundary rule centrally before generation:
  - White-box unit tests must match the target source module’s language and compatible runtime/build ecosystem.
  - Black-box API, E2E/UI, and performance tests may use another user-selected supported language against a running isolated target.
  - Component/integration scenarios must explicitly state whether they are white-box or black-box.
- Reject incompatible choices or request a compatible selection; do not silently change the user's preferred language.
- Adapter contract includes project detection, config validation, capability listing, plan binding, generation, environment/dependencies, structured commands, execution/discovery, result/coverage/mutation parsing, and repair hints.
- Adapter commands are structured and policy-validated; no model-provided free-form shell commands.

### Proposed adapter tiers (phased; not all promised for MVP)

| Tier | Languages/frameworks |
|---|---|
| Core | Python: `pytest`, Playwright; TypeScript/JavaScript: Vitest, Playwright; Java: JUnit 5, RestAssured. |
| Enterprise/ecosystem | C#: xUnit, Playwright for .NET; Go: `go test`, Testify; Kotlin, Swift, Dart, Ruby, PHP. |
| QA DSL | Robot Framework (`.robot`), Gherkin (`.feature`, with step binding), Karate DSL. |
| Cross-cutting tools | Playwright, k6, SAST/DAST/dependency scanners, coverage and mutation tools. |

## 6. Execution, isolation, and test environments

### Must-Have

- Run approved tests in isolated ephemeral environments, not directly on the host.
- Support deterministic seed scripts/fixtures for database state, authentication, and test data.
- Use separate application and test-runner containers for cross-language black-box testing where needed.
- Use read-only source mounts and separate writable generated-test areas.
- Run as non-root; drop unnecessary capabilities; apply seccomp/AppArmor or equivalent where available.
- Disable network by default; permit only explicit allowlisted destinations or a private per-run sidecar network.
- Do not expose host home, Docker socket, wholesale host environment, or host credentials.
- Use short-lived scoped test credentials; redact outputs and revoke credentials on teardown.
- Enforce CPU, memory, PID, disk, output-size, and wall-clock limits; terminate process groups on timeout.
- Validate adapter command IDs/arguments against policy; record command identity and image digest.
- Use synthetic/sanitized data and isolated disposable databases; prevent writes to external systems.
- Treat logs, DOM snapshots, coverage files, and other artifacts as untrusted; size-limit, scan, redact, and store by policy.
- Clean containers, networks, volumes, processes, fixtures, and credentials on success, error, timeout, and cancellation; record cleanup failures.
- Require explicit target authorization and type-specific policy for DAST, penetration, load, deployment, or fault-injection tests.
- Never infer production authorization from a URL in source/configuration.

### Accepted later capabilities

- Evaluate gVisor, Firecracker, or equivalent MicroVM isolation for hosted/high-risk execution.
- Broader browser, database, service, mobile device/emulator, and CI runner environments.

## 7. Quality gates and evidence

### Must-Have

- Validate syntax/imports, framework discovery, test discovery, and generated artifact scope.
- Normalize pass/fail/skip/error/timeout outcomes.
- Assess assertion presence/meaningfulness; reject assertion-free or weak tests where detectable.
- Measure line/branch coverage delta where supported; distinguish generated from existing test contribution.
- Repeat runs within configured budgets to detect flakiness.
- Report mutation evidence when selected/included and supported.
- Track duplicate/overlap signals and deterministic fixture behavior.
- Keep unsupported or unmeasured metrics explicit; missing data is not zero or pass.
- Assign test/suite state: `Accepted`, `Needs review`, or `Rejected`.
- Include thresholds and their source in reports; no universal final thresholds are set.
- Do not present an overall green result when a selected domain did not run.

### Accepted later capabilities

- Multi-language mutation adapters and semantic oracle-strength analysis.
- Advanced flakiness statistics, duplicate detection, and historical quality trends.
- Mutation testing and coverage instrumentation across additional ecosystems.

Mutation score formula recorded in the project:

`Mutation Score = (Killed Mutants / Valid NonEquivalent Mutants) × 100`

Equivalent mutants are excluded from failures/denominator; unsupported constructs must be qualified. Mutation score is a quality signal, not proof of correctness.

## 8. Bounded diagnosis and self-healing

### Must-Have

- Classify failures before proposing repairs: import/syntax, missing dependency, fixture/setup, startup, assertion/behavior mismatch, timeout/resource, flaky, environment, policy, or ambiguous plan.
- Allow repairs primarily to generated tests, fixtures, and test configuration; MVP does not auto-patch application business logic.
- Hard cap of 5 attempts; recommended default 3 per affected scenario, plus global/time budget.
- Make each repair a hashable, reviewable patch and rerun only after policy validation.
- Stop on repeated identical failure, exhausted budget, policy denial, or ambiguous/non-deterministic diagnosis.
- Never modify an assertion expected value merely to turn a failing test green (the discussion explicitly rejected changing `assert result == 90` to `assert result == 100` for that reason).
- Require exact human approval before assertion changes, expected-behavior changes, adding skip/xfail, changing application logic, lowering quality thresholds, or suppressing failures.
- Retain previous failures and repair attempts in reports.

## 9. Reporting and integrations

### Must-Have

- Produce one individual report per selected domain and one consolidated report per run.
- Provide Markdown and JSON outputs.
- Domain reports include selected types/options, plan revision/approvals, target/environment, generated/reused tests, counts, duration, quality metrics, failure classes, repairs/diffs, artifact links, limitations, and recommendations.
- Consolidated report includes run/repository revision, approved scope, pending/declined recommendations, domain outcomes, overall complete/partial/fail state, quality gate, key failures/risks, and links to all domain reports/evidence.
- Redact secrets and avoid logging full source by default.
- CLI is the primary product interface; CI runner and MCP interface invoke the same core use cases and cannot bypass approval/security policy.

### Accepted later capabilities

- Web dashboard, HTML reports, CI annotations, provider-specific integrations.
- Automated defect ticket creation only under explicit user-configured integration policy.

## 10. Orchestration, audit, and reproducibility

- Stateful graph workflow (LangGraph proposed) with durable super-step checkpointing, approval interrupts, retry policies, and execution history.
- Workflow stages are explicit: intake, analysis, scope, recommendations, plan, approval, generation, execution, quality, repair, reporting.
- Idempotency keys derive from run/stage/revision/adapter invocation.
- Resume validates repository revision, policy/config/taxonomy versions, plan hashes, adapter/image digest; changed inputs require re-analysis or approval.
- Record actor/action/time/run and scope/plan revision/policy decision/adapter image/approval/command/repair hash/cleanup result.
- Capture structured logs, stage duration, execution duration, resource use, adapter failures, retries, cleanup failures, partial runs, and report generation.
- Concurrency is bounded per machine/user/adapter. No distributed queue is selected or required before workload evidence.
- Run results are not committed to the target repository by default; retention and deletion rules are open.

## 11. Candidate tools and integrations

These names were discussed as candidates, not all final selections:

- Parsing: Tree-sitter, AST/native parsers.
- Orchestration: LangGraph.
- Containers: Docker, Docker Compose, Docker SDK for Python.
- Browser: Playwright.
- Python: pytest; mutation: mutmut or Cosmic Ray.
- JavaScript/TypeScript: Vitest; mutation: Stryker.
- Java: JUnit 5, RestAssured; mutation: PIT.
- C#: xUnit, Playwright for .NET.
- Go: `go test`, Testify.
- QA DSLs: Robot Framework, Gherkin/step-binding runtime, Karate.
- Coverage: coverage.py, Istanbul, JaCoCo.
- Mutation: Mutahunter also appeared in the initial brief; exact tool choice remains open.
- Security: Semgrep, Bandit, Trivy, OWASP ZAP.
- Performance: k6, potentially constrained scripts from OpenAPI.
- Fixture/database candidates: SQL scripts, Alembic, Testcontainers.
- Optional semantic retrieval later: ChromaDB; not primary repository understanding.
- Stronger isolation later: gVisor, Firecracker/MicroVM.

## 12. Feature delivery phases

| Phase | Feature bundle | Acceptance checkpoint |
|---|---|---|
| 0. Product/contracts | Canonical taxonomy IDs; config/scope/plan/result/report contracts; threat model; approval semantics | Requirements map to contracts; alias normalization deterministic; open decisions recorded. |
| 1. Repository intelligence | Local read-only intake, language/framework/test detection, AST/symbol map, basic dependency/change map | No project code execution; malformed/ignored files handled; evidence locations present. |
| 2. Scope and taxonomy | Registry, multi-select CLI/config/NL resolution, precedence, support states, recommendation approval, language preflight | All entrypoints resolve to same scope; no unapproved recommendation executes; unit-language mismatch blocked. |
| 3. Planning and approval | Neutral scenarios with stable IDs, editable review, durable interrupt/resume | Plan includes target/evidence/assertion intent; approval invalidates on plan change; no duplicate side effects on resume. |
| 4. Core adapters and generation | First source-language adapters; generation from approved plan; patch validation | Adapter conformance; generated tests map to scenarios; forbidden paths/app edits rejected. |
| 5. Sandbox and execution | Isolated execution, fixtures, time/resource/network limits, teardown | No host credential/socket exposure; network off by default; timeout/cancel cleanup verified. |
| 6. Quality and reporting | Result normalization, assertion checks, coverage where supported, repeat-run signal, domain + consolidated reports | Per-domain plus consolidated outputs, partial/unsupported visible, evidence linked, unavailable metrics explicit. |
| 7. Change-aware and bounded repair | Impact ranking, failure classification, repair proposals, retry budget | Impact confidence visible; full-run option; cap enforced; sensitive changes approved. |
| 8. Security/performance | Authorized scanner/API security and bounded performance adapters | Explicit target/workload bounds, no unapproved network, limitations reported, no production default. |
| 9. CI/MCP and ecosystem growth | Thin integrations and prioritized additional languages/DSLs | Shared use cases; no policy bypass; support matrix accurate. |

Recommended MVP is one complete narrow vertical slice: repository analysis → user-selected unit/API scope → approved neutral plan → one or two adapters → isolated execution → basic quality evidence → domain and consolidated reports. Broad taxonomy support is phased.

## 13. Explicitly rejected feature approaches

- Single-select only.
- Agent autonomously running all possible testing types.
- Executing extra recommendations without approval.
- One consolidated report without per-domain reports.
- Separate independent AI agent for every test category.
- Vector database as the primary repository/code understanding mechanism.
- Generating tests before producing/reviewing a neutral plan.
- Arbitrary LLM-provided shell commands or execution on the host.
- Treating ordinary Docker as a complete security boundary.
- Auto-changing assertion expectations, adding skips, or modifying app logic to force green.
- Claiming every framework/language will be supported in initial release.
- Treating passing tests or coverage alone as proof of usefulness/correctness/security.
- Inferring production authorization from repository content.
- Unbounded self-healing loops.

## 14. Open product decisions

- Which LLM provider/model and data processing/privacy terms?
- First deployment: local-only or hosted? If hosted, what tenant isolation and MicroVM baseline?
- Persistence format/retention/deletion policy; filesystem store versus database.
- Exact Tier 1 adapter sequence and first target ecosystems.
- Mutation tool choices and support per language.
- Numerical coverage/mutation/flakiness thresholds and advisory versus blocking behavior.
- CI approval model, pre-approved policy profiles, and break-glass behavior.
- Adapter trust/signing/distribution/versioning policy.
- Supported OS and container runtimes; default resource limits/concurrency.
- Exact REST/MCP endpoints/tools/auth and provider integrations (not specified yet).
- Authorized-target workflow for DAST, penetration, load, deployment, and fault injection.
- No numerical latency, throughput, availability SLA, or compliance certification has been set.

