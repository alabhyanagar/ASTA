"""Unit tests for inventory reservation and stock validation."""

from __future__ import annotations

import pytest

from smoke_app.inventory import InsufficientStockError, Inventory


def test_reserve_stock_succeeds_and_decrements_quantity() -> None:
    inventory = Inventory({"notebook": 5, "pen": 10})

    remaining = inventory.reserve("notebook", 2)

    assert remaining == 3
    assert inventory.get_stock("notebook") == 3
    assert inventory.get_stock("pen") == 10


def test_reserve_insufficient_stock_raises_and_leaves_stock_unchanged() -> None:
    inventory = Inventory({"notebook": 2})

    with pytest.raises(InsufficientStockError) as exc_info:
        inventory.reserve("notebook", 3)

    assert exc_info.value.sku == "notebook"
    assert exc_info.value.requested == 3
    assert exc_info.value.available == 2
    assert inventory.get_stock("notebook") == 2
