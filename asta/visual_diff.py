"""Deterministic Pillow visual screenshot and DOM fingerprint diff engine.

100% deterministic, AI-free, typed Python for comparing baseline and actual
PNG screenshots and layout DOM fingerprints.
"""

from __future__ import annotations

import hashlib
import io
import math
import re
import threading
import warnings
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit

from PIL import Image, ImageChops, ImageDraw
from pydantic import BaseModel, ConfigDict, Field

MAX_VISUAL_IMAGE_PIXELS: int = 32_000_000
MAX_VISUAL_IMAGE_BYTES: int = 96 * 1024 * 1024  # input byte cap before decode

_HIGHLIGHT_RGBA: tuple[int, int, int, int] = (255, 46, 99, 255)  # #ff2e63
_OVERLAY_HIGHLIGHT_RGBA: tuple[int, int, int, int] = (255, 46, 99, 170)
_BACKDROP_RGBA: tuple[int, int, int, int] = (18, 20, 26, 255)
_DOM_SHIFT_THRESHOLD_PX: float = 4.0
_SLUG_MAX_LEN: int = 48
_PIL_DECODE_LOCK = threading.Lock()

_DECODE_ERRORS = (
    Image.DecompressionBombError,
    Image.DecompressionBombWarning,
    OSError,
    ValueError,
    SyntaxError,
    EOFError,
)


class VisualDiffResult(BaseModel):
    """Deterministic outcome of a baseline-vs-actual visual snapshot comparison."""

    model_config = ConfigDict(extra="forbid")

    snapshot_key: str
    browser: str
    viewport: str
    theme: str
    status: Literal["passed", "failed", "no_baseline", "error"]
    baseline_sha256: str | None = None
    actual_sha256: str | None = None
    diff_sha256: str | None = None
    width: int = 0
    height: int = 0
    baseline_width: int | None = None
    baseline_height: int | None = None
    total_pixels: int = 0
    changed_pixels: int = 0
    diff_ratio: float = 0.0
    max_diff_ratio: float = 0.005
    channel_tolerance: int = 8
    dimension_mismatch: bool = False
    dom_changes: list[str] = Field(default_factory=list)
    reason: str | None = None


@dataclass(frozen=True, order=True)
class _DomNode:
    y: float
    x: float
    w: float
    h: float
    tag: str
    role: str


def _normalize_url_for_key(raw: str) -> tuple[str, str]:
    """Return (slug_source_path, normalized_identity) without leaking secrets.

    Slug comes from the path only — never the query, which may carry
    tokens. Identity normalizes scheme/host case, default ports, fragment,
    trailing slash and query ordering so equivalent URLs share a baseline,
    while different queries still digest differently.
    """
    parsed = urlsplit(raw)
    if parsed.scheme and parsed.netloc:
        scheme = parsed.scheme.lower()
        host = (parsed.hostname or "").lower()
        try:
            port = parsed.port
        except ValueError:
            port = None
        if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
            port = None
        authority = f"{host}:{port}" if port else host
        path = parsed.path or "/"
        if len(path) > 1:
            path = path.rstrip("/")
        query = urlencode(sorted(parse_qsl(parsed.query, keep_blank_values=True)))
        identity = f"{scheme}://{authority}{path}"
        if query:
            identity += f"?{query}"
        return path, identity
    # Route-only input: strip query/fragment from slug and identity alike.
    path = raw.split("?", 1)[0].split("#", 1)[0] or "/"
    if len(path) > 1:
        path = path.rstrip("/")
    query = ""
    if "?" in raw:
        query = urlencode(
            sorted(parse_qsl(raw.split("?", 1)[1].split("#", 1)[0], keep_blank_values=True))
        )
    identity = path + (f"?{query}" if query else "")
    return path, identity


def make_snapshot_key(url_or_route: str) -> str:
    """Normalize a URL or route into a deterministic filename-safe snapshot key."""
    raw = url_or_route.strip()
    slug_source, identity = _normalize_url_for_key(raw)
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:12]

    normalized = re.sub(r"[^a-z0-9_-]+", "-", slug_source.lower())
    normalized = re.sub(r"-{2,}", "-", normalized).strip("-_")
    if len(normalized) > _SLUG_MAX_LEN:
        normalized = normalized[:_SLUG_MAX_LEN].rstrip("-_")
    if not normalized:
        normalized = "root"

    return f"{normalized}_{digest}"


def canonical_viewport_name(raw: str) -> str:
    """Canonicalize a viewport preset/WxH to ``WxH`` (baseline identity)."""
    from asta.worker.layout_audit import parse_viewport_spec

    _name, width, height = parse_viewport_spec(str(raw).strip().lower())
    return f"{width}x{height}"


