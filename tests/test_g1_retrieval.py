"""G1 step 3: retrieval slices."""

from __future__ import annotations

import json
from pathlib import Path

from asta.understand.index import build_index
from asta.understand.retrieval import retrieve_context

REPO = Path(__file__).resolve().parents[1]
FIXTURE = REPO / "ASTA_Smoke_Fixtures" / "projects" / "passing_python"


def test_retrieval_focus_ranks_relevant_first() -> None:
    index = build_index(FIXTURE)
    payload = json.loads(retrieve_context(index, "pricing discount"))
    files = [f["file"] for f in payload["files"]]
    assert files and "pricing" in files[0]


def test_retrieval_budget_and_scrubbing(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text(
        'API_KEY = "sk-live-secret-value-1234567890"\n'
        "def alpha():\n    return 1\n",
        encoding="utf-8",
    )
    text = retrieve_context(build_index(tmp_path), "alpha", char_budget=2000)
    assert len(text) <= 2000
    assert "sk-live-secret-value" not in text
