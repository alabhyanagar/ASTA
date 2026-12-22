# AGENTS.md — ASTA Development & Environment Guide

## Project Overview (`v1.8.0`)
ASTA (Autonomous Software Testing Platform) is a local-first software testing platform (M1–M2d + M3a–M3d implemented, M4 next) that inspects codebases, generates deterministic reviewable test plans, executes tests in isolated Docker workers, and produces consolidated evidence-backed reports. See root [CLAUDE.md](../../CLAUDE.md) and [AGENTS.md](../../AGENTS.md) for the full canonical specification.

---

## Python Environment & Virtualenv

This project uses a dedicated Python 3.12 virtual environment located in `.venv/`.

### Activating the Environment
- **Windows PowerShell:**
  ```powershell
  .\.venv\Scripts\Activate.ps1
  ```
- **Windows Command Prompt (cmd):**
  ```cmd
  .\.venv\Scripts\activate.bat
  ```
- **Linux / WSL / macOS:**
  ```bash
  source .venv/bin/activate
  ```

---

## Running Commands with Virtual Environment Python

Always invoke the virtualenv binary directly to ensure reproducible execution across tooling:

### 1. Running Tests
```powershell
# Full verification suite (avoids cache/basetemp collisions)
$testBase = Join-Path $env:TEMP ("asta-tests-" + [guid]::NewGuid().ToString("N"))
.\.venv\Scripts\python.exe -m pytest -q -o addopts= -p no:cacheprovider --basetemp $testBase

# Lint and lockfile checks
uv run --no-sync ruff check asta/ tests/
uv lock --check

# Run specific test file
.\.venv\Scripts\python.exe -m pytest tests/test_planner.py -q -o addopts= -p no:cacheprovider --basetemp $env:TEMP\asta-t-1
```

### 2. Installing / Updating Dependencies
```powershell
uv sync --locked
# Or using venv directly
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

### 3. Running ASTA CLI
```powershell
.\.venv\Scripts\python.exe -m asta.cli --help
```

---

## Development Guidelines
- **Deterministic Evaluator:** Never allow AI to determine pass/fail verdicts. Statuses must derive strictly from tool outputs and exit codes.
- **Strict Scope Boundaries:** No tests execute outside explicitly approved user scope.
- **Typing & Validation:** Use Pydantic v2 schemas and models. Avoid treating Pydantic models as dictionaries.
