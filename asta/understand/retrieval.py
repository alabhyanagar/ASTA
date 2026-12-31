"""Focus-based context slices from the code index (G1 step 3).

Replaces the single 16k-char dump for AI calls where a focus is known:
matched symbols/files first, then one graph hop (callers/callees/imports),
related schemas and existing tests. Hard char budget, secret-scrubbed.
"""

from __future__ import annotations

import json

from asta.audit import SecretRedactor
from asta.understand.graph import build_graph
from asta.understand.models import CodeIndex, IndexedFile

DEFAULT_CHAR_BUDGET = 24_000


def _file_slice(f: IndexedFile) -> dict:
    return {
        "file": f.path,
        "language": f.language,
        "is_test": f.is_test,
        "symbols": [
            {
                "name": s.name,
                "kind": s.kind,
                "signature": s.signature,
                "docstring": s.docstring,
                "lines": [s.line_start, s.line_end],
            }
            for s in f.symbols
        ],
        "routes": [r.model_dump() for r in f.routes],
        "schemas": [s.model_dump() for s in f.schemas],
        "imports": f.internal_imports,
        "calls": f.calls,
        "test_names": f.test_names,
    }


def _matches(f: IndexedFile, terms: list[str]) -> int:
    haystack = " ".join(
        [f.path]
        + [s.name for s in f.symbols]
        + [r.path for r in f.routes]
        + [s.name for s in f.schemas]
    ).lower()
    return sum(1 for t in terms if t and t in haystack)


def retrieve_context(
    index: CodeIndex,
    focus: str = "",
    *,
    char_budget: int = DEFAULT_CHAR_BUDGET,
) -> str:
    """Return a scrubbed JSON context slice for ``focus`` within budget."""
    if char_budget < 512:
        raise ValueError("char_budget must be >= 512")
    terms = [t.lower() for t in focus.replace("/", " ").replace("_", " ").split() if len(t) > 2]
    graph = build_graph(index)
    scored = sorted(
        index.files,
        key=lambda f: (-_matches(f, terms), f.is_test, f.path),
    )
    # One graph hop from the best matches.
    hop_files: set[str] = set()
    for f in scored[:5]:
        if _matches(f, terms) == 0 and terms:
            continue
        hop_files.update(graph.imports_of(f.path))
        hop_files.update(graph.imported_by(f.path))
        for callee in graph.callees_of_file(f.path):
            hop_files.update(graph.symbol_files.get(callee, []))
    ordered = scored[:]
    ordered.sort(
        key=lambda f: (
            -_matches(f, terms),
            0 if f.path in hop_files else 1,
            f.is_test,
            f.path,
        )
    )
    slices: list[dict] = []
    total = 0
    for f in ordered:
        if terms and _matches(f, terms) == 0 and f.path not in hop_files and slices:
            continue
        chunk = _file_slice(f)
        size = len(json.dumps(chunk))
        if slices and total + size > char_budget:
            continue
        slices.append(chunk)
        total += size
        if total >= char_budget:
            break
    payload = {
        "focus": focus,
        "index_hash": index.index_hash,
        "files": slices,
        "truncated": total >= char_budget,
    }
    text = json.dumps(payload, indent=2, sort_keys=True)
    redacted, _ = SecretRedactor.redact_text(text)
    return redacted[:char_budget]
