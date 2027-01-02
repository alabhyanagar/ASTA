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


def _load_spec(
    spec_path: str, expected_hash: str, *, cached_file: str | None = None
) -> dict[str, Any]:
    if cached_file:
        outputs_dir = Path("/workspace/outputs").resolve()
        candidate = (outputs_dir / "openapi_cached.json").resolve()
        if candidate.parent != outputs_dir or not candidate.is_file():
            raise ValueError("Cached OpenAPI specification is missing from worker outputs")
        raw = candidate.read_bytes()
        if not raw or len(raw) > MAX_SPEC_BYTES:
            raise ValueError("OpenAPI specification is empty or exceeds 2 MiB")
        if hashlib.sha256(raw).hexdigest() != expected_hash:
            raise ValueError("OpenAPI specification hash differs from the approved plan")
        document = json.loads(raw.decode("utf-8-sig"))
        if not isinstance(document, dict):
            raise ValueError("OpenAPI document must contain a mapping/object")
        _reject_remote_refs(document)
        return document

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
        document = yaml.safe_load(raw.decode("utf-8-sig"))
    else:
        document = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(document, dict):
        raise ValueError("OpenAPI document must contain a mapping/object")
    _reject_remote_refs(document)
    return document


def _origin_of(url: str) -> str:
    from urllib.parse import urlsplit

    parsed = urlsplit(url)
    host = f"[{parsed.hostname}]" if parsed.hostname and ":" in parsed.hostname else (parsed.hostname or "")
    port = parsed.port
    default_port = 443 if parsed.scheme == "https" else 80
    suffix = f":{port}" if port and port != default_port else ""
    return f"{parsed.scheme}://{host}{suffix}"


def _parse_cookie_header(header_value: str) -> dict[str, str]:
    cookies: dict[str, str] = {}
    for part in header_value.split(";"):
        part = part.strip()
        if "=" in part:
            name, value = part.split("=", 1)
            cookies[name.strip()] = value.strip()
    return cookies


def _exchange_token(
    request_fn: Any,
    *,
    origin: str,
    login_path: str,
    credential: str,
    token_field: str,
    timeout: float,
) -> str:
    """POST the login credential to the same-origin login path; return the token.

    The login secret travels inside the egress-validated request body and is
    never echoed into result output or error messages (ASTA-214).
    """
    if not login_path.startswith("/") or login_path.startswith("//"):
        raise ValueError("auth login_path must be a same-origin relative path")
    url = origin.rstrip("/") + login_path
    body = json.dumps({"credential": credential}).encode("utf-8")
    response = request_fn(url, "POST", {"Content-Type": "application/json"}, body, timeout)
    if not (200 <= int(response.status_code) < 300):
        raise ValueError(
            f"auth token exchange failed with HTTP {response.status_code}"
        )
    token: str | None = None
    body_bytes = getattr(response, "content", None)
    if body_bytes is None:
        body_bytes = getattr(response, "body", b"")
    try:
        data = json.loads(body_bytes.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        data = {}
    if isinstance(data, dict):
        candidate = data.get(token_field)
        if isinstance(candidate, str) and candidate:
            token = candidate
    if token is None:
        headers = response.headers or {}
        set_cookie = ""
        for key, value in headers.items():
            if str(key).lower() == "set-cookie":
                set_cookie = str(value)
                break
        token = _parse_cookie_header(set_cookie).get(token_field)
    if not token:
        raise ValueError("auth token exchange response did not contain the bound token field")
    return token


def _scrub_secrets(value: Any, secrets_values: list[str]) -> Any:
    """Replace dynamic session secrets anywhere in worker output.

    Covers dict keys as well as values, tuples, and byte strings — target
    responses are attacker-controlled in every container shape.
    """
    needles = [s for s in secrets_values if s]
    if not needles:
        return value
    if isinstance(value, str):
        scrubbed = value
        for needle in needles:
            scrubbed = scrubbed.replace(needle, "REDACTED")
        return scrubbed
    if isinstance(value, bytes):
        scrubbed_b = value
        for needle in needles:
            scrubbed_b = scrubbed_b.replace(needle.encode("utf-8", errors="ignore"), b"REDACTED")
        return scrubbed_b
    if isinstance(value, dict):
        return {
            _scrub_secrets(k, needles): _scrub_secrets(v, needles) for k, v in value.items()
        }
    if isinstance(value, list):
        return [_scrub_secrets(item, needles) for item in value]
    if isinstance(value, tuple):
        return tuple(_scrub_secrets(item, needles) for item in value)
    return value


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
        translate_loopback_to_host_gateway=bool(
            policy.get("allow_loopback_targets", False) and os.environ.get("ASTA_HOST_GATEWAY")
        ),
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

    # Authenticated session bootstrap (ASTA-214): token_exchange swaps the
    # static login credential for a short-lived session token inside the
    # scoped-egress boundary; header_token keeps the static credential.
    effective_credential = credential
    session_secrets: list[str] = []
    auth_session = spec.get("auth_session") if isinstance(spec.get("auth_session"), dict) else {}
    if auth_session.get("mode") == "token_exchange":
        if not credential:
            raise ValueError("token_exchange requires a resolved login credential")
        effective_credential = _exchange_token(
            request_fn,
            origin=_origin_of(str(target)),
            login_path=str(auth_session.get("login_path") or ""),
            credential=credential,
            token_field=str(auth_session.get("token_field") or "access_token"),
            timeout=timeout,
        )
        session_secrets.append(effective_credential)

    try:
        if adapter_id == "httpx_adapter":
            output = HttpxAdapter().execute(
                target_url=target,
                assertions=spec.get("assertions") or [],
                request_fn=request_fn,
                timeout_seconds=timeout,
                credential=effective_credential,
                credential_header=credential_header,
                credential_prefix=credential_prefix,
            )
        elif adapter_id == "schemathesis_adapter":
            schema = _load_spec(
                spec.get("openapi_spec", ""),
                spec.get("openapi_sha256", ""),
                cached_file=spec.get("openapi_cached_file"),
            )
            output = SchemathesisAdapter().execute(
                target_url=target,
                schema=schema,
                request_fn=request_fn,
                timeout_seconds=timeout,
                max_operations=int(spec.get("max_operations", 20)),
                credential=effective_credential,
                credential_header=credential_header,
                credential_prefix=credential_prefix,
            )
        else:
            raise ValueError(f"Unsupported API adapter '{adapter_id}'")
    except Exception as exc:
        # Exception text reaches stdout via main()'s JSON envelope: scrub any
        # dynamic token (and the static credential) before it can leak.
        scrubbed = _scrub_secrets(str(exc), session_secrets + ([credential] if credential else []))
        raise ValueError(f"{type(exc).__name__}: {scrubbed}") from None
    # Dynamic tokens are registered nowhere host-side; scrub them here so
    # they cannot leak into stdout evidence even if the target echoes them.
    return _scrub_secrets(output, session_secrets)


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
