"""gRPC check execution (M5c step 8) — NOT live-verified.

Reflection-based service listing + unary calls via pinned ``grpcio``
in the worker image. The reflection protocol is spoken with a small
wire codec (no extra reflection package); descriptors returned by the
server build dynamic messages, so no user code is compiled or run.
Streaming methods are labelled unsupported, never silently passed.
"""

from __future__ import annotations

import json
import time
from typing import Any
from urllib.parse import urlsplit

from asta.protocols.models import (
    MAX_PAYLOAD_BYTES,
    ProtocolCheckSpec,
    assertion_result,
    evaluate_value_assertions,
    finalize_check_result,
)

REFLECTION_METHOD = (
    "/grpc.reflection.v1alpha.ServerReflection/ServerReflectionInfo"
)
MAX_SERVICES = 200
MAX_DESCRIPTOR_FILES = 64


class ReflectionUnavailable(Exception):
    """Server does not expose gRPC reflection."""


def _varint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _field_bytes(number: int, payload: bytes) -> bytes:
    return _varint((number << 3) | 2) + _varint(len(payload)) + payload


def encode_reflection_request(kind: str, value: str = "") -> bytes:
    """ServerReflectionRequest: 3=file_by_filename,
    4=file_containing_symbol, 7=list_services."""
    field = {"file_by_filename": 3, "file_containing_symbol": 4,
             "list_services": 7}[kind]
    return _field_bytes(field, value.encode())


