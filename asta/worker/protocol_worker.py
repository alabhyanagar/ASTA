"""Fixed protocol/async worker entrypoint; never executes user code (M5c).

Runs inside the Docker sandbox with the source mounted read-only. Targets
go through the same egress allowlist as HTTPX/Schemathesis; Redis/Kafka
clients talk only to ASTA sidecars on the internal network. Verdicts come
only from protocol responses and asserted outcomes — never from AI.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

from asta.adapters.httpx_adapter import CheckedResponse
from asta.protocols.models import (
    AsyncCheckSpec,
    ProtocolCheckSpec,
    aggregate_results,
    finalize_check_result,
)
from asta.worker.egress import EgressPolicyValidator, NetworkPhase, TargetPolicy

MAX_INPUT_BYTES = 2 * 1024 * 1024
MAX_SOURCE_FILE_BYTES = 2 * 1024 * 1024
SOURCE_ROOT = Path("/workspace/source")


def load_bound_source_file(
    rel: str, bound_files: dict[str, str], *, source_root: Path | None = None
) -> bytes:
    """Read a hash-bound schema/WSDL/proto file from the read-only mount."""
    root = (source_root or SOURCE_ROOT).resolve()
    candidate = (root / Path(*str(rel).split("/"))).resolve()
    if root not in candidate.parents or not candidate.is_file():
        raise ValueError(f"bound file must be inside the read-only source mount: {rel!r}")
    raw = candidate.read_bytes()
    if not raw or len(raw) > MAX_SOURCE_FILE_BYTES:
        raise ValueError(f"bound file {rel!r} is empty or exceeds 2 MiB")
    expected = (bound_files or {}).get(rel)
    if not expected or hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError(f"bound file {rel!r} hash differs from the approved plan")
    return raw


def verify_spec_files(
    spec_files: list[dict[str, Any]], *, source_root: Path | None = None
) -> None:
    root = (source_root or SOURCE_ROOT).resolve()
    for entry in spec_files or []:
        rel = str(entry.get("file") or "")
        candidate = (root / Path(*rel.split("/"))).resolve()
        if root not in candidate.parents or not candidate.is_file():
            raise ValueError(f"spec file missing from source mount: {rel!r}")
        raw = candidate.read_bytes()
        if len(raw) > MAX_SOURCE_FILE_BYTES:
            raise ValueError(f"spec file {rel!r} exceeds 2 MiB")
        if hashlib.sha256(raw).hexdigest() != entry.get("sha256"):
            raise ValueError(
                f"spec file {rel!r} changed after approval; regenerate the plan"
            )


def resolve_target_url(base_url: str, target: str) -> str:
    if target.startswith(("http://", "https://", "ws://", "wss://", "grpc://", "grpcs://")):
        return target
    return urljoin(base_url.rstrip("/") + "/", target.lstrip("/"))


def scrub_secrets(value: Any, secrets_values: list[str]) -> Any:
    needles = [s for s in secrets_values if s]
    if not needles:
        return value
    if isinstance(value, str):
        out = value
        for needle in needles:
            out = out.replace(needle, "REDACTED")
        return out
    if isinstance(value, dict):
        return {scrub_secrets(k, needles): scrub_secrets(v, needles) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub_secrets(v, needles) for v in value]
    return value


class WorkerContext:
    """Egress-checked transport + credential header for one check group."""

    def __init__(
        self,
        spec: dict[str, Any],
        credential: str | None,
        *,
        request_fn: Any = None,
        source_root: Path | None = None,
        env: dict[str, str] | None = None,
    ) -> None:
        self.spec = spec
        self.credential = credential
        self.source_root = source_root
        self.env = dict(os.environ if env is None else env)
        self.base_url = str(spec.get("target_url") or "")
        policy = spec.get("network_policy") or {}
        if not self.base_url or policy.get("enabled") is not True:
            raise ValueError(
                "protocol/async checks require an approved target and "
                "enabled scoped network policy"
            )
        allowed = policy.get("allowed_targets") or []
        if not allowed:
            raise ValueError("protocol/async check has no approved target allowlist")
        self.allowed_targets = list(allowed)
        self.allow_private = bool(policy.get("allow_private_targets", False))
        self.allow_loopback = bool(policy.get("allow_loopback_targets", False))
        self.egress = EgressPolicyValidator(
            TargetPolicy(
                phase=NetworkPhase.EXECUTION,
                network_enabled=True,
                allowed_targets=tuple(allowed),
                allow_private_targets=self.allow_private,
                allow_loopback_targets=self.allow_loopback,
                allow_metadata_endpoints=False,
                translate_loopback_to_host_gateway=bool(
                    self.allow_loopback and self.env.get("ASTA_HOST_GATEWAY")
                ),
                max_redirects=3,
            )
        )
        self._request_fn = request_fn
        settings = spec.get("credential_settings") or {}
        self.credential_header = settings.get("header", "Authorization")
        self.credential_prefix = settings.get("prefix", "Bearer ")

    def auth_headers(self, *, include: bool = True) -> dict[str, str]:
        if include and self.credential:
            return {self.credential_header: f"{self.credential_prefix}{self.credential}"}
        return {}

    def request(
        self,
        url: str,
        method: str = "GET",
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
        timeout: float = 10.0,
    ) -> CheckedResponse:
        if self._request_fn is not None:
            return self._request_fn(url, method, headers or {}, body, timeout)
        response = self.egress.request_http_checked(
            url,
            method=method,
            headers=headers or {},
            body=body,
            timeout=timeout,
            max_response_bytes=1_048_576,
        )
        return CheckedResponse(
            response.status_code, response.headers, response.body,
            response.elapsed_seconds,
        )

    def check_target_allowed(self, url: str) -> None:
        """Same-origin/allowlist gate for ws/grpc targets (egress parity)."""
        from asta.protocols.models import target_origin

        origin = target_origin(url)
        allowed = {t.rstrip("/").lower() for t in self.allowed_targets}
        if origin is None or origin.lower() not in allowed:
            raise ValueError(
                f"target {url!r} origin {origin!r} is not in the approved "
                f"allowlist {sorted(allowed)}"
            )
        host = urlsplit(url).hostname or ""
        if host in {"localhost", "127.0.0.1", "::1"} and not self.allow_loopback:
            raise ValueError(f"loopback target {host!r} is not approved")
        # Private/sidecar hosts only when the plan approved private targets
        # (app-sidecar mode); the Docker network is internal in that mode.
        if host in {"sidecar", "redis", "kafka"} and not self.allow_private:
            raise ValueError(f"internal target {host!r} requires sidecar mode")


def run_payload(
    payload: dict[str, Any],
    credential: str | None = None,
    *,
    request_fn: Any = None,
    source_root: Path | None = None,
    env: dict[str, str] | None = None,
    clients: dict[str, Any] | None = None,
) -> dict[str, Any]:
    spec = payload.get("spec")
    if not isinstance(spec, dict):
        raise ValueError("Worker input is missing the bound execution specification")
    adapter_id = spec.get("adapter_id")
    if adapter_id not in {"protocol_adapter", "async_adapter"}:
        raise ValueError(f"Unsupported protocol/async adapter '{adapter_id}'")
    started = time.monotonic()
    verify_spec_files(spec.get("spec_files") or [], source_root=source_root)
    ctx = WorkerContext(
        spec, credential, request_fn=request_fn, source_root=source_root, env=env
    )
    results: list[dict[str, Any]] = []
    if adapter_id == "protocol_adapter":
        from asta.protocols.execution import run_protocol_check

        for raw in spec.get("protocol_checks") or []:
            check = ProtocolCheckSpec.model_validate(raw)
            results.append(run_protocol_check(ctx, check, clients=clients))
    else:
        from asta.protocols.async_execution import run_async_check

        for raw in spec.get("async_checks") or []:
            check = AsyncCheckSpec.model_validate(raw)
            results.append(run_async_check(ctx, check, clients=clients))
    aggregate = aggregate_results(results)
    exit_code = 0 if aggregate["raw_outcome"] == "passed" else 1
    if aggregate["raw_outcome"] in {"error", "malformed_output"}:
        exit_code = 2 if aggregate["raw_outcome"] == "error" else 1
    output: dict[str, Any] = {
        "adapter_id": adapter_id,
        "adapter_version": "1.0.0",
        "tool_name": spec.get("tool_name") or "asta-protocol-worker",
        "tool_version": "1.0.0",
        "exit_code": exit_code,
        "duration_seconds": round(time.monotonic() - started, 3),
        "junit_valid": aggregate["tests_executed"] > 0,
        "cases": [
            {
                "name": f"{r['kind']}:{r['id']}",
                "status": r["status"],
                "duration_seconds": r["duration_seconds"],
                "message": r.get("first_error") or "",
            }
            for r in results
        ],
        "artifact_refs": {},
        "protocol_results": results if adapter_id == "protocol_adapter" else [],
        "async_results": results if adapter_id == "async_adapter" else [],
        **aggregate,
    }
    return scrub_secrets(output, [credential] if credential else [])


def unsupported_result(spec: Any, kind: str, reason: str) -> dict[str, Any]:
    return finalize_check_result(
        spec, kind=kind, assertions=[], duration_seconds=0.0,
        unsupported_reason=reason,
    )


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args != ["--input", "/workspace/outputs/api_input.json"]:
        sys.stderr.write("asta-protocol-worker: unapproved argument vector\n")
        return 2
    credential = os.environ.pop("ASTA_API_CREDENTIAL", None)
    try:
        raw = Path(args[1]).read_bytes()
        if len(raw) > MAX_INPUT_BYTES:
            raise ValueError("protocol worker input exceeds 2 MiB")
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError("protocol worker input must be a JSON object")
        output = run_payload(payload, credential=credential)
        sys.stdout.write(json.dumps(output, sort_keys=True, separators=(",", ":")) + "\n")
        return int(output.get("exit_code", 1))
    except Exception as exc:
        message = scrub_secrets(
            f"{type(exc).__name__}: {exc}", [credential] if credential else []
        )
        sys.stdout.write(
            json.dumps(
                {
                    "adapter_id": "protocol_adapter",
                    "raw_outcome": "malformed_output",
                    "failure_reason": message,
                },
                sort_keys=True,
            )
            + "\n"
        )
        return 2
    finally:
        credential = None


if __name__ == "__main__":
    raise SystemExit(main())
