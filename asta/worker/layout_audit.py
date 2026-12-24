"""Shared deterministic multi-viewport layout audit probe (AI-free).

Provides viewport/browser/theme allowlist parsers and a single-source-of-truth
pure JavaScript audit function injectable into both the black-box Playwright
worker and the exploratory browser agent.
"""

from __future__ import annotations

import re
from typing import Any

DEFAULT_VIEWPORTS: dict[str, tuple[int, int]] = {
    "mobile": (390, 844),
    "tablet": (768, 1024),
    "desktop": (1280, 720),
}
DEFAULT_THEMES: tuple[str, ...] = ("light", "dark")
SUPPORTED_BROWSERS: tuple[str, ...] = ("chromium", "firefox", "webkit")
RESPONSIVE_DEFECT_KINDS: tuple[str, ...] = (
    "horizontal_overflow",
    "element_overlap",
    "clipped_text",
    "contrast_low",
)

_MIN_VIEWPORT_WIDTH = 240
_MAX_VIEWPORT_WIDTH = 3840
_MIN_VIEWPORT_HEIGHT = 240
_MAX_VIEWPORT_HEIGHT = 2160
_VIEWPORT_RE = re.compile(r"^([0-9]+)x([0-9]+)$")
MAX_VIEWPORTS: int = 12  # matrix explosion guard (browsers x themes x viewports x urls)


def parse_viewport_spec(raw: str) -> tuple[str, int, int]:
    """Parse a viewport preset name or ``WxH`` string within safe bounds."""
    if not isinstance(raw, str):
        raise ValueError("Viewport specification must be a string")
    token = raw.strip().lower()
    if not token:
        raise ValueError("Viewport specification cannot be empty")
    if token in DEFAULT_VIEWPORTS:
        width, height = DEFAULT_VIEWPORTS[token]
        return (token, width, height)
    match = _VIEWPORT_RE.match(token)
    if match is None:
        presets = ", ".join(DEFAULT_VIEWPORTS)
        raise ValueError(
            f"Invalid viewport specification {raw!r}; expected one of {presets} or WxH"
        )
    width = int(match.group(1))
    height = int(match.group(2))
    if not (
        _MIN_VIEWPORT_WIDTH <= width <= _MAX_VIEWPORT_WIDTH
        and _MIN_VIEWPORT_HEIGHT <= height <= _MAX_VIEWPORT_HEIGHT
    ):
        raise ValueError(
            f"Viewport {width}x{height} out of bounds "
            f"({_MIN_VIEWPORT_WIDTH}..{_MAX_VIEWPORT_WIDTH} x "
            f"{_MIN_VIEWPORT_HEIGHT}..{_MAX_VIEWPORT_HEIGHT})"
        )
    return (f"{width}x{height}", width, height)


def parse_viewports_list(raw_list: list[str] | str) -> list[dict[str, Any]]:
    """Parse and deduplicate viewports preserving order."""
    if isinstance(raw_list, str):
        tokens = [part.strip() for part in raw_list.split(",") if part.strip()]
    else:
        tokens = list(raw_list)
    if not tokens:
        raise ValueError("At least one viewport must be specified")
    if len(tokens) > MAX_VIEWPORTS:
        raise ValueError(
            f"Too many viewports ({len(tokens)}); maximum is {MAX_VIEWPORTS}"
        )
    seen_dims: set[tuple[int, int]] = set()
    parsed: list[dict[str, Any]] = []
    for item in tokens:
        name, width, height = parse_viewport_spec(item)
        dims = (width, height)
        if dims in seen_dims:
            continue
        seen_dims.add(dims)
        parsed.append({"name": name, "width": width, "height": height})
    return parsed


