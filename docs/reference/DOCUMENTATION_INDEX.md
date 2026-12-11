# ASTA Supporting Documentation Index

**Product:** Autonomous Software Testing Platform (ASTA)
**Status:** M1d-3 completed (`v1.0.0` tagged; Gate D sign-off recorded in `ADR-035` and `CHANGES.md`; MIT `LICENSE` declared at repo root). Full test suite verified prior to release hygiene updates (`283 passed, 5 skipped, 0 failed`). Forward M2–M6 completion roadmap finalized in [`../planning/milestones/ASTA_M2_M6_IMPLEMENTATION_BACKLOG.md`](../planning/milestones/ASTA_M2_M6_IMPLEMENTATION_BACKLOG.md).
**Baseline documents:** [`PRD.md`](../architecture/specs/PRD.md), [`SRS.md`](../architecture/specs/SRS.md), [`TAD.md`](../architecture/specs/TAD.md), [`ASTA_M1_CLI_IMPLEMENTATION_BACKLOG.md`](../planning/milestones/ASTA_M1_CLI_IMPLEMENTATION_BACKLOG.md), [`ASTA_M2_M6_IMPLEMENTATION_BACKLOG.md`](../planning/milestones/ASTA_M2_M6_IMPLEMENTATION_BACKLOG.md)

This folder contains the current product reference baseline, its supporting specifications, and a coordinated stakeholder-review DOCX package. The supporting documents make the baseline traceable and actionable; they do not silently convert proposals or TBDs into approved technology choices.

## Source-of-truth hierarchy

1. **PRD** defines product intent, personas, goals, scope, priorities, and user-facing policy.
2. **SRS** defines normative functional/non-functional requirements, states, verification statements, and TBDs. Its `shall` requirements remain the testable contract.
3. **TAD** defines the proposed logical architecture, boundaries, interactions, and technology candidates.
4. **Supporting specifications** below refine the above. Any conflict must be recorded and resolved; do not silently override the SRS.
5. **Architecture diagrams** are visual navigation aids; the textual TAD is authoritative where a diagram omits detail.

## Documents

