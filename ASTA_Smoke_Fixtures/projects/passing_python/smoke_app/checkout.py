"""Checkout orchestration combining pricing and inventory reservation."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from smoke_app.inventory import Inventory
from smoke_app.pricing import (
    apply_discount,
    calculate_discount_cents,
    calculate_line_total_cents,
    calculate_subtotal_cents,
    format_cents,
)


@dataclass(frozen=True)
class CheckoutItem:
    """Represents a single line item in a checkout request."""

    sku: str
    name: str
    unit_price_cents: int
    quantity: int


@dataclass(frozen=True)
class CheckoutReceipt:
    """Immutable checkout result summarizing totals and purchased items."""

    items: tuple[CheckoutItem, ...]
    subtotal_cents: int
    discount_percent: int
    discount_cents: int
    total_cents: int


def process_checkout(
    items: Sequence[CheckoutItem],
    inventory: Inventory,
    discount_percent: int = 0,
) -> CheckoutReceipt:
    """Validate pricing, reserve inventory atomically, and return a receipt."""
    if not items:
        raise ValueError("checkout requires at least one item")

    line_totals = [
        calculate_line_total_cents(item.unit_price_cents, item.quantity) for item in items
    ]
    subtotal_cents = calculate_subtotal_cents(line_totals)
    discount_cents = calculate_discount_cents(subtotal_cents, discount_percent)
    total_cents = apply_discount(subtotal_cents, discount_percent)

    inventory.reserve_items([(item.sku, item.quantity) for item in items])

    return CheckoutReceipt(
        items=tuple(items),
        subtotal_cents=subtotal_cents,
        discount_percent=discount_percent,
        discount_cents=discount_cents,
        total_cents=total_cents,
    )


def format_receipt(receipt: CheckoutReceipt) -> str:
    """Format a CheckoutReceipt as a deterministic multi-line summary."""
    lines = ["Checkout Summary", "----------------"]
    for item in receipt.items:
        line_total = calculate_line_total_cents(item.unit_price_cents, item.quantity)
        lines.append(
            f"- {item.name} ({item.sku}) x{item.quantity} @ "
            f"{format_cents(item.unit_price_cents)} = {format_cents(line_total)}"
        )
    lines.append(f"Subtotal: {format_cents(receipt.subtotal_cents)}")
    lines.append(
        f"Discount ({receipt.discount_percent}%): -{format_cents(receipt.discount_cents)}"
    )
    lines.append(f"Total: {format_cents(receipt.total_cents)}")
    return "\n".join(lines)
