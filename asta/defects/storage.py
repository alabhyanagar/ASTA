"""JSON persistence for G4 defects under .asta/projects/<id>/defects/.

Same pattern as cases/codegen storage. Nothing is written into the
target repo; Markdown export is an explicit CLI action.
"""

from __future__ import annotations

from pathlib import Path

from asta.defects.models import DefectBundle
from asta.fs_utils import atomic_write_text, validate_safe_id


def defects_dir(workspace_path: Path, project_id: str) -> Path:
    safe = validate_safe_id(project_id, kind="project ID")
    return Path(workspace_path) / ".asta" / "projects" / safe / "defects"


def defects_path(workspace_path: Path, project_id: str) -> Path:
    return defects_dir(workspace_path, project_id) / "defects.json"


def save_defects(
    workspace_path: Path, project_id: str, bundle: DefectBundle
) -> Path:
    target = defects_path(workspace_path, project_id)
    atomic_write_text(target, bundle.model_dump_json(indent=2))
    return target


def load_defects(
    workspace_path: Path, project_id: str
) -> DefectBundle | None:
    target = defects_path(workspace_path, project_id)
    if not target.is_file():
        return None
    try:
        return DefectBundle.model_validate_json(
            target.read_text(encoding="utf-8"))
    except Exception:
        return None
