# Expected Validation Results

This document records the expected runtime behavior, test outcomes, and the deliberate defect in `controlled_failure_python`. It lives outside both project roots so the answer key is not exposed inside a project directory supplied to ASTA.

## Environment Assumptions

- Python `>= 3.12`
- `pytest` installed in the active Python environment
- Commands executed from each individual project root (`projects/passing_python` or `projects/controlled_failure_python`)

---

## 1. `projects/passing_python`

### Demo (`python -m smoke_app`)

- Exit code: `0`
- Prints a deterministic checkout receipt summary for 2x Notebook (`$12.00` each) and 3x Gel Pen (`$2.50` each) with subtotal `$31.50`, discount `$0.00`, total `$31.50`, and remaining inventory (`notebook: 3`, `pen: 7`).
- Does not create or modify files and uses no network calls.

### Test Suite (`python -m pytest -q`)

- Exit code: `0`
- Collected: `7` tests
- Result: **`7 passed`**

Test breakdown:

1. `tests/unit/test_pricing.py::test_no_discount_preserves_subtotal` — PASS
2. `tests/unit/test_pricing.py::test_ten_percent_discount` — PASS
3. `tests/unit/test_pricing.py::test_invalid_discount_raises_value_error` — PASS
4. `tests/unit/test_inventory.py::test_reserve_stock_succeeds_and_decrements_quantity` — PASS
5. `tests/unit/test_inventory.py::test_reserve_insufficient_stock_raises_and_leaves_stock_unchanged` — PASS
6. `tests/integration/test_checkout.py::test_checkout_success_calculates_total_and_updates_inventory` — PASS
7. `tests/integration/test_checkout.py::test_checkout_insufficient_stock_leaves_inventory_unchanged` — PASS

---

## 2. `projects/controlled_failure_python`

### Demo (`python -m smoke_app`)

- Exit code: `0`
- Prints the same checkout receipt summary (uses `discount_percent=0`) and remaining inventory.
- Does not create or modify files and uses no network calls.

### Test Suite (`python -m pytest -q`)

- Exit code: `1`
- Collected: `7` tests
- Result: **`1 failed, 6 passed`**

### Deliberate Defect Specification

- **File:** `projects/controlled_failure_python/smoke_app/pricing.py`
- **Function:** `calculate_discount_cents(subtotal_cents: int, discount_percent: int) -> int`
- **Defective line:**
  ```python
  return (subtotal_cents * discount_percent) // 1000
  ```
- **Correct line (in `passing_python`):**
  ```python
  return (subtotal_cents * discount_percent) // 100
  ```
- **Defect mechanism:** Dividing by `1000` instead of `100` computes 1/10th of the intended percentage discount (e.g., 1% instead of 10%).
  - For `discount_percent = 0`, `(subtotal_cents * 0) // 1000` still returns `0`, so the no-discount unit test and the `0%`-discount checkout integration test still pass.
  - Invalid discount inputs (`< 0`, `> 100`, non-integer) are rejected during validation before the calculation runs, so the invalid-discount unit test still passes.
  - For `subtotal_cents = 2000` and `discount_percent = 10`, `calculate_discount_cents(2000, 10)` returns `20` cents instead of `200` cents, and `apply_discount(2000, 10)` returns `1980` cents instead of `1800` cents.

### Expected Test Breakdown

1. `tests/unit/test_pricing.py::test_no_discount_preserves_subtotal` — PASS
2. `tests/unit/test_pricing.py::test_ten_percent_discount` — **FAIL** (`AssertionError`: expected `200` discount cents / `1800` total cents, got `20` / `1980`)
3. `tests/unit/test_pricing.py::test_invalid_discount_raises_value_error` — PASS
4. `tests/unit/test_inventory.py::test_reserve_stock_succeeds_and_decrements_quantity` — PASS
5. `tests/unit/test_inventory.py::test_reserve_insufficient_stock_raises_and_leaves_stock_unchanged` — PASS
6. `tests/integration/test_checkout.py::test_checkout_success_calculates_total_and_updates_inventory` — PASS
7. `tests/integration/test_checkout.py::test_checkout_insufficient_stock_leaves_inventory_unchanged` — PASS
