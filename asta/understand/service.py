"""Orchestration for `asta understand` (G1): index -> candidates -> review."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from asta.understand.index import build_index
from asta.understand.models import CodeIndex, UseCaseBundle
from asta.understand.storage import (
    load_index,
    load_use_cases,
    save_index,
    save_use_cases,
)
from asta.understand.usecases import deterministic_candidates, enrich_with_ai, merge_use_cases


def understand_project(
    workspace_path: Path,
    project: Any,
    *,
    spec_files: list[Path] | None = None,
    rebuild: bool = False,
    llm_client: Any = None,
    confirm_remote_cb: Any = None,
) -> tuple[CodeIndex, UseCaseBundle]:
    """Index a registered project and (re)extract use cases.

    Local projects index their source tree; black-box projects use crawl
    page contexts. State is written only under .asta/projects/<id>/understand/.
    """
    workspace_path = Path(workspace_path)
    project_id = str(project.id)
    previous_index = None if rebuild else load_index(workspace_path, project_id)
    previous_bundle = load_use_cases(workspace_path, project_id)

    pages: list[Any] = []
    oracles: list[Any] = []
    if spec_files:
        from asta.oracle_extractor import extract_oracles_from_files

        bundle = extract_oracles_from_files(
            [str(p) for p in spec_files], project_id=project_id
        )
        oracles = list(bundle.oracles)
    else:
        from asta.oracle_extractor import load_project_oracles

        stored = load_project_oracles(workspace_path, project_id)
        if stored is not None:
            oracles = list(stored.oracles)

    if getattr(project, "intake_mode", "local") == "black_box":
        from asta.adapters.playwright_crawler import load_page_contexts

        pages = load_page_contexts(workspace_path, project_id)
        # No source tree to index; empty index keyed by target URL.
        index = CodeIndex(project_id=project_id, root_name=str(project.target_url or ""))
        import hashlib

        index.index_hash = hashlib.sha256(
            "|".join(sorted(str(getattr(p, "url", "")) for p in pages)).encode()
        ).hexdigest()
    else:
        index = build_index(
            Path(project.source_path),
            project_id=project_id,
            previous=previous_index,
            rebuild=rebuild,
        )
    save_index(workspace_path, project_id, index)

    candidates = deterministic_candidates(
        index, oracles=oracles, pages=pages, project_id=project_id
    )
    mode = "deterministic"
    notice: str | None = None
    cases = candidates
    if llm_client is not None:
        cases, notice = enrich_with_ai(
            candidates, llm_client, confirm_remote_cb=confirm_remote_cb
        )
        if notice is None:
            mode = "ai_enriched"

    changed_files: set[str] = set()
    if previous_index is not None:
        prev_hashes = {f.path: f.content_hash for f in previous_index.files}
        changed_files = {
            f.path for f in index.files if prev_hashes.get(f.path) not in (None, f.content_hash)
        }
    cases = merge_use_cases(previous_bundle, cases, changed_files=changed_files)

    bundle = UseCaseBundle(
        project_id=project_id,
        index_hash=index.index_hash,
        mode=mode,  # type: ignore[arg-type]
        notice=notice,
        use_cases=cases,
    )
    save_use_cases(workspace_path, project_id, bundle)
    return index, bundle


def set_use_case_status(
    workspace_path: Path,
    project_id: str,
    use_case_id: str,
    status: str,
    *,
    title: str | None = None,
    goal: str | None = None,
) -> UseCaseBundle:
    bundle = load_use_cases(workspace_path, project_id)
    if bundle is None:
        raise ValueError("No use cases yet. Run 'asta understand' first.")
    for case in bundle.use_cases:
        if case.id == use_case_id:
            case.status = status  # type: ignore[assignment]
            case.stale = False
            if title:
                case.title = title
            if goal:
                case.goal = goal
            save_use_cases(workspace_path, project_id, bundle)
            return bundle
    raise ValueError(f"Use case '{use_case_id}' not found.")


def approve_all_use_cases(workspace_path: Path, project_id: str) -> UseCaseBundle:
    bundle = load_use_cases(workspace_path, project_id)
    if bundle is None:
        raise ValueError("No use cases yet. Run 'asta understand' first.")
    for case in bundle.use_cases:
        if case.status == "proposed":
            case.status = "approved"
            case.stale = False
    save_use_cases(workspace_path, project_id, bundle)
    return bundle
