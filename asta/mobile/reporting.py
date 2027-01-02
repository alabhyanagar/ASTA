"""M6a mobile run-summary aggregation + validation."""
from __future__ import annotations

import copy
import html
from typing import Any

_STATUSES = {"passed", "failed", "error", "inconclusive", "unsupported"}


def _clean(raw: Any) -> list[dict[str, Any]] | None:
    if not isinstance(raw, list):
        return None
    out = []
    for e in raw:
        if not isinstance(e, dict) or e.get("status") not in _STATUSES \
                or not e.get("id") or e.get("platform") not in {"android", "ios"}:
            return None
        out.append(copy.deepcopy(e))
    return out


def summarize_mobile(check_details: list[dict[str, Any]]) -> dict[str, Any] | None:
    results: list[dict[str, Any]] = []
    for detail in check_details or []:
        if not isinstance(detail, dict):
            continue
        latest: list[dict[str, Any]] = []
        for attempt in detail.get("attempts") or []:
            output = (attempt or {}).get("adapter_output") or {}
            if isinstance(output.get("mobile_results"), list) \
                    and output["mobile_results"]:
                latest = output["mobile_results"]
        results.extend(latest)
    if not results:
        return None
    return build_mobile_summary(results)


def build_mobile_summary(results: list[dict[str, Any]]) -> dict[str, Any]:
    groups: dict[str, Any] = {}
    for r in results:
        g = groups.setdefault(str(r["platform"]),
                              {"passed": 0, "total": 0, "results": []})
        g["total"] += 1
        g["passed"] += 1 if r["status"] == "passed" else 0
        g["results"].append(r)
    parts = []
    if "android" in groups:
        g = groups["android"]
        shots = sum(len((r.get("evidence") or {}).get("screenshots") or [])
                    for r in g["results"])
        parts.append(f"android {g['passed']}/{g['total']} flows "
                     f"({shots} screenshots, not-live-verified until "
                     "manual emulator test)")
    if "ios" in groups:
        g = groups["ios"]
        unsupported = sum(1 for r in g["results"] if r["status"] == "unsupported")
        if unsupported == g["total"]:
            parts.append("ios unsupported (host gate: requires macOS + "
                         "Xcode simulator)")
        else:
            parts.append(f"ios {g['passed']}/{g['total']} flows")
    return {"groups": groups,
            "summary_lines": ["Mobile: " + ", ".join(parts)] if parts else []}


def validate_mobile_summary(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict) or not isinstance(raw.get("groups"), dict):
        return None
    results: list[dict[str, Any]] = []
    for group in raw["groups"].values():
        if not isinstance(group, dict):
            return None
        cleaned = _clean(group.get("results"))
        if cleaned is None:
            return None
        results.extend(cleaned)
    return build_mobile_summary(results) if results else None


def _all(summary: dict[str, Any]) -> list[dict[str, Any]]:
    return [r for g in (summary.get("groups") or {}).values()
            for r in g.get("results") or []]


def render_markdown_lines(summary: dict[str, Any]) -> list[str]:
    lines = ["## Mobile", ""]
    lines += [f"- {line}" for line in summary.get("summary_lines") or []]
    lines.append("")
    for r in _all(summary):
        lines.append(f"### {r.get('platform')}: {r.get('name')} "
                     f"(`{r.get('id')}`) — {r.get('status')}")
        if r.get("first_error"):
            lines.append(f"- {r['first_error']}")
        for a in r.get("assertions") or []:
            lines.append(f"- {'PASS' if a.get('passed') else 'FAIL'} "
                         f"{a.get('name')}: {a.get('message')}")
        evidence = r.get("evidence") or {}
        for shot in evidence.get("screenshots") or []:
            lines.append(f"- screenshot: {shot.get('file')} "
                         f"({shot.get('bytes')} bytes)")
        if evidence.get("logcat_tail"):
            lines.append("- logcat tail recorded in run evidence (redacted)")
        lines.append("")
    return lines


def render_html_section(summary: dict[str, Any]) -> str:
    items = "".join(f"<li>{html.escape(str(line))}</li>"
                    for line in summary.get("summary_lines") or [])
    rows = "".join(
        f"<li>{html.escape(str(r.get('platform')))}: "
        f"{html.escape(str(r.get('name')))} — "
        f"{html.escape(str(r.get('status')))}</li>" for r in _all(summary))
    return (f"<section><h2>Mobile</h2><ul>{items}</ul>"
            f"<ul>{rows}</ul></section>")
