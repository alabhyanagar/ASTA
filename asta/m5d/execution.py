"""M5d execution dispatch."""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from asta.m5d.models import finalize_result


def run_m5d_check(ctx: Any, check: Any, *, kind: str, spec: dict[str, Any],
                  source_root: Path | None = None,
                  clients: dict[str, Any] | None = None,
                  credential: str | None = None) -> dict[str, Any]:
    started = time.monotonic()
    try:
        if kind == "iac":
            from asta.m5d.iac import scan_iac_tree

            root = (source_root or Path("/workspace/source")).resolve()
            result = scan_iac_tree(root, paths=check.paths or None,
                                   rules=check.rules or None, waivers=check.waivers)
            findings = result["findings"]
            assertions = [{
                "name": "iac_findings_within_limit",
                "passed": len(findings) <= check.max_findings,
                "message": (f"{len(findings)} unwaived IaC finding(s) "
                            f"(limit {check.max_findings}); "
                            + "; ".join(f"{f['rule']} {f['file']}:{f['line']}"
                                        for f in findings[:5])),
            }]
            return finalize_result(
                check, kind=kind, assertions=assertions,
                duration=time.monotonic() - started,
                evidence={"findings": findings, "waived": result["waived"],
                          "files_scanned": result["files_scanned"],
                          "sarif": result["sarif"]})
        if kind == "authz":
            from asta.m5d.authz import run_authz_check
            return run_authz_check(ctx, check, credential=credential, clients=clients)
        if kind == "db":
            from asta.m5d.db import run_db_check
            return run_db_check(ctx, check, spec=spec, source_root=source_root,
                                clients=clients)
        if kind == "load":
            from asta.m5d.load import run_load_check
            return run_load_check(ctx, check, credential=credential, clients=clients)
        if kind in {"dast", "zap"}:
            from asta.m5d.dast import run_dast_check
            return run_dast_check(ctx, check, kind=kind, credential=credential,
                                  clients=clients)
    except Exception as exc:  # transport/env errors are Error, never Failed
        return finalize_result(check, kind=kind, assertions=[],
                               duration=time.monotonic() - started,
                               error=f"{type(exc).__name__}: {exc}")
    return finalize_result(check, kind=kind, assertions=[],
                           duration=time.monotonic() - started,
                           unsupported=f"unknown M5d kind {kind!r}")
