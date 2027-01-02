"""M5c step 4: WebSocket worker with fake transport + caps."""

from __future__ import annotations

import json
from pathlib import Path

from asta.protocols.models import ProtocolCheckSpec
from asta.protocols.websocket_execution import run_websocket_check, ws_url
from asta.worker.protocol_worker import WorkerContext


def _ctx():
    spec = {
        "adapter_id": "protocol_adapter",
        "target_url": "http://sidecar:8000/",
        "network_policy": {"enabled": True,
                           "allowed_targets": ["http://sidecar:8000"],
                           "allow_private_targets": True},
        "credential_settings": {"header": "Authorization", "prefix": "Bearer "},
    }
    return WorkerContext(spec, "token-123", env={})


def _ws(**kw):
    base = {"id": "ws1", "name": "echo", "protocol": "websocket",
            "target": "/ws/echo", "messages": [{"type": "ping"}],
            "expect_message_contains": ["pong"], "timeout_seconds": 5}
    return ProtocolCheckSpec.model_validate({**base, **kw})


class FakeConn:
    def __init__(self, replies):
        self.replies = list(replies)
        self.sent = []
        self.close_code = 1000

    def send(self, raw):
        self.sent.append(raw)

    def recv(self, timeout=None):
        if not self.replies:
            raise TimeoutError("no reply")
        return self.replies.pop(0)

    def close(self):
        self.close_code = 1000


def test_ws_exchange_and_close_code() -> None:
    seen = {}

    def connect(url, *, headers, subprotocols, timeout):
        seen["url"] = url
        seen["headers"] = headers
        return FakeConn([json.dumps({"type": "pong"})])

    result = run_websocket_check(
        _ctx(), _ws(expect_close_code=1000,
                    expect_messages=[{"path": "0.type", "equals": "pong"}]),
        clients={"websocket_connect": connect})
    assert result["status"] == "passed", result
    assert seen["url"] == "ws://sidecar:8000/ws/echo"
    assert seen["headers"]["Authorization"] == "Bearer token-123"
    assert ws_url("https://example.com/", "/ws") == "wss://example.com/ws"


def test_ws_timeout_is_failed_with_evidence() -> None:
    def connect(url, *, headers, subprotocols, timeout):
        return FakeConn([])

    result = run_websocket_check(_ctx(), _ws(), clients={"websocket_connect": connect})
    assert result["status"] == "failed"
    assert any("no reply contained" in a["message"] for a in result["assertions"])


def test_ws_auth_rejection() -> None:
    class Rejected(Exception):
        code = 1008

    def connect(url, *, headers, subprotocols, timeout):
        assert headers == {}
        raise Rejected("policy violation")

    result = run_websocket_check(
        _ctx(), _ws(messages=[], expect_message_contains=[],
                    expect_auth_rejection=True),
        clients={"websocket_connect": connect})
    assert result["status"] == "passed", result

    def accepts(url, *, headers, subprotocols, timeout):
        return FakeConn([])

    result = run_websocket_check(
        _ctx(), _ws(messages=[], expect_message_contains=[],
                    expect_auth_rejection=True),
        clients={"websocket_connect": accepts})
    assert result["status"] == "failed"
    assert "accepted" in result["assertions"][0]["message"]


def test_ws_caps_and_dockerfile_pin() -> None:
    dockerfile = Path("asta/worker/Dockerfile").read_text()
    assert "websockets==13.1" in dockerfile
    # Model cap: >20 messages rejected before execution.
    try:
        _ws(messages=["x"] * 21)
        raise AssertionError("expected cap rejection")
    except ValueError as exc:
        assert "messages" in str(exc)
