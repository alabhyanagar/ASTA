"""Approval-bound protocol/async check specs and normalized results (M5c).

Specs are user-approved literals carried in the plan payload (hence the
approval content hash): targets, caps, timeouts and credential *references*
(never values). Verdicts derive only from protocol responses / asserted
async outcomes in the fixed Docker worker — AI never decides pass/fail, and
an inferred expectation cannot pass until the user confirms it.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path, PurePosixPath
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

PROTOCOL_SCHEMA_VERSION = "1.0"
# Pinned sandbox-only client versions (worker image; host never requires them).
WEBSOCKETS_VERSION = "13.1"
REDIS_VERSION = "5.2.1"
KAFKA_PYTHON_VERSION = "2.0.2"
GRPCIO_VERSION = "1.68.1"

ProtocolName = Literal["graphql", "websocket", "soap", "grpc"]
PROTOCOLS: tuple[str, ...] = ("graphql", "websocket", "soap", "grpc")
PROTOCOL_CAPABILITY_IDS: dict[str, str] = {
    "graphql": "graphql_api",
    "websocket": "websocket_api",
    "soap": "soap_api",
    "grpc": "grpc_api",
}
ASYNC_CAPABILITY_ID = "async_worker"
ALL_M5C_CAPABILITY_IDS: frozenset[str] = frozenset(
    {*PROTOCOL_CAPABILITY_IDS.values(), ASYNC_CAPABILITY_ID}
)
PROTOCOL_ADAPTER_ID = "protocol_adapter"
ASYNC_ADAPTER_ID = "async_adapter"
M5C_ADAPTER_IDS: frozenset[str] = frozenset({PROTOCOL_ADAPTER_ID, ASYNC_ADAPTER_ID})

MAX_SPEC_FILE_BYTES = 2 * 1024 * 1024
MAX_CHECKS_PER_FILE = 100
MAX_MESSAGES = 20
MAX_MESSAGE_BYTES = 64 * 1024
MAX_PAYLOAD_BYTES = 64 * 1024
MAX_TIMEOUT_SECONDS = 300
# Brokers ASTA may talk to: only its own sidecars on the internal network.
ALLOWED_BROKER_HOSTS = frozenset({"redis", "kafka"})
_PROD_HOST_RE = re.compile(
    r"(^|[.-])(prod|production|live)([.-]|$)", re.IGNORECASE
)
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_SECRET_FIELD_RE = re.compile(
    r"(password|secret|token_value|api_key_value|credential_value)", re.IGNORECASE
)


def is_production_looking_host(host: str) -> bool:
    return bool(_PROD_HOST_RE.search(host or ""))


def _check_no_secret_fields(value: Any, where: str = "spec") -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            if _SECRET_FIELD_RE.search(str(key)) and child not in (None, ""):
                raise ValueError(
                    f"{where}: field {key!r} looks like a literal secret; "
                    "use credential_reference (a reference, never a value)"
                )
            _check_no_secret_fields(child, where)
    elif isinstance(value, list):
        for child in value:
            _check_no_secret_fields(child, where)


def validate_credential_reference(value: str | None) -> str | None:
    if value is None:
        return None
    ref = str(value).strip()
    if not ref or len(ref) > 256 or any(c.isspace() for c in ref):
        raise ValueError("credential_reference must be a short reference without spaces")
    # References name where the secret lives; they are never the secret.
    if not re.match(r"^(env|keyring|file):[A-Za-z0-9_./:@-]+$", ref) and not re.match(
        r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$", ref
    ):
        raise ValueError(
            "credential_reference must look like env:NAME, keyring:name, "
            "file:path, or a plain reference name (never a secret value)"
        )
    return ref


def validate_target_path(value: str, *, protocol: str = "") -> str:
    """A check target: same-origin relative path or absolute approved URL."""
    raw = str(value or "").strip()
    if not raw:
        raise ValueError("target must be a non-empty path or URL")
    if len(raw) > 2048:
        raise ValueError("target exceeds 2048 characters")
    if raw.startswith("/"):
        if raw.startswith("//") or "\\" in raw or ".." in PurePosixPath(raw).parts:
            raise ValueError(f"target path must stay on the approved origin: {value!r}")
        return raw
    parsed = urlsplit(raw)
    schemes = {"http", "https", "ws", "wss", "grpc", "grpcs"}
    if parsed.scheme not in schemes or not parsed.hostname:
        raise ValueError(
            f"target must be a relative path or absolute URL ({sorted(schemes)}): {value!r}"
        )
    if parsed.username or parsed.password:
        raise ValueError("target URL must not embed credentials")
    if protocol == "websocket" and parsed.scheme not in {"ws", "wss", "http", "https"}:
        raise ValueError("websocket target scheme must be ws/wss (or http/https base)")
    if protocol == "grpc" and parsed.scheme not in {"grpc", "grpcs", "http", "https"}:
        raise ValueError("grpc target scheme must be grpc/grpcs (or http/https base)")
    return raw


def target_origin(value: str) -> str | None:
    parsed = urlsplit(value)
    if not parsed.scheme or not parsed.hostname:
        return None
    host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname.lower()
    port = parsed.port
    default = {"http": 80, "ws": 80, "grpc": 80, "https": 443, "wss": 443, "grpcs": 443}.get(
        parsed.scheme
    )
    suffix = f":{port}" if port and port != default else ""
    scheme = {"ws": "http", "wss": "https", "grpc": "http", "grpcs": "https"}.get(
        parsed.scheme, parsed.scheme
    )
    return f"{scheme}://{host}{suffix}"


def validate_relative_source_file(value: str, *, kind: str) -> str:
    raw = str(value or "").strip().replace("\\", "/")
    if not raw or raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        raise ValueError(f"{kind} must be a relative path inside the project: {value!r}")
    parts = PurePosixPath(raw).parts
    if any(p in {"", ".", ".."} for p in parts):
        raise ValueError(f"{kind} must not contain '.' or '..' segments: {value!r}")
    return PurePosixPath(raw).as_posix()


class ValueAssertion(BaseModel):
    """One deterministic dotted-path assertion (httpx adapter shape)."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=512)
    equals: Any = None
    contains: str | None = Field(default=None, max_length=4096)
    exists: bool | None = None

    @model_validator(mode="after")
    def _one_operator(self) -> ValueAssertion:
        ops = [self.equals is not None, self.contains is not None, self.exists is not None]
        if sum(ops) != 1:
            raise ValueError(
                f"assertion {self.path!r} needs exactly one of equals/contains/exists"
            )
        return self