def _parse_allowlist(
    raw_list: list[str] | str,
    *,
    allowlist: tuple[str, ...],
    label: str,
) -> list[str]:
    if isinstance(raw_list, str):
        tokens = [part.strip() for part in raw_list.split(",") if part.strip()]
    else:
        tokens = list(raw_list)
    if not tokens:
        raise ValueError(f"At least one {label} must be specified")
    allowed = ", ".join(allowlist)
    seen: set[str] = set()
    result: list[str] = []
    for item in tokens:
        if not isinstance(item, str):
            raise ValueError(f"{label.capitalize()} value must be a string")
        token = item.strip().lower()
        if not token:
            raise ValueError(f"{label.capitalize()} value cannot be empty")
        if token not in allowlist:
            raise ValueError(f"Unsupported {label} {item!r}; allowed: {allowed}")
        if token in seen:
            continue
        seen.add(token)
        result.append(token)
    return result


def parse_browsers_list(raw_list: list[str] | str) -> list[str]:
    """Validate and deduplicate Playwright browser engines preserving order."""
    return _parse_allowlist(raw_list, allowlist=SUPPORTED_BROWSERS, label="browser")


def parse_themes_list(raw_list: list[str] | str) -> list[str]:
    """Validate and deduplicate color-scheme themes preserving order."""
    return _parse_allowlist(raw_list, allowlist=DEFAULT_THEMES, label="theme")


