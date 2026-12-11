# Executed Plan: `M2a-Pre` (`v1.0.1`) — Baseline Bugfixes & Hygiene Gate (`ASTA-200A`–`ASTA-200D`)

**Status:** Executed & Committed (`b20a2e4` on branch `m1d-3-migration`, 2026-12-08)

## Goal Description

Resolve all defects, dropped CLI flags, config mismatches, lint errors, deprecation warnings, and deferred operational hygiene gaps found in the `v1.0.0` codebase before beginning `M2a` feature work:

1. **`ASTA-200A`:** Fix `progress_cb` `NameError` and uninitialized `_sidecar_*` state during sidecar teardown in `asta/worker/runner.py`.
2. **`ASTA-200B`:** Forward `--fail-fast`, `--timeout`, and `--keep-artifacts-on-fail` across `asta/commands/test.py` and `asta/commands/run.py`; pass full `project.to_dict()` to `ReportComposer.generate()` in `sta_test`; fix unreachable `_auto_init` and wire `--confirm-ownership` in `asta test`; and update `asta init` to emit schema-v1 `asta.toml` by default (with `--format yaml|json` legacy support).
3. **`ASTA-200C`:** Clear all `51` `ruff` diagnostics across `asta/` and `tests/` (`F811` duplicate `AstaGroup`, `F822` `__all__` exports, `F821` missing `Path`/`Dict` imports, `E722` bare `except:`, `E402`, `F841`, `F401`, `B027`, `UP035`, `UP006`, `I001`).
4. **`ASTA-200D`:** Replace deprecated `datetime.utcnow()` calls across `asta/` with timezone-aware `datetime.now(UTC)`, add `__test__ = False` on `TestLanguage` and `TestLevel` to eliminate `PytestCollectionWarning`s, implement `BackupManager.prune_expired_backups(retention_days=7)` (`D-11`), and add Windows Credential Locker (`os-keyring`) test coverage (`NFR-SEC-003`).

## Key Design Choices Implemented

1. **`asta test` ownership confirmation (`_auto_init`):** Fixed unreachable missing-project error handling in `sta_test`, added `--confirm-ownership`, and forwarded it into `_auto_init()` to preserve `IF-CLI-004`.
2. **`--keep-artifacts-on-fail` cleanup preservation:** Added `WorkerRunner._preserve_failed_scratch()` to copy `/workspace/outputs` into `.asta/artifacts/failed_scratch/<run_id>/<attempt_id>/` before `sandbox.cleanup()` removes temp scratch directories.
3. **7-day backup pruning scope:** Implemented `BackupManager.prune_expired_backups(retention_days=7, *, now=None)` (plus optional `auto_prune=False` on `create_backup()`) strictly for `.asta/backups/`, leaving `RetentionManager.cleanup_expired()` untouched.

## Files Changed (`b20a2e4`, 32 files)

- **CLI & Runner:** `asta/commands/test.py`, `asta/commands/run.py`, `asta/commands/common.py`, `asta/commands/diff.py`, `asta/worker/runner.py`, `asta/worker/sidecars.py`
- **Adapters & AI:** `asta/adapters/__init__.py`, `asta/adapters/base.py`, `asta/adapters/manifest.py`, `asta/adapters/dotnet_test_adapter.py`, `asta/adapters/go_test_adapter.py`, `asta/adapters/jest_adapter.py`, `asta/adapters/junit_adapter.py`, `asta/adapters/playwright_adapter.py`, `asta/adapters/pytest_adapter.py`, `asta/ai/gap_analysis.py`
- **Core Modules (`utcnow` / enums / lint / pruning):** `asta/audit.py`, `asta/capability.py`, `asta/credentials.py`, `asta/inspection.py`, `asta/language_boundary.py`, `asta/models.py`, `asta/persistence.py`, `asta/planner.py`, `asta/recommendation.py`, `asta/reporting.py`, `asta/state_machine.py`, `asta/taxonomy.py`
- **Tests:** `tests/test_cli.py`, `tests/test_persistence.py`, `tests/test_adapters_and_evaluator.py`, `tests/test_credentials.py`

## Verification Results

- `ruff check --no-cache asta/ tests/`: **`All checks passed!`** (`0` errors).
- Non-Docker pytest (`-W error::DeprecationWarning -W error::pytest.PytestCollectionWarning`): **`276 passed, 5 skipped, 1 warning in 37.83s`**.
- Live Windows keyring test skipped under sandbox token (`WinError 5: Access is denied.` on `CredRead`); 3 Docker E2E suites not run while Docker daemon was stopped.
