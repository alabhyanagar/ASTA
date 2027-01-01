"""M5c manual fix: ws-echo close-code observation.

The pinned websockets sync client has no ``close_code`` attribute; the
server's close code is only observable from the ConnectionClosed raised
by a recv() that reads the close frame.  The fixture sends the reply
then closes 1000 immediately, so asserting the close code must drain
past the wanted replies.  The step-4 FakeConn carried ``close_code``
and masked this.
"""

from __future__ import annotations

import threading

import pytest

from asta.protocols.models import ProtocolCheckSpec, aggregate_results
from asta.protocols.websocket_execution import run_websocket_check
from asta.worker.protocol_worker import WorkerContext


def _ctx(base_url: str = "http://sidecar:8000/"):
    spec = {
        "adapter_id": "protocol_adapter",
        "target_url": base_url,
        "network_policy": {"enabled": True,
                           "allowed_targets": [base_url.rstrip("/")],
                           "allow_private_targets": True,
                           # Live-server test binds 127.0.0.1.
                           "allow_loopback_targets": True},
        "credential_settings": {"header": "Authorization", "prefix": "Bearer "},
    }
    return WorkerContext(spec, "", env={})


def _echo_spec(**kw):
    base = {"id": "ws-echo", "name": "WebSocket echo",
            "protocol": "websocket", "target": "/ws/echo",
            "messages": ["ping"],
            "expect_message_contains": ["pong:ping"],
            "expect_close_code": 1000, "timeout_seconds": 5}
    return ProtocolCheckSpec.model_validate({**base, **kw})


class _Closed(Exception):
    def __init__(self, code: int) -> None:
        super().__init__(f"received {code}")
        self.code = code


class RealisticConn:
    """Mimics websockets 13.1 sync client: NO close_code attribute."""

    def __init__(self, replies, close_code=None):
        self.replies = list(replies)
        self._close_code = close_code
        self.sent = []

    def send(self, raw):
        self.sent.append(raw)

    def recv(self, timeout=None):
        if self.replies:
            return self.replies.pop(0)
        if self._close_code is not None:
            raise _Closed(self._close_code)
        raise TimeoutError("no reply")

    def close(self):
        pass


def test_ws_echo_reply_then_immediate_close_1000() -> None:
    def connect(url, *, headers, subprotocols, timeout):
        return RealisticConn(["pong:ping"], close_code=1000)

    result = run_websocket_check(
        _ctx(), _echo_spec(), clients={"websocket_connect": connect})
    assert result["status"] == "passed", result
    assert result["evidence"]["replies"] == ["pong:ping"]
    assert result["evidence"]["close_code"] == 1000


def test_ws_close_code_wrong_code_fails_with_detail() -> None:
    def connect(url, *, headers, subprotocols, timeout):
        return RealisticConn(["pong:ping"], close_code=1008)

    result = run_websocket_check(
        _ctx(), _echo_spec(), clients={"websocket_connect": connect})
    assert result["status"] == "failed"
    close_assertion = next(
        a for a in result["assertions"] if a["name"] == "close_code")
    assert "server closed with 1008" in close_assertion["message"]


def test_ws_no_close_frame_fails_with_detail() -> None:
    def connect(url, *, headers, subprotocols, timeout):
        return RealisticConn(["pong:ping"], close_code=None)

    result = run_websocket_check(
        _ctx(), _echo_spec(timeout_seconds=0.5),
        clients={"websocket_connect": connect})
    assert result["status"] == "failed"
    close_assertion = next(
        a for a in result["assertions"] if a["name"] == "close_code")
    assert "no close frame" in close_assertion["message"]


def test_aggregate_failure_reason_names_assertion() -> None:
    def connect(url, *, headers, subprotocols, timeout):
        return RealisticConn(["pong:ping"], close_code=1008)

    result = run_websocket_check(
        _ctx(), _echo_spec(), clients={"websocket_connect": connect})
    aggregate = aggregate_results([result])
    assert aggregate["raw_outcome"] == "failed"
    assert "failed checks: ws-echo" in aggregate["failure_reason"]
    assert "close_code" in aggregate["failure_reason"]
    assert "1008" in aggregate["failure_reason"]


def test_ws_echo_real_websockets_server() -> None:
    """Live check against a fixture-like server (skip if lib absent)."""
    sync_server = pytest.importorskip("websockets.sync.server")

    def handler(ws):
        message = ws.recv()
        ws.send("pong:" + message)
        ws.close(code=1000)

    server = sync_server.serve(handler, "127.0.0.1", 0)
    port = server.socket.getsockname()[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = run_websocket_check(
            _ctx(f"http://127.0.0.1:{port}/"), _echo_spec())
    finally:
        server.shutdown()
    assert result["status"] == "passed", result
    assert result["evidence"]["close_code"] == 1000
