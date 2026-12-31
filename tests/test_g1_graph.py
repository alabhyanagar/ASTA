"""G1 step 2: graph + existing-test mapping."""

from __future__ import annotations

from pathlib import Path

from asta.understand.graph import build_graph
from asta.understand.index import build_index

REPO = Path(__file__).resolve().parents[1]
FIXTURE = REPO / "ASTA_Smoke_Fixtures" / "projects" / "passing_python"


def test_graph_imports_calls_and_test_coverage() -> None:
    graph = build_graph(build_index(FIXTURE))
    assert "smoke_app/pricing.py" in graph.imports_of("smoke_app/checkout.py")
    assert "calculate_discount_cents" in graph.callees_of_file("smoke_app/checkout.py")
    covering = graph.tests_covering("calculate_discount_cents")
    assert any("test_pricing" in p for p in covering)


def test_graph_route_handler_and_external(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text(
        "from fastapi import FastAPI\napp = FastAPI()\n\n"
        "@app.get('/health')\ndef health():\n    return external_helper()\n",
        encoding="utf-8",
    )
    graph = build_graph(build_index(tmp_path))
    route_edges = [e for e in graph.edges if e.kind == "route_handler"]
    assert route_edges and route_edges[0].source == "GET /health"
    assert "external_helper" in graph.external_calls
    # Unresolved names never become call edges.
    assert not any(e.kind == "call" and e.target == "external_helper" for e in graph.edges)
