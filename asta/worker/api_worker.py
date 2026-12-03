"""Fixed API-check worker entrypoint; never executes user project code."""

from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any

import yaml

from asta.adapters.httpx_adapter import CheckedResponse, HttpxAdapter
from asta.adapters.schemathesis_adapter import SchemathesisAdapter
from asta.worker.egress import EgressPolicyValidator, NetworkPhase, TargetPolicy

MAX_INPUT_BYTES = 2 * 1024 * 1024
MAX_SPEC_BYTES = 2 * 1024 * 1024


def _reject_remote_refs(value: Any) -> None:
    if isinstance(value, dict):
        ref = value.get("$ref")
        if isinstance(ref, str) and not ref.startswith("#/"):
            raise ValueError("Remote and external OpenAPI references are not allowed")
        for child in value.values():
            _reject_remote_refs(child)
    elif isinstance(value, list):
        for child in value:
            _reject_remote_refs(child)


def _load_spec(spec_path: str, expected_hash: str) -> dict[str, Any]:
    source = Path("/workspace/source").resolve()
    candidate = (source / spec_path).resolve()
    if source not in candidate.parents or not candidate.is_file():
        raise ValueError("OpenAPI specification must be a file inside the read-only source mount")
    raw = candidate.read_bytes()
    if not raw or len(raw) > MAX_SPEC_BYTES:
        raise ValueError("OpenAPI specification is empty or exceeds 2 MiB")
    if hashlib.sha256(raw).hexdigest() != expected_hash:
        raise ValueError("OpenAPI specification hash differs from the approved plan")
    if candidate.suffix.lower() in {".yaml", ".yml"}:
        document = yaml.safe_load(raw)
    else:
        document = json.loads(raw)
    if not isinstance(document, dict):
        raise ValueError("OpenAPI document must contain a mapping/object")
    _reject_remote_refs(document)
    return document


def run_payload(payload: dict[str, Any], credential: str | None = None) -> dict[str, Any]:
    spec = payload.get("spec")
    if not isinstance(spec, dict):
        raise ValueError("Worker input is missing the bound execution specification")
    adapter_id = spec.get("adapter_id")
    target = spec.get("target_url")
    policy = spec.get("network_policy") or {}
    if not target or policy.get("enabled") is not True:
        raise ValueError(
            "API checks require an explicitly approved target and enabled scoped network policy"
        )
    allowed = policy.get("allowed_targets") or []
    if not allowed:
        raise ValueError("API check has no approved target allowlist")
    target_policy = TargetPolicy(
        phase=NetworkPhase.EXECUTION,
        network_enabled=True,
        allowed_targets=tuple(allowed),
        allow_private_targets=bool(policy.get("allow_private_targets", False)),
        allow_loopback_targets=bool(policy.get("allow_loopback_targets", False)),
        allow_metadata_endpoints=False,
        max_redirects=3,
    )
    egress = EgressPolicyValidator(target_policy)

    def request_fn(
        url: str, method: str, headers: dict[str, str], body: bytes | None, timeout: float
    ) -> CheckedResponse:
        response = egress.request_http_checked(
            url,
            method=method,
            headers=headers,
            body=body,
            timeout=min(timeout, float(spec.get("limits", {}).get("timeout_seconds", 60))),
            max_response_bytes=1_048_576,
        )
        return CheckedResponse(
            response.status_code, response.headers, response.body, response.elapsed_seconds
        )

    credential_settings = spec.get("credential_settings") or {}
    credential_header = credential_settings.get("header", "Authorization")
    credential_prefix = credential_settings.get("prefix", "Bearer ")
    timeout = min(10.0, float(spec.get("limits", {}).get("timeout_seconds", 60)))
    if adapter_id == "httpx_adapter":
        return HttpxAdapter().execute(
            target_url=target,
            assertions=spec.get("assertions") or [],
            request_fn=request_fn,
            timeout_seconds=timeout,
            credential=credential,
            credential_header=credential_header,
            credential_prefix=credential_prefix,
        )
    if adapter_id == "schemathesis_adapter":
        schema = _load_spec(spec.get("openapi_spec", ""), spec.get("openapi_sha256", ""))
        return SchemathesisAdapter().execute(
            target_url=target,
            schema=schema,
            request_fn=request_fn,
            timeout_seconds=timeout,
            max_operations=int(spec.get("max_operations", 20)),
            credential=credential,
            credential_header=credential_header,
            credential_prefix=credential_prefix,
        )
    raise ValueError(f"Unsupported API adapter '{adapter_id}'")


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args != ["--input", "/workspace/outputs/api_input.json"]:
        sys.stderr.write("asta-api-worker: unapproved argument vector\n")
        return 2
    input_path = Path(args[1])
    credential = os.environ.pop("ASTA_API_CREDENTIAL", None)
    try:
        raw = input_path.read_bytes()
        if len(raw) > MAX_INPUT_BYTES:
            raise ValueError("API worker input exceeds 2 MiB")
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError("API worker input must be a JSON object")
        output = run_payload(payload, credential=credential)
        sys.stdout.write(json.dumps(output, sort_keys=True, separators=(",", ":")) + "\n")
        return 0 if output.get("raw_outcome") in {"passed", "no_tests_collected"} else 1
    except Exception as exc:
        sys.stdout.write(
            json.dumps(
                {
                    "adapter_id": "api_worker",
                    "raw_outcome": "malformed_output",
                    "failure_reason": f"{type(exc).__name__}: {exc}",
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
