"""Unit tests for safe, bounded, redacted Playwright trace.zip parsing (M4b)."""

from __future__ import annotations

import io
import json
import zipfile

import pytest

from asta.trace_viewer import (
    MAX_TRACE_ZIP_BYTES,
    TraceParseError,
    parse_trace_zip_bytes,
)


def _build_zip(entries: dict[str, bytes], *, compress: int = zipfile.ZIP_DEFLATED) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=compress) as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    return buf.getvalue()


def test_parse_valid_playwright_trace_ndjson_is_deterministic_and_redacted() -> None:
    trace_lines = [
        {
            "type": "before",
            "callId": "call@1",
            "apiName": "page.goto",
            "params": {"url": "https://example.test/login?token=sk-1234567890abcdefghijklmnop"},
            "startTime": 100.0,
        },
        {
            "type": "after",
            "callId": "call@1",
            "endTime": 245.5,
        },
        {
            "type": "before",
            "callId": "call@2",
            "apiName": "locator.click",
            "params": {"selector": "button#submit"},
            "startTime": 250.0,
        },
        {
            "type": "after",
            "callId": "call@2",
            "endTime": 280.0,
            "error": {"message": "Timeout waiting for Authorization: Bearer supersecretvalue123456789"},
        },
        {
            "type": "console",
            "messageType": "error",
            "text": "Unhandled error with api_key=MY_SECRET_KEY_VALUE_99999",
            "location": {"url": "https://example.test/app.js"},
            "time": 260.0,
        },
    ]
    network_lines = [
        {
            "type": "resource-snapshot",
            "snapshot": {
                "request": {
                    "method": "GET",
                    "url": "https://example.test/api/profile",
                    "headers": [
                        {"name": "Authorization", "value": "Bearer leak_token_should_strip"},
                        {"name": "Cookie", "value": "session=abc123"},
                    ],
                },
                "response": {
                    "status": 500,
                    "statusText": "Internal Server Error",
                    "headers": [
                        {"name": "Set-Cookie", "value": "session=rotated"},
                    ],
                },
                "time": 120.0,
            },
        },
        {
            "type": "resource-snapshot",
            "snapshot": {
                "request": {"method": "GET", "url": "https://example.test/static/app.js"},
                "response": {"status": 200, "statusText": "OK"},
                "time": 10.0,
            },
        },
    ]
    raw = _build_zip(
        {
            "trace.network": "\n".join(json.dumps(x) for x in network_lines).encode("utf-8"),
            "trace.trace": "\n".join(json.dumps(x) for x in trace_lines).encode("utf-8"),
        }
    )

    first = parse_trace_zip_bytes(raw, artifact_id="art_0123456789abcdef")
    second = parse_trace_zip_bytes(raw, artifact_id="art_0123456789abcdef")

    assert first.model_dump_json() == second.model_dump_json()
    assert first.event_count == 2
    assert first.truncated is False
    assert first.total_duration_ms == pytest.approx(180.0)
    assert first.events[0].action == "page.goto"
    assert first.events[0].duration_ms == pytest.approx(145.5)
    assert first.events[1].action == "locator.click"
    assert first.events[1].error is not None
    assert "supersecretvalue123456789" not in first.events[1].error
    assert "[REDACTED]" in first.events[1].error
    assert "sk-1234567890abcdefghijklmnop" not in first.model_dump_json()
    assert "MY_SECRET_KEY_VALUE_99999" not in first.model_dump_json()
    assert len(first.console_errors) == 1
    assert len(first.network_errors) == 1
    assert first.network_errors[0].status == 500
    assert "leak_token_should_strip" not in first.model_dump_json()
    assert "session=abc123" not in first.model_dump_json()
    assert "session=rotated" not in first.model_dump_json()


def test_parse_trace_rejects_oversized_archive() -> None:
    oversized = b"0" * (MAX_TRACE_ZIP_BYTES + 1)
    with pytest.raises(TraceParseError, match="exceeds maximum"):
        parse_trace_zip_bytes(oversized, artifact_id="art_0000000000000001")


def test_parse_trace_rejects_path_traversal_member() -> None:
    raw = _build_zip({"../evil.trace": b"{}"})
    with pytest.raises(TraceParseError, match="Unsafe trace archive member"):
        parse_trace_zip_bytes(raw, artifact_id="art_0000000000000002")


def test_parse_trace_rejects_zip_bomb_compression_ratio() -> None:
    huge_payload = b"A" * (600 * 1024)  # compresses > 500x with deflate
    raw = _build_zip({"trace.trace": huge_payload})
    with pytest.raises(TraceParseError, match="compression ratio|uncompressed"):
        parse_trace_zip_bytes(raw, artifact_id="art_0000000000000003")


def test_parse_trace_rejects_too_many_members() -> None:
    entries = {f"m_{i:04d}.txt": b"x" for i in range(501)}
    raw = _build_zip(entries)
    with pytest.raises(TraceParseError, match="member limit"):
        parse_trace_zip_bytes(raw, artifact_id="art_0000000000000004")


def test_parse_trace_truncates_at_max_events_and_preserves_xss_text_as_plain_data() -> None:
    lines = []
    for i in range(10):
        lines.append(
            json.dumps(
                {
                    "type": "before",
                    "callId": f"c{i}",
                    "apiName": f"action.{i}",
                    "params": {"selector": "</script><img src=x onerror=alert(1)>"},
                    "startTime": float(i * 10),
                }
            )
        )
        lines.append(
            json.dumps(
                {"type": "after", "callId": f"c{i}", "endTime": float(i * 10 + 5)}
            )
        )
    raw = _build_zip({"trace.trace": "\n".join(lines).encode("utf-8")})
    summary = parse_trace_zip_bytes(raw, artifact_id="art_0000000000000005", max_events=3)
    assert summary.event_count == 10
    assert len(summary.events) == 3
    assert summary.truncated is True
    assert summary.events[0].selector == "</script><img src=x onerror=alert(1)>"


def test_parse_trace_redacts_userinfo_and_encoded_bearer() -> None:
    lines = [
        {
            "type": "before",
            "callId": "u1",
            "apiName": "page.goto",
            "params": {"url": "https://alice:hunter2@example.test/?session=abc123&x=Bearer%20tokSecret99"},
            "startTime": 1.0,
        },
        {"type": "after", "callId": "u1", "endTime": 2.0},
    ]
    raw = _build_zip({"trace.trace": "\n".join(json.dumps(x) for x in lines).encode("utf-8")})
    summary = parse_trace_zip_bytes(raw, artifact_id="art_0000000000000006")
    serialized = summary.model_dump_json()
    assert "hunter2" not in serialized
    assert "abc123" not in serialized
    assert "tokSecret99" not in serialized
