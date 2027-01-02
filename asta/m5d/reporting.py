"""M5d run-summary aggregation + validation."""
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
                or not e.get("id") or not e.get("kind"):
            return None
        out.append(copy.deepcopy(e))
    return out


def summarize_m5d(check_details: list[dict[str, Any]]) -> dict[str, Any] | None:
    results: list[dict[str, Any]] = []
    for detail in check_details or []:
        if not isinstance(detail, dict):
            continue
        latest: list[dict[str, Any]] = []
        for attempt in detail.get("attempts") or []:
            output = (attempt or {}).get("adapter_output") or {}
            if isinstance(output.get("m5d_results"), list) and output["m5d_results"]:
                latest = output["m5d_results"]
        results.extend(latest)
    if not results:
        return None
    return build_m5d_summary(results)


def build_m5d_summary(results: list[dict[str, Any]]) -> dict[str, Any]:
    groups: dict[str, Any] = {}
    for r in results:
        g = groups.setdefault(str(r["kind"]), {"passed": 0, "total": 0, "results": []})
        g["total"] += 1
        g["passed"] += 1 if r["status"] == "passed" else 0
        g["results"].append(r)
    lines: list[str] = []
    if "authz" in groups:
        cells = [c for r in groups["authz"]["results"]
                 for c in (r.get("evidence") or {}).get("cells") or []]
        idor = sum((r.get("evidence") or {}).get("idor_findings") or 0
                   for r in groups["authz"]["results"])
        passed_cells = sum(1 for c in cells if c.get("passed"))
        lines.append(f"AuthZ: {passed_cells}/{len(cells)} cells as expected "
                     f"({idor} IDOR findings)")
    if "db" in groups:
        g = groups["db"]
        lines.append(f"DB: {g['passed']}/{g['total']} migration cycles verified")
    if "load" in groups:
        for r in groups["load"]["results"]:
            m = (r.get("evidence") or {}).get("load") or {}
            if m:
                lines.append(
                    f"Load: p95={m.get('p95_ms')}ms p99={m.get('p99_ms')}ms "
                    f"err={m.get('error_rate_pct')}% @ {m.get('users')} users/"
                    f"{m.get('duration_seconds')}s (sandbox)")
    if "dast" in groups or "zap" in groups:
        parts = []
        for kind in ("dast", "zap"):
            if kind in groups:
                g = groups[kind]
                parts.append(f"{kind} {g['passed']}/{g['total']}")
        lines.append("DAST: " + ", ".join(parts))
    if "iac" in groups:
        findings = sum(len((r.get("evidence") or {}).get("findings") or [])
                       for r in groups["iac"]["results"])
        waived = sum(len((r.get("evidence") or {}).get("waived") or [])
                     for r in groups["iac"]["results"])
        lines.append(f"IaC: {findings} findings ({waived} waived)")
    return {"groups": groups, "summary_lines": lines}


def validate_m5d_summary(raw: Any) -> dict[str, Any] | None:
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
    return build_m5d_summary(results) if results else None


def _all(summary: dict[str, Any]) -> list[dict[str, Any]]:
    return [r for g in (summary.get("groups") or {}).values()
            for r in g.get("results") or []]


def render_markdown_lines(summary: dict[str, Any]) -> list[str]:
    lines = ["## DB / AuthZ / Load / DAST / IaC", ""]
    lines += [f"- {line}" for line in summary.get("summary_lines") or []]
    lines.append("")
    for r in _all(summary):
        lines.append(f"### {r.get('kind')}: {r.get('name')} (`{r.get('id')}`) — {r.get('status')}")
        if r.get("first_error"):
            lines.append(f"- {r['first_error']}")
        for a in r.get("assertions") or []:
            lines.append(f"- {'PASS' if a.get('passed') else 'FAIL'} {a.get('name')}: {a.get('message')}")
        lines.append("")
    return lines


def render_html_section(summary: dict[str, Any]) -> str:
    items = "".join(f"<li>{html.escape(str(line))}</li>"
                    for line in summary.get("summary_lines") or [])
    rows = "".join(
        f"<li>{html.escape(str(r.get('kind')))}: {html.escape(str(r.get('name')))}"
        f" — {html.escape(str(r.get('status')))}</li>" for r in _all(summary))
    return (f"<section><h2>DB / AuthZ / Load / DAST / IaC</h2>"
            f"<ul>{items}</ul><ul>{rows}</ul></section>")
