# M3c Implementation Plan (`v1.7.0`) — Root-Cause Triage, Bug Cards & Evidence-Cited Explanations (`ASTA-305` & `ASTA-306`)

> **Scope:** [ASTA_M2_M6_IMPLEMENTATION_BACKLOG.md](../../planning/milestones/ASTA_M2_M6_IMPLEMENTATION_BACKLOG.md#L114-L120) (`ASTA-305`, `ASTA-306`)  
> **Target Version:** `1.6.0` → `1.7.0`  
> **Status:** Executed & Verified at `v1.7.0` (`537 passed, 27 skipped, 2 warnings` under `.venv` host sandbox run; `0` failed; `ruff check` & `uv lock --check` clean)

---

## Goal Description

Group cascading failures across test layers into deterministic root causes and emit structured per-bug issue cards backed by verified evidence hashes without relaxing deterministic verdicts or `--replay` AI-free guarantees:

1. **`ASTA-305` — Cross-Layer Root-Cause Triage & Finding Clustering (`FR-AN-001`):**
   - Implement pure deterministic clustering (`build_triage_report`) in `asta/ai/triage.py` distinguishing `shared_sidecar_crash`, `network_egress_block`, `selector_flake`, `security_finding`, `a11y_defect`, `environment_or_setup_error`, `api_contract_defect`, `app_bug`, and `unknown_failure`.
   - Deduplicate cascading symptoms across unit/integration/API/UI/scanner checks using normalized deterministic SHA-256 `cluster_id` / `bug_id` signatures while preserving 100% of contributing `check_ids`, `check_keys`, `domains`, `finding_indices`, and verified `evidence_refs`.

2. **`ASTA-306` — Per-Bug Issue Cards & Evidence-Cited AI Explanations (`FR-AI-007`):**
   - Emit structured `BugCard` entries (reproduction steps, expected vs. actual, file/line, rule/advisory/package metadata, linked artifact SHA-256 hashes, `evidence_integrity_ok` reflecting `missing`/`corrupt` artifacts).
   - Provide standalone `--format bug-cards` / `bug_cards` export (`bug_cards.json`, `bug_cards.md`, `bug_card_<bug_id>.md`) while keeping `--format all` byte-compatible with the 9 baseline report files and embedding `triage` + `bug_cards` in `report.json`, `report_consolidated.md`, `report.html`, and SARIF (`astaClusterId`, `astaBugId`).
   - Add optional `explain_triage_with_ai` (`AITask.REPORT_DIAGNOSE`) that marks summaries `inferred=True, advisory_only=True` with calibrated `confidence` and **rejects/omits** any explanation missing citations or citing nonexistent/unverified evidence IDs (`rejected_ai_explanations`). Force AI OFF unconditionally on `--replay`.

---

## Implemented Changes

- **Slice 1 (`ASTA-305` / `ASTA-306` Engine & Prompts):** `asta/ai/triage.py`, `asta/ai/prompts.py`.
- **Slice 2 (Schema & Multi-Format Reporting):** `asta/reporting.py` (`REPORT_JSON_SCHEMA`, `build_report`, `generate` with `bug_cards`/`bug-cards`, `render_markdown`, `render_html`, `render_sarif`).
- **Slice 3 (CLI, Status, Shell & MCP Parity):** `asta/commands/report.py`, `asta/commands/status.py`, `asta/mcp_server.py`, `asta/ui/shell.py`.
- **Slice 4 (Tests, Release `v1.7.0` & Docs):** `tests/test_m3c_triage_and_bug_cards.py`, `tests/test_ux_projects_plans_runs.py`, `pyproject.toml`, `asta/__init__.py`, `uv.lock`, and plan/reference docs.
