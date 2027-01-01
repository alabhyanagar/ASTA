"""JSON persistence for mutation results under .asta/projects/<id>/mutation/.

Results live in ASTA workspace state, never in the target repo, matching
the understand/cases/defects storage pattern.
"""

from __future__ import annotations

from pathlib import Path

from asta.fs_utils import atomic_write_text, validate_safe_id
from asta.mutation.models import MutationBundle, MutationResult


def mutation_dir(workspace_path: Path, project_id: str) -> Path:
    safe = validate_safe_id(project_id, kind="project ID")
    return Path(workspace_path) / ".asta" / "projects" / safe / "mutation"


def save_mutation_bundle(
    workspace_path: Path, project_id: str, bundle: MutationBundle
) -> Path:
    target = mutation_dir(workspace_path, project_id) / "mutation.json"
    atomic_write_text(target, bundle.model_dump_json(indent=2))
    return target


def load_mutation_bundle(
    workspace_path: Path, project_id: str
) -> MutationBundle | None:
    target = mutation_dir(workspace_path, project_id) / "mutation.json"
    if not target.is_file():
        return None
    try:
        return MutationBundle.model_validate_json(
            target.read_text(encoding="utf-8")
        )
    except Exception:
        return None


def record_mutation_result(
    workspace_path: Path, project_id: str, result: MutationResult
) -> MutationBundle:
    bundle = load_mutation_bundle(workspace_path, project_id) or MutationBundle(
        project_id=project_id
    )
    if result.project_id is None:
        result.project_id = project_id
    bundle.project_id = project_id
    bundle.upsert(result)
    save_mutation_bundle(workspace_path, project_id, bundle)
    return bundle
