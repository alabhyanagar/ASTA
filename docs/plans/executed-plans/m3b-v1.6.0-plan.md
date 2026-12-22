# M3b Implementation Plan (`v1.6.0`) — Bounded Exploratory Playwright Agent & Observe-Propose Loop (`ASTA-303` & `ASTA-304`)

> **Scope:** [ASTA_M2_M6_IMPLEMENTATION_BACKLOG.md](../../planning/milestones/ASTA_M2_M6_IMPLEMENTATION_BACKLOG.md#L106-L115) (`ASTA-303`, `ASTA-304`)  
> **Target Version:** `1.5.0` → `1.6.0`  
> **Status:** Executed & Verified at `v1.6.0` (`532 passed, 27 skipped` under `.venv` sandboxed host run; live Docker explore test `test_live_docker_playwright_explore_smoke` skips when Docker/`asta-worker-playwright:1.1` is absent in sandbox)

---

## Goal Description

Extend ASTA from M3a (`v1.5.0` bounded self-healing) into bounded browser exploration and iterative follow-up test planning without relaxing deterministic verdicts or human approval bindings:

1. **`ASTA-303` — Bounded Exploratory Playwright Agent (`asta explore`):**
   - Execute bounded headless Playwright browser exploration inside isolated `DockerSandbox` (`asta-worker-playwright:1.1`) using `_start_playwright_egress_proxy` same-origin enforcement, strict `--max-steps` (`1–30`), `--max-wall-clock` (`15–600s`), optional `--sidecar`, `--focus`, and screenshot + Playwright `trace.zip` artifact capture.
   - Surface structured findings (`console_error`, `page_error`, `http_4xx`, `http_5xx`, `request_failed`, `broken_asset`, `layout_overflow`, `a11y_violation`, `nav_error`), redacted via `SecretRedactor`.
   - Persist `ExplorationReport` snapshots under `.asta/projects/<id>/explorations/` and synthesize signed candidate Playwright `.spec.ts` bundles into `.asta/drafts/` (`DraftManifest` SHA-256 verification).
   - Enforce verdict `Inconclusive` unless an explicit expectation oracle is approved; never write `run_*.json`.

2. **`ASTA-304` — Iterative `Observe → Propose Next Plan` Loop (`asta plan --propose-next`, `asta approve --approve-recommendation`):**
   - Observe prior completed runs, `ExplorationReport` findings, crawled `PageContext` entries, and `RequirementOracle` records (`collect_run_and_explore_observations`, `observe_and_propose_next_plan`).
   - Map observations deterministically (with optional AI follow-up advisory constrained strictly to registered capabilities) into `PlanCheck(state="pending_recommendation", execution_spec={})` plus persisted `Recommendation(status="pending")` rows with evidence links.
   - Enforce non-auto-approval invariants: plain `asta approve --confirm-all` approves ONLY already-`included` checks and leaves `pending_recommendation` untouched; explicit `--approve-recommendation <id|capability>` promotes eligible checks respecting `risk_approval`, binds execution specs (including suggested exploratory `.spec.ts` draft directories cleanly), updates approval bindings without fake `*_recommended` capability IDs, and recomputes `content_hash`.

---

## Implemented Changes

- **Slice 1 (`ASTA-303` Engine & Prompts):** `asta/ai/prompts.py`, `asta/ai/explorer.py`.
- **Slice 2 (`asta explore` CLI, Shell & MCP Parity):** `asta/commands/explore.py`, `asta/commands/__init__.py`, `asta/commands/common.py`, `asta/cli.py`, `asta/ui/shell.py`, `asta/mcp_server.py`.
- **Slice 3 (`ASTA-304` Engine & Recommendation State):** `asta/recommendation.py`, `asta/planner.py`.
- **Slice 4 (`--propose-next`, `--from-run`, `--approve-recommendation` CLI/Shell/MCP Parity & Release Hygiene):** `asta/commands/plan.py`, `asta/commands/approve.py`, `asta/ui/shell.py`, `asta/mcp_server.py`, `pyproject.toml`, `asta/__init__.py`, `uv.lock`, `tests/test_m3b_explore_and_followup.py`, `tests/test_ux_projects_plans_runs.py`, and reference/plan docs.
