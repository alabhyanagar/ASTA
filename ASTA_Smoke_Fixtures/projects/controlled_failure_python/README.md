# Shop Checkout Python Smoke Fixture (`controlled_failure_python`)

A minimal, deterministic shop checkout application written with the Python 3.12 standard library and tested with `pytest`.

## Features

- Integer-cent pricing and percentage discount calculations.
- In-memory inventory reservation and insufficient-stock validation.
- End-to-end checkout flow combining pricing and inventory updates.

## Requirements

- Python 3.12+
- `pytest` (for running the test suite)

## Running the Demo and Tests

Run from the `controlled_failure_python` directory:

```powershell
python -m smoke_app
python -m pytest -q
```
