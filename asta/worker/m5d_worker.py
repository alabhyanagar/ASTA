"""Fixed M5d worker entrypoint; never executes user code directly.

DB migration commands are user-declared argv run only inside the sandbox
against the disposable postgres sidecar (approved in plan hash).
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

from asta.m5d.models import aggregate, parse_check
from asta.worker.protocol_worker import WorkerContext, scrub_secrets, verify_spec_files

MAX_INPUT_BYTES = 2 * 1024 * 1024


def resolve(base: str, target: str) -> str:
    if target.startswith(("http://", "https://")):
        return target
    return urljoin(base.rstrip("/") + "/", target.lstrip("/"))


def run_payload(payload: dict[str, Any], credential: str | None = None, *,
                request_fn: Any = None, source_root: Path | None = None,
                env: dict[str, str] | None = None,
                clients: dict[str, Any] | None = None) -> dict[str, Any]:
    spec = payload.get("spec")
    if not isinstance(spec, dict) or spec.get("adapter_id") != "m5d_adapter":
        raise ValueError("Worker input is missing the bound M5d specification")
    started = time.monotonic()
    verify_spec_files(spec.get("spec_files") or [], source_root=source_root)
    kind = str(spec.get("m5d_kind") or "")
    ctx = None
    if kind != "iac":
        ctx = WorkerContext(spec, credential, request_fn=request_fn,
                            source_root=source_root, env=env)
    from asta.m5d.execution import run_m5d_check

    results = []
    for raw in spec.get("checks") or []:
        check = parse_check(kind, raw)
        results.append(run_m5d_check(ctx, check, kind=kind, spec=spec,
                                     source_root=source_root, clients=clients,
                                     credential=credential))
    agg = aggregate(results)
    sarif = None
    for r in results:
        if (r.get("evidence") or {}).get("sarif"):
            sarif = r["evidence"]["sarif"]
    output: dict[str, Any] = {
        "adapter_id": "m5d_adapter", "adapter_version": "1.0.0",
        "tool_name": "asta-m5d-worker", "tool_version": "1.0.0",
        "exit_code": 0 if agg["raw_outcome"] == "passed" else (2 if agg["raw_outcome"] == "error" else 1),
        "duration_seconds": round(time.monotonic() - started, 3),
        "junit_valid": agg["tests_executed"] > 0,
        "cases": [{"name": f"{r['kind']}:{r['id']}", "status": r["status"],
                   "duration_seconds": r["duration_seconds"],
                   "message": r.get("first_error") or ""} for r in results],
        "artifact_refs": {}, "m5d_results": results, **agg,
    }
    if sarif:
        output["sarif"] = sarif
    return scrub_secrets(output, [credential] if credential else [])


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args != ["--input", "/workspace/outputs/api_input.json"]:
        sys.stderr.write("asta-m5d-worker: unapproved argument vector\n")
        return 2
    credential = os.environ.pop("ASTA_API_CREDENTIAL", None)
    try:
        raw = Path(args[1]).read_bytes()
        if len(raw) > MAX_INPUT_BYTES:
            raise ValueError("m5d worker input exceeds 2 MiB")
        output = run_payload(json.loads(raw), credential=credential)
        sys.stdout.write(json.dumps(output, sort_keys=True, separators=(",", ":")) + "\n")
        return int(output.get("exit_code", 1))
    except Exception as exc:
        message = scrub_secrets(f"{type(exc).__name__}: {exc}",
                                [credential] if credential else [])
        sys.stdout.write(json.dumps(
            {"adapter_id": "m5d_adapter", "raw_outcome": "malformed_output",
             "failure_reason": message}, sort_keys=True) + "\n")
        return 2
    finally:
        credential = None


if __name__ == "__main__":
    raise SystemExit(main())
