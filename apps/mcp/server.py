"""Model Context Protocol (MCP) Server entrypoint (Phase 2, IF-MCP-001)."""

from __future__ import annotations

from asta.mcp_server import AstaMCPService, create_mcp_server
from asta.models import resolve_workspace_path


def main() -> None:
    """Launch the stdio MCP server bound to the current workspace."""
    server = create_mcp_server(resolve_workspace_path())
    server.run(transport="stdio")


__all__ = ["AstaMCPService", "create_mcp_server", "main"]

if __name__ == "__main__":
    main()
