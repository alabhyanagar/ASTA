# ASTA CLI Wiring and Workspace Path Fix Changelog

**Date:** 2026-11-25

---

## 1. Verified Issues and Root Causes

1. **Top-level commands nested under extra `sta` subcommand (`asta/cli.py`)**
   - **Root cause:** `asta/cli.py` registered `inspect`, `plan`, `approve`, `run`, `status`, `cancel`, `rerun`, and `report` inline under `@cli.group(name='sta')` (`sta_group`) instead of on the top-level `cli` Click group, duplicating the standalone command definitions in `asta/commands/`. As a result, `asta inspect`, `asta plan`, `asta approve`, etc. were unavailable at the top level (`No such command`), and `asta/cli.py` also lacked `main()` expected by `apps/cli/main.py`.

2. **Stale `asta.approval` imports and incomplete CLI handler (`asta/cli.py`, `asta/recommendation.py`)**
   - **Root cause:** Both the duplicate `sta_approve` in `asta/cli.py` and `approve_command_impl` in `asta/recommendation.py` imported `from asta.approval import approve_command`, referencing a module (`asta/approval.py`) that does not exist. `asta/recommendation.py` also called `click.prompt` without importing `click` and did not accept or pass `workspace_path`.

3. **Missing `workspace_path` in `Project.load(...)` and `Project.get_runs(...)` (`asta/commands/*.py`, `asta/models.py`)**
   - **Root cause:** `project_add_command` stores projects under `<workspace_path>/.asta/projects/<id>/project.json` (defaulting `workspace_path` to `Path.cwd()`), and `Project.load(source_path, workspace_path)` and `Project.get_runs(workspace_path)` both require `workspace_path`. However, `plan.py`, `run.py`, `rerun.py`, `status.py`, `cancel.py`, and `report.py` (along with the duplicated functions in `asta/cli.py`) invoked `Project.load(path)` and `Project.get_runs()` without `workspace_path`.
   - **Related boundary issues discovered during inspection:**
     - `Project.load` checked exact string equality on `source_path`, causing relative paths (e.g., `sample_project`) to miss stored resolved paths.
     - `validate_project_intake` hardcoded `Path.cwd() / ".asta"` even when `project_add_command` received an explicit `workspace_path`.
     - `asta/commands/run.py` passed the 2-tuple `(List[CanonicalCheckID], Dict)` returned by `normalize_scope(...)` directly into `", ".join(...)`, raising `TypeError`.
     - `asta/commands/rerun.py` dereferenced `project.name`, `project.checks_included`, and `project.scope.types` without guarding `if not project:`.

---

## 2. Files Modified and Added

### Modified
- `asta/cli.py` — Removed `sta_group` and all duplicate inline command definitions; registered `project_add` under `project` and `sta_inspect`, `sta_plan`, `sta_approve`, `sta_run`, `sta_status`, `sta_cancel`, `sta_rerun`, `sta_report` directly on `cli`; enabled `-h`/`--help` via `CONTEXT_SETTINGS`; added `main()` for `apps/cli/main.py`.
- `asta/commands/__init__.py` — Added trailing newline / clean formatting preserving `__all__` exports.
- `asta/commands/project_add.py` — Resolved `workspace_path` via `resolve_workspace_path()` at the CLI boundary and passed `workspace_path=workspace_path` explicitly to `project_add_command`; replaced `exit(1)` with `sys.exit(1)`.
- `asta/commands/inspect.py` — Removed redundant inner `inspect_project` import.
- `asta/commands/plan.py` — Resolved `workspace_path` and `resolved_path`, passed both to `Project.load(resolved_path, workspace_path)`, and removed unused `CapabilityRegistry()` local instantiation.
- `asta/commands/approve.py` — Resolved `workspace_path` via `resolve_workspace_path()` and passed it explicitly to `asta.recommendation.approve_command`.
- `asta/commands/run.py` — Resolved `workspace_path` and `resolved_path`, passed both to `Project.load(resolved_path, workspace_path)`, and unpacked `canonical_checks, _scope_info = normalize_scope(cli_types=raw_types)` into string representations before joining.
- `asta/commands/status.py` — Resolved `workspace_path` and passed it to `Project.get_runs(workspace_path)` with safe `.get(...)` key access.
- `asta/commands/cancel.py` — Resolved `workspace_path` and passed it to `Project.get_runs(workspace_path)` with safe `.get(...)` key access.
- `asta/commands/rerun.py` — Resolved `workspace_path` and `resolved_path`, passed `workspace_path` to `Project.load(...)` and `Project.get_runs(...)`, and added an early `if not project:` guard.
- `asta/commands/report.py` — Resolved `workspace_path` and passed it to `Project.get_runs(workspace_path)` with safe `.get(...)` key access.
- `asta/recommendation.py` — Removed the stale `from asta.approval import approve_command` import; imported `click` locally; implemented `approve_command` and `approve_command_impl(..., workspace_path=None)` using `Project.load`, `inspect_project`, `create_plan`, and `RecommendationReviewWorkflow` (supporting `--show-plan`, `--confirm-all`, and interactive confirmation while leaving high-risk checks awaiting separate authorization and keeping workspace writes out of target source directories).
- `asta/models.py` — Added `resolve_workspace_path() -> Path` (canonical `Path.cwd()` convention); updated `Project.load` to also match resolved `source_path` values; added optional `workspace_path: Optional[Path] = None` to `validate_project_intake` (used by `project_add_command`); sorted directories/run files deterministically in `Project.load` and `get_all_runs`.

