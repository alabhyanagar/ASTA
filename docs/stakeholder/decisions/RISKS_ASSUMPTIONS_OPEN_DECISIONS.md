# ASTA Risks, Assumptions, and Open Decisions Register

**Status:** M1 local-development decisions recorded on 2026-12-02; formal external release sign-off deferred
**Sources:** [`PRD.md`](PRD.md) §§4, 11; [`SRS.md`](SRS.md) §§12–13; [`TAD.md`](TAD.md) §§16–17
**Related:** [`ADR_REGISTER.md`](ADR_REGISTER.md), [`SECURITY_THREAT_MODEL.md`](SECURITY_THREAT_MODEL.md)

## 1. Register conventions

- **Risk:** uncertain event with impact; needs mitigation and evidence.
- **Assumption:** planning premise, not a confirmed fact; validate before dependent work.
- **Open decision:** stakeholder choice, experiment, or policy still required.
- No owner/date is invented here. Assign both during project kickoff.
- Severity and likelihood scores are intentionally blank until the team adopts a scale.

## 2. Risks

| ID | Risk | Impact | Mitigation / evidence gate | Affected release | Owner / status |
|---|---|---|---|---|---|
| R-01 | Docker or chosen container boundary fails to contain malicious project code | Host compromise or credential/data loss | Trusted-only projects or read-only analysis until platform-specific containment/effectiveness test passes; assess rootless/VM options. | M1 execution | TBD / Open |
| R-02 | Egress control can be bypassed through redirects, DNS/IP/IPv6 variation, metadata, or local routes | Unauthorized target access/SSRF | Deny by default; per-request policy; direct-IP, redirect, IPv6, DNS, localhost/private/metadata proof. | M1 | TBD / Open |
| R-03 | Project or package install hooks execute outside intended boundary | Host compromise, supply-chain exposure | Isolate installation; approved registries; source read-only; resource controls; record dependency provenance. | M1 | TBD / Open |
| R-04 | Project has insufficient authoritative test oracles | False pass/fail and misleading user confidence | Explicit expectation provenance; AI-only expectation → `Inconclusive`; expose gaps and limitations. | M1 | TBD / Open |
| R-05 | Generated tests are syntactically valid but lack meaningful assertions | Low-value or false-positive tests | Deterministic/schema-first generation; require assertion validation; review plan; benchmark planted defects and false positives. | M1/M2 | TBD / Open |
| R-06 | AI output or prompt injection alters intent or is mistaken for evidence | Unauthorized actions or unreliable verdict | One bounded schema-validated gateway; no policy tools; evaluator isolated; AI-off path; injection fixtures. | M2 | TBD / Open |
| R-07 | Local model exceeds expected memory/latency or has incompatible license | Poor UX, unsupported hardware, redistribution constraints | Benchmark latency/memory/quality and review model license before selecting; keep gateway optional. | M2 | TBD / Open |
| R-08 | Secrets appear in reports, artifacts, prompts, or logs | Credential compromise and privacy incident | Minimize collection, scoped references, redaction canaries, remote-content preview, retention/deletion controls. | M1 | TBD / Open |
| R-09 | Performance/security checks harm production target | Service degradation or data damage | Safe-only proposed default; per-check target approval; rate/duration limits; disposable data; stop conditions. | M2/M3 | TBD / Open |
| R-10 | Tool/version/license or OS incompatibility invalidates support claims | Legal/release risk or unreliable execution | Adapter manifest, exact-version matrix, license review, positive/negative fixtures per release. | All | TBD / Open |
| R-11 | Run state and artifact files diverge after crash or deletion | False replay/result or lost evidence | Hash references, restart reconciliation, explicit incomplete state, consistent backup/restore design. | M1 | TBD / Open |
| R-12 | Benchmark answer leaks into agent/worker context | Inflated accuracy and misleading product quality | Keep answer key outside agent and worker; independent scoring after run. | M1 | TBD / Open |
| R-13 | Multi-domain findings duplicate or conflict | Confusing report and inaccurate overall result | Deduplicate only equivalent target+operation+assertion; preserve all tags/evidence; run comparison fixtures. | M1/M3 | TBD / Open |
| R-14 | User interprets tested-scope pass as whole-project safety/certification | Business or compliance reliance beyond evidence | Report exact scope/counts/gaps/limitations; never claim bug-free/security/compliance/release-ready. | All | TBD / Open |
| R-15 | Platform support is too broad for first release | Delayed delivery and hard-to-reproduce failures | Select narrow OS/language/runtime matrix; publish verified support only. | M1 | TBD / Open |

## 3. Assumptions (unvalidated)

