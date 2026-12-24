"""Deterministic HTTP API assertion adapter with a checked transport boundary."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
import jsonschema

from asta.adapters.manifest import validate_manifest

MAX_ASSERTIONS = 100
MAX_RESPONSE_BYTES = 1_048_576
ALLOWED_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})
SENSITIVE_HEADERS = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "cookie",
        "set-cookie",
        "x-api-key",
        "api-key",
        "x-auth-token",
        "x-access-token",
    }
)


def _is_sensitive_header(name: str, credential_header: str = "") -> bool:
    lowered = name.lower()
    return (
        lowered in SENSITIVE_HEADERS
        or (bool(credential_header) and lowered == credential_header.lower())
        or any(tok in lowered for tok in ("api-key", "apikey", "token", "secret", "password"))
    )


def _safe_response_headers(
    headers: dict[str, str], credential_header: str = ""
) -> dict[str, str]:
    """Keep response evidence while removing authentication and cookie values."""
    return {
        name: (
            "[REDACTED]" if _is_sensitive_header(name, credential_header) else str(value)
        )
        for name, value in headers.items()
    }


@dataclass(frozen=True)
class CheckedResponse:
    """Response value returned by the egress checked transport."""

    status_code: int
    headers: dict[str, str]
    content: bytes
    elapsed_seconds: float

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")

    def json(self) -> Any:
        return json.loads(self.content)


HTTPX_ADAPTER_INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["target_url", "assertions"],
    "properties": {
        "target_url": {"type": "string", "minLength": 8},
        "assertions": {"type": "array", "maxItems": MAX_ASSERTIONS, "items": {"type": "object"}},
    },
    "additionalProperties": False,
}
HTTPX_ADAPTER_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "adapter_id",
        "adapter_version",
        "tool_name",
        "tool_version",
        "exit_code",
        "duration_seconds",
        "raw_outcome",
        "tests_total",
        "tests_executed",
        "passed_count",
        "failed_count",
        "error_count",
        "skipped_count",
        "junit_valid",
        "cases",
        "artifact_refs",
    ],
    "properties": {
        "adapter_id": {"const": "httpx_adapter"},
        "adapter_version": {"type": "string"},
        "tool_name": {"const": "httpx"},
        "tool_version": {"type": "string"},
        "exit_code": {"type": "integer"},
        "duration_seconds": {"type": "number", "minimum": 0},
        "raw_outcome": {
            "enum": ["passed", "failed", "error", "no_tests_collected", "malformed_output"]
        },
        "tests_total": {"type": "integer", "minimum": 0},
        "tests_executed": {"type": "integer", "minimum": 0},
        "passed_count": {"type": "integer", "minimum": 0},
        "failed_count": {"type": "integer", "minimum": 0},
        "error_count": {"type": "integer", "minimum": 0},
        "skipped_count": {"type": "integer", "minimum": 0},
        "junit_valid": {"type": "boolean"},
        "failure_reason": {"type": "string"},
        "cases": {"type": "array"},
        "artifact_refs": {"type": "object"},
    },
    "additionalProperties": False,
}

HTTPX_ADAPTER_MANIFEST = validate_manifest(
    {
        "adapter_id": "httpx_adapter",
        "contract_version": "1.0.0",
        "adapter_version": "1.0.0",
        "capabilities": ("httpx_api_assert",),
        "taxonomy_tags": (
            ("test_levels", ("api",)),
            ("domains", ("api",)),
            ("techniques", ("api_assertion",)),
            ("validation_intents", ("contract_compliance", "functional_correctness")),
        ),
        "applicability_signals": (
            {
                "name": "api_target_authorized",
                "category": "authorization",
                "required": True,
                "description": "Explicitly authorized API target",
            },
            {
                "name": "assertion_definitions",
                "category": "config",
                "required": True,
                "description": "Declarative endpoint assertions",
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
        "prerequisites": ("docker-worker", "httpx==0.28.1", "Python 3.12+"),
        "tool_name": "httpx",
        "tool_version": "0.28.1",
        "license": "BSD-3-Clause",
        "supported_os": ("linux",),
        "supported_runtime": "python>=3.12",
        "command_template": {
            "executable": "python",
            "base_args": ["-m", "asta.worker.api_worker"],
            "allowed_flags": [],
            "allow_shell": False,
        },
        "input_schema": HTTPX_ADAPTER_INPUT_SCHEMA,
        "output_schema": HTTPX_ADAPTER_OUTPUT_SCHEMA,
        "evidence_mapping": {
            "all_assertions_pass": "Passed",
            "any_assertion_fail": "Failed",
            "transport_or_output_error": "Error",
            "zero_assertions": "Inconclusive",
        },
        "limits": {
            "timeout_seconds": 60,
            "cpu_cores": 1.0,
            "memory_mb": 512,
            "disk_mb": 64,
            "max_processes": 10,
            "output_mb": 2,
        },
        "unsupported_conditions": ("No authorized target", "No HTTPX assertions"),
    }
)


def _origin(url: str) -> tuple[str, str, int]:
    parsed = urlsplit(url)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise ValueError("Target URL must be an absolute HTTP(S) URL without embedded credentials")
    return (
        parsed.scheme,
        parsed.hostname.lower(),
        parsed.port or (443 if parsed.scheme == "https" else 80),
    )


def _path_value(document: Any, dotted_path: str) -> Any:
    current = document
    for part in dotted_path.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            return _MISSING
    return current


_MISSING = object()


class HttpxAdapter:
    """Run bounded declarative assertions; all sockets are delegated to request_fn."""

    manifest = HTTPX_ADAPTER_MANIFEST

    def validate_assertions(self, assertions: list[dict[str, Any]]) -> None:
        if not isinstance(assertions, list) or not assertions or len(assertions) > MAX_ASSERTIONS:
            raise ValueError(f"assertions must contain 1..{MAX_ASSERTIONS} items")
        allowed = {
            "id",
            "method",
            "path",
            "headers",
            "json_body",
            "expected_status",
            "json_equals",
            "body_contains",
            "max_response_ms",
        }
        for index, item in enumerate(assertions):
            if not isinstance(item, dict) or set(item) - allowed:
                raise ValueError(f"assertion {index} contains unsupported fields")
            method = item.get("method", "GET")
            if not isinstance(method, str) or method.upper() not in ALLOWED_METHODS:
                raise ValueError(f"assertion {index} has unsupported HTTP method")
            path = item.get("path")
            if not isinstance(path, str) or not path.startswith("/") or path.startswith("//"):
                raise ValueError(
                    f"assertion {index} path must be an absolute path on the authorized origin"
                )
            if any(part in {".", ".."} for part in path.split("/")):
                raise ValueError(f"assertion {index} path traversal is not allowed")
            headers = item.get("headers", {})
            if not isinstance(headers, dict) or len(headers) > 20:
                raise ValueError(f"assertion {index} headers must be a small object")
            if any(str(name).lower() in SENSITIVE_HEADERS for name in headers):
                raise ValueError(
                    "Authentication and cookie headers must come from scoped credentials"
                )
            if not any(
                key in item
                for key in ("expected_status", "json_equals", "body_contains", "max_response_ms")
            ):
                raise ValueError(f"assertion {index} must define at least one expected result")
            if "expected_status" in item:
                value = item["expected_status"]
                values = value if isinstance(value, list) else [value]
                if not values or any(
                    not isinstance(code, int) or not 100 <= code <= 599 for code in values
                ):
                    raise ValueError(
                        f"assertion {index} expected_status must contain HTTP status codes"
                    )
            if "json_equals" in item and not isinstance(item["json_equals"], dict):
                raise ValueError(f"assertion {index} json_equals must be an object")
            if "body_contains" in item and not isinstance(item["body_contains"], str):
                raise ValueError(f"assertion {index} body_contains must be a string")
            if "max_response_ms" in item and (
                isinstance(item["max_response_ms"], bool)
                or not isinstance(item["max_response_ms"], (int, float))
                or item["max_response_ms"] <= 0
            ):
                raise ValueError(f"assertion {index} max_response_ms must be positive")

    def execute(
        self,
        *,
        target_url: str,
        assertions: list[dict[str, Any]],
        request_fn: Callable[[str, str, dict[str, str], bytes | None, float], CheckedResponse],
        timeout_seconds: float = 10.0,
        credential: str | None = None,
        credential_header: str = "Authorization",
        credential_prefix: str = "Bearer ",
    ) -> dict[str, Any]:
        started = time.monotonic()
        try:
            _origin(target_url)
            self.validate_assertions(assertions)
        except (TypeError, ValueError) as exc:
            return self._error_output(str(exc), time.monotonic() - started)

        outcomes: list[dict[str, Any]] = []
        passed = failed = errors = 0
        for index, assertion in enumerate(assertions):
            method = str(assertion.get("method", "GET")).upper()
            url = urljoin(target_url.rstrip("/") + "/", assertion["path"].lstrip("/"))
            if _origin(url) != _origin(target_url):
                return self._error_output(
                    "Assertion path escaped the approved target origin", time.monotonic() - started
                )
            headers = {str(key): str(value) for key, value in assertion.get("headers", {}).items()}
            if credential:
                if credential_header.lower() in {key.lower() for key in headers}:
                    return self._error_output(
                        "Credential header cannot be overridden by an assertion",
                        time.monotonic() - started,
                    )
                headers[credential_header] = credential_prefix + credential
            body = None
            if "json_body" in assertion:
                body = json.dumps(assertion["json_body"], separators=(",", ":")).encode("utf-8")
                headers.setdefault("Content-Type", "application/json")
            case: dict[str, Any] = {
                "id": assertion.get("id", f"assertion-{index + 1}"),
                "method": method,
                "url": url,
                "request_headers": {
                    name.lower(): (
                        "[REDACTED]"
                        if _is_sensitive_header(name, credential_header)
                        else value
                    )
                    for name, value in headers.items()
                },
            }
            try:
                request = httpx.Request(method, url, headers=headers, content=body)
                safe_request_headers = {
                    key: value for key, value in request.headers.items() if key.lower() != "host"
                }
                response = request_fn(
                    str(request.url),
                    method,
                    safe_request_headers,
                    request.content or None,
                    timeout_seconds,
                )
                failures: list[str] = []
                if "expected_status" in assertion:
                    expected = assertion["expected_status"]
                    accepted = expected if isinstance(expected, list) else [expected]
                    if response.status_code not in accepted:
                        failures.append(f"expected status {accepted}, got {response.status_code}")
                if "body_contains" in assertion and assertion["body_contains"] not in response.text:
                    failures.append("response body did not contain configured text")
                if "json_equals" in assertion:
                    try:
                        payload = response.json()
                        for field, expected in assertion["json_equals"].items():
                            actual = _path_value(payload, field)
                            if actual is _MISSING or actual != expected:
                                failures.append(
                                    f"JSON field {field!r} did not equal configured value"
                                )
                    except (json.JSONDecodeError, UnicodeDecodeError):
                        failures.append("response was not valid JSON")
                elapsed_ms = round(response.elapsed_seconds * 1000, 3)
                if "max_response_ms" in assertion and elapsed_ms > assertion["max_response_ms"]:
                    failures.append(f"response time {elapsed_ms}ms exceeded configured maximum")
                case.update(
                    {
                        "status_code": response.status_code,
                        "elapsed_ms": elapsed_ms,
                        "expected": {
                            key: assertion[key]
                            for key in (
                                "expected_status",
                                "json_equals",
                                "body_contains",
                                "max_response_ms",
                            )
                            if key in assertion
                        },
                        "actual": {
                            "status_code": response.status_code,
                            "elapsed_ms": elapsed_ms,
                        },
                        "response_headers": _safe_response_headers(response.headers, credential_header),
                        "response_body": response.content[:65536].decode(
                            "utf-8", errors="replace"
                        ),
                        "assertions_failed": failures,
                        "status": "failed" if failures else "passed",
                    }
                )
                if failures:
                    failed += 1
                else:
                    passed += 1
            except PermissionError as exc:
                errors += 1
                case.update({"status": "error", "error": str(exc)})
            except Exception as exc:
                errors += 1
                case.update({"status": "error", "error": f"{type(exc).__name__}: {exc}"})
            outcomes.append(case)

        raw_outcome = (
            "passed"
            if outcomes and failed == 0 and errors == 0
            else ("failed" if failed else "error")
        )
        if not outcomes:
            raw_outcome = "no_tests_collected"
        output: dict[str, Any] = {
            "adapter_id": self.manifest.adapter_id,
            "adapter_version": self.manifest.adapter_version,
            "tool_name": self.manifest.tool_name,
            "tool_version": httpx.__version__,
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
                f"Malformed HTTPX adapter output: {exc.message}", output["duration_seconds"]
            )
        return output

    def _error_output(self, reason: str, duration: float) -> dict[str, Any]:
        return {
            "adapter_id": self.manifest.adapter_id,
            "adapter_version": self.manifest.adapter_version,
            "tool_name": self.manifest.tool_name,
            "tool_version": httpx.__version__,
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
