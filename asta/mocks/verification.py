"""Deterministic mock journal verification (M5b step 6).

Unstubbed calls and unmet expected calls are findings that fail the
run verdict (via the evaluator); they are never silently passed.
"""

from __future__ import annotations

from typing import Any

from asta.mocks.models import ExpectedCall, path_matches


def normalize_wiremock_journal(payload: Any, service: str) -> list[dict]:
    """Normalize WireMock /__admin/requests into ASTA journal entries."""
    entries: list[dict] = []
    requests = []
    if isinstance(payload, dict):
        requests = payload.get("requests") or []
    for idx, item in enumerate(requests, start=1):
        if not isinstance(item, dict):
            continue
        request = item.get("request") or {}
        response = item.get("response") or {}
        was_matched = bool(item.get("wasMatched"))
        entries.append({
            "seq": idx,
            "service": service,
            "method": str(request.get("method") or "").upper(),
            "path": str(request.get("url") or "/").split("?")[0],
            "query": {},
            "stub_id": None,
            "stub_name": None,
            "status": int(response.get("status") or 0),
            "matched": was_matched,
            "unstubbed": not was_matched,
        })
    return entries


def verify_journal(
    *,
    requires_mocks: list[str],
    expected_calls: list[ExpectedCall],
    journals: dict[str, list[dict]],
    runtime: str = "builtin",
    fetch_errors: dict[str, str] | None = None,
) -> dict[str, Any]:
    fetch_errors = fetch_errors or {}
    entries: list[dict] = []
    for service in requires_mocks:
        entries.extend(journals.get(service) or [])
    entries.sort(key=lambda e: (str(e.get("service")), int(e.get("seq") or 0)))
    unstubbed = [e for e in entries if e.get("unstubbed") or not e.get("matched")]
    findings: list[str] = []
    for entry in unstubbed:
        findings.append(
            f"Unstubbed mock call: {entry.get('method')} {entry.get('path')} "
            f"on service '{entry.get('service')}' returned "
            f"{entry.get('status')} (no approved stub matched)"
        )
    expected_results: list[dict] = []
    for expected in expected_calls:
        count = sum(
            1 for e in entries
            if e.get("service") == expected.service
            and e.get("method") == expected.method
            and path_matches(expected.path_pattern, str(e.get("path") or ""))
            and e.get("matched")
        )
        ok = count >= expected.min_count and (
            expected.max_count is None or count <= expected.max_count
        )
        expected_results.append({
            **expected.model_dump(), "observed_count": count, "ok": ok,
        })
        if not ok:
            findings.append(
                f"Expected mock call not satisfied: {expected.method} "
                f"{expected.path_pattern} on '{expected.service}' "
                f"min={expected.min_count}"
                + (f" max={expected.max_count}" if expected.max_count else "")
                + f" observed={count}"
            )
    for service, error in sorted(fetch_errors.items()):
        findings.append(
            f"Mock journal could not be fetched for '{service}': {error}"
        )
    return {
        "schema_version": "1.0",
        "runtime": runtime,
        "runtime_label": (
            "WireMock (opt-in, pre-pull required, not verified live by ASTA)"
            if runtime == "wiremock"
            else "built-in ASTA stub server (sandbox-only)"
        ),
        "requires_mocks": list(requires_mocks),
        "egress_disabled": True,
        "journal": entries,
        "unstubbed": unstubbed,
        "expected_calls": expected_results,
        "findings": findings,
        "verified": not findings,
    }
