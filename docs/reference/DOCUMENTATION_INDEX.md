# ASTA Supporting Documentation Index

**Product:** Autonomous Software Testing Platform (ASTA)
**Status:** M1d-3 Pass 1/Pass 2 hygiene verified; full suite `283 passed, 5 skipped, 0 failed` (288 collected; 2,700 warnings) on 2026-12-02; Ruff and lock checks passed. Formal M1 release sign-off remains open pending Gate D and stakeholder decisions (`C-01`-`C-10`, `D-01`-`D-19`).
**Baseline documents:** [`PRD.md`](PRD.md), [`SRS.md`](SRS.md), [`TAD.md`](TAD.md), [`ASTA_M1_CLI_IMPLEMENTATION_BACKLOG.md`](ASTA_M1_CLI_IMPLEMENTATION_BACKLOG.md)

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
| [`Stakeholder_Review_Package/ASTA_PRD_Stakeholder_Review_Draft.docx`](Stakeholder_Review_Package/ASTA_PRD_Stakeholder_Review_Draft.docx) | Editable stakeholder-review PRD, version 0.9. | Approval pending; content baseline `ASTA-CONTENT-BASELINE-2026-11-20-02`. |
| [`Stakeholder_Review_Package/ASTA_SRS_Stakeholder_Review_Draft.docx`](Stakeholder_Review_Package/ASTA_SRS_Stakeholder_Review_Draft.docx) | Editable stakeholder-review SRS, version 0.9. | Approval pending; includes source-to-requirement coverage and the complete taxonomy. |
| [`Stakeholder_Review_Package/ASTA_TAD_Stakeholder_Review_Draft.docx`](Stakeholder_Review_Package/ASTA_TAD_Stakeholder_Review_Draft.docx) | Editable stakeholder-review TAD, version 0.9, with both architecture diagrams. | Approval pending; stack and physical contracts remain proposed/TBD. |
| [`STAKEHOLDER_CONTENT_COVERAGE_LEDGER.md`](STAKEHOLDER_CONTENT_COVERAGE_LEDGER.md) | Source inventory, source-to-document map, conflict register, and completeness closure rule. | Audit record for the stakeholder package. |
| [`STAKEHOLDER_CONTENT_BASELINE.md`](STAKEHOLDER_CONTENT_BASELINE.md) | Frozen content baseline and open decisions used to draft the stakeholder package. | Revision 02; not product approval. |
| [`ASTA_M1_CLI_IMPLEMENTATION_BACKLOG.md`](ASTA_M1_CLI_IMPLEMENTATION_BACKLOG.md) | Executable M1a–M1d engineering backlog (`ASTA-001`–`ASTA-113`), gates, and M1 defaults. | Authoritative M1 engineering backlog; diverges on `asta` naming / `asta.toml` / host-OS specifics noted in ADR register. |
| [`TRACEABILITY_MATRIX.md`](TRACEABILITY_MATRIX.md) | Links every SRS requirement ID, M1 use case, and `ASTA-*` item to code, pytest node IDs, and honest gaps. | Updated M1a–M1d Gate D trace (`2026-12-02`); open gaps and blockers recorded explicitly. |
| [`BUG_GARDEN_BENCHMARK_REPORT.md`](BUG_GARDEN_BENCHMARK_REPORT.md) | Live isolated-worker defect-detection runs (`mixed_unit_api_bug_garden`, `passing_python`, `controlled_failure_python`), timings, replay digests, and `Not measured` bounds. | Gate D verification evidence (`2026-12-02`); statistical multi-repo benchmark remains `Not measured`. |
| [`ADR_REGISTER.md`](ADR_REGISTER.md) | Records confirmed decisions, M1 implementation proposals awaiting stakeholder sign-off, rejected options, and open items. | Updated M1d-3 Pass 2 (`2026-12-02`); implementation observations remain distinct from owner-approved `Confirmed` decisions. |
| [`SECURITY_THREAT_MODEL.md`](SECURITY_THREAT_MODEL.md) | Assets, trust boundaries, threat scenarios, controls, and proof gates. | Design baseline; Gate C Docker isolation & API egress tests passed (`2026-12-02`); live Windows keyring round-trip passed; DB encryption and credential policy remain open. |
| [`INTERFACE_AND_WORKFLOW_SPEC.md`](INTERFACE_AND_WORKFLOW_SPEC.md) | CLI/config/MCP workflows, approval semantics, and later API/UI contract candidates. | Baseline spec; CLI implemented via `asta` / `asta.toml` (`ADR-013`/`D-01` track spec conflict); MCP/API/UI deferred. |
| [`TAXONOMY_AND_ADAPTER_MATRIX.md`](TAXONOMY_AND_ADAPTER_MATRIX.md) | Normalized testing catalogue, applicability, language boundaries, and adapter support status. | Taxonomy v1 implemented (`pytest`, `schemathesis`, `httpx`); verified support frozen in `COMPATIBILITY_AND_DEPENDENCY_POLICY.md`. |
| [`DATA_AND_ARTIFACT_CONTRACTS.md`](DATA_AND_ARTIFACT_CONTRACTS.md) | Entity fields, M1a local persistence choices, lifecycle states, artifact integrity, and `REPORT_JSON_SCHEMA` v1.0.0. | SQLite, `by_hash`, and `report.json` v1.0.0 verified; TTL retention/encryption remain open (`D-11`); Windows backup handle defect recorded. |
| [`VERIFICATION_AND_QUALITY_PLAN.md`](VERIFICATION_AND_QUALITY_PLAN.md) | Product quality gates, verification methods, benchmark fixtures, and release evidence. | Plan (`D-08`/`D-09` thresholds open); live suite & acceptance fixture evidence recorded in `BUG_GARDEN_BENCHMARK_REPORT.md`. |
| [`FAILURE_RECOVERY_AND_STATE_MODEL.md`](FAILURE_RECOVERY_AND_STATE_MODEL.md) | Run/plan/attempt state transitions, failure outcomes (`Partial`, `Paused_Checkpoint`, `Blocked`, `Cancelled`), and recovery. | Implemented and verified across E2E/unit suites (`test_m1d1_closure.py`, `test_state_machine.py`). |
| [`DEPLOYMENT_OPERATIONS_GUIDE.md`](DEPLOYMENT_OPERATIONS_GUIDE.md) | Windows/WSL2/Docker developer operations, worker build, lifecycle guidance, and backup/restore limitations. | Updated 2026-12-02; persistence backup/restore regression and Windows cleanup tests passed; locked install/uninstall passed; upgrade/rollback and production recovery policy remain open. |
| [`COMPATIBILITY_AND_DEPENDENCY_POLICY.md`](COMPATIBILITY_AND_DEPENDENCY_POLICY.md) | Verified M1 runtime/OS/tool support matrix, pinned/locked package & image inventory, licenses, and CVE scan status. | Updated M1d-3 Pass 2 (`2026-12-02`); observed tuple only; lock check and point-in-time `uv audit` pass; live Windows keyring and locked install/uninstall verified; formal legal review and ASTA license selection remain pending. |
| [`DEPENDENCY_LICENSE_INVENTORY.md`](DEPENDENCY_LICENSE_INVENTORY.md) | Exact locked package versions, publisher-reported license metadata, and dated advisory scan result. | Updated 2026-12-02; no known vulnerabilities reported for 65 locked packages; formal legal review remains open. |
| [`RISKS_ASSUMPTIONS_OPEN_DECISIONS.md`](RISKS_ASSUMPTIONS_OPEN_DECISIONS.md) | Consolidated risk, assumption, blocker, and open-decision register (`R-01`–`R-16`, `A-01`–`A-09`, `D-01`–`D-19`). | Updated M1d-3 Pass 2 (`2026-12-02`) with current test/Ruff/lock, keyring, dependency audit, install/uninstall, and backup/restore regression evidence; upgrade/rollback and owner-policy gates remain open. |

## Change control

- Give new requirements stable IDs in the SRS before implementation; do not overload an existing ID.
- Update the traceability matrix when an SRS requirement, priority, phase, or acceptance condition changes.
- Record consequential architectural choices in the ADR register, including the chosen option, alternatives considered, rationale, owner, and date.
- If an approved change affects security, data, or user approval behavior, update the threat model and relevant contracts as part of the same change.
- Keep versioned run snapshots and immutable execution evidence compatible with the source specifications.
- Mark unknown values `TBD`; mark recommendations `Proposed`; reserve `Confirmed` for decisions actually agreed in the project discussion or baseline documents.