def _read_varint(data: bytes, pos: int) -> tuple[int, int]:
    result = 0
    shift = 0
    while pos < len(data):
        byte = data[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, pos
        shift += 7
    raise ValueError("truncated varint in reflection response")


def _parse_fields(data: bytes) -> list[tuple[int, int, Any]]:
    fields: list[tuple[int, int, Any]] = []
    pos = 0
    while pos < len(data):
        tag, pos = _read_varint(data, pos)
        number, wire = tag >> 3, tag & 7
        if wire == 0:
            value, pos = _read_varint(data, pos)
        elif wire == 2:
            length, pos = _read_varint(data, pos)
            value = data[pos:pos + length]
            pos += length
            if len(value) != length:
                raise ValueError("truncated reflection response")
        elif wire == 5:
            value, pos = data[pos:pos + 4], pos + 4
        elif wire == 1:
            value, pos = data[pos:pos + 8], pos + 8
        else:
            raise ValueError(f"unsupported wire type {wire} in reflection")
        fields.append((number, wire, value))
    return fields


def parse_reflection_response(data: bytes) -> dict[str, Any]:
    """Parse ServerReflectionResponse into services/files/error."""
    out: dict[str, Any] = {"services": [], "files": [], "error": None}
    for number, _wire, value in _parse_fields(data):
        if number == 4 and isinstance(value, bytes):
            for sub_no, _w, sub in _parse_fields(value):
                if sub_no == 1 and isinstance(sub, bytes):
                    out["files"].append(sub)
        elif number == 6 and isinstance(value, bytes):
            for sub_no, _w, sub in _parse_fields(value):
                if sub_no == 1 and isinstance(sub, bytes):
                    for name_no, _w2, name in _parse_fields(sub):
                        if name_no == 1 and isinstance(name, bytes):
                            out["services"].append(
                                name.decode(errors="replace"))
        elif number == 7 and isinstance(value, bytes):
            code, message = 0, ""
            for sub_no, _w, sub in _parse_fields(value):
                if sub_no == 1 and isinstance(sub, int):
                    code = sub
                elif sub_no == 2 and isinstance(sub, bytes):
                    message = sub.decode(errors="replace")
            out["error"] = {"code": code, "message": message}
    return out


class GrpcReflectionClient:
    """Real client over a grpcio channel (worker image only)."""

    def __init__(self, channel: Any, *, grpc_module: Any = None) -> None:
        self._channel = channel
        self._grpc = grpc_module

    def _reflect(self, kind: str, value: str,
                 timeout: float) -> dict[str, Any]:
        call = self._channel.stream_stream(
            REFLECTION_METHOD,
            request_serializer=lambda b: b,
            response_deserializer=lambda b: b,
        )
        try:
            responses = list(call(
                iter([encode_reflection_request(kind, value)]),
                timeout=timeout,
            ))
        except Exception as exc:
            code = ""
            code_fn = getattr(exc, "code", None)
            if callable(code_fn):
                try:
                    code = str(code_fn().name)
                except Exception:
                    code = ""
            if code in {"UNIMPLEMENTED", "NOT_FOUND"}:
                raise ReflectionUnavailable(
                    "gRPC reflection is not enabled on the target "
                    f"({code}); enable server reflection or the check "
                    "cannot verify services/methods"
                ) from exc
            raise
        if not responses:
            raise ReflectionUnavailable(
                "gRPC reflection returned no response")
        parsed = parse_reflection_response(responses[0])
        if parsed["error"]:
            err = parsed["error"]
            raise ReflectionUnavailable(
                f"gRPC reflection error {err['code']}: {err['message']}")
        return parsed

    def list_services(self, timeout: float) -> list[str]:
        parsed = self._reflect("list_services", "", timeout)
        return list(parsed["services"])[:MAX_SERVICES]

    def _descriptor_pool(self, service: str, timeout: float) -> Any:
        from google.protobuf import descriptor_pb2, descriptor_pool

        pool = descriptor_pool.DescriptorPool()
        pending: list[bytes] = list(
            self._reflect(
                "file_containing_symbol", service, timeout)["files"])
        seen: set[str] = set()
        fetched = 0
        while pending:
            raw = pending.pop(0)
            proto = descriptor_pb2.FileDescriptorProto()
            proto.ParseFromString(raw)
            if proto.name in seen:
                continue
            missing = [d for d in proto.dependency if d not in seen]
            if missing:
                if fetched >= MAX_DESCRIPTOR_FILES:
                    raise ReflectionUnavailable(
                        "gRPC descriptor dependency cap exceeded")
                for dep in missing:
                    fetched += 1
                    pending.extend(self._reflect(
                        "file_by_filename", dep, timeout)["files"])
                pending.append(raw)
                continue
            pool.AddSerializedFile(raw)
            seen.add(proto.name)
        return pool

    def call_unary(
        self, service: str, method: str, request: dict[str, Any],
        *, timeout: float, metadata: list[tuple[str, str]],
    ) -> tuple[str, dict[str, Any] | None, str]:
        from google.protobuf import json_format, message_factory

        pool = self._descriptor_pool(service, timeout)
        try:
            service_desc = pool.FindServiceByName(service)
        except KeyError as exc:
            raise ReflectionUnavailable(
                f"gRPC service {service!r} not found via reflection"
            ) from exc
        method_desc = None
        for candidate in service_desc.methods:
            if candidate.name == method:
                method_desc = candidate
                break
        if method_desc is None:
            raise ReflectionUnavailable(
                f"gRPC method {service}/{method} not found via reflection")
        if method_desc.client_streaming or method_desc.server_streaming:
            raise ReflectionUnavailable(
                f"gRPC method {service}/{method} is streaming; ASTA "
                "verifies unary methods only")
        request_cls = message_factory.GetMessageClass(
            method_desc.input_type)
        response_cls = message_factory.GetMessageClass(
            method_desc.output_type)
        request_msg = json_format.ParseDict(request or {}, request_cls())
        call = self._channel.unary_unary(
            f"/{service}/{method}",
            request_serializer=lambda m: m.SerializeToString(),
            response_deserializer=response_cls.FromString,
        )
        try:
            response = call(request_msg, timeout=timeout,
                            metadata=metadata or None)
        except Exception as exc:
            code_fn = getattr(exc, "code", None)
            details_fn = getattr(exc, "details", None)
            if callable(code_fn):
                try:
                    status = str(code_fn().name)
                except Exception:
                    status = "UNKNOWN"
                detail = (
                    str(details_fn() or "")
                    if callable(details_fn) else "")
                return status, None, detail[:1024]
            raise
        return "OK", json_format.MessageToDict(
            response, preserving_proto_field_name=True), ""


def _default_client(address: str, *, secure: bool, timeout: float) -> Any:
    try:
        import grpc
    except ImportError as exc:
        raise RuntimeError(
            "grpcio client is not installed in the worker image; "
            "rebuild it: docker build -t asta-worker:1.0 "
            "-f asta/worker/Dockerfile ."
        ) from exc
    options = [
        ("grpc.max_send_message_length", MAX_PAYLOAD_BYTES),
        ("grpc.max_receive_message_length", MAX_PAYLOAD_BYTES),
    ]
    if secure:
        channel = grpc.secure_channel(
            address, grpc.ssl_channel_credentials(), options=options)
    else:
        channel = grpc.insecure_channel(address, options=options)
    return GrpcReflectionClient(channel, grpc_module=grpc)


def grpc_address(base_url: str, target: str) -> tuple[str, bool, str]:
    """Derive host:port + TLS flag from approved base/target URLs."""
    from asta.worker.protocol_worker import resolve_target_url

    url = resolve_target_url(base_url, target)
    parsed = urlsplit(url)
    scheme = (parsed.scheme or "http").lower()
    secure = scheme in {"grpcs", "https"}
    host = parsed.hostname or ""
    if not host:
        raise ValueError(f"gRPC target {target!r} has no host")
    port = parsed.port or (443 if secure else 80)
    return f"{host}:{port}", secure, url


def run_grpc_check(ctx: Any, check: ProtocolCheckSpec, *,
                   clients: Any = None) -> dict:
    started = time.monotonic()
    assertions: list[dict[str, Any]] = []
    evidence: dict[str, Any] = {
        "target": check.target, "live_verified": False}
    try:
        if len(json.dumps(check.request or {}).encode()) > MAX_PAYLOAD_BYTES:
            raise ValueError("grpc request exceeds 64 KiB cap")
        address, secure, url = grpc_address(ctx.base_url, check.target)
        ctx.check_target_allowed(url)
        evidence["address"] = address
        factory = (clients or {}).get("grpc_client") or _default_client
        client = factory(address, secure=secure,
                         timeout=float(check.timeout_seconds))
        metadata: list[tuple[str, str]] = []
        for name, value in (ctx.auth_headers() or {}).items():
            metadata.append((str(name).lower(), str(value)))
        timeout = float(check.timeout_seconds)

        if not check.grpc_service:
            services = client.list_services(timeout)
            evidence["services"] = list(services)[:MAX_SERVICES]
            if check.expect_services:
                missing = [s for s in check.expect_services
                           if s not in services]
                assertions.append(assertion_result(
                    "grpc_services", not missing,
                    expected=list(check.expect_services),
                    actual=list(services),
                    message="" if not missing else
                    f"missing services: {', '.join(missing)}",
                ))
            else:
                assertions.append(assertion_result(
                    "grpc_services_listed", bool(services),
                    expected="at least one service via reflection",
                    actual=list(services),
                    message="" if services
                    else "reflection listed no services",
                ))
            return finalize_check_result(
                check, kind="grpc", assertions=assertions,
                evidence=evidence,
                duration_seconds=time.monotonic() - started,
            )

        status, response, detail = client.call_unary(
            check.grpc_service, check.grpc_method or "",
            dict(check.request or {}), timeout=timeout, metadata=metadata,
        )
        evidence["grpc_status"] = status
        if detail:
            evidence["grpc_detail"] = detail[:512]
        if response is not None:
            evidence["response_excerpt"] = json.dumps(
                response, default=str)[:2048]
        expected_status = (check.expect_grpc_status or "OK").upper()
        assertions.append(assertion_result(
            "grpc_status", status.upper() == expected_status,
            expected=expected_status, actual=status,
            message="" if status.upper() == expected_status else
            f"gRPC status {status} != expected {expected_status}"
            + (f": {detail}" if detail else ""),
        ))
        if check.assertions:
            if response is None:
                assertions.append(assertion_result(
                    "grpc_response", False,
                    expected="response message for field assertions",
                    actual=f"status {status}",
                    message="no response message to assert fields against",
                ))
            else:
                assertions.extend(
                    evaluate_value_assertions(response, check.assertions))
        return finalize_check_result(
            check, kind="grpc", assertions=assertions, evidence=evidence,
            duration_seconds=time.monotonic() - started,
        )
    except ReflectionUnavailable as exc:
        return finalize_check_result(
            check, kind="grpc", assertions=assertions, evidence=evidence,
            duration_seconds=time.monotonic() - started,
            unsupported_reason=str(exc),
        )
    except Exception as exc:
        return finalize_check_result(
            check, kind="grpc", assertions=assertions, evidence=evidence,
            duration_seconds=time.monotonic() - started,
            first_error=f"{type(exc).__name__}: {exc}",
        )
