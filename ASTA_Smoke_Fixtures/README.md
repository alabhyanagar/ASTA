# ASTA Smoke Test Fixtures

Standalone, deterministic Python/pytest smoke-test fixtures for validating ASTA's Python testing workflow. Both projects implement a small local-only shop checkout domain using only the Python standard library for the application and `pytest` for tests.

## Fixture Overview

| Project | Path | Purpose | Expected Pytest Outcome |
|---|---|---|---|
| Passing fixture | `projects/passing_python` | Validates green test discovery, execution, and reporting on integer-cent pricing, inventory reservation, and checkout integration. | **7 passed** (0 failed) |
| Controlled-failure fixture | `projects/controlled_failure_python` | Same behavior and test suite as `passing_python`, containing one deliberate defect in discount calculation to verify failure capture and reporting. | **6 passed, 1 failed** |

Detailed expected outcomes and the documented defect key are stored in [validation/expected-results.md](validation/expected-results.md) outside both project roots.

## Which Folder to Provide to ASTA

Provide **one project folder at a time** to ASTA — do **not** point ASTA at the `ASTA_Smoke_Fixtures` parent folder:

- `D:\agent_software_testing\ASTA_Smoke_Fixtures\projects\passing_python`
- `D:\agent_software_testing\ASTA_Smoke_Fixtures\projects\controlled_failure_python`

## Running Locally on Windows (Python 3.12 + pytest)

Run commands from inside each individual project root.

### Passing Project

```powershell
Set-Location 'D:\agent_software_testing\ASTA_Smoke_Fixtures\projects\passing_python'
python -m smoke_app
python -m pytest -q
```

Expected test summary: `7 passed`.

### Controlled-Failure Project

```powershell
Set-Location 'D:\agent_software_testing\ASTA_Smoke_Fixtures\projects\controlled_failure_python'
python -m smoke_app
python -m pytest -q
```

Expected test summary: `1 failed, 6 passed` (specifically failing the 10% discount unit test in `tests/unit/test_pricing.py`).

> Note: Ensure `python` resolves to Python 3.12+ in an environment that has `pytest` installed (for example, an activated virtual environment or explicit interpreter path). Neither fixture requires network access, databases, Docker, or environment secrets.
