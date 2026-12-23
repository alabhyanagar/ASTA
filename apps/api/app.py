"""FastAPI Backend Application entrypoint (M4b, ASTA-403).

Thin launcher delegating to ``asta.api.app.create_app`` (mirrors ``apps/mcp/server.py``).
Supports ``uvicorn apps.api.app:app --host 127.0.0.1 --port 8000 --reload``.
"""

from __future__ import annotations

from asta.api.app import create_app

app = create_app()

__all__ = ["app", "create_app"]
