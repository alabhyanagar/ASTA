"""In-memory inventory tracking and atomic stock reservation."""

from __future__ import annotations

from collections.abc import Iterable, Mapping


class InsufficientStockError(Exception):
    """Raised when requested stock exceeds available inventory."""

    def __init__(self, sku: str, requested: int, available: int) -> None:
        self.sku = sku
        self.requested = requested
        self.available = available
        super().__init__(
            f"Insufficient stock for '{sku}': requested {requested}, available {available}"
        )


def _validate_sku(sku: str) -> str:
    if not isinstance(sku, str) or not sku.strip():
        raise ValueError("sku must be a non-empty string")
    return sku


def _validate_int(value: int, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field_name} must be an integer")
    return value


class Inventory:
    """Tracks available item counts by SKU in memory."""

    def __init__(self, initial_stock: Mapping[str, int] | None = None) -> None:
        self._stock: dict[str, int] = {}
        if initial_stock is not None:
            for sku, qty in initial_stock.items():
                checked_sku = _validate_sku(sku)
                checked_qty = _validate_int(qty, f"stock[{checked_sku}]")
                if checked_qty < 0:
                    raise ValueError(f"stock[{checked_sku}] cannot be negative")
                self._stock[checked_sku] = checked_qty

    def get_stock(self, sku: str) -> int:
        """Return currently available units for a SKU (0 if absent)."""
        checked_sku = _validate_sku(sku)
        return self._stock.get(checked_sku, 0)

    def snapshot(self) -> dict[str, int]:
        """Return a sorted copy of all SKU stock counts."""
        return {sku: self._stock[sku] for sku in sorted(self._stock)}

    def reserve(self, sku: str, quantity: int) -> int:
        """Reserve units for a single SKU and return the remaining stock."""
        checked_sku = _validate_sku(sku)
        qty = _validate_int(quantity, "quantity")
        if qty <= 0:
            raise ValueError("quantity must be greater than zero")

        available = self._stock.get(checked_sku, 0)
        if qty > available:
            raise InsufficientStockError(checked_sku, qty, available)

        remaining = available - qty
        self._stock[checked_sku] = remaining
        return remaining

    def reserve_items(self, items: Iterable[tuple[str, int]]) -> dict[str, int]:
        """Atomically validate and reserve multiple (sku, quantity) pairs."""
        required_by_sku: dict[str, int] = {}
        for sku, quantity in items:
            checked_sku = _validate_sku(sku)
            qty = _validate_int(quantity, "quantity")
            if qty <= 0:
                raise ValueError("quantity must be greater than zero")
            required_by_sku[checked_sku] = required_by_sku.get(checked_sku, 0) + qty

        # Validate every SKU before applying any stock mutation.
        for sku, needed in required_by_sku.items():
            available = self._stock.get(sku, 0)
            if needed > available:
                raise InsufficientStockError(sku, needed, available)

        for sku, needed in required_by_sku.items():
            self._stock[sku] = self._stock.get(sku, 0) - needed

        return self.snapshot()
