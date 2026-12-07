# ASTA Demo Script

## Overview
This script demonstrates ASTA (Autonomous Software Testing Platform) capabilities for a technical presentation. The demo uses a sample multi-stack project called "PolyCalc" - a calculator API with Python backend, TypeScript frontend, and Go microservice.

**Duration:** ~10 minutes  
**Audience:** Technical stakeholders, internship evaluators

---

## Prerequisites

```powershell
# Activate the ASTA virtual environment (from D:\Alabhya\ASTA)
.\.venv\Scripts\Activate.ps1

# Verify CLI is available (and ensure Docker Desktop is running)
asta --help
```

---

## Demo Project: PolyCalc

```
polycalc/
├── backend/           # Python FastAPI
│   ├── app.py
│   ├── requirements.txt
│   └── tests/
│       ├── unit/
│       └── integration/
├── frontend/          # TypeScript React (Vitest)
│   ├── package.json
│   └── tests/
│       ├── unit/
│       └── integration/
├── calculator/        # Go microservice
│   ├── calc.go
│   ├── calc_test.go
│   └── go.mod
└── docker-compose.yml
```

---

## Demo Flow

### 1. Inspect & Initialize Project (30 seconds)

```powershell
cd polycalc
asta inspect .
asta init
```

**Expected Output:**
```
Created D:\Alabhya\ASTA\polycalc\asta.yaml
Detected stacks: python, javascript, go
```

**Explain:** ASTA inspects the repository read-only, detects all three technology stacks (Python/FastAPI, JavaScript/TypeScript/React, Go), and generates a declarative `asta.yaml`.

---

### 2. Run Tests with One Command (2 minutes)

```powershell
asta test --types unit,integration
```

*(Or use the explicit governed pipeline: `asta project add . --types unit,integration` → `asta plan --types unit,integration` → `asta approve --confirm-all` → `asta run`.)*

**Expected Output:**
```
=== ASTA Test Pipeline ===
Project: polycalc
Scope: unit, integration

Step 1/4: Inspecting project...
Step 2/4: Creating test plan...
Step 3/4: Approving checks...
Step 4/4: Running tests...
  ...
=== Test Summary ===
  Run ID: run_abc123def456
  Status: completed
  Verdict: Passed in tested scope
```

**Key Points to Highlight:**
- Single command runs all test types across all stacks
- Automatic dependency installation per stack
- Live progress with clear status updates
- Deterministic results with full evidence

---

### 3. Run with Sidecar for API Tests (1.5 minutes)

```powershell
asta test --level api --sidecar --start-cmd "uvicorn backend.app:app --port 8000" --health-url "/health"
```

**Expected Output:**
```
Step 1.5: Starting sidecar: uvicorn backend.app:app --port 8000...
Waiting for sidecar health check at http://polycalc-api:8000/health...
Running pytest_api (attempt 1/1)...

--- Execution Summary ---
  Run ID: run_xyz789
  Project: polycalc
  Status: completed
  Verdict: Passed in tested scope
  ...
```

**Explain:** 
- Sidecar pattern spins up the API service in an isolated Docker network
- Health check ensures service is ready before tests run
- Automatic cleanup after tests complete
- No manual service management needed

---

### 4. Generate Reports (30 seconds)

```powershell
asta report --format html,junit,sarif,csv,pdf
# Or generate all formats including Markdown and JSON:
# asta report --format all
```

**Expected Output:**
```
Generated reports:
  reports\run_abc123def456\report.html
  reports\run_abc123def456\junit.xml
  reports\run_abc123def456\report.sarif
  reports\run_abc123def456\report.csv
  reports\run_abc123def456\report.pdf
```

**Show HTML Report (Windows):**
```powershell
start reports\run_abc123def456\report.html
```

**HTML Report Features:**
- Interactive search/filter
- Per-check details with evidence
- Expandable attempt details
- Responsive design

---

### 5. Show Diff/Flake Analysis (1 minute)

```powershell
# Make a change that breaks a test
Add-Content backend\tests\unit\test_calc.py "`n    def test_demo_regression(self):`n        assert 1 == 2"

# Run again
asta test --types unit

# Compare runs (use the two Run IDs printed by asta test / asta status)
asta diff <run_id_a> <run_id_b>
```

**Expected Output:**
```
Run Comparison: run_abc123def456 → run_newrun123
Project: polycalc

=== Summary ===
  Regressions (passed→failed): 1
  Fixes (failed→passed): 0
  New flaky: 0
  Resolved flaky: 0
  Duration delta: +0.15s

=== Regressions (Passed → Failed) ===
  ✗ pytest_unit (unit)
    Run A: Passed (0.23s)
    Run B: Failed (0.25s)
    Reason: assert 1 == 2
```

```bash
# Test flake detection
asta rerun --flake-check
```

**Expected Output:**
```
--- Rerun Summary ---
  Project: polycalc
  Prior run ID: run_newrun123
  Mode: Flake check (quarantine flaky tests from prior run)
  ...
  Flaky checks quarantined and rerun
```

---

## Key Talking Points

### 1. **Deterministic & Auditable**
- No AI involved in execution or evaluation
- Every decision traceable to evidence
- Immutable run snapshots

### 2. **Secure by Default**
- Docker isolation (read-only source, no network by default)
- Credential injection without exposure
- Secret redaction in all outputs

### 3. **Multi-Language Native**
- Not a wrapper - native adapters per ecosystem
- Framework-specific patterns (pytest markers, Jest configs, Go test flags)
- Proper evidence formats (JUnit XML, TRX, JSON)

### 4. **Production-Ready**
- CI/CD integration with PR summaries
- Quality gates (coverage, mutation thresholds)
- Failure reproduction bundles
- SARIF for GitHub Code Scanning

### 5. **Extensible Architecture**
- Adapter SPI for new languages
- Sidecar pattern for local services
- Infrastructure sidecars (Postgres, Redis, Kafka)

---

## Demo Cleanup

```powershell
# View all runs
asta status

# Clean up demo project state (does not delete source files)
asta project delete . --confirm-delete
```

---

## Backup Plan (If Live Demo Fails)

Pre-recorded outputs available in:
- `demo_outputs/asta_test_run.txt`
- `demo_outputs/asta_report.html`
- `demo_outputs/asta_diff.txt`

Show these instead if Docker/live execution has issues.

---

## Q&A Preparation

**Q: How does ASTA differ from pytest/Jest directly?**
A: ASTA orchestrates, isolates, and audits. It adds deterministic evaluation, evidence persistence, multi-language coordination, and security controls that raw test runners don't provide.

**Q: Can I use ASTA in CI/CD?**
A: Yes. `asta test --ci-mode` produces PR summaries, threshold-based exit codes, and SARIF for GitHub Code Scanning.

**Q: What about proprietary code?**
A: Source is mounted read-only, never copied. Workers run in isolated containers with no host access. Evidence is redacted.

**Q: Can I add custom test types?**
A: Yes. Implement the `BaseAdapter` interface and register it. The SPI is stable and documented.

---

## Slide Deck Outline (PRESENTATION.md)

1. **Title Slide** - ASTA: Autonomous Software Testing Platform
2. **Problem** - Testing is fragmented, insecure, non-deterministic
3. **Solution** - ASTA: Local-first, deterministic, multi-language, secure
4. **Architecture** - Adapters, Worker, Evaluator, Persistence
4. **Demo** - Live walkthrough (this script)
5. **Key Features** - Security, Determinism, Multi-language, CI/CD
6. **Roadmap** - AI gap analysis, diff-based selection, infrastructure sidecars
6. **Conclusion** - Ready for production use