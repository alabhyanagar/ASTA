"""CLI entry point for the shop checkout smoke demonstration."""

from __future__ import annotations

from smoke_app.checkout import CheckoutItem, format_receipt, process_checkout
from smoke_app.inventory import Inventory


def main() -> int:
    """Run a deterministic in-memory checkout demonstration and print a summary."""
    inventory = Inventory({"notebook": 5, "pen": 10})
    items = [
        CheckoutItem(sku="notebook", name="Notebook", unit_price_cents=1200, quantity=2),
        CheckoutItem(sku="pen", name="Gel Pen", unit_price_cents=250, quantity=3),
    ]
    receipt = process_checkout(items=items, inventory=inventory, discount_percent=0)

    print(format_receipt(receipt))
    print("Remaining stock:", inventory.snapshot())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
