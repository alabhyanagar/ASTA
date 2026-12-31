"""JSON persistence for G2 test cases under .asta/projects/<id>/cases/."""

from __future__ import annotations

from pathlib import Path

from asta.cases.models import TestCaseBundle, ensure_unique_case_ids
from asta.fs_utils import atomic_write_text, validate_safe_id


def cases_dir(workspace_path: Path, project_id: str) -> Path:
    safe = validate_safe_id(project_id, kind="project ID")
    return Path(workspace_path) / ".asta" / "projects" / safe / "cases"


def save_cases(workspace_path: Path, project_id: str, bundle: TestCaseBundle) -> Path:
    target = cases_dir(workspace_path, project_id) / "cases.json"
    atomic_write_text(target, bundle.model_dump_json(indent=2))
    return target


def load_cases(workspace_path: Path, project_id: str) -> TestCaseBundle | None:
    target = cases_dir(workspace_path, project_id) / "cases.json"
    if not target.is_file():
        return None
    try:
        bundle = TestCaseBundle.model_validate_json(
            target.read_text(encoding="utf-8")
        )
    except Exception:
        return None
    # Migrate pre-fix bundles with duplicate ids (manual-testing finding):
    # renumber in memory; the next save persists unique ids.
    ensure_unique_case_ids(bundle.cases)
    return bundle
