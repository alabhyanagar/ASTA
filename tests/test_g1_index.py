"""G1 step 1: codebase index core."""

from __future__ import annotations

from pathlib import Path

from asta.understand.index import build_index, is_test_path
from asta.understand.storage import load_index, save_index

REPO = Path(__file__).resolve().parents[1]
FIXTURE = REPO / "ASTA_Smoke_Fixtures" / "projects" / "passing_python"


def test_index_fixture_symbols_routes_tests() -> None:
    index = build_index(FIXTURE, project_id="proj_test")
    assert index.stats.files_indexed > 0
    assert index.index_hash
    paths = {f.path for f in index.files}
    assert "smoke_app/pricing.py" in paths
    pricing = index.file_map()["smoke_app/pricing.py"]
    names = {s.name for s in pricing.symbols}
    assert "calculate_discount_cents" in names
    assert index.stats.test_files >= 1
    assert index.stats.tests >= 1


def test_index_polycalc_backend_routes() -> None:
    index = build_index(REPO / "polycalc" / "backend")
    assert index.stats.routes >= 1
    route_paths = {r.path for f in index.files for r in f.routes}
    assert any("calc" in p or "health" in p for p in route_paths)


def test_index_incremental_reuse_and_change(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("def alpha():\n    return 1\n", encoding="utf-8")
    first = build_index(tmp_path)
    assert first.stats.files_added == 1
    second = build_index(tmp_path, previous=first)
    assert second.stats.files_reused == 1
    assert second.index_hash == first.index_hash
    (tmp_path / "a.py").write_text("def alpha():\n    return 2\n", encoding="utf-8")
    third = build_index(tmp_path, previous=second)
    assert third.stats.files_changed == 1
    assert third.index_hash != first.index_hash
    (tmp_path / "a.py").unlink()
    fourth = build_index(tmp_path, previous=third)
    assert fourth.stats.files_removed == 1


def test_index_caps_and_omitted_are_explicit(tmp_path: Path) -> None:
    for i in range(5):
        (tmp_path / f"m{i}.py").write_text("x = 1\n", encoding="utf-8")
    index = build_index(tmp_path, max_files=2)
    assert index.truncated is True
    assert len(index.omitted_files) == 3
    assert index.stats.files_indexed == 2


def test_index_storage_roundtrip(tmp_path: Path) -> None:
    index = build_index(FIXTURE, project_id="proj_abc")
    target = save_index(tmp_path, "proj_abc", index)
    assert target.is_file()
    loaded = load_index(tmp_path, "proj_abc")
    assert loaded is not None
    assert loaded.index_hash == index.index_hash
    assert load_index(tmp_path, "proj_missing") is None


def test_is_test_path() -> None:
    assert is_test_path("tests/unit/test_pricing.py")
    assert is_test_path("src/app.test.ts")
    assert not is_test_path("smoke_app/pricing.py")
