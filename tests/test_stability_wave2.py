"""Wave 2 stability regressions (v2.3.1): M5a findings."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
from PIL import Image

from asta.visual_diff import (
    canonical_viewport_name,
    compare_png_bytes,
    diff_dom_fingerprints,
    make_snapshot_key,
    validate_png_bytes,
)
from asta.worker.layout_audit import parse_viewports_list


def _png(color: tuple[int, int, int] = (255, 0, 0), size: tuple[int, int] = (8, 8)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def test_snapshot_key_never_leaks_query_secrets() -> None:
    key = make_snapshot_key("https://preview.example.com/reset?token=supersecrettoken123&next=/home")
    assert "supersecrettoken123" not in key
    assert "token" not in key


def test_snapshot_key_normalizes_equivalent_urls() -> None:
    a = make_snapshot_key("https://EXAMPLE.com:443/a/?b=2&a=1#frag")
    b = make_snapshot_key("https://example.com/a?a=1&b=2")
    assert a == b
    assert make_snapshot_key("http://example.com:8080/a") != make_snapshot_key(
        "http://example.com/a"
    )


def test_viewport_count_capped() -> None:
    with pytest.raises(ValueError, match="Too many viewports"):
        parse_viewports_list([f"{300 + i}x{300 + i}" for i in range(13)])


def test_canonical_viewport_name() -> None:
    assert canonical_viewport_name("desktop") == "1280x720"
    assert canonical_viewport_name("1280x720") == "1280x720"
    assert canonical_viewport_name("mobile") == "390x844"


def test_non_png_rejected() -> None:
    buf = io.BytesIO()
    Image.new("RGB", (8, 8)).save(buf, format="JPEG")
    with pytest.raises(ValueError, match="not a PNG"):
        validate_png_bytes(buf.getvalue())
    result, _ = compare_png_bytes(buf.getvalue(), buf.getvalue())
    assert result.status == "error"


def test_dom_fingerprint_role_capped() -> None:
    big = [{"tag": "div", "role": "x" * 100_000, "x": 0, "y": 0, "w": 10, "h": 10}]
    changes = diff_dom_fingerprints(big, [])
    assert changes
    assert len(changes[0]) < 300


def test_dimension_mismatch_ratio_is_real() -> None:
    result, _ = compare_png_bytes(_png(size=(8, 8)), _png(size=(8, 9)))
    assert result.status == "failed"
    assert result.dimension_mismatch is True
    assert 0.0 < result.diff_ratio < 1.0


def test_baseline_identity_validation_and_canonical_viewport(tmp_path: Path) -> None:
    from asta.persistence import PersistenceManager

    pm = PersistenceManager(tmp_path / "ws")
    art = pm.artifact_manager.store_run_artifact(
        "run1", "screenshot", _png(), redaction_state="checked_clean"
    )
    row = pm.upsert_visual_baseline(
        project_id="p1",
        snapshot_key="root_abc123",
        browser="chromium",
        viewport="desktop",
        theme="light",
        content_hash=art["content_hash"],
        artifact_id=art["artifact_id"],
    )
    assert row["viewport"] == "1280x720"
    # Lookup by preset or WxH finds the same baseline.
    assert pm.get_visual_baseline("p1", "root_abc123", "chromium", "desktop", "light")
    assert pm.get_visual_baseline("p1", "root_abc123", "chromium", "1280x720", "light")
    with pytest.raises(ValueError, match="Unsupported browser"):
        pm.upsert_visual_baseline(
            project_id="p1",
            snapshot_key="root_abc123",
            browser="netscape",
            viewport="banana",
            theme="sepia",
            content_hash=art["content_hash"],
        )


def test_baseline_non_png_blob_rejected(tmp_path: Path) -> None:
    from asta.persistence import PersistenceManager

    pm = PersistenceManager(tmp_path / "ws")
    art = pm.artifact_manager.store_run_artifact(
        "run1", "screenshot", b"not a png", redaction_state="checked_clean"
    )
    with pytest.raises(ValueError, match="not a valid PNG"):
        pm.upsert_visual_baseline(
            project_id="p1",
            snapshot_key="root_abc123",
            browser="chromium",
            viewport="1280x720",
            theme="light",
            content_hash=art["content_hash"],
        )


def test_layout_evidence_malformed_entries_fail_closed(tmp_path: Path) -> None:
    from asta.persistence import PersistenceManager
    from asta.worker.runner import evaluate_playwright_visual_and_layout

    pm = PersistenceManager(tmp_path / "ws")
    res = evaluate_playwright_visual_and_layout(
        persistence=pm,
        run_id="run1",
        project_id="p1",
        spec={"visual": True, "browser": "chromium"},
        layout_audit_bytes=json.dumps({"entries": ["x", 42, None]}).encode(),
        visual_artifacts_by_filename={},
        quarantined_filenames=set(),
        artifact_refs={},
    )
    assert res.visual_status == "error"
    assert res.raw_outcome_override == "error"


def test_layout_evidence_browser_mismatch_fails_closed(tmp_path: Path) -> None:
    from asta.persistence import PersistenceManager
    from asta.worker.runner import evaluate_playwright_visual_and_layout

    pm = PersistenceManager(tmp_path / "ws")
    entry = {
        "url": "http://127.0.0.1:3000/",
        "snapshot_key": "root_abc",
        "browser": "firefox",
        "viewport": "desktop",
        "theme": "light",
        "filename": "visual__root_abc__firefox__desktop__light.png",
        "defects": [],
    }
    res = evaluate_playwright_visual_and_layout(
        persistence=pm,
        run_id="run1",
        project_id="p1",
        spec={"visual": True, "browser": "chromium"},
        layout_audit_bytes=json.dumps({"entries": [entry]}).encode(),
        visual_artifacts_by_filename={},
        quarantined_filenames=set(),
        artifact_refs={},
    )
    assert res.raw_outcome_override == "error"
    assert "does not match bound browser" in (res.reason_override or "")


def test_stale_layout_audit_ignored_when_not_opted_in(tmp_path: Path) -> None:
    from asta.persistence import PersistenceManager
    from asta.worker.runner import evaluate_playwright_visual_and_layout

    pm = PersistenceManager(tmp_path / "ws")
    entry = {
        "url": "http://127.0.0.1:3000/",
        "snapshot_key": "root_abc",
        "browser": "chromium",
        "viewport": "desktop",
        "theme": "light",
        "defects": [{"kind": "horizontal_overflow", "selector": "div", "detail": "x"}],
    }
    res = evaluate_playwright_visual_and_layout(
        persistence=pm,
        run_id="run1",
        project_id="p1",
        spec={"visual": False, "responsive": False, "browser": "chromium"},
        layout_audit_bytes=json.dumps({"entries": [entry]}).encode(),
        visual_artifacts_by_filename={},
        quarantined_filenames=set(),
        artifact_refs={},
    )
    assert res.raw_outcome_override is None
    assert res.layout_defects == []


def test_spec_output_dir_separate_from_sweep_artifacts() -> None:
    from asta.worker import black_box_web_worker

    source = Path(black_box_web_worker.__file__).read_text(encoding="utf-8")
    assert "outputDir: '/workspace/outputs/pw_spec_output'" in source
    assert "outputDir: '/workspace/outputs/pw_artifacts'" not in source
