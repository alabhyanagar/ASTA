"""JSON persistence for mock stubs under .asta/projects/<id>/mocks/."""

from __future__ import annotations

from pathlib import Path

from asta.fs_utils import atomic_write_text, validate_safe_id
from asta.mocks.models import MockBundle


def mocks_dir(workspace_path: Path, project_id: str) -> Path:
    safe = validate_safe_id(project_id, kind="project ID")
    return Path(workspace_path) / ".asta" / "projects" / safe / "mocks"


def save_mocks(workspace_path: Path, project_id: str, bundle: MockBundle) -> Path:
    target = mocks_dir(workspace_path, project_id) / "mocks.json"
    atomic_write_text(target, bundle.model_dump_json(indent=2))
    return target


def load_mocks(workspace_path: Path, project_id: str) -> MockBundle | None:
    target = mocks_dir(workspace_path, project_id) / "mocks.json"
    if not target.is_file():
        return None
    try:
        return MockBundle.model_validate_json(target.read_text(encoding="utf-8"))
    except Exception:
        return None
