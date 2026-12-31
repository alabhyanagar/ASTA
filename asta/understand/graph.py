"""Import/call/route/test graph over a CodeIndex (G1 step 2).

Best-effort and name-resolved within the repo; unresolved names are reported
as external, never guessed into edges.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from asta.understand.models import CodeIndex


class GraphEdge(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str  # import | call | route_handler | test_covers
    source: str  # file path or file:symbol
    target: str


class CodeGraph(BaseModel):
    model_config = ConfigDict(extra="forbid")

    edges: list[GraphEdge] = Field(default_factory=list)
    external_calls: list[str] = Field(default_factory=list)
    symbol_files: dict[str, list[str]] = Field(default_factory=dict)

    def callers_of(self, symbol: str) -> list[str]:
        return sorted({e.source for e in self.edges if e.kind == "call" and e.target == symbol})

    def callees_of_file(self, path: str) -> list[str]:
        return sorted({e.target for e in self.edges if e.kind == "call" and e.source == path})

    def tests_covering(self, symbol: str) -> list[str]:
        return sorted(
            {e.source for e in self.edges if e.kind == "test_covers" and e.target == symbol}
        )

    def imports_of(self, path: str) -> list[str]:
        return sorted({e.target for e in self.edges if e.kind == "import" and e.source == path})

    def imported_by(self, path: str) -> list[str]:
        return sorted({e.source for e in self.edges if e.kind == "import" and e.target == path})


def build_graph(index: CodeIndex) -> CodeGraph:
    symbol_files: dict[str, list[str]] = {}
    for f in index.files:
        if f.is_test:
            continue
        for sym in f.symbols:
            short = sym.name.rsplit(".", 1)[-1]
            symbol_files.setdefault(short, []).append(f.path)
            symbol_files.setdefault(sym.name, []).append(f.path)
    for key in symbol_files:
        symbol_files[key] = sorted(set(symbol_files[key]))

    edges: list[GraphEdge] = []
    external: set[str] = set()
    known_files = {f.path for f in index.files}
    for f in index.files:
        for target in f.internal_imports:
            if target in known_files and target != f.path:
                edges.append(GraphEdge(kind="import", source=f.path, target=target))
        for call in f.calls:
            if call in symbol_files:
                # Only edge when the callee lives in another (or same) indexed
                # non-test file; ambiguous names still edge by name.
                edges.append(GraphEdge(kind="call", source=f.path, target=call))
                if f.is_test:
                    edges.append(GraphEdge(kind="test_covers", source=f.path, target=call))
            elif not f.is_test:
                external.add(call)
        for route in f.routes:
            edges.append(
                GraphEdge(
                    kind="route_handler",
                    source=f"{route.method} {route.path}",
                    target=f"{f.path}:{route.handler}",
                )
            )
    # Dedupe deterministically.
    seen: set[tuple[str, str, str]] = set()
    unique: list[GraphEdge] = []
    for edge in sorted(edges, key=lambda e: (e.kind, e.source, e.target)):
        key = (edge.kind, edge.source, edge.target)
        if key not in seen:
            seen.add(key)
            unique.append(edge)
    return CodeGraph(
        edges=unique, external_calls=sorted(external), symbol_files=symbol_files
    )
