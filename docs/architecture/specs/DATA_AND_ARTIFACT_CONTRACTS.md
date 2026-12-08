# ASTA Data and Artifact Contracts

**Status:** Logical/report contract draft; M1a local physical persistence baseline selected
**Sources:** [`SRS.md`](SRS.md) §§7, 10–11; [`TAD.md`](TAD.md) §§4, 10–11
**Related:** [`ADR_REGISTER.md`](ADR_REGISTER.md), [`FAILURE_RECOVERY_AND_STATE_MODEL.md`](FAILURE_RECOVERY_AND_STATE_MODEL.md)

## 1. Contract status and invariants

This document refines the SRS entities and records the physical choices made for M1a. The current local implementation uses Python stdlib SQLite at `.asta/asta.db`, SQL migrations, audit/lifecycle tables, and SHA-256 content-addressed artifact files. It does not select an ORM, hosted storage backend, encryption mechanism, secret store, or final report/API payload schema.

Invariants:

1. Every run stores a snapshot of scope, capabilities, limits, policy, retention, plan revision, and available source revision. Later project/config edits do not rewrite it.
2. Every plan/check/approval refers to stable identifiers and the exact revisions/content it covers.
3. Every attempt has exactly one status from the attempt enum; retries create new attempts and preserve old evidence.
4. Evaluator output is reproducible from stored evidence, expectation, and policy without a new model call.
5. Secret values never appear in normal project/plan/run/finding/report records. Only a scoped `CredentialReference` is persisted.
6. Artifacts have a stable ID, content hash, type, provenance, redaction state, and run/check relationship. Missing/corrupt evidence is explicit, not silently dropped.
7. A report has `schema_version`; exact versioning/compatibility policy must be decided before implementation.

## 2. Logical entities and minimum fields

| Entity | Minimum logical fields (SRS baseline) | Relationship/invariant |
|---|---|---|
| `Project` | Name, source/reference, detected type/profile, settings, retention | Owns targets, requirements, plans, runs, and credential references. Record source type, revision/snapshot when available, created time, and settings. |
| `Target` | URL/host/path, environment, authorization record, allowed scope | Belongs to project; exact target/action/environment is checked before execution and each network request. |
| `Requirement` | User story, acceptance criterion, expected outcome, provenance | Expectation source is explicit; never treat a model-only expectation as authoritative. |
| `TestPlan` | Version, state, creator/source, explanation, timestamps | Contains checks. Plan approval is tied to exact run/scope/plan revision/content hash. |
| `TestCase` / `Check` | Key, target, capability/tags, purpose, risk, prerequisites, expectation/source, adapter, limits, script version | Includes explicit applicability/execution reason and adapter/tool version; duplicate only when target+operation+assertion equivalent. |
| `Run` | Plan/config snapshot, state, timing, environment, revision | Binds approvals and immutable run configuration snapshot. |
| `TestExecution` / `Attempt` | Attempt number, status, observations, reason, duration | Belongs to run/check; owns artifact references; retries preserve previous attempts. |
| `Finding` | Severity, title, expected/actual where known, reproduction, source, confidence, signature | Links evidence, source/provenance, and one or more attempts. Severity scale remains TBD. |
| `Artifact` | Type, hash, location/reference, redaction state/time | Linked to run/execution/finding; local content-addressed file storage is proposed. Never expose raw secret values. |
| `CredentialReference` | Secret-store pointer, purpose, allowed targets/actions | No secret value in DB/config/report. Secret store choice is TBD. |
| `ProviderConfiguration` | Provider, model, endpoint, credential reference, sharing policy | Secret is a reference; remote calls require explicit project opt-in and an audit event. |
| `Approval` | Approved item/class, actor, time, scope, policy version | Must include exact check/run/revision/hash/decision/limits sufficient to validate freshness. |
| `AuditEvent` | Event type, run/project/component IDs, actor/source, timestamp, decision, reason, policy version | At minimum audit approvals, target decisions, AI data-sharing calls, egress decisions, cancellations, and artifact access. Secret-redacted. |

Recommended implementation metadata such as `created_at`, `updated_at`, UUID format, foreign-key strategy, and concurrency version are to be decided in physical data-model ADR; they are not currently fixed fields beyond the SRS terms above.

