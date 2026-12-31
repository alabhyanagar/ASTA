"""JSON persistence for G1 index/use cases under .asta/projects/<id>/understand/.

JSON (not SQLite) matches existing symbol_context.json storage; files are a
deletable/rebuildable cache and are never written into the target repo.
"""

from __future__ import annotations

from pathlib import Path

from asta.fs_utils import atomic_write_text, validate_safe_id
from asta.understand.models import CodeIndex, UseCaseBundle


def understand_dir(workspace_path: Path, project_id: str) -> Path:
    safe = validate_safe_id(project_id, kind="project ID")
    return Path(workspace_path) / ".asta" / "projects" / safe / "understand"


def save_index(workspace_path: Path, project_id: str, index: CodeIndex) -> Path:
    target = understand_dir(workspace_path, project_id) / "index.json"
    atomic_write_text(target, index.model_dump_json(indent=2))
    return target


def load_index(workspace_path: Path, project_id: str) -> CodeIndex | None:
    target = understand_dir(workspace_path, project_id) / "index.json"
    if not target.is_file():
        return None
    try:
        return CodeIndex.model_validate_json(target.read_text(encoding="utf-8"))
    except Exception:
        return None


def save_use_cases(workspace_path: Path, project_id: str, bundle: UseCaseBundle) -> Path:
    target = understand_dir(workspace_path, project_id) / "usecases.json"
    atomic_write_text(target, bundle.model_dump_json(indent=2))
    return target


def load_use_cases(workspace_path: Path, project_id: str) -> UseCaseBundle | None:
    target = understand_dir(workspace_path, project_id) / "usecases.json"
    if not target.is_file():
        return None
    try:
        return UseCaseBundle.model_validate_json(target.read_text(encoding="utf-8"))
    except Exception:
        return None
