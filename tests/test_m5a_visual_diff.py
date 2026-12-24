"""M5a Task 3 tests: deterministic Pillow visual & DOM diff engine."""

from __future__ import annotations

import ast
import hashlib
import io
import re
from pathlib import Path

import pytest
from PIL import Image

import asta.visual_diff as visual_diff
from asta.visual_diff import (
    MAX_VISUAL_IMAGE_PIXELS,
    VisualDiffResult,
    compare_png_bytes,
    diff_dom_fingerprints,
    make_snapshot_key,
)

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _make_png_bytes(
    size: tuple[int, int],
    color: tuple[int, ...] | int,
    mode: str = "RGBA",
    rect: tuple[tuple[int, int, int, int], tuple[int, ...] | int] | None = None,
) -> bytes:
    img = Image.new(mode, size, color)
    if rect is not None:
        box, fill = rect
        x0, y0, x1, y1 = box
        for x in range(x0, x1):
            for y in range(y0, y1):
                img.putpixel((x, y), fill)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_identical_pngs_pass_with_no_diff_bytes() -> None:
    png = _make_png_bytes((50, 40), (10, 20, 30, 255))
    result, diff_png = compare_png_bytes(
        png,
        png,
        snapshot_key="home_12345678",
        browser="chromium",
        viewport="mobile",
        theme="dark",
    )

    assert isinstance(result, VisualDiffResult)
    assert result.status == "passed"
    assert result.changed_pixels == 0
    assert result.total_pixels == 2000
    assert result.diff_ratio == 0.0
    assert result.dimension_mismatch is False
    assert result.width == 50
    assert result.height == 40
    assert result.baseline_width == 50
    assert result.baseline_height == 40
    assert result.baseline_sha256 == hashlib.sha256(png).hexdigest()
    assert result.actual_sha256 == hashlib.sha256(png).hexdigest()
    assert diff_png is None
    assert result.diff_sha256 is None
    assert result.snapshot_key == "home_12345678"
    assert result.browser == "chromium"
    assert result.viewport == "mobile"
    assert result.theme == "dark"


def test_single_channel_delta_within_tolerance_passes_with_zero_changed_pixels() -> None:
    base = _make_png_bytes((40, 40), (100, 120, 140, 255))
    actual = _make_png_bytes((40, 40), (105, 120, 140, 255))

    result, diff_png = compare_png_bytes(base, actual, channel_tolerance=8)

    assert result.status == "passed"
    assert result.changed_pixels == 0
    assert result.diff_ratio == 0.0
    assert diff_png is None
    assert result.diff_sha256 is None


def test_channel_delta_above_tolerance_is_counted() -> None:
    base = _make_png_bytes((20, 20), (100, 120, 140, 255))
    actual = _make_png_bytes((20, 20), (100, 120, 140, 246))  # alpha delta = 9 > 8

    result, diff_png = compare_png_bytes(base, actual, channel_tolerance=8, max_diff_ratio=0.0)

    assert result.status == "failed"
    assert result.changed_pixels == 400
    assert result.diff_ratio == 1.0
    assert diff_png is not None
    assert diff_png.startswith(PNG_MAGIC)
    assert result.diff_sha256 == hashlib.sha256(diff_png).hexdigest()


def test_ten_percent_rectangle_change_fails_with_valid_diff_png() -> None:
    base = _make_png_bytes((100, 100), (240, 240, 240, 255))
    # 10 x 100 rectangle = 1000 / 10000 pixels = 0.10
    actual = _make_png_bytes(
        (100, 100),
        (240, 240, 240, 255),
        rect=((0, 0, 10, 100), (20, 80, 200, 255)),
    )

    result, diff_png = compare_png_bytes(base, actual, max_diff_ratio=0.005)

    assert result.status == "failed"
    assert result.dimension_mismatch is False
    assert result.total_pixels == 10_000
    assert result.changed_pixels == 1_000
    assert 0.09 <= result.diff_ratio <= 0.11
    assert diff_png is not None
    assert diff_png.startswith(PNG_MAGIC)
    assert result.diff_sha256 == hashlib.sha256(diff_png).hexdigest()

    diff_img = Image.open(io.BytesIO(diff_png))
    assert diff_img.size == (100, 100)


