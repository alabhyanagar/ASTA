"""M5c step 8: gRPC reflection listing + unary (fake-tested, not live)."""

from __future__ import annotations

from pathlib import Path

from asta.protocols.grpc_execution import (
    GrpcReflectionClient,
    ReflectionUnavailable,
    _field_bytes,
    encode_reflection_request,
    parse_reflection_response,
    run_grpc_check,
)
from asta.protocols.models import ProtocolCheckSpec


class _Ctx:
    base_url = "http://sidecar:50051"

    def check_target_allowed(self, url: str) -> None:
        assert "sidecar" in url

    def auth_headers(self) -> dict[str, str]:
        return {"Authorization": "Bearer test-value"}


class _FakeClient:
    def __init__(self, *, services=None, status="OK", response=None,
                 detail="", unavailable=False) -> None:
        self.services = services or ["calc.Calculator"]
        self.status = status
        self.response = response
        self.detail = detail
        self.unavailable = unavailable
        self.metadata: list[tuple[str, str]] = []

    def list_services(self, timeout: float) -> list[str]:
        if self.unavailable:
            raise ReflectionUnavailable("reflection not enabled (UNIMPLEMENTED)")
        return list(self.services)

    def call_unary(self, service, method, request, *, timeout, metadata):  # type: ignore[no-untyped-def]
        self.metadata = list(metadata)
        if self.unavailable:
            raise ReflectionUnavailable("reflection not enabled (UNIMPLEMENTED)")
        return self.status, self.response, self.detail


def _factory(client: _FakeClient):  # type: ignore[no-untyped-def]
    return {"grpc_client": lambda address, *, secure, timeout: client}


def test_reflection_wire_codec() -> None:
    request = encode_reflection_request("list_services")
    assert request == b"\x3a\x00"  # field 7, length 0
    # list_services_response { service { name: "calc.Calculator" } }
    service = _field_bytes(1, b"calc.Calculator")
    response = _field_bytes(6, _field_bytes(1, service))
    parsed = parse_reflection_response(response)
    assert parsed["services"] == ["calc.Calculator"]
    # error_response { code: 12, message: "no reflection" }
    error = b"\x08\x0c" + _field_bytes(2, b"no reflection")
    parsed = parse_reflection_response(_field_bytes(7, error))
    assert parsed["error"] == {"code": 12, "message": "no reflection"}


def test_reflection_client_over_fake_channel() -> None:
    service = _field_bytes(1, b"calc.Calculator")
    payload = _field_bytes(6, _field_bytes(1, service))

    class _Channel:
        def stream_stream(self, method, **_kwargs):  # type: ignore[no-untyped-def]
            assert "ServerReflectionInfo" in method
            return lambda requests, timeout=None: iter([payload])

    client = GrpcReflectionClient(_Channel())
    assert client.list_services(5.0) == ["calc.Calculator"]


def test_listing_and_unary_assertions() -> None:
    listing = ProtocolCheckSpec(
        id="g1", name="list", protocol="grpc",
        expect_services=["calc.Calculator"])
    result = run_grpc_check(_Ctx(), listing, clients=_factory(_FakeClient()))
    assert result["status"] == "passed", result
    assert result["evidence"]["live_verified"] is False

    unary = ProtocolCheckSpec(
        id="g2", name="add", protocol="grpc",
        grpc_service="calc.Calculator", grpc_method="Add",
        request={"a": 2, "b": 3},
        assertions=[{"path": "result", "equals": 5}])
    fake = _FakeClient(response={"result": 5})
    result = run_grpc_check(_Ctx(), unary, clients=_factory(fake))
    assert result["status"] == "passed", result
    # Credential travels as lowercase metadata, never in evidence.
    assert fake.metadata == [("authorization", "Bearer test-value")]
    assert "test-value" not in str(result["evidence"])


def test_expected_error_status_and_reflection_unavailable() -> None:
    check = ProtocolCheckSpec(
        id="g3", name="missing", protocol="grpc",
        grpc_service="calc.Calculator", grpc_method="Get",
        expect_grpc_status="NOT_FOUND")
    fake = _FakeClient(status="NOT_FOUND", response=None, detail="no such id")
    result = run_grpc_check(_Ctx(), check, clients=_factory(fake))
    assert result["status"] == "passed", result

    listing = ProtocolCheckSpec(id="g4", name="list", protocol="grpc")
    result = run_grpc_check(
        _Ctx(), listing, clients=_factory(_FakeClient(unavailable=True)))
    assert result["status"] == "unsupported"
    assert "reflection" in result["unsupported_reason"]


def test_missing_grpcio_diagnosable_and_dockerfile_pin() -> None:
    # Host venv has no grpcio: default client must say rebuild, not crash raw.
    check = ProtocolCheckSpec(id="g5", name="list", protocol="grpc")
    result = run_grpc_check(_Ctx(), check)
    assert result["status"] == "error"
    assert "docker build -t asta-worker:1.0" in result["first_error"]
    dockerfile = Path("asta/worker/Dockerfile").read_text(encoding="utf-8")
    assert "grpcio==1.68.1" in dockerfile