def validate_png_bytes(raw_bytes: bytes) -> tuple[int, int]:
    """Validate bytes are a decodable PNG within caps; return (width, height)."""
    img = _open_safe_rgba(raw_bytes)
    try:
        return img.size
    finally:
        img.close()


def _open_safe_rgba(raw_bytes: bytes) -> Image.Image:
    """Decode PNG/image bytes to RGBA while enforcing ``MAX_VISUAL_IMAGE_PIXELS``."""
    if not raw_bytes:
        raise ValueError("Empty image bytes")
    if len(raw_bytes) > MAX_VISUAL_IMAGE_BYTES:
        raise ValueError(
            f"Image byte size ({len(raw_bytes)}) exceeds limit ({MAX_VISUAL_IMAGE_BYTES})"
        )
    if not raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("Image is not a PNG (bad magic bytes)")

    pixel_limit = MAX_VISUAL_IMAGE_PIXELS
    if pixel_limit <= 0:
        raise ValueError("MAX_VISUAL_IMAGE_PIXELS must be positive")

    with _PIL_DECODE_LOCK:
        prev_limit = Image.MAX_IMAGE_PIXELS
        try:
            Image.MAX_IMAGE_PIXELS = pixel_limit
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                with Image.open(io.BytesIO(raw_bytes)) as img:
                    if img.format != "PNG":
                        raise ValueError(f"Image format is {img.format!r}, expected PNG")
                    w, h = img.size
                    if w <= 0 or h <= 0:
                        raise ValueError(f"Invalid image dimensions: {w}x{h}")
                    if w * h > pixel_limit:
                        raise Image.DecompressionBombError(
                            f"Image size ({w * h} pixels) exceeds limit ({pixel_limit} pixels)"
                        )
                    img.load()
                    return img.convert("RGBA") if img.mode != "RGBA" else img.copy()
        finally:
            Image.MAX_IMAGE_PIXELS = prev_limit


def _encode_png(image: Image.Image) -> bytes:
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def _channel_diff_mask(
    baseline_rgba: Image.Image,
    actual_rgba: Image.Image,
    channel_tolerance: int,
) -> Image.Image:
    """Return an ``L`` mask (255 where max(|dR|,|dG|,|dB|,|dA|) > channel_tolerance)."""
    diff = ImageChops.difference(baseline_rgba, actual_rgba)
    r, g, b, a = diff.split()
    max_delta = ImageChops.lighter(ImageChops.lighter(r, g), ImageChops.lighter(b, a))
    tol = int(channel_tolerance)
    return max_delta.point(lambda v: 255 if v > tol else 0)


def _render_pixel_diff(baseline_rgba: Image.Image, mask: Image.Image) -> bytes:
    """Composite ``#ff2e63`` changed-pixel highlights over a dimmed grayscale baseline."""
    gray = baseline_rgba.convert("L").convert("RGBA")
    backdrop = Image.new("RGBA", baseline_rgba.size, _BACKDROP_RGBA)
    dimmed = Image.blend(backdrop, gray, 0.35)
    highlight = Image.new("RGBA", baseline_rgba.size, _HIGHLIGHT_RGBA)
    composited = Image.composite(highlight, dimmed, mask)
    return _encode_png(composited)


def _render_dimension_mismatch_diff(
    baseline_rgba: Image.Image,
    actual_rgba: Image.Image,
    channel_tolerance: int,
) -> tuple[bytes, int]:
    """Render a padded canvas with dimmed baseline, delta overlay, and magenta bounds."""
    w1, h1 = baseline_rgba.size
    w2, h2 = actual_rgba.size
    cw, ch = max(w1, w2), max(h1, h2)

    canvas = Image.new("RGBA", (cw, ch), _BACKDROP_RGBA)
    base_gray_full = Image.new("RGBA", (cw, ch), _BACKDROP_RGBA)
    base_gray_full.paste(baseline_rgba.convert("L").convert("RGBA"), (0, 0))
    canvas = Image.blend(canvas, base_gray_full, 0.35)

    base_padded = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    base_padded.paste(baseline_rgba, (0, 0))
    actual_padded = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    actual_padded.paste(actual_rgba, (0, 0))

    delta_mask = _channel_diff_mask(base_padded, actual_padded, channel_tolerance)
    overlay = Image.new("RGBA", (cw, ch), _OVERLAY_HIGHLIGHT_RGBA)
    overlay_layer = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    overlay_layer.paste(overlay, (0, 0), delta_mask)
    canvas = Image.alpha_composite(canvas, overlay_layer)

    changed_pixels = int(delta_mask.histogram()[255])
    draw = ImageDraw.Draw(canvas)
    if w1 > 0 and h1 > 0:
        draw.rectangle(
            (0, 0, w1 - 1, h1 - 1),
            outline=_HIGHLIGHT_RGBA,
            width=2 if min(w1, h1) >= 4 else 1,
        )
    if w2 > 0 and h2 > 0:
        draw.rectangle(
            (0, 0, w2 - 1, h2 - 1),
            outline=_HIGHLIGHT_RGBA,
            width=2 if min(w2, h2) >= 4 else 1,
        )

    return _encode_png(canvas), changed_pixels


