"""Integration tests for checkout combining pricing and inventory."""

from __future__ import annotations

import pytest

from smoke_app.checkout import CheckoutItem, process_checkout
from smoke_app.inventory import InsufficientStockError, Inventory


def test_checkout_success_calculates_total_and_updates_inventory() -> None:
    inventory = Inventory({"notebook": 5, "pen": 10})
    items = [
        CheckoutItem(sku="notebook", name="Notebook", unit_price_cents=1200, quantity=2),
        CheckoutItem(sku="pen", name="Gel Pen", unit_price_cents=250, quantity=3),
    ]

    receipt = process_checkout(items=items, inventory=inventory, discount_percent=0)

    assert receipt.subtotal_cents == 3150
    assert receipt.discount_cents == 0
    assert receipt.total_cents == 3150
    assert inventory.get_stock("notebook") == 3
    assert inventory.get_stock("pen") == 7


def test_checkout_insufficient_stock_leaves_inventory_unchanged() -> None:
    inventory = Inventory({"notebook": 5, "pen": 2})
    items = [
        CheckoutItem(sku="notebook", name="Notebook", unit_price_cents=1200, quantity=2),
        CheckoutItem(sku="pen", name="Gel Pen", unit_price_cents=250, quantity=3),
    ]

    with pytest.raises(InsufficientStockError) as exc_info:
        process_checkout(items=items, inventory=inventory, discount_percent=0)

    assert exc_info.value.sku == "pen"
    assert inventory.get_stock("notebook") == 5
    assert inventory.get_stock("pen") == 2
