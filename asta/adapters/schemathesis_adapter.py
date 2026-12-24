"""Bounded OpenAPI contract adapter using Schemathesis-generated cases."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlencode, urlsplit, urlunsplit

import jsonschema
import requests
import schemathesis
from urllib3._collections import HTTPHeaderDict

from asta.adapters.httpx_adapter import (
    HTTPX_ADAPTER_OUTPUT_SCHEMA,
    CheckedResponse,
    _origin,
    _safe_response_headers,
)
from asta.adapters.manifest import validate_manifest

MAX_OPERATIONS = 20
MAX_SPEC_BYTES = 2 * 1024 * 1024

SCHEMATHESIS_ADAPTER_INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["target_url", "openapi_spec"],
    "properties": {
        "target_url": {"type": "string", "minLength": 8},
        "openapi_spec": {"type": "string", "minLength": 1},
        "max_operations": {"type": "integer", "minimum": 1, "maximum": MAX_OPERATIONS},
    },
    "additionalProperties": False,
}
SCHEMATHESIS_ADAPTER_OUTPUT_SCHEMA = {
    **HTTPX_ADAPTER_OUTPUT_SCHEMA,
    "properties": {
        **HTTPX_ADAPTER_OUTPUT_SCHEMA["properties"],
        "adapter_id": {"const": "schemathesis_adapter"},
        "tool_name": {"const": "schemathesis"},
    },
}

SCHEMATHESIS_ADAPTER_MANIFEST = validate_manifest(
    {
        "adapter_id": "schemathesis_adapter",
        "contract_version": "1.0.0",
        "adapter_version": "1.0.0",
        "capabilities": ("schemathesis_api",),
        "taxonomy_tags": (
            ("test_levels", ("api",)),
            ("domains", ("api",)),
            ("techniques", ("contract_test",)),
            ("validation_intents", ("contract_compliance",)),
        ),
        "applicability_signals": (
            {
                "name": "openapi_spec",
                "category": "api_spec",
                "required": True,
                "description": "OpenAPI 3.0 or 3.1 specification",
            },
            {
                "name": "api_target_authorized",
                "category": "authorization",
                "required": True,
                "description": "Explicitly authorized API target",
            },
            {
                "name": "network_access",
                "category": "network",
                "required": True,
                "description": "Target scoped egress policy",
            },
        ),
        "support_state": "supported",
        "risk_class": "Needs approval",
        "prerequisites": ("docker-worker", "schemathesis==4.34.2", "httpx==0.28.1", "Python 3.12+"),
        "tool_name": "schemathesis",
        "tool_version": "4.34.2",
        "license": "MIT",
        "supported_os": ("linux",),
        "supported_runtime": "python>=3.12",
        "command_template": {
            "executable": "python",
            "base_args": ["-m", "asta.worker.api_worker"],
            "allowed_flags": [],
            "allow_shell": False,
        },
        "input_schema": SCHEMATHESIS_ADAPTER_INPUT_SCHEMA,
        "output_schema": SCHEMATHESIS_ADAPTER_OUTPUT_SCHEMA,
        "evidence_mapping": {
            "all_contract_checks_pass": "Passed",
            "contract_violation": "Failed",
            "invalid_spec_or_transport_error": "Error",
            "zero_operations": "Inconclusive",
        },
        "limits": {
            "timeout_seconds": 120,
            "cpu_cores": 1.0,
            "memory_mb": 1024,
            "disk_mb": 128,
            "max_processes": 20,
            "output_mb": 3,
        },
        "unsupported_conditions": ("Unsupported OpenAPI version", "No operations in specification"),
    }
)


class SchemathesisAdapter:
    """Generate and validate a bounded representative case per OpenAPI operation."""

    manifest = SCHEMATHESIS_ADAPTER_MANIFEST

    def execute(
        self,
        *,
        target_url: str,
        schema: dict[str, Any],
        request_fn: Callable[[str, str, dict[str, str], bytes | None, float], CheckedResponse],
        timeout_seconds: float = 10.0,
        max_operations: int = MAX_OPERATIONS,
        credential: str | None = None,
        credential_header: str = "Authorization",
        credential_prefix: str = "Bearer ",
    ) -> dict[str, Any]:
        started = time.monotonic()
        try:
            _origin(target_url)
            if (
                not isinstance(schema, dict)
                or len(json.dumps(schema).encode("utf-8")) > MAX_SPEC_BYTES
            ):
                raise ValueError("OpenAPI schema must be an object no larger than 2 MiB")
            version = str(schema.get("openapi", ""))
            if not (version.startswith("3.0.") or version.startswith("3.1.")):
                raise ValueError("Only OpenAPI 3.0.x and 3.1.x are supported")
            if not isinstance(max_operations, int) or not 1 <= max_operations <= MAX_OPERATIONS:
                raise ValueError(f"max_operations must be between 1 and {MAX_OPERATIONS}")
            loaded = schemathesis.openapi.from_dict(schema)
        except Exception as exc:
            return self._error_output(
                f"Invalid OpenAPI input: {type(exc).__name__}: {exc}", time.monotonic() - started
            )

        outcomes: list[dict[str, Any]] = []
        passed = failed = errors = 0
        try:
            operations = list(loaded.get_all_operations())[:max_operations]
            for index, result in enumerate(operations):
                try:
                    operation = result.ok()
                except Exception as exc:
                    errors += 1
                    outcomes.append(
                        {"id": f"operation-{index + 1}", "status": "error", "error": str(exc)}
                    )
                    continue
                label = f"{operation.method.upper()} {operation.path}"
                try:
                    # Deterministic single case via hypothesis.find;
                    # Strategy.example() is interactive-only and warns.
                    from hypothesis import find as _hyp_find
                    from hypothesis import settings as _hyp_settings

                    case = _hyp_find(
                        operation.as_strategy(),
                        lambda _case: True,
                        settings=_hyp_settings(
                            derandomize=True,
                            max_examples=10,
                            database=None,
                            deadline=None,
                        ),
                    )
                    kwargs = case.as_transport_kwargs(base_url=target_url)
                    url = str(kwargs["url"])
                    params = kwargs.get("params") or {}
                    if params:
                        parts = urlsplit(url)
                        query = "&".join(
                            item for item in (parts.query, urlencode(params, doseq=True)) if item
                        )
                        url = urlunsplit(
                            (parts.scheme, parts.netloc, parts.path, query, parts.fragment)
                        )
                    if _origin(url) != _origin(target_url):
                        raise PermissionError(
                            "Generated operation escaped the approved target origin"
                        )
                    headers = {
                        str(key): str(value) for key, value in (kwargs.get("headers") or {}).items()
                    }
                    if credential:
                        headers[credential_header] = credential_prefix + credential
                    body_value = getattr(case, "body", None)
                    body = None
                    if body_value is not None and type(body_value).__name__ != "NotSet":
                        if isinstance(body_value, (dict, list)):
                            body = json.dumps(body_value, separators=(",", ":")).encode("utf-8")
                            headers.setdefault(
                                "Content-Type",
                                getattr(case, "media_type", None) or "application/json",
                            )
                        elif isinstance(body_value, bytes):
                            body = body_value
                        else:
                            body = str(body_value).encode("utf-8")
                    response_data = request_fn(
                        url, str(kwargs["method"]).upper(), headers, body, timeout_seconds
                    )
                    response = requests.Response()
                    response.status_code = response_data.status_code
                    response.headers.update(response_data.headers)
                    response.raw = SimpleNamespace(
                        headers=HTTPHeaderDict(response_data.headers),
                        version=11,
                    )
                    response._content = response_data.content
                    response.url = url
                    response.elapsed = timedelta(seconds=response_data.elapsed_seconds)
                    response.encoding = "utf-8"
                    response.request = requests.Request(
                        str(kwargs["method"]).upper(), url
                    ).prepare()
                    validation_error = None
                    try:
                        case.validate_response(response)
                    except Exception as exc:
                        validation_error = f"{type(exc).__name__}: {exc}"
                    outcome = {
                        "id": label,
                        "method": str(kwargs["method"]).upper(),
                        "url": url,
                        "status_code": response_data.status_code,
                        "elapsed_ms": round(response_data.elapsed_seconds * 1000, 3),
                        "response_headers": _safe_response_headers(response_data.headers),
                        "response_body": response_data.content[:1_048_576].decode(
                            "utf-8", errors="replace"
                        ),
                        "status": "failed" if validation_error else "passed",
                    }
                    if validation_error:
                        outcome["error"] = validation_error
                        failed += 1
                    else:
                        passed += 1
                    outcomes.append(outcome)
                except PermissionError as exc:
                    errors += 1
                    outcomes.append({"id": label, "status": "error", "error": str(exc)})
                except Exception as exc:
                    errors += 1
                    outcomes.append(
                        {"id": label, "status": "error", "error": f"{type(exc).__name__}: {exc}"}
                    )
        except Exception as exc:
            return self._error_output(
                f"Schemathesis execution failed: {type(exc).__name__}: {exc}",
                time.monotonic() - started,
            )

        if not outcomes:
            raw_outcome = "no_tests_collected"
        elif failed:
            raw_outcome = "failed"
        elif errors:
            raw_outcome = "error"
        else:
            raw_outcome = "passed"
        output: dict[str, Any] = {
            "adapter_id": self.manifest.adapter_id,
            "adapter_version": self.manifest.adapter_version,
            "tool_name": self.manifest.tool_name,
            "tool_version": schemathesis.__version__,
            "exit_code": 0 if raw_outcome in {"passed", "no_tests_collected"} else 1,
            "duration_seconds": round(time.monotonic() - started, 6),
            "raw_outcome": raw_outcome,
            "tests_total": len(outcomes),
            "tests_executed": len(outcomes),
            "passed_count": passed,
            "failed_count": failed,
            "error_count": errors,
            "skipped_count": 0,
            "junit_valid": True,
            "cases": outcomes,
            "artifact_refs": {},
        }
        try:
            jsonschema.validate(output, self.manifest.output_schema)
        except jsonschema.ValidationError as exc:
            return self._error_output(
                f"Malformed Schemathesis output: {exc.message}", output["duration_seconds"]
            )
        return output

    def _error_output(self, reason: str, duration: float) -> dict[str, Any]:
        return {
            "adapter_id": self.manifest.adapter_id,
            "adapter_version": self.manifest.adapter_version,
            "tool_name": self.manifest.tool_name,
            "tool_version": schemathesis.__version__,
            "exit_code": 2,
            "duration_seconds": max(duration, 0.0),
            "raw_outcome": "error",
            "tests_total": 0,
            "tests_executed": 0,
            "passed_count": 0,
            "failed_count": 0,
            "error_count": 1,
            "skipped_count": 0,
            "junit_valid": True,
            "failure_reason": reason,
            "cases": [],
            "artifact_refs": {},
        }