def _normalize_dom_groups(
    fp_list: list[dict[str, Any]],
) -> dict[tuple[str, str], list[_DomNode]]:
    groups: dict[tuple[str, str], list[_DomNode]] = {}
    for entry in fp_list:
        if not isinstance(entry, dict):
            continue
        tag = (str(entry.get("tag") or "").strip().lower() or "unknown")[:64]
        role = str(entry.get("role") or "").strip().lower()[:64]
        try:
            x = float(entry.get("x") or 0.0)
            y = float(entry.get("y") or 0.0)
            w = float(entry.get("w") or 0.0)
            h = float(entry.get("h") or 0.0)
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(w) and math.isfinite(h)):
            continue
        node = _DomNode(y=y, x=x, w=w, h=h, tag=tag, role=role)
        groups.setdefault((tag, role), []).append(node)

    for nodes in groups.values():
        nodes.sort()
    return groups


def _format_node_label(tag: str, role: str, idx: int) -> str:
    base = f"{tag}[role={role}]" if role else tag
    return f"{base}#{idx}"


def diff_dom_fingerprints(
    baseline_fp: list[dict[str, Any]] | None,
    actual_fp: list[dict[str, Any]] | None,
    *,
    max_changes: int = 20,
) -> list[str]:
    """Deterministically compare sorted DOM fingerprint lists and flag structural shifts."""
    if baseline_fp is None or actual_fp is None or max_changes <= 0:
        return []

    base_groups = _normalize_dom_groups(baseline_fp)
    actual_groups = _normalize_dom_groups(actual_fp)
    all_keys = sorted(set(base_groups) | set(actual_groups))

    changes: list[str] = []
    for key in all_keys:
        tag, role = key
        b_nodes = base_groups.get(key, [])
        a_nodes = actual_groups.get(key, [])
        common = min(len(b_nodes), len(a_nodes))

        for idx in range(common):
            b = b_nodes[idx]
            a = a_nodes[idx]
            if (
                abs(a.x - b.x) > _DOM_SHIFT_THRESHOLD_PX
                or abs(a.y - b.y) > _DOM_SHIFT_THRESHOLD_PX
                or abs(a.w - b.w) > _DOM_SHIFT_THRESHOLD_PX
                or abs(a.h - b.h) > _DOM_SHIFT_THRESHOLD_PX
            ):
                label = _format_node_label(tag, role, idx)
                changes.append(
                    f"shifted {label} ({b.x:g},{b.y:g} {b.w:g}x{b.h:g} -> "
                    f"{a.x:g},{a.y:g} {a.w:g}x{a.h:g})"
                )
                if len(changes) >= max_changes:
                    return changes

        for idx in range(common, len(b_nodes)):
            b = b_nodes[idx]
            label = _format_node_label(tag, role, idx)
            changes.append(f"removed {label} ({b.x:g},{b.y:g} {b.w:g}x{b.h:g})")
            if len(changes) >= max_changes:
                return changes

        for idx in range(common, len(a_nodes)):
            a = a_nodes[idx]
            label = _format_node_label(tag, role, idx)
            changes.append(f"added {label} ({a.x:g},{a.y:g} {a.w:g}x{a.h:g})")
            if len(changes) >= max_changes:
                return changes

    return changes


