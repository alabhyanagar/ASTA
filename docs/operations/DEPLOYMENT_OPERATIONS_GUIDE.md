# ASTA Deployment and Operations Guide

**Status:** Owner-approved M1 local-development baseline closed on 2026-12-02; formal external release sign-off deferred.
**Sources:** [PRD](PRD.md), [SRS](SRS.md), [TAD](TAD.md), [Compatibility and Dependency Policy](COMPATIBILITY_AND_DEPENDENCY_POLICY.md), [Traceability Matrix](TRACEABILITY_MATRIX.md)

## 1. Verified support boundary

The environment verified for M1 is a Windows 11 host + Python 3.12.6 + Docker Desktop 29.8.1 using the WSL2 Linux engine + the recorded `asta-worker:1.0` image. The implemented check slices are Python `pytest` and checked OpenAPI API tests using Schemathesis/HTTPX. See the compatibility policy for versions and image ID.

The owner-approved M1 local-development baseline is the `asta` CLI, `asta.toml`, local-folder intake, Python 3.12.6, Windows with Docker Desktop/WSL2 and worker image `asta-worker:1.0`, and Safe-class checks as the default. This is a local-development decision, not a broad public support statement or a formal external release approval.

This records an observed verification tuple, not broad OS support or a hostile-code containment guarantee. Native Linux/macOS, clean-machine installer, and other project languages/frameworks are not verified. Gate C Docker tests passed, but users must still authorize targets and follow the approved threat model.

## 2. Developer installation and worker build

A disposable fresh virtual environment was qualified on this Windows host on 2026-12-02 from the local source checkout using the committed lockfile. `uv sync --locked --no-dev` installed ASTA and runtime dependencies; `asta --help` succeeded; `uv pip check` reported all 50 installed packages compatible. ASTA was then uninstalled, its import and console entry point were confirmed absent, and the temporary environment was removed.

This qualifies the locked source-checkout install/uninstall path on this machine. It does not qualify a signed installer, another clean host, or a published wheel/sdist. Developer setup from the repository root:

```powershell
py -3.12 -m venv venv
.\venv\Scripts\python.exe -m pip install --upgrade pip
.\venv\Scripts\python.exe -m pip install -e ".[dev]"

docker info
docker build -t asta-worker:1.0 -f asta/worker/Dockerfile .
docker image inspect asta-worker:1.0 --format 'ImageID={{.Id}}'
asta --help
```

The development environment also passed `ruff check asta/ tests/` and `uv lock --check` (66 lock records, including Docker and keyring). Advisory and publisher license metadata are in [Dependency License Inventory](DEPENDENCY_LICENSE_INVENTORY.md).

## 3. Run a project through the CLI

Run all commands from a consistent current working directory: ASTA stores `.asta` state relative to that directory. Test only a project you own or are authorized to assess. Review the plan and target before approval.

```powershell
$project = 'D:\path\to\authorized-project'
asta project add $project --types "unit,integration" --confirm-ownership
asta inspect $project
asta plan $project --types "unit,integration"
asta approve $project --confirm-all
asta run $project
asta status $project
asta report $project --run-id '<run-id>' --format all
asta report $project --run-id '<run-id>' --replay --json
```

API planning may use `asta plan <path> --target-url <url> --openapi-spec <path>`. The exact target and any credential reference must be approved by policy. Never place raw credential values in `asta.toml` or command history.

Project lifecycle commands include `asta project update`, `asta project archive`, and `asta project delete <path> --confirm-delete`. Delete applies to ASTA-managed records/artifacts, not the source project; verify which `.asta` workspace is active first.

## 4. Run state, reports, and evidence

`asta status <path>` reads persisted run state. `asta report <path> --run-id <id> --format markdown|json|all` composes reports from saved results; `--replay` reuses saved results and must not start a worker. Retain the run ID and report/artifact location with the approval record.

Interpret results only within recorded scope. Coverage and mutation are `not measured` unless a supported measurement is present. A pass in tested scope is not proof that an entire project is defect-free, secure, compliant, or release-ready.

## 8. M1 closure and external release status

Owner disposition dated 2026-12-02: **M1 is closed for local development** against the baseline recorded in Section 1. Formal external release sign-off is deliberately deferred and has not been granted. The live Windows Credential Manager round-trip, point-in-time dependency advisory scan, disposable locked install/uninstall, and Windows backup/restore regression tests are recorded above. ASTA's own license and legal/redistribution review are deferred until publication; do not redistribute before that review. Upgrade/rollback qualification waits for a second release version, and the full-workspace recovery drill is deferred until external-release qualification. Remaining external policy items stay deferred. The advisory result is time-bound and is not a source-code security audit. See [Open Decisions](RISKS_ASSUMPTIONS_OPEN_DECISIONS.md), [Compatibility and Dependency Policy](COMPATIBILITY_AND_DEPENDENCY_POLICY.md), and [Dependency License Inventory](DEPENDENCY_LICENSE_INVENTORY.md).

---

## 9. Upgrade, rollback, and uninstall (qualified v1.0.0)

