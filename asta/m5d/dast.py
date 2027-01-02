"""DAST passive checks + gated ZAP active (sandbox sidecar only)."""
from __future__ import annotations

import time
from typing import Any

from asta.m5d.models import ZAP_IMAGE, finalize_result
from asta.worker.m5d_worker import resolve

_SAFE_PROBES = ["/.git/HEAD", "/.env", "/admin/", "/server-status"]
_LEAK_MARKERS = ("traceback (most recent call last)", "stack trace",
                 "sql syntax", "exception in thread")


def run_dast_check(ctx: Any, check: Any, *, kind: str,
                   credential: str | None = None,
                   clients: dict[str, Any] | None = None) -> dict[str, Any]:
    started = time.monotonic()
    if kind == "zap":
        return _run_zap(ctx, check, clients=clients, started=started)
    assertions: list[dict[str, Any]] = []
    findings: list[dict[str, Any]] = []

    def add(name: str, passed: bool, message: str) -> None:
        assertions.append({"name": name, "passed": passed, "message": message})
        if not passed:
            findings.append({"rule": name, "detail": message})

    headers = {"Authorization": f"Bearer {credential}"} if credential else {}
    for path in check.paths:
        url = resolve(ctx.base_url, path)
        try:
            resp = ctx.request(url, "GET", dict(headers), None, timeout=15.0)
        except Exception as exc:
            return finalize_result(
                check, kind=kind, assertions=assertions,
                duration=time.monotonic() - started,
                error=f"transport error GET {path}: {type(exc).__name__}: {exc}",
                evidence={"findings": findings})
        hdrs = {str(k).lower(): str(v) for k, v in (resp.headers or {}).items()}
        add(f"{path}:x-content-type-options",
            hdrs.get("x-content-type-options", "").lower() == "nosniff",
            f"{path} X-Content-Type-Options={hdrs.get('x-content-type-options')!r} (want nosniff)")
        add(f"{path}:frame-protection",
            bool(hdrs.get("x-frame-options") or "frame-ancestors" in hdrs.get("content-security-policy", "")),
            f"{path} missing X-Frame-Options / CSP frame-ancestors")
        add(f"{path}:csp", bool(hdrs.get("content-security-policy")),
            f"{path} missing Content-Security-Policy")
        cookie = hdrs.get("set-cookie", "")
        if cookie:
            add(f"{path}:cookie-flags",
                "httponly" in cookie.lower() and "samesite" in cookie.lower(),
                f"{path} Set-Cookie missing HttpOnly/SameSite")
        cors = hdrs.get("access-control-allow-origin", "")
        add(f"{path}:cors", cors != "*",
            f"{path} CORS Access-Control-Allow-Origin={cors!r}")
        body = (resp.content or b"").decode("utf-8", "ignore").lower()
        leaked = [m for m in _LEAK_MARKERS if m in body]
        add(f"{path}:error-leakage", not leaked,
            f"{path} error leakage markers: {leaked}")
        add(f"{path}:server-header", "server" not in hdrs or "/" not in hdrs.get("server", ""),
            f"{path} Server header reveals version: {hdrs.get('server')!r}")
    for probe in _SAFE_PROBES:
        url = resolve(ctx.base_url, probe)
        try:
            resp = ctx.request(url, "GET", {}, None, timeout=10.0)
        except Exception:
            continue
        add(f"probe:{probe}", int(resp.status_code) in {401, 403, 404},
            f"{probe} returned HTTP {resp.status_code} (want 401/403/404)")
    return finalize_result(check, kind=kind, assertions=assertions,
                           duration=time.monotonic() - started,
                           evidence={"findings": findings,
                                     "findings_total": len(findings)})


def _run_zap(ctx: Any, check: Any, *, clients: dict[str, Any] | None,
             started: float) -> dict[str, Any]:
    """ZAP active scan: gated, pinned image, pre-pull required.

    The worker cannot pull images or talk to Docker; the runner-side ZAP
    sidecar is optional/deferrable. Without an injected ZAP client this
    is Unsupported with reason — never a fake pass. Not live-verified.
    """
    zap = (clients or {}).get("zap")
    if zap is None:
        return finalize_result(
            check, kind="zap", assertions=[], duration=time.monotonic() - started,
            unsupported=(f"OWASP ZAP active scan not run: pre-pull {ZAP_IMAGE} and "
                         "enable ZAP sidecar (deferrable step, not live-verified; "
                         "passive DAST results are separate)"))
    alerts = zap.scan(resolve(ctx.base_url, check.target))
    assertions = [{
        "name": "zap_alerts_within_limit",
        "passed": len(alerts) <= check.max_alerts,
        "message": f"ZAP alerts={len(alerts)} limit={check.max_alerts}",
    }]
    return finalize_result(check, kind="zap", assertions=assertions,
                           duration=time.monotonic() - started,
                           evidence={"alerts": alerts, "image": ZAP_IMAGE})