| ID | Assumption | Evidence needed / decision trigger | Status |
|---|---|---|---|
| A-01 | Initial release is single-user and local-first, one worker per machine | Confirm product deployment boundaries and concurrent CLI/MCP behavior. | Product direction confirmed; operational specifics open. |
| A-02 | A CLI is the first dependable interface; MCP shares the core | Verify target MCP hosts support required user confirmation; retain CLI fallback. | Confirmed direction; exact MCP operations/schemas open. |
| A-03 | SQLite and local content-addressed files can serve initial single-machine use | Measure transaction/concurrency needs; decide backup/deletion and crash consistency. | Proposed only. |
| A-04 | Python can serve the control plane and first adapters | Define tested project languages separately; test packaging/OS. | Recommended only. |
| A-05 | Initial project samples can be limited (proposal: Python web/API and plain websites) | Product owner approves actual language/framework support matrix. | Not approved. |
| A-06 | Local Ollama is a reasonable first optional AI provider | Benchmark supported hardware/model quality, latency, license, and UX. | Proposed only. |
| A-07 | Safe-class checks can be a production default | Stakeholders approve risk policy and supported environments. | Proposed; final production policy TBD. |
| A-08 | User can provide authorization manifests and test data for reachable targets | Validate user workflow and target ownership evidence. | Needs product/legal review. |
| A-09 | Generated artifacts outside source tree meet initial workflow needs | Validate how users inspect, version, rerun, and export artifacts. | Baseline direction; user experience details open. |

## 4. Stakeholder decisions and external-release items

| ID | Decision | Options/known state | Blocking consequence |
|---|---|---|---|
| D-01 | OS, hardware, and sandbox runtime | Owner-approved M1 local-development tuple: Python 3.12.6 on Windows with Docker Desktop WSL2 and worker image `asta-worker:1.0`. This is not a broad public support or hostile-code containment claim. | Closes the M1 local-development choice; qualify broader support before publication. |
| D-02 | Initial project languages/frameworks | Local-folder intake is selected. M1 verified check slices are Python `pytest` and checked OpenAPI API tests; broader language/framework support is deferred. | Do not claim support beyond verified adapters. |
| D-03 | Product/package/CLI command name | `asta` CLI and `asta.toml` are locked for M1 local development; standalone installer/package format is deferred. | No installer or distribution claim until that format is selected and qualified. |
| D-04 | Archive limits | Archive and Git-URL intake are not part of the M1 local-folder workflow; safe archive limits remain deferred unless that intake is added. | Reject unsupported intake; does not block the selected local-folder workflow. |
| D-05 | Sandbox fallback policy | M1 execution uses the verified Docker worker through WSL2 and fails closed if unavailable; host subprocess fallback is prohibited. | Broader security qualification remains before external support claims. |
| D-06 | Safe and risk approval policy | Safe-class is the default for M1 local development. Checks outside the Safe class retain exact per-check authorization; broader production risk policy is deferred. | Does not block local M1 use; keep approval gates for other risk classes. |
| D-07 | Severity scale | Critical/High/Medium/Low/Informational are candidate labels. | Finding/report schema and triage. |
| D-08 | Retry/flaky policy | Retry count/backoff and rerun policy user-approved; illustrative `retries: 3` is not approved. | Attempt classification and runtime bounds. |
| D-09 | Quality thresholds | Coverage, mutation, defect recall, false-positive target, benchmark minimum TBD; proposed 50% planted API defect recall is explicitly unapproved. | Cannot claim benchmark quality or suite acceptance. |
| D-10 | AI model/provider | Local Ollama proposed first; exact model, hardware, license, remote service policy TBD. | M2 capability selection and privacy disclosure. |
| D-11 | Data retention/encryption/backups | Owner decision: retain backups for 7 days (editable later), with operator-managed expiry for now; retain ASTA-managed project state until `asta project delete`, which leaves target source untouched. `BackupManager` verifies SQLite and artifact SHA-256 hashes. Full-workspace recovery drill is deferred until external release; automatic cleanup is not yet implemented. | M1 local-development policy is recorded; production recovery and automated retention qualification remain deferred. |
| D-12 | External tools and ASTA project licensing | Locked dependency/tool license metadata and point-in-time advisory results are inventoried. ASTA project license selection and formal legal/redistribution review are deferred until publication; review new bundled tools before distribution. | No redistribution before project license selection and legal review; does not block local development. |
| D-13 | API authentication and multi-user | Local token proposal; lifecycle/network binding/roles TBD; multi-user is Later. | M3 API security contract. |
| D-14 | Performance ceilings and service targets | Rate/users/duration, latency, concurrency, availability/SLA TBD. | Cannot safely run load tests or make production performance claims. |
| D-15 | Remote AI opt-in UX and disclosure | Preview selected content, explicit opt-in, audit requirement; exact UX/data categories TBD. | Remote AI must remain off until approved. |
| D-16 | Fix mode and CI timing | Both Later; fix disabled by default, separate copy/branch and explicit authorization. | Do not implement in M1/M2 without scope change. |
| D-17 | REST/API and UI implementation | FastAPI+Pydantic and React+TypeScript+Vite are M3 candidates. | Preserve as candidates until M3 acceptance/auth design. |
| D-18 | Schema, IDs, and versioning | M1a SQL migrations and SHA-256 artifact layout are selected; final report/API JSON schemas, cross-entity ID conventions, and compatibility policy remain TBD. | Block report/API implementation until contracts are approved. |
| D-19 | Package delivery shape | Local source-checkout development is selected; signed installer and published package shape are deferred. | Decide and qualify a distribution format before external publication. |