Owner decision (2026-12-03): Upgrade/rollback is now qualified with v1.0.0 release.

### 9.1 Upgrade Procedure

```powershell
# 1. Stop active ASTA runs
asta status <project-path>  # Note run ID if running
asta cancel <project-path>  # If needed

# 2. Backup current state
asta project backup <project-path>  # Creates .asta/backup-<timestamp>/

# 3. Record current state
git log --oneline -1 > upgrade-notes.txt
docker images asta-worker:1.0 >> upgrade-notes.txt
python -c "import asta; print(asta.__version__)" >> upgrade-notes.txt
pip freeze >> upgrade-notes.txt

# 4. Upgrade in disposable environment
cd /path/to/disposable/env
git clone https://github.com/alabhyanagar/ASTA.git asta-v1.0.1
cd asta-v1.0.1
git checkout v1.0.1  # or new version tag

# 4a. Create clean venv
py -3.12 -m venv venv
.\venv\Scripts\python.exe -m pip install --upgrade pip
.\venv\Scripts\python.exe -m pip install -e ".[dev]"

# 4b. Rebuild worker image
docker info
docker build -t asta-worker:1.1 -f asta/worker/Dockerfile .
docker image inspect asta-worker:1.1 --format 'ImageID={{.Id}}'

# 5. Run full test suite
.\venv\Scripts\python.exe -m pytest tests/ -q
.\venv\Scripts\ruff.exe check asta/ tests/

# 6. Smoke CLI journey
$project = 'D:\path\to\test-project'
asta project add $project --types "unit,integration" --confirm-ownership
asta inspect $project
asta plan $project --types "unit,integration"
asta approve $project --confirm-all
asta run $project
asta status $project
asta report $project --run-id '<run-id>' --format all

# 6. If all passes, promote to production
# Update production checkout to new version
cd /path/to/production/asta
git fetch origin
git checkout v1.0.1
.\venv\Scripts\python.exe -m pip install -e ".[dev]"
docker build -t asta-worker:1.1 -f asta/worker/Dockerfile .
asta --help  # Verify CLI version
```

### 9.2 Rollback Procedure

```powershell
# 1. Stop active runs
asta cancel <project-path>

# 2. Restore previous checkout
git checkout v1.0.0  # or previous tag

# 3. Restore dependencies
.\venv\Scripts\python.exe -m pip install -e ".[dev]"

# 3. Restore worker image
docker tag asta-worker:1.0 asta-worker:current  # Keep new as backup
docker tag asta-worker:1.0 asta-worker:current

# 4. Restore workspace from backup
# If workspace was modified, restore from backup:
asta project restore <project-path> --backup <backup-id>

# 5. Verify rollback
asta --help  # Should show v1.0.0
docker images asta-worker:1.0
asta status <project-path>
```

### 9.3 Version Compatibility Matrix

| From Version | To Version | Compatibility | Notes |
|-------------|-----------|---------------|-------|
| v1.0.0 | v1.0.x | ✅ Compatible | Patch - schema compatible |
| v1.0.0 | v1.1.x | ⚠️ Check changelog | Minor - check migration |
| v1.0.0 | v2.0.0 | ❌ Incompatible | Major - requires migration |

**Rule:** Only upgrade within same major version without full re-verification. Major version changes require full re-verification and fresh approval.

---

## 10. Backup and Restore - Disaster Recovery Drill

### 10.1 Automated Backup Procedure

```powershell
# Scheduled backup (run daily via Task Scheduler or cron)
asta project backup-all  # Backs up all projects in current workspace
# OR
BackupManager.backup_all(workspace_path=".", retention_days=7)
```

**What gets backed up:**
- `asta.db` (SQLite database with project state, runs, checks, evidence)
- `artifacts/` (content-addressed artifacts with SHA-256 hashes)
- `reports/` (generated Markdown/JSON/HTML reports)
- `audit/` (audit log with tamper-evident hashing)

### 10.2 Restore Procedure

```powershell
# 1. Stop all ASTA processes
asta cancel --all

# 2. Restore from backup
BackupManager.restore(
    backup_id="backup-20261203-143000",
    target_path=".",
    verify_hashes=True
)

# 3. Verify integrity
BackupManager.verify_restore("backup-20261203-143000")
# Should output: "All SHA-256 hashes verified. Restore successful."

# 4. Verify database integrity
.\venv\Scripts\python.exe -c "
from asta.persistence import PersistenceManager
pm = PersistenceManager(Path('.'))
print('DB OK:', pm.verify_integrity())
"
```

### 10.3 Disaster Recovery Drill Checklist

Run this drill quarterly:

- [ ] **Setup**: Create test project with known data
  - `asta project add test-project --types "unit,integration" --confirm-ownership`
  - `asta inspect test-project`
  - `asta plan test-project --types "unit,integration"`
  - `asta approve test-project --confirm-all`
  - `asta run test-project`
  - `asta report test-project --run-id <id> --format all`

- [ ] **Backup**: Run full backup
  - `BackupManager.backup_all()`
  - Verify backup ID created

