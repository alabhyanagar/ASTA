# Execution Guardrails (`M2d / v1.4.0`)

These rules apply automatically in every Claude Code turn on this repository:

0. **Verify Ground Truth on Disk (Keep Session Understanding):**
   - Keep your existing understanding of ASTA's architecture across this conversation — do **not** discard context.
   - However, never cite earlier pytest counts (e.g., `479 passed`), older line numbers, or pre-Wave-4 signatures from chat memory. Before editing or reporting, read [CLAUDE.md](../../CLAUDE.md), [docs/plans/current_plan.md](../../docs/plans/current_plan.md), and the exact target line range on disk.

1. **Verified Edits Only:**
   - Never report a file path as modified or created unless `git status -s` or `git diff --name-only` run *in the same turn* confirms that exact change on disk.

2. **Inspect Exact Symbols Before Coding:**
   - Before calling, subclassing, or extending any internal symbol (`LLMClient`, `AIConfig`, `PersistenceManager`, `PlanProvenance`, `ApprovalBinding`, `ReportComposer`, `DockerSandbox`), `Read` its exact `__init__` / dataclass fields on disk.
   - Never invent unverified attributes (for example, `PersistenceManager` has **no** `credential_resolver`).

3. **Trace New Options End-to-End:**
   - For every CLI/MCP parameter added in M2d (`--no-ai`, `--model`, `--focus`, `--max-files`, `--include-drafts`, `--generate-drafts`, `--allow-ai-drafts`), trace it completely from Click/MCP input -> command handler -> core engine -> output payload/disk artifact, and write a test proving that parameter takes effect.

4. **Honest Counts & Real Tracebacks:**
   - Never extrapolate or reuse previous pytest counts. Run tests *after* your final edit in each wave and copy the exact observed `passed` / `skipped` / `failed` summary.
   - On any failure, inspect the Python traceback first before speculating about Docker or Windows environment issues.

5. **Mandatory Wave Completion Gate:**
   Before marking any wave complete, run and inspect all four checks:
   - `git diff --name-only` against the wave's target file list
   - Targeted pytest suite for the wave (confirming newly added tests ran and passed)
   - `uv run --no-sync ruff check asta/ tests/`
   - `git status -s polycalc/ apps/` (must contain zero modifications from your wave)

6. **Protected Paths & Read-Only Invariants:**
   - **Never modify** anything under `polycalc/`, `apps/api/`, or `apps/web/`.
   - **Never** mount `/workspace/drafts` or `/workspace/source` read-write inside target execution containers.
   - **Never** allow AI/LLM output to compute `Passed`/`Failed` verdicts (`asta/evaluator.py`) or run on `asta report --replay`.