LAYOUT_AUDIT_JS_FUNCTION: str = r"""(enabledChecks) => {
  const defaultChecks = [
    'horizontal_overflow',
    'element_overlap',
    'clipped_text',
    'contrast_low',
  ];
  const checks = new Set(Array.isArray(enabledChecks) ? enabledChecks : defaultChecks);
  const defects = [];
  let partialAudit = false;
  const vw = window.innerWidth || 0;
  const vh = window.innerHeight || 0;
  const styleCache = new WeakMap();
  const rectCache = new WeakMap();

  const getStyle = (el) => {
    let st = styleCache.get(el);
    if (!st) {
      st = window.getComputedStyle(el);
      styleCache.set(el, st);
    }
    return st;
  };

  const getRect = (el) => {
    let r = rectCache.get(el);
    if (!r) {
      r = el.getBoundingClientRect();
      rectCache.set(el, r);
    }
    return r;
  };

  const escapeIdent = (val) => {
    const raw = String(val || '');
    if (typeof CSS !== 'undefined' && typeof CSS.escape === 'function') {
      try { return CSS.escape(raw); } catch (_) {}
    }
    return raw.replace(/[^a-zA-Z0-9_-]/g, '');
  };

  const selectorFor = (el) => {
    if (!el || !el.tagName) return 'unknown';
    if (el.id) return `#${escapeIdent(el.id)}`.slice(0, 160);
    const parts = [];
    let cur = el;
    let depth = 0;
    while (cur && cur.nodeType === 1 && depth < 3) {
      if (cur.id) {
        parts.unshift(`#${escapeIdent(cur.id)}`);
        break;
      }
      let seg = cur.tagName.toLowerCase();
      if (cur.classList && cur.classList.length > 0) {
        const cls = Array.from(cur.classList)
          .filter((c) => c && c.length <= 32)
          .slice(0, 2)
          .map(escapeIdent)
          .filter(Boolean);
        if (cls.length > 0) seg += `.${cls.join('.')}`;
      }
      const parent = cur.parentElement;
      if (parent && seg === cur.tagName.toLowerCase()) {
        const siblings = Array.from(parent.children).filter((ch) => ch.tagName === cur.tagName);
        if (siblings.length > 1) {
          seg += `:nth-of-type(${siblings.indexOf(cur) + 1})`;
        }
      }
      parts.unshift(seg);
      if (cur.tagName.toLowerCase() === 'body') break;
      cur = parent;
      depth += 1;
    }
    return parts.join(' > ').slice(0, 160);
  };

  const effectiveOpacity = (el) => {
    let alpha = 1;
    let cur = el;
    let depth = 0;
    while (cur && cur.nodeType === 1 && depth < 50) {
      depth += 1;
      const val = parseFloat(getStyle(cur).opacity || '1');
      if (Number.isFinite(val)) {
        alpha *= Math.max(0, Math.min(1, val));
        if (alpha <= 0) return 0;
      }
      cur = cur.parentElement;
    }
    return alpha;
  };

  const isVisible = (el) => {
    const st = getStyle(el);
    if (st.display === 'none' || st.visibility === 'hidden' || st.visibility === 'collapse') {
      return false;
    }
    const r = getRect(el);
    if (r.width <= 0 || r.height <= 0) return false;
    return effectiveOpacity(el) > 0;
  };

  const inViewport = (r) => r.right > 0 && r.left < vw && r.bottom > 0 && r.top < vh;

  const isSrOnlyRect = (r) => r.width <= 2 || r.height <= 2;

  const isSrOnlyBox = (el, r) => (
    isSrOnlyRect(r) || el.clientWidth <= 2 || el.clientHeight <= 2
  );

  const hasOverflowScrollAncestor = (el) => {
    let cur = el.parentElement;
    let depth = 0;
    while (cur && cur !== document.body && cur !== document.documentElement && depth < 50) {
      depth += 1;
      const ox = getStyle(cur).overflowX;
      if (ox === 'auto' || ox === 'scroll' || ox === 'hidden' || ox === 'clip') return true;
      cur = cur.parentElement;
    }
    return false;
  };

  const dialogOf = (el) => (
    el.closest
      ? el.closest('dialog[open], [role="dialog"], [role="alertdialog"], [aria-modal="true"]')
      : null
  );

  const hasDirectText = (el) => {
    for (const node of el.childNodes) {
      if (node.nodeType === 3 && (node.nodeValue || '').trim().length > 0) return true;
    }
    return false;
  };

  const parseRgba = (raw) => {
    if (!raw) return null;
    const s = String(raw).trim().toLowerCase();
    if (s === 'transparent') return { r: 0, g: 0, b: 0, a: 0 };
    const m = /^rgba?\(\s*([0-9.]+%?)\s*[,\s]\s*([0-9.]+%?)\s*[,\s]\s*([0-9.]+%?)(?:\s*[,/]\s*([0-9.]+%?))?\s*\)$/.exec(s);
    if (!m) return null;
    const chan = (v) => {
      const n = parseFloat(v);
      return v.endsWith('%') ? Math.max(0, Math.min(255, (n / 100) * 255)) : Math.max(0, Math.min(255, n));
    };
    const alpha = (v) => {
      if (v === undefined) return 1;
      const n = parseFloat(v);
      return v.endsWith('%') ? Math.max(0, Math.min(1, n / 100)) : Math.max(0, Math.min(1, n));
    };
    return { r: chan(m[1]), g: chan(m[2]), b: chan(m[3]), a: alpha(m[4]) };
  };

  const blendOver = (fg, bg) => {
    const a = fg.a + bg.a * (1 - fg.a);
    if (a <= 0) return { r: 0, g: 0, b: 0, a: 0 };
    return {
      r: (fg.r * fg.a + bg.r * bg.a * (1 - fg.a)) / a,
      g: (fg.g * fg.a + bg.g * bg.a * (1 - fg.a)) / a,
      b: (fg.b * fg.a + bg.b * bg.a * (1 - fg.a)) / a,
      a,
    };
  };

  const toLinear = (c) => {
    const s = c / 255;
    return s <= 0.04045 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
  };

  const relativeLuminance = (rgb) => (
    0.2126 * toLinear(rgb.r) + 0.7152 * toLinear(rgb.g) + 0.0722 * toLinear(rgb.b)
  );

  const contrastRatio = (fg, bg) => {
    const l1 = relativeLuminance(fg);
    const l2 = relativeLuminance(bg);
    return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
  };

  const resolveBackground = (el) => {
    const layers = [];
    let opaque = false;
    let cur = el;
    let depth = 0;
    while (cur && cur.nodeType === 1 && depth < 50) {
      depth += 1;
      const st = getStyle(cur);
      const opVal = parseFloat(st.opacity || '1');
      if (Number.isFinite(opVal) && opVal < 1) return null;
      if (st.backgroundImage && st.backgroundImage !== 'none') return null;
      if (st.backgroundColor) {
        const bg = parseRgba(st.backgroundColor);
        if (!bg) return null;
        if (bg.a > 0) {
          layers.push(bg);
          if (bg.a >= 0.999) {
            opaque = true;
            break;
          }
        }
      }
      cur = cur.parentElement;
    }
    let base;
    if (opaque) {
      base = layers.pop();
    } else {
      const rootScheme = (getStyle(document.documentElement).colorScheme || '').toLowerCase();
      if (rootScheme.includes('dark') && !rootScheme.includes('light')) return null;
      base = { r: 255, g: 255, b: 255, a: 1 };
    }
    while (layers.length > 0) {
      base = blendOver(layers.pop(), base);
    }
    return base;
  };

  if (checks.has('horizontal_overflow')) {
    const scrollW = document.documentElement.scrollWidth || 0;
    const clientW = document.documentElement.clientWidth || vw;
    if (scrollW > clientW + 2) {
      const skipTags = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'META', 'LINK']);
      const offenders = [];
      const offenderEls = new Set();
      const allEls = document.body ? document.body.querySelectorAll('*') : [];
      const scanCap = Math.min(allEls.length, 1500);
      if (allEls.length > scanCap) partialAudit = true;
      for (let i = 0; i < scanCap; i += 1) {
        const el = allEls[i];
        if (skipTags.has(el.tagName)) continue;
        if (!isVisible(el)) continue;
        if (hasOverflowScrollAncestor(el)) continue;
        const r = getRect(el);
        if (r.right <= clientW + 2 && r.left >= -2) continue;
        let hasOffenderParent = false;
        let p = el.parentElement;
        while (p && p !== document.body) {
          if (offenderEls.has(p)) {
            hasOffenderParent = true;
            break;
          }
          p = p.parentElement;
        }
        if (hasOffenderParent) continue;
        offenderEls.add(el);
        offenders.push({
          selector: selectorFor(el),
          overflowPx: Math.round(Math.max(r.right - clientW, -r.left)),
        });
      }
      offenders.sort((a, b) => b.overflowPx - a.overflowPx);
      const topSelectors = Array.from(new Set(offenders.map((o) => o.selector))).slice(0, 5);
      defects.push({
        kind: 'horizontal_overflow',
        severity: 'medium',
        selector: topSelectors[0] || 'html',
        selectors: topSelectors,
        overflow_px: Math.round(scrollW - clientW),
        detail: (
          `Horizontal overflow: scrollWidth=${Math.round(scrollW)}px > clientWidth=${Math.round(clientW)}px`
          + (topSelectors.length > 0 ? ` (offenders: ${topSelectors.join(', ')})` : '')
        ),
      });
    }
  }

  if (checks.has('element_overlap')) {
    const overlapPool = Array.from(
      document.querySelectorAll('a, button, input, select, textarea, [role="button"], h1, h2, h3, h4')
    );
    if (overlapPool.length > 2000) partialAudit = true;
    const candidates = overlapPool.slice(0, 2000).filter((el) => {
      if (el.tagName === 'INPUT' && (el.getAttribute('type') || '').toLowerCase() === 'hidden') {
        return false;
      }
      const st = getStyle(el);
      if (st.pointerEvents === 'none') return false;
      if (!isVisible(el)) return false;
      const r = getRect(el);
      if (r.width <= 2 || r.height <= 2) return false;
      return inViewport(r);
    }).slice(0, 200);

    let overlapCount = 0;
    for (let i = 0; i < candidates.length && overlapCount < 20; i += 1) {
      const a = candidates[i];
      const ra = getRect(a);
      const dialogA = dialogOf(a);
      for (let j = i + 1; j < candidates.length && overlapCount < 20; j += 1) {
        const b = candidates[j];
        if (a.contains(b) || b.contains(a)) continue;
        if (dialogA !== dialogOf(b)) continue;
        const rb = getRect(b);
        const ix = Math.max(0, Math.min(ra.right, rb.right) - Math.max(ra.left, rb.left));
        const iy = Math.max(0, Math.min(ra.bottom, rb.bottom) - Math.max(ra.top, rb.top));
        const interArea = ix * iy;
        if (interArea <= 0) continue;
        const minArea = Math.min(ra.width * ra.height, rb.width * rb.height);
        if (minArea <= 0) continue;
        const ratio = interArea / minArea;
        if (ratio > 0.25) {
          const sa = selectorFor(a);
          const sb = selectorFor(b);
          defects.push({
            kind: 'element_overlap',
            severity: 'medium',
            selector: sa,
            other_selector: sb,
            overlap_ratio: Math.round(ratio * 1000) / 1000,
            detail: `Elements overlap (${Math.round(ratio * 100)}% of smaller box): ${sa} and ${sb}`,
          });
          overlapCount += 1;
        }
      }
    }
  }

  if (checks.has('clipped_text')) {
    const skipClipTags = new Set([
      'SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'SVG', 'INPUT',
      'SELECT', 'TEXTAREA', 'OPTION', 'OPTGROUP', 'HTML', 'BODY',
    ]);
    const allEls = document.body ? document.body.querySelectorAll('*') : [];
    let scanned = 0;
    let clippedCount = 0;
    for (let i = 0; i < Math.min(allEls.length, 5000) && scanned < 500 && clippedCount < 20; i += 1) {
      const el = allEls[i];
      if (skipClipTags.has(el.tagName)) continue;
      if (el.closest && el.closest('svg')) continue;
      if (!hasDirectText(el)) continue;
      if (!isVisible(el)) continue;
      const r = getRect(el);
      if (isSrOnlyBox(el, r)) continue;
      scanned += 1;
      const st = getStyle(el);
      if (st.textOverflow === 'ellipsis') continue;
      const clipX = (st.overflowX === 'hidden' || st.overflowX === 'clip')
        && el.scrollWidth > el.clientWidth + 2;
      const clipY = (st.overflowY === 'hidden' || st.overflowY === 'clip')
        && el.scrollHeight > el.clientHeight + 2;
      if (clipX || clipY) {
        const axes = [clipX ? 'x' : '', clipY ? 'y' : ''].filter(Boolean).join('+');
        defects.push({
          kind: 'clipped_text',
          severity: 'low',
          selector: selectorFor(el),
          detail: (
            `Clipped text (${axes}): scroll=${Math.round(el.scrollWidth)}x${Math.round(el.scrollHeight)}px `
            + `client=${Math.round(el.clientWidth)}x${Math.round(el.clientHeight)}px`
          ),
        });
        clippedCount += 1;
      }
    }
  }

  if (checks.has('contrast_low')) {
    const skipContrastTags = new Set([
      'SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'SVG', 'OPTION',
      'OPTGROUP', 'TITLE', 'META', 'HEAD', 'INPUT', 'SELECT', 'TEXTAREA',
    ]);
    const allEls = document.body ? document.body.querySelectorAll('*') : [];
    let scanned = 0;
    let lowCount = 0;
    for (let i = 0; i < Math.min(allEls.length, 5000) && scanned < 300 && lowCount < 15; i += 1) {
      const el = allEls[i];
      if (skipContrastTags.has(el.tagName)) continue;
      if (el.closest && el.closest('svg')) continue;
      if (el.disabled || el.getAttribute('aria-disabled') === 'true') continue;
      if (el.closest && el.closest('[aria-disabled="true"], [disabled]')) continue;
      if (!hasDirectText(el)) continue;
      if (!isVisible(el)) continue;
      const r = getRect(el);
      if (isSrOnlyRect(r)) continue;
      scanned += 1;
      const st = getStyle(el);
      const rawFg = parseRgba(st.color);
      if (!rawFg || rawFg.a <= 0) continue;
      const bg = resolveBackground(el);
      if (!bg) continue;
      const fgAlpha = rawFg.a * effectiveOpacity(el);
      if (fgAlpha <= 0) continue;
      const fg = fgAlpha < 0.999 ? blendOver({ r: rawFg.r, g: rawFg.g, b: rawFg.b, a: fgAlpha }, bg) : rawFg;
      const fontSize = parseFloat(st.fontSize || '16') || 16;
      const fw = String(st.fontWeight || '400').toLowerCase();
      const isBold = fw === 'bold' || fw === 'bolder' || parseInt(fw, 10) >= 700;
      const required = (fontSize >= 24 || (fontSize >= 18.67 && isBold)) ? 3.0 : 4.5;
      const ratio = contrastRatio(fg, bg);
      if (ratio < required) {
        defects.push({
          kind: 'contrast_low',
          severity: 'medium',
          selector: selectorFor(el),
          contrast_ratio: Math.round(ratio * 100) / 100,
          required_ratio: required,
          detail: (
            `Low contrast ratio ${ratio.toFixed(2)}:1 < ${required.toFixed(1)}:1 `
            + `(fontSize=${fontSize.toFixed(1)}px${isBold ? ' bold' : ''})`
          ),
        });
        lowCount += 1;
      }
    }
  }

  const round2 = (n) => Math.round(n / 2) * 2;
  const fpSelector = [
    'header', 'nav', 'main', 'aside', 'footer', 'section[aria-label]',
    '[role="banner"]', '[role="navigation"]', '[role="main"]', '[role="contentinfo"]',
    'h1', 'h2', 'h3', 'h4', 'a', 'button', 'input', 'select', 'textarea', '[role="button"]',
  ].join(', ');
  const fpPool = Array.from(document.querySelectorAll(fpSelector));
  if (fpPool.length > 2000) partialAudit = true;
  const domFingerprint = fpPool.slice(0, 2000)
    .filter((el) => isVisible(el))
    .map((el) => {
      const r = getRect(el);
      return {
        tag: el.tagName.toLowerCase().slice(0, 64),
        role: (el.getAttribute('role') || '').toLowerCase().slice(0, 64),
        x: round2(r.left),
        y: round2(r.top),
        w: round2(r.width),
        h: round2(r.height),
      };
    })
    .sort((a, b) => (
      (a.y - b.y)
      || (a.x - b.x)
      || a.tag.localeCompare(b.tag)
      || a.role.localeCompare(b.role)
      || (a.w - b.w)
      || (a.h - b.h)
    ))
    .slice(0, 150);

  return { defects, domFingerprint, partial: partialAudit };
}"""


def build_layout_audit_snippet() -> str:
    """Return injectable JS defining ``runAstaLayoutAudit(page, enabledChecks)``."""
    return (
        f"const runAstaLayoutAuditFn = {LAYOUT_AUDIT_JS_FUNCTION};\n"
        "async function runAstaLayoutAudit(page, enabledChecks) {\n"
        "  const timeout = new Promise((_, reject) =>\n"
        "    setTimeout(() => reject(new Error('layout audit timed out after 15000ms')), 15000));\n"
        "  return await Promise.race([page.evaluate(runAstaLayoutAuditFn, enabledChecks), timeout]);\n"
        "}\n"
    )


__all__ = [
    "DEFAULT_VIEWPORTS",
    "DEFAULT_THEMES",
    "SUPPORTED_BROWSERS",
    "RESPONSIVE_DEFECT_KINDS",
    "LAYOUT_AUDIT_JS_FUNCTION",
    "parse_viewport_spec",
    "parse_viewports_list",
    "MAX_VIEWPORTS",
    "parse_browsers_list",
    "parse_themes_list",
    "build_layout_audit_snippet",
]
