"""AuthZ persona-matrix execution (IDOR/BOLA) against app sidecar."""
from __future__ import annotations

import hashlib
import time
from typing import Any

from asta.m5d.models import finalize_result
from asta.worker.m5d_worker import resolve


def run_authz_check(ctx: Any, check: Any, *, credential: str | None = None,
                    clients: dict[str, Any] | None = None) -> dict[str, Any]:
    started = time.monotonic()
    assertions: list[dict[str, Any]] = []
    cells: list[dict[str, Any]] = []
    findings = 0
    for resource in check.resources:
        target = str(resource["target"])
        method = str(resource.get("method", "GET"))
        body = resource.get("body")
        import json as _json

        payload = _json.dumps(body).encode() if body is not None else None
        for persona in check.personas:
            expect = (resource.get("expect") or {}).get(persona.name)
            if expect is None:
                continue
            headers = dict(persona.headers)
            if persona.credential_reference and credential:
                headers.setdefault("Authorization", f"Bearer {credential}")
            if payload:
                headers.setdefault("Content-Type", "application/json")
            url = resolve(ctx.base_url, target)
            try:
                resp = ctx.request(url, method, headers, payload,
                                   timeout=min(30.0, check.timeout_seconds))
            except Exception as exc:
                return finalize_result(
                    check, kind="authz", assertions=assertions,
                    duration=time.monotonic() - started,
                    error=f"transport error for {persona.name} {method} {target}: "
                          f"{type(exc).__name__}: {exc}",
                    evidence={"cells": cells})
            status = int(resp.status_code)
            allowed = 200 <= status < 300
            passed = allowed if expect == "allow" else status in {401, 403, 404}
            # Deny expected but allowed = IDOR/BOLA finding (high).
            is_finding = expect == "deny" and allowed
            if is_finding:
                findings += 1
            body_bytes = resp.content or b""
            cell = {"persona": persona.name, "method": method, "target": target,
                    "expect": expect, "status": status, "passed": passed,
                    "finding": "IDOR/BOLA" if is_finding else None,
                    "body_sha256": hashlib.sha256(body_bytes).hexdigest()[:16],
                    "body_bytes": len(body_bytes)}
            cells.append(cell)
            assertions.append({
                "name": f"{persona.name}:{method} {target}",
                "passed": passed,
                "message": (f"{persona.name} {method} {target}: expected {expect}, "
                            f"got HTTP {status}"
                            + (" — IDOR/BOLA finding" if is_finding else "")),
            })
    return finalize_result(check, kind="authz", assertions=assertions,
                           duration=time.monotonic() - started,
                           evidence={"cells": cells, "idor_findings": findings,
                                     "cells_total": len(cells),
                                     "cells_passed": sum(1 for c in cells if c["passed"])})
