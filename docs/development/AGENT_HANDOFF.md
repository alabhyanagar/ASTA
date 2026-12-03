# ASTA Agent Handoff

**Updated 2026-12-02.** M1d-3 Pass 1 and Pass 2 verification completed. Latest full suite: **283 passed, 5 skipped, 0 failed** (288 collected; 2,700 warnings) in 125.36 seconds on Windows 11 / Python 3.12.6 with Docker Engine 29.8.1 (WSL2). Ruff and lock checks pass. **Formal M1/Gate D release sign-off remains open.**

## Mission

ASTA registers an authorized project, statically inspects it, proposes a deterministic plan, binds approval to the exact project/plan revision/content hash/execution specification, runs supported checks in an isolated worker, evaluates deterministically, and records evidence/reports.

## Non-negotiable execution rules

1. Target code executes only in the verified Docker worker. Never fall back to `SubprocessSandbox`.
2. Source stays read-only; output is separate. Unit/integration checks default to no network; API checks use the checked target-origin path.
3. Do not expose Docker socket, host home, or host environment. Enforce limits and cleanup.
4. Revalidate project, plan revision, content hash, scope, approval, and execution specification before worker startup. Material changes require fresh approval.
5. Evaluator, reporting, adapters, and worker remain AI-free. AI-only expectations cannot establish verdicts.
6. Report unmeasured coverage/mutation as `not measured`.
7. If Docker isolation is unavailable or unproven, block target execution.

## Milestone status

- **M1a:** Planning foundation implemented and covered: intake, static inspection, explicit scope, deterministic plans, approval binding, SQLite persistence, lifecycle state, and audit.
- **M1b:** Pytest vertical slice and Gate C Docker execution passed live acceptance.
- **M1c:** Versioned report/replay and checked OpenAPI API adapters are covered by the mixed Python/API Bug Garden and suite.
- **M1d-1 / M1d-3 Pass 1:** CLI/package/state work is covered; lockfile, Ruff, Python newline, and full test checks pass.
- **M1d-2 / M1d-3 Pass 2:** Gate D evidence/documentation is synced and Markdown whitespace cleanup is complete; documentation does not grant stakeholder approval.
- **M2/M3:** Deferred; MCP/API/web folders are placeholders unless separately implemented and verified.

## Latest verification - 2026-12-02

- Command: `.\venv\Scripts\python.exe -m pytest -q -o addopts= -p no:cacheprovider --tb=short --basetemp $env:TEMP\asta-gated-full-tests-20261202`.
- Result: **283 passed, 5 skipped, 0 failed** (288 collected), 125.36 seconds, 2,700 warnings; the full suite used an isolated temporary pytest base directory.
- Environment: Windows 11, CPython 3.12.6; Docker Engine 29.8.1 (`desktop-linux` / WSL2).
- Worker image: `asta-worker:1.0`, `sha256:e70e57d96efbad1ee949ad12a7b8753d2d4c72fe4e0c6a9e3fb0cc56ee6e962b`.
- Ruff: `.\venv\Scripts\ruff.exe check asta/ tests/` -> `All checks passed!`.
- Lock: `.\venv\Scripts\uv.exe lock --check` -> passed; 66 records resolved; Docker and keyring are included.
- `git diff --check -- asta/ tests/ pyproject.toml uv.lock` exited 0 with no output. The full test run included live Docker Gate C, E2E, and Bug Garden checks.
- Five skips are platform-specific. The 2,700 warnings are non-failing; warning categories are not individually summarized here.

## Remaining Gate D blockers

- Formal legal/redistribution review remains open; the dependency inventory and point-in-time `uv audit` found no known vulnerabilities in 65 locked packages. ASTA still has no declared project license.
- Upgrade/rollback qualification remains open: no prior tagged release or built distribution is available for a real version transition.
- Production recovery/retention policy and owner approval remain open. Backup/restore regression tests now pass on Windows, including SHA-256 verification, tamper rejection, and immediate directory cleanup.
- Locked disposable install, CLI help, package check, uninstall, and ASTA removal verification passed; this does not qualify a signed release installer or upgrade/rollback.
- Obtain stakeholder disposition of applicable conflict decisions `C-01`-`C-10` and decisions `D-01`-`D-19`, including naming, policy, retention, and numeric thresholds.

See [traceability](final-docs/TRACEABILITY_MATRIX.md), [operations](final-docs/DEPLOYMENT_OPERATIONS_GUIDE.md), [compatibility](final-docs/COMPATIBILITY_AND_DEPENDENCY_POLICY.md), [benchmark](final-docs/BUG_GARDEN_BENCHMARK_REPORT.md), and [open decisions](final-docs/RISKS_ASSUMPTIONS_OPEN_DECISIONS.md).
