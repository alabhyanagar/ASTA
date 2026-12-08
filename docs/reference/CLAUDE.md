# CLAUDE.md - ASTA Development & Environment Guide

## Project overview

ASTA is a local-first, user-directed testing tool. Its M1 CLI inspects projects, creates an approved deterministic plan, runs supported checks in Docker, evaluates results without AI verdicts, and records evidence/reports.

## Verified development baseline

The 2026-12-02 run used Windows 11, Python 3.12.6, Docker Engine 29.8.1 with the WSL2 backend, and worker image `asta-worker:1.0` (`sha256:e70e57d96efbad1ee949ad12a7b8753d2d4c72fe4e0c6a9e3fb0cc56ee6e962b`). It completed with **283 passed, 5 skipped, 0 failed** (288 collected; 2,700 warnings) in 125.36 seconds. The five skips are platform-specific; live Docker Gate C/E2E tests ran.

The current repository environment is `.venv/` (older Gate D logs reference `venv/`).

```powershell
.\.venv\Scripts\Activate.ps1
.\.venv\Scripts\python.exe -m asta.cli --help
.\.venv\Scripts\python.exe -m pytest -v --tb=short
ruff check --no-cache asta/ tests/
uv lock --check
```

Pass 1 verification: Ruff reported `All checks passed!`; `uv lock --check` resolved 66 records and passed; scoped `git diff --check` exited 0. The lock includes Docker and keyring. Gate D follow-up: live Windows keyring, point-in-time `uv audit` (no known issues in 65 locked packages), disposable locked install/uninstall, and backup/restore regression tests passed. Formal legal review, prior-version upgrade/rollback, production recovery policy, and owner decisions remain open.

## Worker build and CLI workflow

```powershell
docker info
docker build -t asta-worker:1.0 -f asta/worker/Dockerfile .
$project = 'D:\path\to\authorized-project'
asta project add $project --types unit,integration --confirm-ownership
asta inspect $project
asta plan $project --types unit,integration
asta approve $project --confirm-all
asta run $project
asta status $project
asta report $project --run-id '<run-id>' --format all
```

CLI state is rooted under `.asta/` relative to the current working directory; keep that directory consistent across commands. Use only authorized targets and review the exact plan before approval.

## Development constraints

- Target code runs only in Docker; never fall back to `SubprocessSandbox`.
- Keep source read-only, output separate, and network denied by default. Do not expose Docker socket, host home, or host environment.
- Bind approval to project, plan revision, content hash, scope, and execution specification.
- Evaluator, reporting, adapters, and worker remain AI-free. AI-only expectations cannot produce `Passed` or `Failed`.
- Report unmeasured coverage/mutation as `not measured`.
- Do not broaden M1 into browser/mobile/database/performance/security scanning or automatic source edits without an approved scope change.
- Additional `v1.0.0` CLI commands beyond M1 core: `asta test`, `asta init`, `asta suggest`, `asta draft` (AI-free via `asta/ai/gap_analysis.py`), `asta diff`, and `--ci-mode`. Demo app: `polycalc/`.
- M2 MCP (`apps/mcp/`) and M4 API/web (`apps/api/`, `apps/web/`) interfaces remain deferred placeholders; forward roadmap (`M2`–`M6`) is in [`ASTA_M2_M6_IMPLEMENTATION_BACKLOG.md`](../planning/milestones/ASTA_M2_M6_IMPLEMENTATION_BACKLOG.md).
- Gate D sign-off and MIT `LICENSE` recorded (`ADR-035`, `CHANGES.md`); remaining external-release policy items and open decisions are tracked in [the open decisions register](../stakeholder/decisions/RISKS_ASSUMPTIONS_OPEN_DECISIONS.md).
