# CLAUDE.md - ASTA Reference & Environment Guide (`v1.8.0`)

> **Canonical Agent Guide:** See root [CLAUDE.md](../../CLAUDE.md), [AGENTS.md](../../AGENTS.md), and [.claude/rules/execution-guardrails.md](../../.claude/rules/execution-guardrails.md) for full developer instructions, interactive workflows, and `docs/plans/current_plan.md`.

## Project overview

ASTA is a local-first, user-directed testing platform (**M1 + M2a–M2d + M3a–M3d complete at `v1.8.0`**). It inspects local projects or `--black-box` URLs, builds approved deterministic plans (with `--changed-since`, named revisions, optional `[ai]` NL scope normalization, hash-bound `--include-drafts` with bounded `asta heal`, `asta explore`, `--propose-next` follow-up recommendations, and opt-in branch-isolated `asta fix --allow-source-fix`), runs checks in isolated Docker workers, evaluates results without AI verdicts, and produces evidence-backed reports including cross-layer root-cause triage & `--format bug-cards`.

## Verified development baseline (`v1.8.0`)

- **Platform:** Windows 11, Python `>=3.12` (`.venv/`), Docker Desktop / WSL2 Linux containers, base image `asta-worker:1.0` plus `:1.1` adapter images (`asta-worker-node:1.1`, `asta-worker-go:1.1`, `asta-worker-playwright:1.1`, `asta-worker-security:1.1`, `asta-worker-java:1.1`, `asta-worker-dotnet:1.1`).
- **Verification Suite:** **540 passed, 28 skipped** in the latest `v1.8.0` sandboxed host run (`22` Docker-daemon skips + `6` Windows-host/symlink skips); `v1.4.0` baseline with live Docker Desktop + built worker images recorded **529 passed, 6 skipped**.

```powershell
.\.venv\Scripts\Activate.ps1
.\.venv\Scripts\python.exe -m asta.cli --help
$testBase = Join-Path $env:TEMP ("asta-tests-" + [guid]::NewGuid().ToString("N"))
.\.venv\Scripts\python.exe -m pytest -q -o addopts= -p no:cacheprovider --basetemp $testBase
uv run --no-sync ruff check asta/ tests/
uv lock --check
```

## Worker build and CLI workflow

```powershell
docker info
docker build -t asta-worker:1.0 -f asta/worker/Dockerfile .
$project = 'D:\path\to\authorized-project'
asta project add $project --types unit,integration --confirm-ownership
asta inspect $project
asta plan $project --types unit,integration --name unit-plan
asta approve $project --plan unit-plan --confirm-all
asta run $project --plan unit-plan --name run-1
asta status $project
asta report $project --run-id run-1 --format all
```

CLI state is rooted under `.asta/` relative to the current working directory; keep that directory consistent across commands (or launch bare `asta` / `asta ui` for the interactive terminal shell).

## Development constraints

- Target code runs only in Docker (`DockerSandbox`); never fall back to `SubprocessSandbox`.
- Keep source `/workspace/source:ro` read-only, outputs separate (`/workspace/outputs:rw`), and network denied by default (scoped egress only for authorized API/Playwright targets).
- Bind approval to project, plan revision, content hash, scope, and execution specification.
- Evaluator, adapters, worker, and `report --replay` remain AI-free (`LLMClient` in `asta/ai/provider.py` advises/synthesizes/diagnoses cleanly without deciding verdicts).
- Report unmeasured coverage/mutation as `not measured` (warn/skip unmeasured `[quality_gates]`).
- **Do not edit `polycalc/`** (kept with intentional schema bugs for demonstration).
- `apps/mcp/server.py` (`asta mcp serve`) is the live Phase 2 MCP stdio interface; `apps/api/` and `apps/web/` remain Phase 3 placeholders. **M3a (`v1.5.0`)** is archived in [`docs/plans/executed-plans/last-implemented-plan.md`](../plans/executed-plans/last-implemented-plan.md) with current milestone status in [`docs/plans/current_plan.md`](../plans/current_plan.md); forward roadmap is in [`implementation-roadmap.md`](../memory/implementation-roadmap.md). Remaining release-policy items are tracked in [the open decisions register](../stakeholder/decisions/RISKS_ASSUMPTIONS_OPEN_DECISIONS.md).
