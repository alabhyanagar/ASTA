"""JSON + generated-file persistence under .asta/projects/<id>/codegen/.

Generation writes only here, never into the target repo (write-back is
the explicit, approval-bound apply step). Same pattern as cases/understand.
"""

from __future__ import annotations

from pathlib import Path, PurePosixPath

from asta.codegen.models import CodegenBundle
from asta.fs_utils import atomic_write_text, validate_safe_id


def codegen_dir(workspace_path: Path, project_id: str) -> Path:
    safe = validate_safe_id(project_id, kind="project ID")
    return Path(workspace_path) / ".asta" / "projects" / safe / "codegen"


def _safe_rel(path: str) -> PurePosixPath:
    rel = PurePosixPath(path.replace("\\", "/"))
    if rel.is_absolute() or ".." in rel.parts or not rel.parts:
        raise ValueError(f"Unsafe generated file path: {path!r}")
    return rel


def save_codegen(
    workspace_path: Path, project_id: str, bundle: CodegenBundle
) -> Path:
    base = codegen_dir(workspace_path, project_id)
    for gen_file in bundle.files:
        rel = _safe_rel(gen_file.path)
        atomic_write_text(base / "files" / Path(*rel.parts), gen_file.content)
    target = base / "codegen.json"
    atomic_write_text(target, bundle.model_dump_json(indent=2))
    return target


def load_codegen(workspace_path: Path, project_id: str) -> CodegenBundle | None:
    target = codegen_dir(workspace_path, project_id) / "codegen.json"
    if not target.is_file():
        return None
    try:
        return CodegenBundle.model_validate_json(
            target.read_text(encoding="utf-8")
        )
    except Exception:
        return None