## 3. Enumerations and lifecycle values

### 3.1 Attempt status (exactly one)

```text
Passed | Failed | Flaky | Skipped | Blocked | Inconclusive | Unsupported | Error
```

Rules: failure followed by pass is `Flaky`; timeout is `Failed` only when an explicit configured timeout assertion is violated, otherwise `Error`; missing oracle/criteria yields `Inconclusive`; missing prerequisite/authorization remains explicit. These are not interchangeable with capability or run states.

### 3.2 Overall verdict

```text
Failures found         = any attempt/check is Failed
Unreliable results     = no Failed, but at least one Flaky or Error
Passed in tested scope = at least one Passed and no Failed/Flaky/Error
No result              = otherwise
```

Always include tested scope, status counts, gaps, and limitations. Never imply the entire project is bug-free, secure, compliant, or release-ready.

### 3.3 Quality disposition (separate from attempt status)

```text
Accepted | Needs review | Rejected
```

Disposition evaluates suite/check quality (execution plus assertion quality, coverage where supported, repeatability, mutation evidence, duplicates, fixture determinism, and configured thresholds). Missing measurements are `not measured`, never zero/pass.

### 3.4 Plan, run, attempt, and finding states

TAD lifecycle proposal:

```text
Plan:    Draft → Awaiting review → Approved → Superseded or Executed
Run:     Queued → Inspecting → Planning → Awaiting approval → Generating
         → Running → Evaluating → Reporting → Completed
         | Cancelled | Failed | Blocked | Partial
Attempt: Created → Running → Completed(status)
Finding: New → Reviewed → Accepted / Rejected / Deferred / Resolved
```

This state list is the architecture baseline. Exact transition guards, terminal-state definitions, persisted event schema, and whether `Partial` is terminal require approval in the workflow implementation design. A cancellation preserves completed attempts/evidence; unstarted checks are `Skipped`; run is `Cancelled` as stated in SRS use cases.

### 3.5 Capability/applicability states

```text
Applicable | Not applicable | Unsupported | Blocked | Awaiting authorization
```

Reports additionally distinguish `Pending`, `Declined`, and `Not measured`; these are planning/report dispositions, not attempt statuses. Exact cross-enum schemas should use separate fields rather than one overloaded status.

## 4. Expectation and provenance contract

Each check records expected outcome/assertion and exactly which source supports it:

```text
user criteria | formal specification | existing test | configured threshold
| defined universal check | AI-inferred
```

Only the first five categories can authoritatively produce `Passed`/`Failed`. An AI-inferred expectation is advisory and yields `Inconclusive` unless later supported by an authoritative source. Detected project facts include evidence source and confidence where implemented. Store adapter, tool version, script version, source/revision, target, limits, and policy version needed for replay.

## 5. Artifact contract

### Artifact metadata (logical minimum)

| Attribute | Requirement |
|---|---|
| Artifact ID | Stable opaque reference; format TBD. |
| Type | Script, log, trace, screenshot, response, report, coverage/measurement, or other declared evidence type. |
| Content digest | Hash of stored bytes; algorithm TBD. Content-addressed storage is proposed. |
| Run/check/attempt references | Identify the producer and relevant check; preserve provenance. |
| Producer metadata | Adapter ID/version, tool version, script version, capture time where available. |
| Redaction | State/time and redaction policy version; secrets must be redacted before persistence. |
| Storage reference | Local content-addressed file path/URI proposal; physical layout and access control TBD. |
| Retention/deletion | Apply project/run policy; duration and backup behavior TBD. |
| Validation | Validate type, size, path, hash, and safe rendering/download behavior. |

Never trust artifact file names as paths. Report references resolve by ID/hash, not raw project-controlled path. If artifact is missing, corrupt, withheld, or redacted, report the limitation explicitly.

## 6. Human and machine report contract outline

Baseline formats: Markdown and versioned JSON (`REPORT_JSON_SCHEMA` `1.0.0`). Additional formats already implemented in `v1.0.0` (`asta/reporting.py` and `asta/commands/run.py`): interactive HTML (`report.html`), consolidated JUnit XML (`junit.xml`), SARIF v2.1.0 (`report.sarif`), CSV (`report.csv`), PDF (`report.pdf` via optional `reportlab`), `failure_bundle.json`, and `--ci-mode` PR summaries (`pr_summary.json` / `pr_summary.md`). Each run creates one report per selected domain and one consolidated report.

