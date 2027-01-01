"""ASTA mocks command group (M5b): generate/review/approve HTTP stubs.

Stubs are proposals until approved; approved stubs only ever run inside
the isolated sandbox network (step 6 runtime).  Generation is
deterministic (G1 routes / OpenAPI), bodies are flagged inferred, and
secrets are scanned/redacted before storage.
"""

from __future__ import annotations

import json

import click

from asta.commands.common import (
    EXIT_BLOCKED_OR_INVALID,
    EXIT_SUCCESS,
    AstaCliError,
    AstaGroup,
    ensure_project_mutable,
    finish_command,
    resolve_project_for_cli,
)
from asta.mocks.models import MockBundle
from asta.mocks.service import (
    approve_all_stubs,
    edit_stub,
    generate_mocks,
    require_bundle,
    set_stub_status,
)
from asta.models import resolve_workspace_path


def _print_bundle(bundle: MockBundle) -> None:
    click.echo(
        f"Mock stubs: {len(bundle.stubs)} "
        f"({len(bundle.approved())} approved) "
        f"services={','.join(bundle.services()) or '-'}"
    )
    if bundle.notice:
        click.echo(bundle.notice)
    for stub in bundle.stubs:
        flags = " [inferred body]" if stub.inferred else ""
        if stub.redactions:
            flags += f" [redacted: {', '.join(stub.redactions)}]"
        if stub.fault_mode != "none":
            flags += f" [fault={stub.fault_mode}]"
        click.echo(
            f"  {stub.id} [{stub.status}/{stub.service}/{stub.source}] "
            f"{stub.method} {stub.path_pattern} -> {stub.response_status}{flags}"
        )


def _run(action: str, path: str | None, json_mode: bool, fn) -> None:  # type: ignore[no-untyped-def]
    workspace = resolve_workspace_path()
    project, _resolved = resolve_project_for_cli(
        path, workspace, json_mode=json_mode, command="mocks"
    )
    try:
        bundle = fn(workspace, project)
    except ValueError as exc:
        raise AstaCliError(
            str(exc), exit_code=EXIT_BLOCKED_OR_INVALID,
            status="invalid_usage", error_code="mocks_invalid", command="mocks",
        ) from exc
    data = {"project_id": project.id, "project_name": project.name,
            **bundle.to_dict()}
    if not json_mode:
        _print_bundle(bundle)
    finish_command(json_mode=json_mode, command="mocks", status="completed",
                   exit_code=EXIT_SUCCESS, data=data)


@click.group(cls=AstaGroup, name="mocks",
             help="Generate/review/approve sandbox HTTP service-mock stubs")
def sta_mocks() -> None:
    """Service-mock stub commands (sandbox-only, approval-gated)."""


@sta_mocks.command("generate", help="Propose stubs from G1 routes or OpenAPI")
@click.argument("path", type=str, required=False)
@click.option("--service", default="default", show_default=True,
              help="Mock service name (env ASTA_MOCK_<SERVICE>_URL).")
@click.option("--openapi", "openapi_spec", default=None,
              help="OpenAPI JSON/YAML file inside the project tree.")
@click.option("--json", "json_mode", is_flag=True)
def mocks_generate(path: str | None, service: str,
                   openapi_spec: str | None, json_mode: bool) -> None:
    def fn(workspace, project):  # type: ignore[no-untyped-def]
        ensure_project_mutable(project, command="mocks", action="generate mocks")
        return generate_mocks(workspace, project, service=service,
                              openapi_spec=openapi_spec)
    _run("generate", path, json_mode, fn)


@sta_mocks.command("list", help="List mock stubs")
@click.argument("path", type=str, required=False)
@click.option("--json", "json_mode", is_flag=True)
def mocks_list(path: str | None, json_mode: bool) -> None:
    _run("list", path, json_mode,
         lambda ws, p: require_bundle(ws, p.id))


