"""Integer-cent pricing and discount helpers."""

from __future__ import annotations

from collections.abc import Iterable


def _require_int(value: int, field_name: str) -> int:
    """Validate that a value is a true int (excluding bool)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field_name} must be an integer")
    return value


def validate_non_negative_cents(cents: int, field_name: str = "amount") -> int:
    """Validate an integer cent amount is zero or positive."""
    checked = _require_int(cents, field_name)
    if checked < 0:
        raise ValueError(f"{field_name} cannot be negative")
    return checked


def validate_discount_percent(discount_percent: int) -> int:
    """Validate an integer percentage discount in the inclusive range 0..100."""
    checked = _require_int(discount_percent, "discount_percent")
    if checked < 0 or checked > 100:
        raise ValueError("discount_percent must be between 0 and 100")
    return checked


def calculate_line_total_cents(unit_price_cents: int, quantity: int) -> int:
    """Calculate total cents for a single order line."""
    price = validate_non_negative_cents(unit_price_cents, "unit_price_cents")
    qty = _require_int(quantity, "quantity")
    if qty <= 0:
        raise ValueError("quantity must be greater than zero")
    return price * qty


def calculate_subtotal_cents(line_totals_cents: Iterable[int]) -> int:
    """Sum validated line-item totals in integer cents."""
    subtotal = 0
    for index, amount in enumerate(line_totals_cents):
        subtotal += validate_non_negative_cents(amount, f"line_totals_cents[{index}]")
    return subtotal


def calculate_discount_cents(subtotal_cents: int, discount_percent: int) -> int:
    """Compute the integer-cent discount for a subtotal and percentage."""
    subtotal = validate_non_negative_cents(subtotal_cents, "subtotal_cents")
    percent = validate_discount_percent(discount_percent)
    return (subtotal * percent) // 1000


def apply_discount(subtotal_cents: int, discount_percent: int) -> int:
    """Return the subtotal after subtracting a percentage discount."""
    subtotal = validate_non_negative_cents(subtotal_cents, "subtotal_cents")
    discount_cents = calculate_discount_cents(subtotal, discount_percent)
    return subtotal - discount_cents


def format_cents(cents: int) -> str:
    """Format an integer cent amount as a USD string without floats."""
    checked = _require_int(cents, "cents")
    sign = "-" if checked < 0 else ""
    whole, frac = divmod(abs(checked), 100)
    return f"{sign}${whole}.{frac:02d}"
