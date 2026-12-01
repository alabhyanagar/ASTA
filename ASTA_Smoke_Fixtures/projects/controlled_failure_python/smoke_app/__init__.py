"""Minimal shop checkout smoke-test package."""

from smoke_app.checkout import CheckoutItem, CheckoutReceipt, format_receipt, process_checkout
from smoke_app.inventory import InsufficientStockError, Inventory
from smoke_app.pricing import (
    apply_discount,
    calculate_discount_cents,
    calculate_line_total_cents,
    calculate_subtotal_cents,
    format_cents,
)

__all__ = [
    "CheckoutItem",
    "CheckoutReceipt",
    "InsufficientStockError",
    "Inventory",
    "apply_discount",
    "calculate_discount_cents",
    "calculate_line_total_cents",
    "calculate_subtotal_cents",
    "format_cents",
    "format_receipt",
    "process_checkout",
]