def test_small_change_above_tolerance_but_within_max_diff_ratio_passes_with_diff_png() -> None:
    base = _make_png_bytes((100, 100), (240, 240, 240, 255))
    # 2 x 10 rectangle = 20 / 10000 = 0.002 <= 0.005
    actual = _make_png_bytes(
        (100, 100),
        (240, 240, 240, 255),
        rect=((0, 0, 2, 10), (0, 0, 0, 255)),
    )

    result, diff_png = compare_png_bytes(base, actual, max_diff_ratio=0.005, channel_tolerance=8)

    assert result.status == "passed"
    assert result.changed_pixels == 20
    assert result.diff_ratio == pytest.approx(0.002)
    assert diff_png is not None
    assert diff_png.startswith(PNG_MAGIC)
    assert result.diff_sha256 == hashlib.sha256(diff_png).hexdigest()


def test_dimension_mismatch_renders_padded_canvas_and_fails() -> None:
    base = _make_png_bytes((100, 100), (220, 220, 220, 255))
    actual = _make_png_bytes((120, 80), (40, 140, 220, 255))

    result, diff_png = compare_png_bytes(base, actual)

    assert result.status == "failed"
    assert result.dimension_mismatch is True
    # Real changed-pixel ratio on the padded canvas (not fabricated 1.0).
    assert 0.9 < result.diff_ratio <= 1.0
    assert result.total_pixels == 120 * 100
    assert result.changed_pixels == round(result.diff_ratio * result.total_pixels)
    assert result.baseline_width == 100
    assert result.baseline_height == 100
    assert diff_png is not None
    assert diff_png.startswith(PNG_MAGIC)
    assert result.diff_sha256 == hashlib.sha256(diff_png).hexdigest()

    diff_img = Image.open(io.BytesIO(diff_png))
    assert diff_img.size == (120, 100)


@pytest.mark.parametrize(
    ("bad_base", "bad_actual"),
    [
        (b"not-a-png", _make_png_bytes((10, 10), (0, 0, 0, 255))),
        (_make_png_bytes((10, 10), (0, 0, 0, 255)), b"corrupt-png-bytes"),
        (b"", b""),
    ],
)
def test_corrupt_bytes_fail_closed_with_error_status(bad_base: bytes, bad_actual: bytes) -> None:
    result, diff_png = compare_png_bytes(bad_base, bad_actual)

    assert result.status == "error"
    assert diff_png is None
    assert result.diff_sha256 is None
    assert result.reason is not None and len(result.reason) > 0


def test_palette_and_grayscale_pngs_compare_cleanly() -> None:
    gray_base = _make_png_bytes((30, 30), 128, mode="L")
    gray_actual = _make_png_bytes((30, 30), 128, mode="L")
    res_gray, diff_gray = compare_png_bytes(gray_base, gray_actual)
    assert res_gray.status == "passed"
    assert res_gray.changed_pixels == 0
    assert diff_gray is None

    pal_img = Image.new("P", (30, 30))
    pal_img.putpalette([0, 0, 0, 255, 0, 0] + [0] * (254 * 3))
    pal_buf = io.BytesIO()
    pal_img.save(pal_buf, format="PNG")
    pal_bytes = pal_buf.getvalue()

    rgb_match = _make_png_bytes((30, 30), (0, 0, 0), mode="RGB")
    res_pal, diff_pal = compare_png_bytes(pal_bytes, rgb_match)
    assert res_pal.status == "passed"
    assert res_pal.changed_pixels == 0
    assert diff_pal is None


def test_oversized_pixel_header_bomb_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    assert MAX_VISUAL_IMAGE_PIXELS == 32_000_000
    prev_pillow_limit = Image.MAX_IMAGE_PIXELS
    small_png = _make_png_bytes((20, 20), (10, 20, 30, 255))  # 400 pixels
    monkeypatch.setattr(visual_diff, "MAX_VISUAL_IMAGE_PIXELS", 100)

    result, diff_png = compare_png_bytes(small_png, small_png)

    assert result.status == "error"
    assert diff_png is None
    assert result.diff_sha256 is None
    assert result.reason is not None
    assert Image.MAX_IMAGE_PIXELS == prev_pillow_limit


@pytest.mark.parametrize(
    ("max_diff_ratio", "channel_tolerance"),
    [
        (-0.01, 8),
        (1.01, 8),
        (float("nan"), 8),
        (0.005, -1),
        (0.005, 256),
        (0.005, True),
        (0.005, 8.5),
    ],
)
def test_invalid_thresholds_raise_value_error(
    max_diff_ratio: float, channel_tolerance: object
) -> None:
    png = _make_png_bytes((10, 10), (0, 0, 0, 255))
    with pytest.raises(ValueError):
        compare_png_bytes(
            png,
            png,
            max_diff_ratio=max_diff_ratio,
            channel_tolerance=channel_tolerance,  # type: ignore[arg-type]
        )