## 5. Deferred external-release and later-milestone work

1. Before publication, select ASTA's own license and complete legal/redistribution review; continue observing the licenses of all bundled third-party dependencies and tools.
2. Before external operational claims, implement or operationalize the editable 7-day backup retention policy and perform the deferred full-workspace recovery drill. The current 7-day policy is operator-managed until automatic cleanup is implemented.
3. Qualify upgrade/rollback after a second release version exists.
4. Resolve the remaining `C-01`-`C-10` and `D-01`-`D-19` decisions that apply to external release or later milestones; the selected M1 local-development baseline does not close unrelated M2/M3 policy questions.
## 6. Review cadence

Review this register at each milestone exit and whenever a threat-model control, support claim, data-retention promise, or user-approval workflow changes. Close an item only when a named decision/evidence link is recorded in the ADR or baseline document. Preserve superseded entries for traceability.

## 7. Gate D evidence update - 2026-12-02

These are implementation and verification facts; owner decisions and their local-development scope are recorded in Section 8:

- Full suite: **283 passed, 5 skipped, 0 failed** (288 collected; 2,700 warnings) in 125.36 seconds on Windows 11 / Python 3.12.6 with Docker Engine 29.8.1 and WSL2; worker `asta-worker:1.0` image ID `sha256:e70e57d96efbad1ee949ad12a7b8753d2d4c72fe4e0c6a9e3fb0cc56ee6e962b`.
- `ruff check asta/ tests/` passed with zero errors. `uv lock --check` passed with 66 records; Docker and keyring are in the synchronized lock.
- Dependency audit: `uv audit` reported no known vulnerabilities or adverse project statuses in 65 locked dependency packages on this date. This is a point-in-time dependency advisory check, not a source-code security audit.
- Dependency license inventory: exact locked versions and publisher-reported license metadata are recorded in `DEPENDENCY_LICENSE_INVENTORY.md`. The owner defers ASTA's own project-license selection and formal legal/redistribution review until publication; do not redistribute before those steps.
- Windows keyring: live `Windows.WinVaultKeyring` was selected; ASTA `CredentialResolver` wrote and read a unique temporary entry; cleanup removed it. Owner decisions about credential scope/policy remain.
- Install/uninstall: a disposable environment installed the locked source checkout with `uv sync --locked --no-dev`; `asta --help` and `uv pip check` passed; uninstall removed the ASTA import and console entry point. This does not verify a signed installer or another host.
- Upgrade/rollback: **not qualified** because no prior tagged release or built distribution is available for a real transition test.
- Backup/restore: the persistence suite passed 7 tests, including DB/artifact SHA-256 restoration, tampered database/artifact rejection without altering valid live state, and immediate Windows cleanup. The owner-approved 7-day backup retention is operator-managed for now; the full-workspace recovery drill is deferred until external release.
- M1 local-development baseline decisions are recorded in Section 8. Remaining applicable conflict decisions `C-01`-`C-10` and `D-01`-`D-19` are deferred to external release or later milestones.

M1 is **closed for local development** under the owner-approved baseline recorded below. **Formal external Gate D/release sign-off is deferred, not granted.**

## 8. Owner decisions and M1 local-development disposition - 2026-12-02

The owner approved the following scope for closing M1 local development:

- **Locked baseline:** `asta` CLI; `asta.toml`; local-folder intake; Python 3.12.6; Windows with Docker Desktop/WSL2 and worker image `asta-worker:1.0`; Safe-class checks as the default.
- **D-11 - Backup, retention, and deletion:** Keep backups for 7 days, editable later. Expiry is operator-managed until automatic cleanup is implemented. Keep ASTA-managed project records, runs, reports, and artifacts until `asta project delete` is run. The command removes ASTA-owned project state and does not touch the target source directory. Workspace backups may still contain deleted project data until their retention period expires. Use `BackupManager` SHA-256 verification for the database and artifacts. Defer the full-workspace recovery drill until external-release qualification.
- **D-12 - License:** Defer selection of ASTA's own license and formal legal/redistribution review until publication. This does not block local development; distribution remains deferred until those steps are complete.
- **Upgrade/rollback:** Defer qualification until a second release version exists.
- **Milestone and release status:** M1 is accepted as complete for local development against the locked baseline. Formal external release sign-off is deliberately deferred. Other unresolved policy decisions stay open for the release or later milestone where they apply; this owner decision does not silently resolve them.
