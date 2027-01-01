"""Approval-bound mock plan config + plan-time validation (M5b step 6)."""

from __future__ import annotations

import re
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from asta.mocks.models import (
    ExpectedCall,
    MockBundle,
    MockStub,
    dns_name_for_service,
    env_var_for_service,
    validate_service_name,
)

MOCK_ELIGIBLE_CAPABILITIES = frozenset({
    "pytest_integration", "pytest_system", "jest_integration",
    "httpx_api_assert", "schemathesis_api",
})
_INTERNAL_HOSTS = {"sidecar", "localhost", "127.0.0.1"}


def is_internal_target(url: str | None) -> bool:
    if not url:
        return True
    host = (urlsplit(str(url)).hostname or "").lower()
    return host in _INTERNAL_HOSTS or host.startswith("mock-")


def reject_external_mock_targets(
    *, target_url: str | None, allowed_targets: list[str] | None = None
) -> None:
    """Mocks are sandbox-only: no production/external target in mock mode."""
    for url in [target_url, *(allowed_targets or [])]:
        if url and not is_internal_target(url):
            raise ValueError(
                f"Mock mode rejects external/production target {url!r}; "
                "mocks run only inside the isolated sandbox network with "
                "egress disabled. Remove --target-url or point it at the "
                "internal mock (http://mock-<service>:8080/)."
            )


def parse_expected_call(text: str, *, default_service: str) -> ExpectedCall:
    """Parse '[service] METHOD /path [xN]' e.g. 'default GET /health x2'."""
    parts = str(text).strip().split()
    service, min_count = default_service, 1
    if parts and re.fullmatch(r"x\d+", parts[-1]):
        min_count = int(parts.pop()[1:])
    if len(parts) == 3:
        service, method, path = parts
    elif len(parts) == 2:
        method, path = parts
    else:
        raise ValueError(
            f"Invalid --mock-expect {text!r}; use \"[service] METHOD /path "
            "[xN]\", e.g. --mock-expect \"GET /health\" or "
            "--mock-expect \"payments POST /charge x2\"."
        )
    return ExpectedCall(service=service, method=method, path_pattern=path,
                        min_count=min_count)


class MockPlanConfig(BaseModel):
    """Hash-bound mock binding embedded in plan provenance + check specs."""

    model_config = ConfigDict(extra="forbid")

    requires_mocks: list[str] = Field(default_factory=list)
    runtime: Literal["builtin", "wiremock"] = "builtin"
    expected_calls: list[ExpectedCall] = Field(default_factory=list)
    stubs: list[MockStub] = Field(default_factory=list)
    approved_hash: str = ""
    egress_disabled: bool = True

    @field_validator("requires_mocks")
    @classmethod
    def _services(cls, values: list[str]) -> list[str]:
        out: list[str] = []
        for value in values or []:
            name = validate_service_name(value)
            if name not in out:
                out.append(name)
        return sorted(out)

    @model_validator(mode="after")
    def _validate(self) -> MockPlanConfig:
        if not self.requires_mocks:
            raise ValueError("requires_mocks must name at least one service")
        if not self.egress_disabled:
            raise ValueError("mock mode requires egress_disabled=True")
        for service in self.requires_mocks:
            approved = [s for s in self.stubs
                        if s.service == service and s.status == "approved"]
            if not approved:
                raise ValueError(
                    f"No approved mock stubs for service '{service}'; run "
                    "'asta mocks generate <project>' then "
                    "'asta mocks approve <project> --all'."
                )
        for stub in self.stubs:
            if stub.status != "approved":
                raise ValueError(
                    f"Mock stub {stub.id} is '{stub.status}', not approved; "
                    "only approved stubs can be bound into a plan."
                )
            if stub.service not in self.requires_mocks:
                raise ValueError(
                    f"Mock stub {stub.id} service '{stub.service}' is not "
                    "in requires_mocks."
                )
        for expected in self.expected_calls:
            if expected.service not in self.requires_mocks:
                raise ValueError(
                    f"Expected call service '{expected.service}' is not in "
                    "requires_mocks."
                )
        return self

    def env_for_checks(self) -> dict[str, str]:
        return {
            env_var_for_service(service):
                f"http://{dns_name_for_service(service)}:8080"
            for service in self.requires_mocks
        }

    def stubs_for(self, service: str) -> list[MockStub]:
        return [s for s in self.stubs if s.service == service]


def build_mock_plan_config(
    bundle: MockBundle | None,
    *,
    requires_mocks: list[str],
    runtime: str = "builtin",
    expected_calls: list[ExpectedCall] | None = None,
    target_url: str | None = None,
    allowed_targets: list[str] | None = None,
) -> MockPlanConfig:
    reject_external_mock_targets(
        target_url=target_url, allowed_targets=allowed_targets)
    services = sorted({validate_service_name(s) for s in requires_mocks})
    if bundle is None:
        raise ValueError(
            "No mock stubs yet. Run 'asta mocks generate <project>' and "
            "'asta mocks approve <project> --all' before planning with "
            "--requires-mocks."
        )
    stubs = bundle.approved(services)
    config = MockPlanConfig(
        requires_mocks=services,
        runtime=runtime,  # type: ignore[arg-type]
        expected_calls=expected_calls or [],
        stubs=stubs,
        approved_hash=bundle.approved_hash(services),
        egress_disabled=True,
    )
    return config


def wiremock_mappings(stubs: list[MockStub]) -> list[dict[str, Any]]:
    """Convert approved stubs to WireMock mapping JSON (opt-in runtime)."""
    mappings: list[dict[str, Any]] = []
    for stub in stubs:
        url_matcher: dict[str, Any] = (
            {"urlPathPattern": re.sub(r"\{[^}]+\}", "[^/]+", stub.path_pattern)}
            if "{" in stub.path_pattern or "*" in stub.path_pattern
            else {"urlPath": stub.path_pattern}
        )
        mappings.append({
            "name": stub.name,
            "request": {"method": stub.method, **url_matcher},
            "response": {
                "status": stub.response_status,
                "headers": dict(stub.response_headers),
                "jsonBody": stub.response_body,
                **({"fixedDelayMilliseconds": stub.delay_ms}
                   if stub.delay_ms else {}),
            },
        })
    return mappings