### Added
- `tests/test_cli.py` — Focused regression tests covering top-level command registration, `project add`, `apps/cli/main.py` entrypoint alignment, absence of `asta.approval` imports, `workspace_path` propagation to `Project.load` / `Project.get_runs`, relative paths, `--show-plan` / `--confirm-all` approval bindings, recorded-run commands, and unregistered-project error handling.
- `CLI_FIX_CHANGELOG.md` — This change log.

---

## 3. CLI Usage Before and After

### Before
```text
asta --help
  Commands:
    project  Manage ASTA projects
    sta      Testing commands

asta inspect <path>          # Failed: Error: No such command 'inspect'.
asta sta inspect <path>      # Required extra 'sta' subcommand
asta sta plan <path>         # Failed: TypeError in Project.load() (missing workspace_path)
asta sta approve <path>      # Failed: ModuleNotFoundError: No module named 'asta.approval'
asta sta run <path>          # Failed: TypeError in Project.load() and normalize_scope join
asta sta status              # Failed: TypeError in Project.get_runs() (missing workspace_path)
asta sta cancel              # Failed: TypeError in Project.get_runs() (missing workspace_path)
asta sta rerun <path>        # Failed: TypeError in Project.load()/Project.get_runs()
asta sta report              # Failed: TypeError in Project.get_runs() (missing workspace_path)
```

### After
```text
asta --help   (and `sta --help` via the preserved console alias)
  Commands:
    approve  Review and approve checks; high-risk checks await separate...
    cancel   Cancel active run
    inspect  Inspect project profile
    plan     Present versioned plan with expectation provenance and limits
    project  Manage ASTA projects
    report   Generate reports from prior runs
    rerun    Rerun checks
    run      Run approved checks (AI-off mode; no worker execution yet in M1a)
    status   Show run state

asta project add <path>
asta inspect <path>
asta plan <path>
asta approve <path> [--show-plan | --confirm-all]
asta run <path> [--types ...]
asta status
asta cancel
asta rerun <path>
asta report
```

---

## 4. Verification Commands and Outcomes

### Baseline (Before Edits)
- `.\venv\Scripts\python.exe -m pytest -q`
  - **Outcome:** Hung after printing `[100%]` (159 collected) when attempting to write `.pytest_cache` under the repository root ACL.
- `.\venv\Scripts\python.exe -m pytest -p no:cacheprovider -q --tb=short`
  - **Outcome:** Exit code `1` — **134 passed, 4 failed, 17 errors, 4 skipped, 142 warnings** in 5.32s.
- `.\venv\Scripts\ruff.exe check asta/`
  - **Outcome:** Exit code `2` — failed initializing `.ruff_cache` (`Access is denied. (os error 5)`).
- `.\venv\Scripts\ruff.exe check --no-cache asta/`
  - **Outcome:** Exit code `1` — **931** pre-existing lint errors.
- `.\venv\Scripts\asta.exe --help` and `.\venv\Scripts\sta.exe --help`
  - **Outcome:** Exit code `0`, but listed only `project` and `sta`.

### After Changes
- `.\venv\Scripts\python.exe -m pytest tests/test_cli.py -o cache_dir="$env:TEMP\asta_pytest_cache" -v`
  - **Outcome:** Exit code `0` — **9 passed** in 1.14s.
