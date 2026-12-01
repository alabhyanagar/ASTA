"""Compatibility wrapper for ASTA's shared TOML v1 validator."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from asta.schema import load_toml


@dataclass
class ValidationError:
    message: str
    path: list = field(default_factory=list)
    field: str | None = None

    def __str__(self) -> str:
        return self.message


@dataclass
class ValidationResult:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def has_errors(self) -> bool:
        return bool(self.errors)

    @property
    def is_valid(self) -> bool:
        return not self.errors


class TOMLValidator:
    """Load and validate an asta.toml file using the shared v1 contract."""

    def __init__(self, config_path: Path):
        self.config_path = Path(config_path)
        self.result = ValidationResult()
        self.config: dict[str, Any] | None = None

    def load_config(self) -> bool:
        self.config, self.result.errors = load_toml(self.config_path)
        return self.config is not None and not self.result.errors

    def validate_schema(self) -> bool:
        return self.load_config()

    def validate_business_rules(self) -> bool:
        return self.config is not None and not self.result.errors

    def validate(self) -> ValidationResult:
        self.load_config()
        return self.result


def validate_config(config_path: Path) -> list[str]:
    return TOMLValidator(config_path).validate().errors


def can_run_with_config(config_path: Path) -> bool:
    return not validate_config(config_path)
