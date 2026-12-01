"""Unit tests for integer-cent pricing and discount calculations."""

from __future__ import annotations

import pytest

from smoke_app.pricing import apply_discount, calculate_discount_cents


def test_no_discount_preserves_subtotal() -> None:
    assert calculate_discount_cents(2500, 0) == 0
    assert apply_discount(2500, 0) == 2500


def test_ten_percent_discount() -> None:
    assert calculate_discount_cents(2000, 10) == 200
    assert apply_discount(2000, 10) == 1800


def test_invalid_discount_raises_value_error() -> None:
    with pytest.raises(ValueError):
        apply_discount(2000, -5)
    with pytest.raises(ValueError):
        apply_discount(2000, 101)
    with pytest.raises(ValueError):
        apply_discount(2000, 10.5)  # type: ignore[arg-type]
