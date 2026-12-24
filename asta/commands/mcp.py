"""CLI command group for running ASTA's Phase 2 MCP server (`asta mcp serve`)."""

from __future__ import annotations

import click

from asta.commands.common import AstaGroup
from asta.models import resolve_workspace_path


@click.group(cls=AstaGroup, name="mcp", help="Model Context Protocol (MCP) server tools")
def sta_mcp() -> None:
    """Model Context Protocol interface over ASTA's shared services."""


@sta_mcp.command("serve", help="Start the stdio MCP server exposing inspect, plan, approve, run, status, report, and diff")
def mcp_serve() -> None:
    """Run the official MCP stdio server for IDE/agent hosts."""
    from asta.mcp_server import create_mcp_server

    workspace_path = resolve_workspace_path()
    server = create_mcp_server(workspace_path=workspace_path)
    try:
        server.run(transport="stdio")
    except KeyboardInterrupt:
        click.echo("MCP server stopped.", err=True)