class _BaseCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str = Field(min_length=1, max_length=200)
    timeout_seconds: float = Field(default=30.0, gt=0, le=MAX_TIMEOUT_SECONDS)
    expected_source: Literal["spec", "evidence", "inferred"] = "spec"
    expected_confirmed: bool = False
    credential_reference: str | None = None
    case_id: str | None = Field(default=None, max_length=64)

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        if not _ID_RE.match(str(value or "")):
            raise ValueError(f"check id must match {_ID_RE.pattern}: {value!r}")
        return value

    @field_validator("credential_reference")
    @classmethod
    def _cred(cls, value: str | None) -> str | None:
        return validate_credential_reference(value)

    @property
    def oracle_authoritative(self) -> bool:
        """Inferred expectations cannot pass until user-confirmed."""
        return self.expected_source != "inferred" or self.expected_confirmed


class ProtocolCheckSpec(_BaseCheck):
    protocol: ProtocolName
    target: str = "/"
    # GraphQL
    query: str | None = Field(default=None, max_length=MAX_PAYLOAD_BYTES)
    variables: dict[str, Any] = Field(default_factory=dict)
    operation_name: str | None = Field(default=None, max_length=128)
    assertions: list[ValueAssertion] = Field(default_factory=list, max_length=50)
    expect_status: int | None = Field(default=None, ge=100, le=599)
    expect_errors: bool | None = None
    error_contains: str | None = Field(default=None, max_length=1024)
    introspection: bool = False
    schema_snapshot: dict[str, Any] | None = None
    schema_file: str | None = None
    # WebSocket
    messages: list[Any] = Field(default_factory=list, max_length=MAX_MESSAGES)
    expect_messages: list[ValueAssertion] = Field(default_factory=list, max_length=50)
    expect_message_contains: list[str] = Field(default_factory=list, max_length=MAX_MESSAGES)
    expect_close_code: int | None = Field(default=None, ge=1000, le=4999)
    expect_auth_rejection: bool = False
    subprotocols: list[str] = Field(default_factory=list, max_length=8)
    # SOAP
    envelope: str | None = Field(default=None, max_length=MAX_PAYLOAD_BYTES)
    soap_action: str | None = Field(default=None, max_length=512)
    wsdl_target: str | None = None
    wsdl_file: str | None = None
    expect_operations: list[str] = Field(default_factory=list, max_length=100)
    expect_fault: bool | None = None
    fault_contains: str | None = Field(default=None, max_length=1024)
    xml_assertions: list[ValueAssertion] = Field(default_factory=list, max_length=50)
    # gRPC
    grpc_service: str | None = Field(default=None, max_length=256)
    grpc_method: str | None = Field(default=None, max_length=128)
    request: dict[str, Any] = Field(default_factory=dict)
    proto_file: str | None = None
    expect_grpc_status: str | None = Field(default=None, max_length=64)
    expect_services: list[str] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def _validate(self) -> ProtocolCheckSpec:
        self.target = validate_target_path(self.target, protocol=self.protocol)
        if self.wsdl_target:
            self.wsdl_target = validate_target_path(self.wsdl_target, protocol="soap")
        for field_name, kind in (
            ("schema_file", "schema_file"),
            ("wsdl_file", "wsdl_file"),
            ("proto_file", "proto_file"),
        ):
            value = getattr(self, field_name)
            if value:
                setattr(self, field_name, validate_relative_source_file(value, kind=kind))
        _check_no_secret_fields(self.variables, "variables")
        _check_no_secret_fields(self.request, "request")
        for msg in self.messages:
            raw = msg if isinstance(msg, str) else json.dumps(msg)
            if len(raw.encode()) > MAX_MESSAGE_BYTES:
                raise ValueError(f"websocket message exceeds {MAX_MESSAGE_BYTES} bytes cap")
        if self.protocol == "graphql" and not self.query and not self.introspection:
            raise ValueError("graphql check needs a query and/or introspection: true")
        if self.protocol == "soap" and not self.envelope and not (
            self.wsdl_target or self.wsdl_file or self.expect_operations
        ):
            raise ValueError("soap check needs an envelope and/or a WSDL to inspect")
        if self.protocol == "grpc" and bool(self.grpc_service) != bool(self.grpc_method):
            raise ValueError("grpc check needs both grpc_service and grpc_method, or neither (listing)")
        if self.protocol == "websocket" and self.timeout_seconds > 30:
            raise ValueError("websocket check timeout cap is 30s")
        return self