def test_open_safe_rgba_serializes_pillow_decode_with_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from concurrent.futures import ThreadPoolExecutor

    prev_limit = Image.MAX_IMAGE_PIXELS
    png = _make_png_bytes((12, 12), (20, 40, 60, 255))
    real_open = Image.open
    lock_states: list[bool] = []

    def _checked_open(*args, **kwargs):
        lock_states.append(visual_diff._PIL_DECODE_LOCK.locked())
        return real_open(*args, **kwargs)

    monkeypatch.setattr(Image, "open", _checked_open)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: compare_png_bytes(png, png)[0].status, range(8)))

    assert results == ["passed"] * 8
    assert lock_states and all(lock_states)
    assert Image.MAX_IMAGE_PIXELS == prev_limit


def test_diff_dom_fingerprints_detects_added_removed_shifted_and_ignores_jitter() -> None:
    baseline = [
        {"tag": "header", "role": "banner", "x": 0, "y": 0, "w": 1280, "h": 64},
        {"tag": "button", "role": "button", "x": 100, "y": 120, "w": 120, "h": 40},
        {"tag": "a", "role": "", "x": 240, "y": 120, "w": 80, "h": 24},
    ]
    actual = [
        # <= 4px jitter on header -> ignored
        {"tag": "header", "role": "banner", "x": 2, "y": 4, "w": 1278, "h": 66},
        # > 4px shift on button -> flagged
        {"tag": "button", "role": "button", "x": 100, "y": 130, "w": 120, "h": 40},
        # 'a' removed, 'h1' added
        {"tag": "h1", "role": "", "x": 20, "y": 80, "w": 300, "h": 40},
    ]

    changes = diff_dom_fingerprints(baseline, actual)
    joined = "\n".join(changes).lower()

    assert len(changes) == 3
    assert "shifted" in joined and "button" in joined
    assert "removed" in joined and "a" in joined
    assert "added" in joined and "h1" in joined
    assert "header" not in joined

    # Deterministic regardless of input ordering
    assert diff_dom_fingerprints(list(reversed(baseline)), list(reversed(actual))) == changes

    # Cap at max_changes
    assert len(diff_dom_fingerprints(baseline, actual, max_changes=2)) == 2
    assert diff_dom_fingerprints(baseline, actual, max_changes=0) == []
    assert diff_dom_fingerprints(None, actual) == []


def test_compare_png_bytes_attaches_dom_changes() -> None:
    png = _make_png_bytes((20, 20), (10, 10, 10, 255))
    base_fp = [{"tag": "button", "role": "", "x": 10, "y": 10, "w": 50, "h": 20}]
    act_fp = [{"tag": "button", "role": "", "x": 10, "y": 30, "w": 50, "h": 20}]

    result, _ = compare_png_bytes(png, png, baseline_dom_fp=base_fp, actual_dom_fp=act_fp)

    assert result.status == "passed"
    assert len(result.dom_changes) == 1
    assert "button" in result.dom_changes[0].lower()


def test_make_snapshot_key_normalizes_and_distinguishes_routes() -> None:
    routes = [
        "/",
        "/login",
        "/users/123?tab=profile",
        "/users/123?tab=settings",
        "/users/123/tab=profile",
        "https://example.com:8443/Dashboard/Overview?filter=All+Items#top",
    ]
    keys = [make_snapshot_key(r) for r in routes]

    for key in keys:
        assert re.fullmatch(r"[a-z0-9_-]+_[0-9a-f]{12}", key), f"Unsafe snapshot key: {key}"

    assert len(set(keys)) == len(routes)
    assert make_snapshot_key("/users/123?tab=profile") == keys[2]
    # Empty route is the root route.
    assert make_snapshot_key("") == keys[0]


def test_ast_zero_ai_imports_in_visual_diff() -> None:
    target = Path(__file__).resolve().parent.parent / "asta" / "visual_diff.py"
    tree = ast.parse(target.read_text(encoding="utf-8"), filename=str(target))
    forbidden_prefixes = (
        "openai",
        "anthropic",
        "google.generativeai",
        "google.genai",
        "litellm",
        "langchain",
        "llama_index",
        "transformers",
        "torch",
        "asta.ai",
    )
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not any(alias.name.startswith(p) for p in forbidden_prefixes), (
                    f"Forbidden AI import {alias.name}"
                )
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not any(node.module.startswith(p) for p in forbidden_prefixes), (
                f"Forbidden AI import {node.module}"
            )