Proposed M2b additions (`ADR-038`, `ASTA-210`, `ASTA-211`): additive `"coverage"` object (`line_rate`, `branch_rate`, `per_file`) keeping `"unmeasured_metrics"` as `"not measured"` when unmeasured, plus `ArtifactKind.SCREENSHOT` (`.png`) and `ArtifactKind.TRACE` (`.zip`) for Playwright E2E failures. Ephemeral `storageState` / session tokens (`ASTA-214`) must never be persisted as ordinary artifacts or DB records.

Required report content from the SRS:

- `schema_version` (`1.0.0`) in machine-readable JSON, validated against the versioned schema in `asta/reporting.py`;
- project/source/revision provenance where available;
- declared target, scope, environment, policy and timing;
- plan/check list, expectation source, adapter/tool/script versions;
- all attempt statuses/counts and overall verdict, including gaps;
- findings with severity, title, expected/actual where known, reproduction steps, evidence, source type, and confidence where applicable;
- non-executed dispositions: `Pending`, `Declined`, `Unsupported`, `Not applicable`, `Blocked`, `Awaiting authorization`, `Not measured`;
- evidence references, redaction/limitations, recommendations, and clear statement that result is limited to tested scope.

Report JSON v1.0.0 is now defined in `asta/reporting.py`. It separates run verdict and quality disposition; records project/source, plan/approval, scope, timestamps, measured execution duration, final check-status counts (used by the run verdict), separate counts of recorded attempts, all eight canonical statuses, known non-executed dispositions, evidence integrity, limitations, recommendations, and the tested-scope notice. Unknown timing, tool-version, target, or expectation provenance is reported as unavailable/not measured rather than inferred. A future incompatible field or semantic change requires a new schema version; additive compatibility policy beyond v1.0.0 remains to be approved.

## 7. M1a physical persistence and remaining consistency work

- Local relational records use Python stdlib SQLite in `.asta/asta.db`; the versioned SQL migration manager currently applies schema versions `1.0.0`, `1.1.0`, `1.2.0`, and `1.3.0` transactionally. Project profile, config, plan, approval, and run-summary JSON files remain under `.asta/projects/`.
- The lifecycle state machine, run snapshots, audit events, and workspace project tables share the same database. Legacy `.asta/audit.db` events are imported idempotently; the original database is retained.
- Artifact bytes use SHA-256 content-addressed files under `.asta/artifacts/by_hash/<first-two>/<next-two>/<digest>`. Writes use a temporary file and atomic replace. Reads verify the digest and report corruption as an error. A database insert failure may leave an unreferenced content file; orphan cleanup is not automatic.
- Attempt evidence stays in `artifacts`; generated run reports use the separate `run_artifacts` table so a report is never represented by a fabricated test attempt. Each record stores the run ID, artifact type, content hash, redaction state, and content-addressed file path. Report content does not contain its own hash; the CLI prints that hash and artifact ID.
- Automatic retention/deletion is disabled until periods and deletion semantics are approved; unknown categories also have no automatic deletion. This is a safe temporary default, not a complete configurable-retention feature.
- The state machine persists lifecycle transitions and snapshots; the M1a CLI does not create run records or execute project code. The stored state engine is ready for integration with the gated M1b worker workflow.
- Backup creation uses SQLite’s backup API and copies artifact files, but coordinated backup/restore validation, encryption, deletion of backups, and restore integrity checks remain open.
- API request/response/error payloads, hosted PostgreSQL/object storage, and broader migration/retention behavior remain open. Do not mark a run `Completed` while required persistence/report steps fail.

## 8. Remaining schema and payload decisions

M1a selected the local database path, stdlib SQLite migration approach, current migration versions, SHA-256 artifact layout, single-workspace state store, and disabled automatic deletion; these are recorded in ADR-012/013 and covered by persistence tests. Report schema v1.0.0 and run-level artifact registration are implemented. Still open: cross-entity ID convention, compatibility policy beyond v1.0.0, API request/response/error schemas, encryption/secret-store choice, retention/deletion periods, and validated backup/restore behavior. Record later decisions in ADRs and test them at the storage boundary.