class AsyncTrigger(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["http", "redis_stream", "redis_list", "kafka", "none"] = "none"
    target: str | None = None
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"] = "POST"
    body: Any = None
    expect_status: int | None = Field(default=None, ge=100, le=599)
    stream: str | None = Field(default=None, max_length=256)
    list_key: str | None = Field(default=None, max_length=256)
    topic: str | None = Field(default=None, max_length=256)
    payload: Any = None
    broker_host: str | None = None

    @model_validator(mode="after")
    def _validate(self) -> AsyncTrigger:
        if self.kind == "http":
            if not self.target:
                raise ValueError("http trigger needs a target path/URL")
            self.target = validate_target_path(self.target)
        if self.kind == "redis_stream" and not self.stream:
            raise ValueError("redis_stream trigger needs stream")
        if self.kind == "redis_list" and not self.list_key:
            raise ValueError("redis_list trigger needs list_key")
        if self.kind == "kafka" and not self.topic:
            raise ValueError("kafka trigger needs topic")
        if self.broker_host and self.broker_host.lower() not in ALLOWED_BROKER_HOSTS:
            raise ValueError(
                "external brokers are rejected: ASTA async checks talk only to "
                "its own redis/kafka sidecars"
            )
        for value in (self.body, self.payload):
            if value is not None and len(json.dumps(value).encode()) > MAX_PAYLOAD_BYTES:
                raise ValueError(f"trigger payload exceeds {MAX_PAYLOAD_BYTES} bytes cap")
        _check_no_secret_fields(self.body, "trigger.body")
        _check_no_secret_fields(self.payload, "trigger.payload")
        return self


class AsyncOutcome(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal[
        "redis_key", "redis_stream", "kafka_topic", "http",
        "dlq_redis_stream", "dlq_kafka_topic",
    ]
    key: str | None = Field(default=None, max_length=512)
    stream: str | None = Field(default=None, max_length=256)
    topic: str | None = Field(default=None, max_length=256)
    target: str | None = None
    expect_status: int | None = Field(default=None, ge=100, le=599)
    assertions: list[ValueAssertion] = Field(default_factory=list, max_length=50)
    contains: str | None = Field(default=None, max_length=4096)
    equals: Any = None
    broker_host: str | None = None

    @model_validator(mode="after")
    def _validate(self) -> AsyncOutcome:
        needs = {
            "redis_key": ("key", self.key),
            "redis_stream": ("stream", self.stream),
            "dlq_redis_stream": ("stream", self.stream),
            "kafka_topic": ("topic", self.topic),
            "dlq_kafka_topic": ("topic", self.topic),
            "http": ("target", self.target),
        }
        field_name, value = needs[self.kind]
        if not value:
            raise ValueError(f"{self.kind} outcome needs {field_name}")
        if self.target:
            self.target = validate_target_path(self.target)
        if self.broker_host and self.broker_host.lower() not in ALLOWED_BROKER_HOSTS:
            raise ValueError(
                "external brokers are rejected: ASTA async checks talk only to "
                "its own redis/kafka sidecars"
            )
        return self

    @property
    def is_dlq(self) -> bool:
        return self.kind.startswith("dlq_")


class AsyncCheckSpec(_BaseCheck):
    trigger: AsyncTrigger = Field(default_factory=AsyncTrigger)
    outcome: AsyncOutcome
    poll_interval_ms: int = Field(default=500, ge=100, le=5000)

    @property
    def required_sidecars(self) -> list[str]:
        needed: set[str] = set()
        for kind in (self.trigger.kind, self.outcome.kind):
            if kind.startswith("redis") or kind == "dlq_redis_stream":
                needed.add("redis")
            if kind.startswith("kafka") or kind == "dlq_kafka_topic":
                needed.add("kafka")
        return sorted(needed)

    @property
    def http_targets(self) -> list[str]:
        out = []
        if self.trigger.kind == "http" and self.trigger.target:
            out.append(self.trigger.target)
        if self.outcome.kind == "http" and self.outcome.target:
            out.append(self.outcome.target)
        return out


class ProtocolSpecFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str = PROTOCOL_SCHEMA_VERSION
    checks: list[ProtocolCheckSpec] = Field(default_factory=list, max_length=MAX_CHECKS_PER_FILE)

    @model_validator(mode="after")
    def _unique(self) -> ProtocolSpecFile:
        ids = [c.id for c in self.checks]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate protocol check ids in spec file")
        return self


class AsyncSpecFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str = PROTOCOL_SCHEMA_VERSION
    checks: list[AsyncCheckSpec] = Field(default_factory=list, max_length=MAX_CHECKS_PER_FILE)

    @model_validator(mode="after")
    def _unique(self) -> AsyncSpecFile:
        ids = [c.id for c in self.checks]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate async check ids in spec file")
        return self


def _parse_spec_document(raw: bytes, *, kind: str) -> dict[str, Any]:
    if not raw or len(raw) > MAX_SPEC_FILE_BYTES:
        raise ValueError(f"{kind} spec file is empty or exceeds 2 MiB")
    text = raw.decode("utf-8-sig")  # PowerShell Set-Content -Encoding utf8 writes a BOM
    stripped = text.lstrip()
    if stripped.startswith(("{", "[")):
        document = json.loads(text)
    else:
        import yaml

        document = yaml.safe_load(text)
    if isinstance(document, list):
        document = {"checks": document}
    if not isinstance(document, dict):
        raise ValueError(f"{kind} spec file must contain a mapping or a list of checks")
    _check_no_secret_fields(document, f"{kind} spec")
    return document


def load_protocol_spec_file(path: Path, *, source_root: Path) -> dict[str, Any]:
    """Load + validate one protocol spec file inside the project (hash-bound)."""
    return _load_spec_file(path, source_root=source_root, kind="protocol")


def load_async_spec_file(path: Path, *, source_root: Path) -> dict[str, Any]:
    return _load_spec_file(path, source_root=source_root, kind="async")


def _load_spec_file(path: Path, *, source_root: Path, kind: str) -> dict[str, Any]:
    root = Path(source_root).resolve()
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = root / candidate
    candidate = candidate.resolve()
    if root not in candidate.parents or not candidate.is_file():
        raise ValueError(
            f"{kind} spec file must be a file inside the project: {path} "
            "(spec files are hash-bound like OpenAPI specs)"
        )
    if candidate.suffix.lower() not in {".json", ".yaml", ".yml"}:
        raise ValueError(f"{kind} spec file must be .json/.yaml/.yml: {candidate.name}")
    raw = candidate.read_bytes()
    document = _parse_spec_document(raw, kind=kind)
    model = ProtocolSpecFile if kind == "protocol" else AsyncSpecFile
    parsed = model.model_validate(document)
    if not parsed.checks:
        raise ValueError(f"{kind} spec file contains no checks: {candidate.name}")
    return {
        "file": candidate.relative_to(root).as_posix(),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "checks": [c.model_dump() for c in parsed.checks],
    }


def merge_spec_payloads(payloads: list[dict[str, Any]], *, kind: str) -> dict[str, Any] | None:
    """Merge loaded spec files into one hash-bound manifest payload."""
    if not payloads:
        return None
    checks: list[dict[str, Any]] = []
    seen: set[str] = set()
    for payload in payloads:
        for check in payload["checks"]:
            if check["id"] in seen:
                raise ValueError(f"duplicate {kind} check id across spec files: {check['id']}")
            seen.add(check["id"])
            checks.append(check)
    if len(checks) > MAX_CHECKS_PER_FILE:
        raise ValueError(f"too many {kind} checks (cap {MAX_CHECKS_PER_FILE})")
    return {
        "schema_version": PROTOCOL_SCHEMA_VERSION,
        "files": [{"file": p["file"], "sha256": p["sha256"]} for p in payloads],
        "checks": checks,
    }


def validate_spec_targets(
    payload: dict[str, Any] | None,
    *,
    kind: str,
    allowed_targets: list[str],
    sidecar_mode: bool,
) -> None:
    """Reject absolute targets outside the approved allowlist.

    In sidecar (sandbox) mode any absolute external target is rejected —
    checks reach only the app sidecar / approved target, like mock mode.
    """
    if not payload:
        return
    allowed = {t.rstrip("/").lower() for t in allowed_targets}
    targets: list[tuple[str, str]] = []
    for check in payload.get("checks") or []:
        if kind == "protocol":
            targets.append((check["id"], check.get("target") or ""))
            if check.get("wsdl_target"):
                targets.append((check["id"], check["wsdl_target"]))
        else:
            spec = AsyncCheckSpec.model_validate(check)
            targets.extend((check["id"], t) for t in spec.http_targets)
    for check_id, target in targets:
        origin = target_origin(target)
        if origin is None:
            continue
        host = urlsplit(target).hostname or ""
        if sidecar_mode and host.lower() not in {"sidecar", "localhost", "127.0.0.1"}:
            raise ValueError(
                f"{kind} check {check_id!r} target {target!r} is external; "
                "in sidecar mode protocol/async checks may only reach the "
                "app sidecar (external/production targets are rejected)"
            )
        if is_production_looking_host(host):
            raise ValueError(
                f"{kind} check {check_id!r} target host {host!r} looks like "
                "production; production targets are rejected"
            )
        if allowed and origin.lower() not in allowed:
            raise ValueError(
                f"{kind} check {check_id!r} target origin {origin!r} is not in "
                f"the approved target allowlist {sorted(allowed)}"
            )


def assertion_result(
    name: str, passed: bool, *, expected: Any = None, actual: Any = None, message: str = ""
) -> dict[str, Any]:
    return {
        "name": name,
        "passed": bool(passed),
        "expected": _truncate(expected),
        "actual": _truncate(actual),
        "message": message[:1024],
    }


def _truncate(value: Any, limit: int = 1024) -> Any:
    if isinstance(value, str):
        return value[:limit]
    if isinstance(value, (dict, list)):
        text = json.dumps(value, default=str)
        return value if len(text) <= limit else text[:limit] + "…"
    return value


def dotted_get(data: Any, path: str) -> tuple[bool, Any]:
    """Resolve ``a.b.0.c`` against nested dict/list data."""
    current = data
    for part in str(path).split("."):
        if part == "":
            continue
        if isinstance(current, dict) and part in current:
            current = current[part]
        elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            return False, None
    return True, current


def evaluate_value_assertions(
    data: Any, assertions: list[ValueAssertion], *, prefix: str = ""
) -> list[dict[str, Any]]:
    results = []
    for assertion in assertions:
        found, actual = dotted_get(data, assertion.path)
        name = f"{prefix}{assertion.path}"
        if assertion.exists is not None:
            passed = found == assertion.exists
            results.append(assertion_result(
                name, passed, expected=f"exists={assertion.exists}",
                actual=actual if found else "(missing)",
                message="" if passed else f"{assertion.path} existence mismatch",
            ))
        elif assertion.contains is not None:
            passed = found and assertion.contains in (
                actual if isinstance(actual, str) else json.dumps(actual, default=str)
            )
            results.append(assertion_result(
                name, passed, expected=f"contains {assertion.contains!r}", actual=actual,
                message="" if passed else f"{assertion.path} does not contain expected text",
            ))
        else:
            passed = found and actual == assertion.equals
            results.append(assertion_result(
                name, passed, expected=assertion.equals, actual=actual if found else "(missing)",
                message="" if passed else f"{assertion.path} value mismatch",
            ))
    return results


def finalize_check_result(
    spec: _BaseCheck,
    *,
    kind: str,
    assertions: list[dict[str, Any]],
    duration_seconds: float,
    evidence: dict[str, Any] | None = None,
    first_error: str | None = None,
    unsupported_reason: str | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Normalize one check outcome; inferred-unconfirmed can never pass."""
    if unsupported_reason:
        status = "unsupported"
    elif first_error:
        status = "error"
    elif not assertions:
        status = "inconclusive"
        first_error = first_error or "check produced no assertions (nothing was verified)"
    elif all(a["passed"] for a in assertions):
        status = "passed" if spec.oracle_authoritative else "inconclusive"
    else:
        # A failed inferred expectation is also not a verdict: the oracle
        # itself is unconfirmed, so neither Passed nor Failed is assigned.
        status = "failed" if spec.oracle_authoritative else "inconclusive"
    result: dict[str, Any] = {
        "id": spec.id,
        "name": spec.name,
        "kind": kind,
        "status": status,
        "expected_source": spec.expected_source,
        "expected_confirmed": spec.expected_confirmed,
        "case_id": spec.case_id,
        "duration_seconds": round(max(duration_seconds, 0.0), 3),
        "assertions": assertions,
        "evidence": evidence or {},
        "first_error": (first_error or "")[:2048] or None,
        "unsupported_reason": unsupported_reason,
    }
    if status == "inconclusive" and not spec.oracle_authoritative:
        result["first_error"] = result["first_error"] or (
            "expected result is inferred and not user-confirmed; "
            "confirm it before this check can pass or fail"
        )
    if extra:
        result.update(extra)
    return result


def aggregate_results(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Overall raw outcome for one protocol/async check group."""
    statuses = [r["status"] for r in results]
    if not results:
        raw = "no_tests_collected"
    elif "error" in statuses:
        raw = "error"
    elif "failed" in statuses:
        raw = "failed"
    elif all(s == "passed" for s in statuses):
        raw = "passed"
    elif all(s == "unsupported" for s in statuses):
        raw = "unsupported"
    else:
        raw = "inconclusive"
    first_error = next(
        (r.get("first_error") or r.get("unsupported_reason") for r in results
         if r["status"] in {"error", "unsupported", "inconclusive"}
         and (r.get("first_error") or r.get("unsupported_reason"))),
        None,
    )
    failed_names = [r["id"] for r in results if r["status"] == "failed"]
    # Name the first failed assertion, not just the check id (manual
    # M5c: "failed checks: ws-echo" gave no clue which expectation
    # missed).  Bounded so the summary line stays readable.
    failed_detail = ""
    for result in results:
        if result["status"] != "failed":
            continue
        for assertion in result.get("assertions") or []:
            if assertion.get("passed"):
                continue
            detail = assertion.get("message") or (
                f"expected {assertion.get('expected')!r}, "
                f"actual {assertion.get('actual')!r}"
            )
            failed_detail = (
                f"{result['id']}: {assertion.get('name')}: {detail}"
            )[:512]
            break
        if failed_detail:
            break
    return {
        "raw_outcome": raw,
        "tests_total": len(results),
        "tests_executed": sum(1 for s in statuses if s in {"passed", "failed"}),
        "passed_count": statuses.count("passed"),
        "failed_count": statuses.count("failed"),
        "error_count": statuses.count("error"),
        "skipped_count": statuses.count("unsupported"),
        # An environment Error must not be hidden behind failed-check
        # names (manual M5c: DNS error masked as "failed checks:
        # ws-auth").  Lead with the error, keep failed names visible.
        "failure_reason": (
            (
                first_error
                + (f" (also failed checks: {', '.join(failed_names)})"
                   if failed_names else "")
            )
            if "error" in statuses and first_error
            else (
                f"failed checks: {', '.join(failed_names)}"
                + (f" ({failed_detail})" if failed_detail else "")
            ) if failed_names
            else (first_error or "")
        ),
    }
