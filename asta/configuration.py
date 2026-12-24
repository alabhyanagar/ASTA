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


def workspace_ai_config_path(workspace_path: Path) -> Path:
    """Return the path to the workspace AI config file."""
    return workspace_path / ".asta" / "ai.toml"


def load_effective_ai_dict(
    workspace_path: Path,
    project_path: Path | None = None,
    *,
    model_override: str | None = None,
) -> dict[str, Any]:
    """
    Load effective AI config by merging:
    - workspace .asta/ai.toml [ai]
    - project asta.toml [ai]
    - optional model_override
    """
    # Load workspace AI config
    workspace_ai_path = workspace_ai_config_path(Path(workspace_path))
    workspace_ai: dict[str, Any] = {}
    if workspace_ai_path.exists():
        try:
            with open(workspace_ai_path, "rb") as f:
                import tomllib

                raw_ws = tomllib.load(f).get("ai", {})
                if isinstance(raw_ws, dict):
                    workspace_ai = raw_ws
        except Exception as exc:
            raise ValueError(
                f"Invalid workspace AI configuration {workspace_ai_path}: {exc}"
            ) from exc

    # Load project AI config if project_path provided
    project_ai: dict[str, Any] = {}
    if project_path is not None:
        project_config = load_project_configuration(project_path)
        if project_config and isinstance(project_config.get("ai"), dict):
            project_ai = project_config["ai"]

    # Merge: workspace .asta/ai.toml [ai] overrides project asta.toml [ai]
    merged = {**project_ai, **workspace_ai}

    if model_override:
        merged = {**merged, "model": model_override}

    return merged


def load_workspace_ai_config(workspace_path: Path, project_path: Path) -> dict[str, Any]:
    """Load effective AI configuration by merging workspace .asta/ai.toml [ai] with project asta.toml [ai]."""
    # Thin alias for backwards compatibility
    return load_effective_ai_dict(workspace_path, project_path)
