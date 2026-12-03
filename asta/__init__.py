"""ASTA — Autonomous Software Testing Platform.

Keep package initialization lightweight: worker entrypoints import this package
before their submodule, and must not pull in the CLI or host Docker controller.
Public convenience exports are imported on first attribute access.
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

__version__ = "1.0.0"

_LAZY_EXPORTS = {
    "cli": ("asta.cli", "cli"),
    "ASTA_TOML_SCHEMA": ("asta.schema", "ASTA_TOML_SCHEMA"),
    "validate_config": ("asta.schema", "validate_config"),
    "can_run_with_config": ("asta.schema", "can_run_with_config"),
    "TOMLValidator": ("asta.toml_validator", "TOMLValidator"),
    "ValidationResult": ("asta.toml_validator", "ValidationResult"),
    "ValidationError": ("asta.toml_validator", "ValidationError"),
    "project_add": ("asta.commands.project_add", "project_add"),
    "sta_inspect": ("asta.commands.inspect", "sta_inspect"),
    "sta_plan": ("asta.commands.plan", "sta_plan"),
    "sta_approve": ("asta.commands.approve", "sta_approve"),
    "sta_run": ("asta.commands.run", "sta_run"),
    "sta_status": ("asta.commands.status", "sta_status"),
    "sta_cancel": ("asta.commands.cancel", "sta_cancel"),
    "sta_rerun": ("asta.commands.rerun", "sta_rerun"),
    "sta_report": ("asta.commands.report", "sta_report"),
}

__all__ = ["__version__", *_LAZY_EXPORTS]


def __getattr__(name: str) -> Any:
    """Load legacy convenience exports only when callers request them."""
    try:
        module_name, attribute_name = _LAZY_EXPORTS[name]
    except KeyError as exc:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from exc

    value = getattr(import_module(module_name), attribute_name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
