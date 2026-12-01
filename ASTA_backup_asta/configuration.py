"""Project-local ASTA configuration loading and target binding."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from asta.schema import load_toml


class ProjectConfigurationError(ValueError):
    """Raised when asta.toml is invalid or identifies a different source."""


def load_project_configuration(project_path: Path) -> dict[str, Any] | None:
    """Load optional asta.toml and ensure its source resolves to this project."""
    project_path = Path(project_path).resolve()
    config_path = project_path / "asta.toml"
    if not config_path.exists():
        return None

    config, errors = load_toml(config_path)
    if errors:
        raise ProjectConfigurationError("\n".join(errors))

    configured_source = Path(config["project"]["source"])
    if not configured_source.is_absolute():
        configured_source = config_path.parent / configured_source
    try:
        resolved_source = configured_source.resolve(strict=True)
    except OSError as exc:
        raise ProjectConfigurationError(
            f"Invalid asta.toml project.source '{config['project']['source']}': {exc}"
        ) from exc

    if resolved_source != project_path:
        raise ProjectConfigurationError(
            "asta.toml project.source resolves to a different directory than the supplied project."
        )
    return config
