"""Protocol/async run-summary aggregation + validation (M5c step 6)."""

from __future__ import annotations

import copy
from typing import Any

_RESULT_STATUSES = {"passed", "failed", "error", "inconclusive", "unsupported"}


def _clean_results(raw: Any) -> list[dict[str, Any]] | None:
    if not isinstance(raw, list):
        return None
    out: list[dict[str, Any]] = []
    for entry in raw:
        if not isinstance(entry, dict):
            return None
        if entry.get("status") not in _RESULT_STATUSES:
            return None
        if not entry.get("id") or not entry.get("kind"):
            return None
        out.append(copy.deepcopy(entry))
    return out


def summarize_protocol_async(check_details: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Aggregate latest protocol/async results from check attempt records."""
    protocol_results: list[dict[str, Any]] = []
    async_results: list[dict[str, Any]] = []
    for detail in check_details or []:
        if not isinstance(detail, dict):
            continue
        latest_protocol: list[dict[str, Any]] = []
        latest_async: list[dict[str, Any]] = []
        for attempt in detail.get("attempts") or []:
            if not isinstance(attempt, dict):
                continue
            output = attempt.get("adapter_output")
            if not isinstance(output, dict):
                continue
            if isinstance(output.get("protocol_results"), list) and output["protocol_results"]:
                latest_protocol = output["protocol_results"]
            if isinstance(output.get("async_results"), list) and output["async_results"]:
                latest_async = output["async_results"]
        protocol_results.extend(latest_protocol)
        async_results.extend(latest_async)
    if not protocol_results and not async_results:
        return None
    return build_protocol_async_summary(protocol_results, async_results)


def build_protocol_async_summary(
    protocol_results: list[dict[str, Any]], async_results: list[dict[str, Any]]
) -> dict[str, Any]:
    protocols: dict[str, Any] = {}
    for result in protocol_results:
        group = protocols.setdefault(
            str(result["kind"]), {"passed": 0, "total": 0, "results": []})
        group["total"] += 1
        group["passed"] += 1 if result["status"] == "passed" else 0
        group["results"].append(result)
    async_group = {
        "passed": sum(1 for r in async_results if r["status"] == "passed"),
        "total": len(async_results),
        "max_wait_seconds": max(
            (float((r.get("polling") or {}).get("elapsed_seconds") or 0)
             for r in async_results),
            default=0.0,
        ),
        "results": async_results,
    }
    lines: list[str] = []
    if protocols:
        parts = []
        for name in sorted(protocols):
            group = protocols[name]
            suffix = ""
            fault = any(
                (r.get("evidence") or {}).get("status_code") and r.get("soap_fault")
                for r in group["results"]
            )
            if fault:
                suffix = " (fault asserted)"
            parts.append(f"{name} {group['passed']}/{group['total']}{suffix}")
        lines.append("Protocols: " + ", ".join(parts))
    if async_results:
        lines.append(
            f"Async: {async_group['passed']}/{async_group['total']} outcomes "
            f"verified (max wait {async_group['max_wait_seconds']:.1f}s)"
        )
    return {
        "protocols": protocols,
        "async": async_group,
        "summary_lines": lines,
    }


def validate_protocol_async_summary(raw: Any) -> dict[str, Any] | None:
    """Recompute counts from stored results; malformed stays unreported."""
    if not isinstance(raw, dict):
        return None
    protocols_raw = raw.get("protocols") or {}
    async_raw = raw.get("async") or {}
    if not isinstance(protocols_raw, dict) or not isinstance(async_raw, dict):
        return None
    protocol_results: list[dict[str, Any]] = []
    for group in protocols_raw.values():
        if not isinstance(group, dict):
            return None
        cleaned = _clean_results(group.get("results"))
        if cleaned is None:
            return None
        protocol_results.extend(cleaned)
    async_results = _clean_results(async_raw.get("results") or [])
    if async_results is None:
        return None
    if not protocol_results and not async_results:
        return None
    return build_protocol_async_summary(protocol_results, async_results)


def _all_results(summary: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for group in (summary.get("protocols") or {}).values():
        out.extend(group.get("results") or [])
    out.extend((summary.get("async") or {}).get("results") or [])
    return out


def render_markdown_lines(summary: dict[str, Any]) -> list[str]:
    lines = ["## Protocol & Async", ""]
    for line in summary.get("summary_lines") or []:
        lines.append(f"- {line}")
    lines.append("")
    for result in _all_results(summary):
        lines.append(
            f"### {result.get('kind')}: {result.get('name')} "
            f"(`{result.get('id')}`) — {result.get('status')}"
        )
        if result.get("expected_source") == "inferred" and not result.get(
            "expected_confirmed"
        ):
            lines.append("- Expected result: inferred, not user-confirmed")
        for assertion in result.get("assertions") or []:
            mark = "PASS" if assertion.get("passed") else "FAIL"
            lines.append(
                f"- [{mark}] {assertion.get('name')}: "
                f"expected {assertion.get('expected')!r}, "
                f"actual {assertion.get('actual')!r}"
                + (f" — {assertion['message']}" if assertion.get("message") else "")
            )
        if result.get("schema_diff"):
            lines.append(
                "- GraphQL schema breaking changes: "
                + "; ".join(result["schema_diff"])
            )
        if result.get("soap_fault"):
            lines.append(f"- SOAP Fault: {result['soap_fault']}")
        polling = result.get("polling")
        if isinstance(polling, dict):
            lines.append(
                f"- Polling: {polling.get('attempts')} attempts, "
                f"{polling.get('elapsed_seconds')}s elapsed / "
                f"{polling.get('timeout_seconds')}s timeout; "
                f"last observed: {polling.get('last_observed')!r}"
                + (f"; last error: {polling['last_error']}"
                   if polling.get("last_error") else "")
            )
        if result.get("first_error"):
            lines.append(f"- First error: {result['first_error']}")
        if result.get("unsupported_reason"):
            lines.append(f"- Unsupported: {result['unsupported_reason']}")
        evidence = result.get("evidence") or {}
        if evidence.get("response_excerpt"):
            lines.append(f"- Response excerpt: `{str(evidence['response_excerpt'])[:512]}`")
        lines.append("")
    return lines


def render_html_section(summary: dict[str, Any]) -> str:
    import html as _html

    esc = lambda v: _html.escape(str(v if v is not None else ""))  # noqa: E731
    parts = [
        '<section class="protocol-async-panel" aria-label="Protocol and async">',
        "<h2>Protocol &amp; Async</h2>",
    ]
    for line in summary.get("summary_lines") or []:
        parts.append(f"<p>{esc(line)}</p>")
    for result in _all_results(summary):
        parts.append(
            f"<h3>{esc(result.get('kind'))}: {esc(result.get('name'))} "
            f"(<code>{esc(result.get('id'))}</code>) — {esc(result.get('status'))}</h3>"
        )
        if result.get("expected_source") == "inferred" and not result.get(
            "expected_confirmed"
        ):
            parts.append("<p>Expected result: inferred, not user-confirmed</p>")
        rows = "".join(
            "<tr>"
            f"<td>{'PASS' if a.get('passed') else 'FAIL'}</td>"
            f"<td>{esc(a.get('name'))}</td>"
            f"<td>{esc(a.get('expected'))}</td>"
            f"<td>{esc(a.get('actual'))}</td>"
            f"<td>{esc(a.get('message'))}</td>"
            "</tr>"
            for a in result.get("assertions") or []
        )
        if rows:
            parts.append(
                "<table><thead><tr><th>Result</th><th>Assertion</th>"
                "<th>Expected</th><th>Actual</th><th>Message</th></tr></thead>"
                f"<tbody>{rows}</tbody></table>"
            )
        if result.get("schema_diff"):
            parts.append(
                "<p>GraphQL schema breaking changes: "
                + esc("; ".join(result["schema_diff"])) + "</p>"
            )
        if result.get("soap_fault"):
            parts.append(f"<p>SOAP Fault: {esc(result['soap_fault'])}</p>")
        polling = result.get("polling")
        if isinstance(polling, dict):
            parts.append(
                f"<p>Polling: {esc(polling.get('attempts'))} attempts, "
                f"{esc(polling.get('elapsed_seconds'))}s / "
                f"{esc(polling.get('timeout_seconds'))}s; last observed: "
                f"{esc(polling.get('last_observed'))}</p>"
            )
        if result.get("first_error"):
            parts.append(f"<p>First error: {esc(result['first_error'])}</p>")
        if result.get("unsupported_reason"):
            parts.append(f"<p>Unsupported: {esc(result['unsupported_reason'])}</p>")
    parts.append("</section>")
    return "".join(parts)
