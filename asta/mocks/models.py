"""Service-mock stub models (M5b step 5).

Stubs are proposals until the user approves them, exactly like use cases
and test cases.  A stub only ever describes a path on an internal sandbox
mock service (``mock-<service>``); absolute/external/production URLs are
rejected at model validation so a stub can never point a test at a real
service.  Response bodies generated from routes/schemas are flagged
``inferred`` and secret-scanned/redacted before storage.  Nothing here
decides pass/fail, with or without AI.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from asta.understand.models import utc_now_iso

MOCKS_SCHEMA_VERSION = "1.0"
HTTP_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")
MockStatus = Literal["proposed", "approved", "rejected", "edited"]
MockSource = Literal["g1_route", "openapi", "manual", "wiremock"]
FaultMode = Literal["none", "timeout", "error_500", "malformed"]

_SLUG_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
# Hosts that must never be a mock target (defence in depth; paths only).
_EXTERNAL_RE = re.compile(r"(?i)(://|^//|^[a-z0-9.-]+\.(com|io|net|org|dev|cloud)\b)")


def validate_service_name(value: str) -> str:
    name = str(value or "").strip().lower().replace(" ", "-")
    if not _SLUG_RE.match(name):
        raise ValueError(
            f"mock service name must be a slug (a-z, 0-9, '-', '_'): {value!r}"
        )
    return name


def env_var_for_service(service: str) -> str:
    """ASTA_MOCK_<NAME>_URL env var injected into the test container."""
    return "ASTA_MOCK_" + re.sub(r"[^A-Z0-9]", "_", service.upper()) + "_URL"


def dns_name_for_service(service: str) -> str:
    return f"mock-{service.replace('_', '-')}"


def validate_mock_path(value: str) -> str:
    raw = str(value or "").strip()
    if not raw.startswith("/") or raw.startswith("//"):
        raise ValueError(
            f"mock path must be an internal path starting with '/': {value!r}"
        )
    if _EXTERNAL_RE.search(raw) or "?" in raw or "#" in raw or "\\" in raw:
        raise ValueError(
            "mock path must not contain a host, scheme, query or fragment; "
            f"mocks are sandbox-only, never external/production: {value!r}"
        )
    if any(part == ".." for part in raw.split("/")):
        raise ValueError(f"mock path must not contain '..': {value!r}")
    return raw if len(raw) == 1 else raw.rstrip("/") or "/"


def path_matches(pattern: str, path: str) -> bool:
    """Match a stub path pattern ({param} / * segments) against a path."""
    pat = [p for p in pattern.split("/") if p != ""]
    got = [p for p in str(path).split("/") if p != ""]
    if len(pat) != len(got):
        # Trailing wildcard consumes the rest.
        if pat and pat[-1] == "*" and len(got) >= len(pat) - 1:
            pat, got = pat[:-1], got[: len(pat) - 1]
        else:
            return False
    for want, actual in zip(pat, got, strict=True):
        if want == "*" or (want.startswith("{") and want.endswith("}")):
            if not actual:
                return False
            continue
        if want != actual:
            return False
    return True


def scan_and_redact(value: Any) -> tuple[Any, list[str]]:
    """Secret-scan a stub body/headers value; return (redacted, findings)."""
    from asta.audit import SecretRedactor

    redacted, paths = SecretRedactor.redact(value)
    return redacted, list(paths)


class MockStub(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    service: str = "default"
    method: str = "GET"
    path_pattern: str
    query_matchers: dict[str, str] = Field(default_factory=dict)
    header_matchers: dict[str, str] = Field(default_factory=dict)
    response_status: int = 200
    response_headers: dict[str, str] = Field(
        default_factory=lambda: {"Content-Type": "application/json"}
    )
    response_body: Any = None
    delay_ms: int = 0
    fault_mode: FaultMode = "none"
    status: MockStatus = "proposed"
    inferred: bool = True
    source: MockSource = "g1_route"
    evidence: str = ""
    redactions: list[str] = Field(default_factory=list)

    @field_validator("service")
    @classmethod
    def _service(cls, value: str) -> str:
        return validate_service_name(value)

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        name = str(value or "").strip().lower()
        if not re.match(r"^[a-z0-9][a-z0-9_-]{0,95}$", name):
            raise ValueError(f"mock stub name must be a slug: {value!r}")
        return name

    @field_validator("method")
    @classmethod
    def _method(cls, value: str) -> str:
        method = str(value or "").strip().upper()
        if method not in HTTP_METHODS:
            raise ValueError(f"unsupported HTTP method {value!r}")
        return method

    @field_validator("path_pattern")
    @classmethod
    def _path(cls, value: str) -> str:
        return validate_mock_path(value)

    @model_validator(mode="after")
    def _validate(self) -> MockStub:
        if not 100 <= self.response_status <= 599:
            raise ValueError("response_status must be 100..599")
        if not 0 <= self.delay_ms <= 30_000:
            raise ValueError("delay_ms must be 0..30000")
        # Secret scan/redaction is applied on every construction path
        # (generation, edit, API, import) so no caller can store a secret.
        body, found = scan_and_redact(self.response_body)
        headers, hfound = scan_and_redact(dict(self.response_headers))
        matchers, mfound = scan_and_redact(dict(self.header_matchers))
        self.response_body = body
        self.response_headers = {str(k): str(v) for k, v in dict(headers).items()}
        self.header_matchers = {str(k): str(v) for k, v in dict(matchers).items()}
        for finding in [*found, *hfound, *mfound]:
            label = f"redacted:{finding}"
            if label not in self.redactions:
                self.redactions.append(label)
        return self

    @property
    def identity(self) -> tuple[str, str, str]:
        return (self.service, self.method, self.path_pattern)

    def matches(self, method: str, path: str, query: dict, headers: dict) -> bool:
        if self.method != str(method).upper() or not path_matches(self.path_pattern, path):
            return False
        for key, want in self.query_matchers.items():
            if str(query.get(key, "")) != want:
                return False
        lowered = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
        return all(lowered.get(k.lower()) == v for k, v in self.header_matchers.items())

    def to_dict(self) -> dict:
        return self.model_dump()


class ExpectedCall(BaseModel):
    """A journal expectation declared in the approved plan (step 6)."""

    model_config = ConfigDict(extra="forbid")

    service: str = "default"
    method: str = "GET"
    path_pattern: str
    min_count: int = 1
    max_count: int | None = None

    @field_validator("service")
    @classmethod
    def _service(cls, value: str) -> str:
        return validate_service_name(value)

    @field_validator("method")
    @classmethod
    def _method(cls, value: str) -> str:
        method = str(value or "").strip().upper()
        if method not in HTTP_METHODS:
            raise ValueError(f"unsupported HTTP method {value!r}")
        return method

    @field_validator("path_pattern")
    @classmethod
    def _path(cls, value: str) -> str:
        return validate_mock_path(value)

    @model_validator(mode="after")
    def _counts(self) -> ExpectedCall:
        if self.min_count < 0 or (self.max_count is not None and self.max_count < self.min_count):
            raise ValueError("expected-call counts are inconsistent")
        return self


class MockBundle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str = MOCKS_SCHEMA_VERSION
    project_id: str | None = None
    stubs: list[MockStub] = Field(default_factory=list)
    generated_at: str = Field(default_factory=utc_now_iso)
    notice: str | None = None

    def get(self, stub_id: str) -> MockStub | None:
        wanted = str(stub_id).strip().lower()
        for stub in self.stubs:
            if stub.id.lower() == wanted or stub.name == wanted:
                return stub
        return None

    def approved(self, services: list[str] | None = None) -> list[MockStub]:
        stubs = [s for s in self.stubs if s.status == "approved"]
        if services:
            wanted = {validate_service_name(s) for s in services}
            stubs = [s for s in stubs if s.service in wanted]
        return sorted(stubs, key=lambda s: (s.service, s.method, s.path_pattern, s.id))

    def services(self) -> list[str]:
        return sorted({s.service for s in self.stubs})

    def approved_hash(self, services: list[str] | None = None) -> str:
        """Deterministic hash of approved stubs (approval binding)."""
        payload = [s.model_dump() for s in self.approved(services)]
        return hashlib.sha256(
            json.dumps(payload, sort_keys=True, default=str).encode()
        ).hexdigest()

    def next_id(self) -> str:
        highest = 0
        for stub in self.stubs:
            match = re.match(r"MOCK-(\d+)$", stub.id)
            if match:
                highest = max(highest, int(match.group(1)))
        return f"MOCK-{highest + 1:03d}"

    def to_dict(self) -> dict:
        return {
            "schema_version": self.schema_version,
            "project_id": self.project_id,
            "generated_at": self.generated_at,
            "notice": self.notice,
            "count": len(self.stubs),
            "approved_count": len(self.approved()),
            "services": self.services(),
            "stubs": [s.to_dict() for s in self.stubs],
        }