def compare_png_bytes(
    baseline_png: bytes,
    actual_png: bytes,
    *,
    max_diff_ratio: float = 0.005,
    channel_tolerance: int = 8,
    snapshot_key: str = "",
    browser: str = "chromium",
    viewport: str = "1280x720",
    theme: str = "light",
    baseline_dom_fp: list[dict[str, Any]] | None = None,
    actual_dom_fp: list[dict[str, Any]] | None = None,
) -> tuple[VisualDiffResult, bytes | None]:
    """Compare baseline and actual PNG bytes deterministically with Pillow."""
    if isinstance(max_diff_ratio, bool) or not (0.0 <= max_diff_ratio <= 1.0):
        raise ValueError(f"max_diff_ratio must be in [0.0, 1.0], got {max_diff_ratio!r}")
    if (
        not isinstance(channel_tolerance, int)
        or isinstance(channel_tolerance, bool)
        or not (0 <= channel_tolerance <= 255)
    ):
        raise ValueError(f"channel_tolerance must be an integer in [0, 255], got {channel_tolerance!r}")

    baseline_sha256 = hashlib.sha256(baseline_png).hexdigest()
    actual_sha256 = hashlib.sha256(actual_png).hexdigest()
    dom_changes = diff_dom_fingerprints(baseline_dom_fp, actual_dom_fp)

    try:
        baseline_img = _open_safe_rgba(baseline_png)
        actual_img = _open_safe_rgba(actual_png)
    except _DECODE_ERRORS as exc:
        return (
            VisualDiffResult(
                snapshot_key=snapshot_key,
                browser=browser,
                viewport=viewport,
                theme=theme,
                status="error",
                baseline_sha256=baseline_sha256,
                actual_sha256=actual_sha256,
                max_diff_ratio=float(max_diff_ratio),
                channel_tolerance=int(channel_tolerance),
                dom_changes=dom_changes,
                reason=f"Failed to decode PNG image safely: {exc}",
            ),
            None,
        )

    w1, h1 = baseline_img.size
    w2, h2 = actual_img.size
    diff_bytes: bytes | None = None
    diff_sha256: str | None = None

    if (w1, h1) != (w2, h2):
        cw, ch = max(w1, w2), max(h1, h2)
        total_pixels = cw * ch
        if total_pixels > MAX_VISUAL_IMAGE_PIXELS:
            return (
                VisualDiffResult(
                    snapshot_key=snapshot_key,
                    browser=browser,
                    viewport=viewport,
                    theme=theme,
                    status="error",
                    baseline_sha256=baseline_sha256,
                    actual_sha256=actual_sha256,
                    baseline_width=w1,
                    baseline_height=h1,
                    max_diff_ratio=float(max_diff_ratio),
                    channel_tolerance=int(channel_tolerance),
                    dom_changes=dom_changes,
                    reason=(
                        f"Combined diff canvas ({cw}x{ch} = {total_pixels} pixels) "
                        f"exceeds MAX_VISUAL_IMAGE_PIXELS ({MAX_VISUAL_IMAGE_PIXELS})"
                    ),
                ),
                None,
            )

        mismatch_bytes, mismatch_changed = _render_dimension_mismatch_diff(
            baseline_img, actual_img, int(channel_tolerance)
        )
        mismatch_sha256 = hashlib.sha256(mismatch_bytes).hexdigest()
        return (
            VisualDiffResult(
                snapshot_key=snapshot_key,
                browser=browser,
                viewport=viewport,
                theme=theme,
                status="failed",
                baseline_sha256=baseline_sha256,
                actual_sha256=actual_sha256,
                diff_sha256=mismatch_sha256,
                width=cw,
                height=ch,
                baseline_width=w1,
                baseline_height=h1,
                total_pixels=total_pixels,
                changed_pixels=mismatch_changed,
                diff_ratio=(mismatch_changed / total_pixels) if total_pixels else 0.0,
                max_diff_ratio=float(max_diff_ratio),
                channel_tolerance=int(channel_tolerance),
                dimension_mismatch=True,
                dom_changes=dom_changes,
                reason=f"Image dimensions changed from {w1}x{h1} to {w2}x{h2}",
            ),
            mismatch_bytes,
        )

    mask = _channel_diff_mask(baseline_img, actual_img, int(channel_tolerance))
    changed_pixels = int(mask.histogram()[255])
    total_pixels = w1 * h1
    diff_ratio = (changed_pixels / total_pixels) if total_pixels > 0 else 0.0
    passed = diff_ratio <= float(max_diff_ratio)

    if changed_pixels > 0:
        diff_bytes = _render_pixel_diff(baseline_img, mask)
        diff_sha256 = hashlib.sha256(diff_bytes).hexdigest()

    reason: str | None = None
    if not passed:
        reason = (
            f"Visual diff ratio {diff_ratio:.6f} ({changed_pixels}/{total_pixels} pixels) "
            f"exceeded max_diff_ratio {float(max_diff_ratio):.6f}"
        )

    return (
        VisualDiffResult(
            snapshot_key=snapshot_key,
            browser=browser,
            viewport=viewport,
            theme=theme,
            status="passed" if passed else "failed",
            baseline_sha256=baseline_sha256,
            actual_sha256=actual_sha256,
            diff_sha256=diff_sha256,
            width=w1,
            height=h1,
            baseline_width=w1,
            baseline_height=h1,
            total_pixels=total_pixels,
            changed_pixels=changed_pixels,
            diff_ratio=diff_ratio,
            max_diff_ratio=float(max_diff_ratio),
            channel_tolerance=int(channel_tolerance),
            dimension_mismatch=False,
            dom_changes=dom_changes,
            reason=reason,
        ),
        diff_bytes,
    )