| File | Purpose | Status |
|---|---|---|
| [`ASTA_PRD_Stakeholder_Review_Draft.docx`](../stakeholder/review-packages/ASTA_PRD_Stakeholder_Review_Draft.docx) | Editable stakeholder-review PRD, version 0.9. | Approved baseline (`ASTA-CONTENT-BASELINE-2026-11-23-01`). |
| [`ASTA_SRS_Stakeholder_Review_Draft.docx`](../stakeholder/review-packages/ASTA_SRS_Stakeholder_Review_Draft.docx) | Editable stakeholder-review SRS, version 0.9. | Approved baseline; includes source-to-requirement coverage and taxonomy. |
| [`ASTA_TAD_Stakeholder_Review_Draft.docx`](../stakeholder/review-packages/ASTA_TAD_Stakeholder_Review_Draft.docx) | Editable stakeholder-review TAD, version 0.9, with both architecture diagrams. | Approved baseline; forward M2/M3 stack tracked in `ADR_REGISTER.md`. |
| [`STAKEHOLDER_CONTENT_COVERAGE_LEDGER.md`](../stakeholder/decisions/STAKEHOLDER_CONTENT_COVERAGE_LEDGER.md) | Source inventory, source-to-document map, conflict register, and completeness closure rule. | Audit record for the stakeholder package. |
| [`STAKEHOLDER_CONTENT_BASELINE.md`](../stakeholder/decisions/STAKEHOLDER_CONTENT_BASELINE.md) | Frozen content baseline and open decisions used to draft the stakeholder package. | Content baseline record. |
| [`ASTA_M1_CLI_IMPLEMENTATION_BACKLOG.md`](../planning/milestones/ASTA_M1_CLI_IMPLEMENTATION_BACKLOG.md) | Executable M1a–M1d engineering backlog (`ASTA-001`–`ASTA-113`), gates, and M1 defaults. | Completed M1 baseline (`v1.0.0`); retained as M1 reference. |
| [`ASTA_M2_M6_IMPLEMENTATION_BACKLOG.md`](../planning/milestones/ASTA_M2_M6_IMPLEMENTATION_BACKLOG.md) | Finalized M2–M6 completion backlog (`ASTA-200A`–`ASTA-610`), structured in `a/b/c/d` sub-milestones from `v1.0.1` bugfixes through multi-language, QA oracles, gated AI, self-healing, exploration, REST/Web UI, PR/Jira sync, full QA domains, mobile, and multi-tenant SaaS (`v3.0.0`). | Active forward completion roadmap (`v1.0.1` → `v3.0.0`). |
| [`CLI_USER_GUIDE.md`](CLI_USER_GUIDE.md) | Complete CLI User Guide & Command Manual for `v1.1.0` covering every command (`asta`/`sta`, `project`, discovery, planning, approval, execution, reporting, diff), flags, workflows, exit codes, `asta.toml`, and Docker worker images. | Current `v1.1.0` user manual. |
| [`ASTA.txt`](../ASTA.txt) | Point-in-time technical breakdown of ASTA `v1.0.0` (stack, entry points, adapters, sandboxing, reporting, gaps). | Current `v1.0.0` codebase reference snapshot. |
| [`TRACEABILITY_MATRIX.md`](../architecture/specs/TRACEABILITY_MATRIX.md) | Links every SRS requirement ID, M1 use case, and `ASTA-*` item to code, pytest node IDs, and honest gaps. | Reconciled with `v1.0.0` extra commands/exports/license and M2/M3 scaffolds. |
| [`BUG_GARDEN_BENCHMARK_REPORT.md`](../testing/BUG_GARDEN_BENCHMARK_REPORT.md) | Live isolated-worker defect-detection runs (`mixed_unit_api_bug_garden`, `passing_python`, `controlled_failure_python`), timings, replay digests, and `Not measured` bounds. | Gate D verification evidence (`2026-12-02`); statistical multi-repo benchmark remains `Not measured`. |
| [`ADR_REGISTER.md`](../architecture/adrs/ADR_REGISTER.md) | Records confirmed decisions, M1 implementation choices, and `Proposed` M2/M3 ADRs (`ADR-036`–`ADR-042`). | Updated 2026-12-08 with M2/M3 proposals. |
| [`SECURITY_THREAT_MODEL.md`](../architecture/threat-models/SECURITY_THREAT_MODEL.md) | Assets, trust boundaries, threat scenarios, controls, proof gates, and M2/M3 trust boundary controls. | Updated 2026-12-08 with M2/M3 threat controls. |
| [`INTERFACE_AND_WORKFLOW_SPEC.md`](../architecture/specs/INTERFACE_AND_WORKFLOW_SPEC.md) | CLI/config/MCP workflows, `v1.0.0` extra CLI commands, approval semantics, and later API/UI contract candidates. | Updated 2026-12-08 for `asta` / `asta.toml` and `v1.0.0` CLI commands. |
| [`TAXONOMY_AND_ADAPTER_MATRIX.md`](../architecture/specs/TAXONOMY_AND_ADAPTER_MATRIX.md) | Normalized testing catalogue, applicability, language boundaries, and adapter support status. | Updated 2026-12-08 with unwired M2a adapter scaffolds and `evaluate_quality_gates()`. |
| [`DATA_AND_ARTIFACT_CONTRACTS.md`](../architecture/specs/DATA_AND_ARTIFACT_CONTRACTS.md) | Entity fields, M1a local persistence choices, lifecycle states, artifact integrity, and `REPORT_JSON_SCHEMA` v1.0.0. | Updated 2026-12-08 with `v1.0.0` report exports and M2b coverage/media proposals. |
| [`VERIFICATION_AND_QUALITY_PLAN.md`](../testing/VERIFICATION_AND_QUALITY_PLAN.md) | Product quality gates, verification methods, benchmark fixtures, and release evidence. | Plan (`D-08`/`D-09` thresholds open); live suite & acceptance fixture evidence recorded in `BUG_GARDEN_BENCHMARK_REPORT.md`. |
| [`FAILURE_RECOVERY_AND_STATE_MODEL.md`](../architecture/specs/FAILURE_RECOVERY_AND_STATE_MODEL.md) | Run/plan/attempt state transitions, failure outcomes (`Partial`, `Paused_Checkpoint`, `Blocked`, `Cancelled`), and recovery. | Implemented and verified across E2E/unit suites (`test_m1d1_closure.py`, `test_state_machine.py`). |
| [`DEPLOYMENT_OPERATIONS_GUIDE.md`](../operations/DEPLOYMENT_OPERATIONS_GUIDE.md) | Windows/WSL2/Docker developer operations, worker build, lifecycle guidance, and backup/restore limitations. | Updated 2026-12-02; persistence backup/restore regression and Windows cleanup tests passed; locked install/uninstall passed; upgrade/rollback and production recovery policy remain open. |
| [`COMPATIBILITY_AND_DEPENDENCY_POLICY.md`](../architecture/specs/COMPATIBILITY_AND_DEPENDENCY_POLICY.md) | Verified M1 runtime/OS/tool support matrix, pinned/locked package & image inventory, licenses, and CVE scan status. | Updated M1d-3 Pass 2 (`2026-12-02`); observed tuple only; lock check and point-in-time `uv audit` pass; live Windows keyring and locked install/uninstall verified; formal legal review remains pending. |
| [`DEPENDENCY_LICENSE_INVENTORY.md`](../architecture/specs/DEPENDENCY_LICENSE_INVENTORY.md) | Exact locked package versions, publisher-reported license metadata, and dated advisory scan result. | Updated 2026-12-02; no known vulnerabilities reported for 65 locked packages; formal legal review remains open. |
| [`RISKS_ASSUMPTIONS_OPEN_DECISIONS.md`](../stakeholder/decisions/RISKS_ASSUMPTIONS_OPEN_DECISIONS.md) | Consolidated risk, assumption, blocker, and open-decision register (`R-01`–`R-16`, `A-01`–`A-09`, `D-01`–`D-19`). | Updated M1d-3 Pass 2 (`2026-12-02`); automated 7-day backup pruning scheduled in `M2a-Pre` (`ASTA-200D`). |

## Change control

- Give new requirements stable IDs in the SRS before implementation; do not overload an existing ID.
- Update the traceability matrix when an SRS requirement, priority, phase, or acceptance condition changes.
- Record consequential architectural choices in the ADR register, including the chosen option, alternatives considered, rationale, owner, and date.
- If an approved change affects security, data, or user approval behavior, update the threat model and relevant contracts as part of the same change.
- Keep versioned run snapshots and immutable execution evidence compatible with the source specifications.
- Mark unknown values `TBD`; mark recommendations `Proposed`; reserve `Confirmed` for decisions actually agreed in the project discussion or baseline documents.