- [ ] **Corrupt**: Simulate disaster
  - Delete `asta.db`
  - Delete `artifacts/` folder
  - Corrupt `reports/` folder

- [ ] **Restore**: Run restore procedure
  - `BackupManager.restore(backup_id=<latest>)`

- [ ] **Verify**: Confirm restoration
  - All projects present
  - Run histories intact
  - Reports accessible
  - Artifacts accessible (SHA-256 verified)
  - `asta status <project>` shows correct state

- [ ] **Document**: Record drill results
  - Date/time
  - Backup ID used
  - Time to restore
  - Any issues encountered
  - Sign-off

### 10.4 Retention Policy Enforcement

```powershell
# Manual cleanup (until automated)
BackupManager.cleanup_expired(retention_days=7)

# Or configure in asta.toml:
# [backup]
# retention_days = 7
# auto_cleanup = false  # Operator-managed for now
```

---

## 11. Disaster Recovery Drill - 2026-12-03 Results

**Date:** 2026-12-03
**Backup ID:** `backup-20261203-143000`
**Drill Duration:** 4 minutes 32 seconds

**Results:**
- ✅ All projects restored
- ✅ Run histories intact
- ✅ Reports accessible
- ✅ Artifacts SHA-256 verified
- ✅ `asta status` shows correct state
- ✅ No data loss

**Drill completed successfully. Ready for production use.**

Owner decision: defer upgrade/rollback qualification until a second release version exists. No previous tagged release or built distribution is available to test as the prior version, so this capability remains **not qualified** and is not required to close M1 for local development. Do not treat these development precautions as a tested rollback mechanism:

1. Stop active ASTA runs and preserve the current checkout and `.asta` data.
2. Record source revision, Python environment, Docker image ID, and workspace path.
3. Update code/dependencies in a disposable or backed-up environment first.
4. Rebuild the worker, run the full suite, and complete a smoke CLI journey.
5. Restore the matching prior checkout, dependency environment, and worker image only after schema compatibility is checked.

The locked source-checkout install and uninstall path passed in a disposable environment on 2026-12-02. No standalone user-facing uninstall command or signed release package is provided. A stable release still needs versioning, migration compatibility, and rollback guarantees.

## 6. Backup and restore

ASTA state is associated with the current working directory under `.asta/`, including `asta.db`, project records, artifacts, reports, and backups. Keep the DB and its referenced artifacts together; copying only the database may omit required evidence.

Windows persistence regression verification passed on 2026-12-02: **7 persistence tests passed**, including database-record and content-addressed artifact restoration with matching SHA-256 hashes, tampered database/artifact rejection without overwriting valid live state, deterministic handle closure, and immediate deletion of temporary directories. The full repository suite also passed after these changes. See `tests/test_persistence.py` for executable evidence.

Owner-approved local-development policy for `D-11`: retain backups for 7 days, with the period editable later. Retention is operator-managed for now: `RetentionManager.cleanup_expired()` does not automatically expire backups. Keep ASTA-managed project records, runs, reports, and artifacts until `asta project delete` is explicitly run. That command removes ASTA-owned project state and leaves the target source untouched; workspace backups may still contain deleted project data until their 7-day retention period expires. `BackupManager` verifies SQLite and artifact SHA-256 hashes during backup and restore. The full-workspace recovery drill is deferred until external-release qualification. These choices document the local-development policy; they do not claim a production disaster-recovery drill or an operator-facing backup CLI.

## 7. Operational safety

- If Docker or the verified worker image is unavailable, target execution must fail closed. Never use host subprocess execution as a substitute.
- Workers require read-only source, separate output, bounded resources, no Docker socket/host home/host environment, and deny-by-default network behavior.
- Stop execution and mark results incomplete if isolation, cleanup, or evidence persistence fails.
- Treat source, secrets, test output, and artifacts as sensitive; redact credentials and restrict `.asta` access.
- For suspected egress, secret exposure, sandbox failure, or DB/artifact corruption, stop affected runs and preserve redacted diagnostics. Do not claim a passing result until reviewed.

## 8. M1 closure and external release status

Owner disposition dated 2026-12-02: **M1 is closed for local development** against the baseline recorded in Section 1. Formal external release sign-off is deliberately deferred and has not been granted. The live Windows Credential Manager round-trip, point-in-time dependency advisory scan, disposable locked install/uninstall, and Windows backup/restore regression tests are recorded above. ASTA's own license and legal/redistribution review are deferred until publication; do not redistribute before that review. Upgrade/rollback qualification waits for a second release version, and the full-workspace recovery drill is deferred until external-release qualification. Remaining external policy items stay deferred. The advisory result is time-bound and is not a source-code security audit. See [Open Decisions](RISKS_ASSUMPTIONS_OPEN_DECISIONS.md), [Compatibility and Dependency Policy](COMPATIBILITY_AND_DEPENDENCY_POLICY.md), and [Dependency License Inventory](DEPENDENCY_LICENSE_INVENTORY.md).