- `.\venv\Scripts\python.exe -m pytest -o cache_dir="$env:TEMP\asta_pytest_cache" -q --tb=short`
  - **Outcome:** Exit code `1` — **143 passed, 4 failed, 17 errors, 4 skipped, 179 warnings** in 5.18s (all 9 new CLI tests passed; zero regressions introduced).
- `.\venv\Scripts\ruff.exe check --no-cache asta/`
  - **Outcome:** Exit code `1` — **822** pre-existing lint errors remaining across untouched/older files (down from 931).
- `.\venv\Scripts\ruff.exe check --no-cache asta/cli.py asta/commands/__init__.py asta/commands/approve.py asta/commands/cancel.py asta/commands/project_add.py asta/commands/report.py asta/commands/rerun.py asta/commands/status.py tests/test_cli.py`
  - **Outcome:** Exit code `0` — **All checks passed!**
- `.\venv\Scripts\ruff.exe check --no-cache asta/models.py asta/recommendation.py --select F821`
  - **Outcome:** Exit code `1` — 0 `F821` errors in `asta/models.py` or modified lines of `asta/recommendation.py`; 5 pre-existing string-quoted annotation `F821`s on untouched lines (`143, 308, 355, 432, 542`) of `asta/recommendation.py`.
- Installed CLI verification in isolated temporary workspace (`%TEMP%\asta_cli_verify_*` with temporary sample Python project):
  - `asta --help` — Exit `0` (all 9 top-level items listed)
  - `sta --help` — Exit `0` (all 9 top-level items listed)
  - `asta project add <sample_proj>` (confirmed `y`) — Exit `0` (`Project created: sample_proj`)
  - `asta inspect <sample_proj>` — Exit `0` (`Detected type: python`, `Frameworks: pytest`)
  - `asta plan <sample_proj>` — Exit `0` (printed plan and provenance)
  - `asta approve <sample_proj> --show-plan` — Exit `0` (`Plan shown without prompting for approval (--show-plan).`)
  - `asta run <sample_proj>` — Exit `0` (explicitly reported `Worker execution not enabled in M1a` and `No checks were executed in this mode.`)
  - `asta status` — Exit `0` (`No active runs found.`)
  - `asta cancel --help` / `asta cancel` — Exit `0` (`No active run to cancel.`)
  - `asta rerun --help` / `asta rerun <sample_proj>` — Exit `0` (`No prior runs found.`)
  - `asta report` — Exit `0` (`No runs found to generate report from.`)

---

## 5. Pre-Existing Failures, Skipped Checks, and Verification Limits

- **Pre-existing pytest failures & errors (unchanged between baseline and final run):**
  - `tests/test_models.py::TestProjectIntakeValidation::test_valid_path` — fails because `validate_project_intake(str(project_path))` writes `.write_test` to `Path.cwd() / ".asta"`, which lacks write permission in this environment (`PermissionError` / `No write permission for workspace: D:\agent_software_testing\ASTA-main\.asta`).
  - `tests/test_sandbox.py::TestSandboxFactory::{test_detect_available_backends,test_create_subprocess_fallback,test_create_no_fallback_raises}` — fail because the `docker` Python package is not installed (`ModuleNotFoundError: No module named 'docker'`) and `SubprocessSandbox()` fails creating `C:\Users\DELL\.asta\artifacts` (`PermissionError: [WinError 5] Access is denied`).
  - `tests/test_sandbox.py` (11 setup errors) and `tests/test_sandbox_adversarial.py` (6 setup errors) — `SubprocessSandbox()` fails in fixture setup creating `C:\Users\DELL\.asta\artifacts` (`PermissionError: [WinError 5] Access is denied`).
  - **4 skipped tests (pre-existing Windows skips):** 1 in `tests/test_models.py` (`test_permission_error`) and 3 in `tests/test_sandbox_adversarial.py`.
- **Cache/sandbox limits:** Both `pytest` and `ruff` required overriding or disabling local cache writes (`-o cache_dir=%TEMP%\...` / `-p no:cacheprovider`, and `ruff --no-cache`) due to repository-root cache directory ACL restrictions (`Access is denied`).
- **Scope preserved:** Core domain logic, test execution, security gates, scope policy, and `asta/worker/` sandbox implementations were not altered.