@sta_mocks.command("show", help="Show one mock stub")
@click.argument("path", type=str, required=False)
@click.argument("stub_id", type=str)
@click.option("--json", "json_mode", is_flag=True)
def mocks_show(path: str | None, stub_id: str, json_mode: bool) -> None:
    workspace = resolve_workspace_path()
    project, _ = resolve_project_for_cli(
        path, workspace, json_mode=json_mode, command="mocks")
    try:
        bundle = require_bundle(workspace, project.id)
        stub = bundle.get(stub_id)
        if stub is None:
            raise ValueError(f"Mock stub '{stub_id}' not found.")
    except ValueError as exc:
        raise AstaCliError(
            str(exc), exit_code=EXIT_BLOCKED_OR_INVALID, status="not_found",
            error_code="mock_not_found", command="mocks") from exc
    if not json_mode:
        click.echo(json.dumps(stub.to_dict(), indent=2, default=str))
    finish_command(json_mode=json_mode, command="mocks", status="completed",
                   exit_code=EXIT_SUCCESS,
                   data={"project_id": project.id, "stub": stub.to_dict()})


@sta_mocks.command("approve", help="Approve one stub (or --all)")
@click.argument("path", type=str, required=False)
@click.argument("stub_id", type=str, required=False)
@click.option("--all", "approve_all", is_flag=True)
@click.option("--service", default=None)
@click.option("--json", "json_mode", is_flag=True)
def mocks_approve(path: str | None, stub_id: str | None, approve_all: bool,
                  service: str | None, json_mode: bool) -> None:
    if not approve_all and not stub_id:
        raise AstaCliError(
            "Pass a stub id (MOCK-001) or --all.",
            exit_code=EXIT_BLOCKED_OR_INVALID, status="invalid_usage",
            error_code="mocks_invalid", command="mocks")

    def fn(workspace, project):  # type: ignore[no-untyped-def]
        ensure_project_mutable(project, command="mocks", action="approve mocks")
        if approve_all:
            return approve_all_stubs(workspace, project.id, service=service)
        return set_stub_status(workspace, project.id, stub_id or "", "approved")
    _run("approve", path, json_mode, fn)


@sta_mocks.command("reject", help="Reject one stub")
@click.argument("path", type=str, required=False)
@click.argument("stub_id", type=str)
@click.option("--json", "json_mode", is_flag=True)
def mocks_reject(path: str | None, stub_id: str, json_mode: bool) -> None:
    def fn(workspace, project):  # type: ignore[no-untyped-def]
        ensure_project_mutable(project, command="mocks", action="reject mocks")
        return set_stub_status(workspace, project.id, stub_id, "rejected")
    _run("reject", path, json_mode, fn)


@sta_mocks.command("edit", help="Edit one stub (must be re-approved after)")
@click.argument("path", type=str, required=False)
@click.argument("stub_id", type=str)
@click.option("--method", default=None)
@click.option("--path-pattern", default=None)
@click.option("--status-code", "response_status", type=int, default=None)
@click.option("--body-json", default=None, help='Response body as JSON (PowerShell: escape inner quotes, e.g. \'{\"ok\": true}\').')
@click.option("--delay-ms", type=int, default=None)
@click.option("--fault", "fault_mode", default=None,
              type=click.Choice(["none", "timeout", "error_500", "malformed"]))
@click.option("--json", "json_mode", is_flag=True)
def mocks_edit(path: str | None, stub_id: str, method: str | None,
               path_pattern: str | None, response_status: int | None,
               body_json: str | None, delay_ms: int | None,
               fault_mode: str | None, json_mode: bool) -> None:
    body = None
    if body_json is not None:
        try:
            body = json.loads(body_json)
        except ValueError as exc:
            raise AstaCliError(
                f"--body-json is not valid JSON: {exc}",
                exit_code=EXIT_BLOCKED_OR_INVALID, status="invalid_usage",
                error_code="mocks_invalid", command="mocks") from exc

    def fn(workspace, project):  # type: ignore[no-untyped-def]
        ensure_project_mutable(project, command="mocks", action="edit mocks")
        return edit_stub(
            workspace, project.id, stub_id, method=method,
            path_pattern=path_pattern, response_status=response_status,
            response_body=body, delay_ms=delay_ms, fault_mode=fault_mode)
    _run("edit", path, json_mode, fn)
