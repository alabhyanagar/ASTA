"""Mock stub service: generate / review / approve (shared CLI/API/UI)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from asta.mocks.generation import (
    discover_openapi,
    load_openapi,
    merge_generated,
    stubs_from_index,
    stubs_from_openapi,
)
from asta.mocks.models import MockBundle, validate_service_name
from asta.mocks.storage import load_mocks, save_mocks
from asta.understand.storage import load_index


def generate_mocks(
    workspace_path: Path,
    project: Any,
    *,
    service: str = "default",
    openapi_spec: str | None = None,
) -> MockBundle:
    service = validate_service_name(service)
    source_root = Path(project.source_path)
    payloads: list[dict] = []
    if openapi_spec:
        payloads = stubs_from_openapi(
            load_openapi(source_root, openapi_spec), service=service
        )
    else:
        index = load_index(workspace_path, project.id)
        if index is not None:
            payloads = stubs_from_index(index, service=service)
        if not payloads:
            discovered = discover_openapi(source_root)
            if discovered is not None:
                payloads = stubs_from_openapi(
                    load_openapi(source_root, discovered), service=service
                )
        if not payloads:
            raise ValueError(
                "No routes found to stub. Run 'asta understand <project>' "
                "first (G1 route index), or pass --openapi <spec inside "
                "the project>."
            )
    bundle = merge_generated(
        load_mocks(workspace_path, project.id), payloads, project_id=project.id
    )
    save_mocks(workspace_path, project.id, bundle)
    return bundle


def require_bundle(workspace_path: Path, project_id: str) -> MockBundle:
    bundle = load_mocks(workspace_path, project_id)
    if bundle is None or not bundle.stubs:
        raise ValueError(
            "No mock stubs yet. Run 'asta mocks generate <project>' first."
        )
    return bundle


def set_stub_status(
    workspace_path: Path, project_id: str, stub_id: str, status: str
) -> MockBundle:
    bundle = require_bundle(workspace_path, project_id)
    stub = bundle.get(stub_id)
    if stub is None:
        raise ValueError(f"Mock stub '{stub_id}' not found.")
    stub.status = status  # type: ignore[assignment]
    save_mocks(workspace_path, project_id, bundle)
    return bundle


def approve_all_stubs(
    workspace_path: Path, project_id: str, *, service: str | None = None
) -> MockBundle:
    bundle = require_bundle(workspace_path, project_id)
    wanted = validate_service_name(service) if service else None
    for stub in bundle.stubs:
        if stub.status in {"proposed", "edited"} and (
            wanted is None or stub.service == wanted
        ):
            stub.status = "approved"
    save_mocks(workspace_path, project_id, bundle)
    return bundle


def edit_stub(
    workspace_path: Path, project_id: str, stub_id: str, **changes: Any
) -> MockBundle:
    """Edit a stub; re-validates (incl. secret redaction) and marks edited.

    An approved stub that is edited returns to ``edited`` so it must be
    re-approved before a plan can bind it — approval never silently
    covers changed stub content.
    """
    bundle = require_bundle(workspace_path, project_id)
    stub = bundle.get(stub_id)
    if stub is None:
        raise ValueError(f"Mock stub '{stub_id}' not found.")
    allowed = {
        "method", "path_pattern", "response_status", "response_body",
        "response_headers", "query_matchers", "header_matchers",
        "delay_ms", "fault_mode",
    }
    updates = {k: v for k, v in changes.items() if k in allowed and v is not None}
    if not updates:
        raise ValueError("Nothing to edit; pass at least one edit option.")
    from asta.mocks.models import MockStub

    edited = MockStub.model_validate(
        {**stub.model_dump(), **updates, "status": "edited", "inferred": False}
    )
    bundle.stubs = [edited if s.id == stub.id else s for s in bundle.stubs]
    save_mocks(workspace_path, project_id, bundle)
    return bundle
