"""Fixed M6a mobile worker entrypoint; never executes user code directly.

Android: Maestro flows against a headless emulator in the dedicated
runner image. iOS: host-gate unsupported verdict. Spec/app hashes are
verified against the approved plan before anything runs.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from asta.mobile.execution import run_mobile_check
from asta.mobile.models import aggregate, parse_mobile_check
from asta.worker.protocol_worker import scrub_secrets, verify_spec_files

MAX_INPUT_BYTES = 2 * 1024 * 1024


def run_payload(payload: dict[str, Any], credential: str | None = None, *,
                source_root: Path | None = None,
                output_root: Path | None = None,
                runner: Any = None, popen: Any = None,
                tool_probe: Any = None,
                host_platform: str | None = None) -> dict[str, Any]:
    spec = payload.get("spec")
    if not isinstance(spec, dict) or spec.get("adapter_id") not in {
            "mobile_adapter", "mobile_ios_adapter"}:
        raise ValueError("Worker input is missing the bound mobile specification")
    started = time.monotonic()
    verify_spec_files(spec.get("spec_files") or [], source_root=source_root)
    platform = str(spec.get("mobile_platform") or "")
    results = []
    for raw in spec.get("checks") or []:
        check = parse_mobile_check(raw)
        if check.platform != platform:
            raise ValueError(
                f"mobile check {check.id!r} platform {check.platform!r} "
                f"does not match bound platform {platform!r}")
        results.append(run_mobile_check(
            check, spec=spec, source_root=source_root,
            output_root=output_root, credential=credential,
            runner=runner, popen=popen, tool_probe=tool_probe,
            host_platform=host_platform))
    agg = aggregate(results)
    output: dict[str, Any] = {
        "adapter_id": spec["adapter_id"], "adapter_version": "1.0.0",
        "tool_name": spec.get("tool_name") or "asta-mobile-worker",
        "tool_version": "1.0.0",
        "exit_code": 0 if agg["raw_outcome"] == "passed" else (
            2 if agg["raw_outcome"] == "error" else 1),
        "duration_seconds": round(time.monotonic() - started, 3),
        "junit_valid": agg["tests_executed"] > 0,
        "cases": [{"name": f"{r['platform']}:{r['id']}", "status": r["status"],
                   "duration_seconds": r["duration_seconds"],
                   "message": r.get("first_error") or ""} for r in results],
        "artifact_refs": {}, "mobile_results": results, **agg,
    }
    return scrub_secrets(output, [credential] if credential else [])


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args != ["--input", "/workspace/outputs/api_input.json"]:
        sys.stderr.write("asta-mobile-worker: unapproved argument vector\n")
        return 2
    credential = os.environ.pop("ASTA_API_CREDENTIAL", None)
    adapter_id = "mobile_adapter"
    try:
        raw = Path(args[1]).read_bytes()
        if len(raw) > MAX_INPUT_BYTES:
            raise ValueError("mobile worker input exceeds 2 MiB")
        payload = json.loads(raw)
        adapter_id = str((payload.get("spec") or {}).get("adapter_id")
                         or adapter_id)
        output = run_payload(payload, credential=credential)
        sys.stdout.write(json.dumps(output, sort_keys=True, separators=(",", ":")) + "\n")
        return int(output.get("exit_code", 1))
    except Exception as exc:
        message = scrub_secrets(f"{type(exc).__name__}: {exc}",
                                [credential] if credential else [])
        sys.stdout.write(json.dumps(
            {"adapter_id": adapter_id, "raw_outcome": "malformed_output",
             "failure_reason": message}, sort_keys=True) + "\n")
        return 2
    finally:
        credential = None


if __name__ == "__main__":
    raise SystemExit(main())
