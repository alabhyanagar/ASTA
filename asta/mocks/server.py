"""Built-in HTTP stub server (stdlib only) for the http_mock sidecar.

Runs inside the sandbox network only, serving the approved stubs bound
into the plan.  Every non-admin request is journaled; unstubbed calls
return 404 and are flagged ``unstubbed`` so verification can report
them instead of silently passing.  Admin endpoints (health/journal/
reset) are not journaled.
"""

from __future__ import annotations

import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from asta.mocks.models import MockStub

ADMIN_PREFIX = "/__asta/"


class StubServer:
    def __init__(self, stubs: list[MockStub], service: str = "default") -> None:
        self.stubs = [s for s in stubs if s.service == service]
        self.service = service
        self.journal: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._seq = 0

    def handle(self, method: str, raw_path: str,
               headers: dict[str, str]) -> tuple[int, dict[str, str], bytes]:
        parsed = urlsplit(raw_path)
        path = parsed.path or "/"
        if path == ADMIN_PREFIX + "health":
            return 200, {"Content-Type": "application/json"}, b'{"ok": true}'
        if path == ADMIN_PREFIX + "journal":
            with self._lock:
                payload = {"service": self.service, "entries": list(self.journal)}
            return (200, {"Content-Type": "application/json"},
                    json.dumps(payload).encode())
        if path == ADMIN_PREFIX + "reset" and method.upper() == "POST":
            with self._lock:
                self.journal.clear()
            return 200, {"Content-Type": "application/json"}, b'{"ok": true}'
        query = dict(parse_qsl(parsed.query))
        stub = next(
            (s for s in self.stubs if s.matches(method, path, query, headers)),
            None,
        )
        if stub is None:
            status, body = 404, {
                "error": "unstubbed",
                "message": f"No approved mock stub for {method.upper()} {path} "
                           f"on service '{self.service}'",
                "method": method.upper(), "path": path,
            }
            self._record(method, path, query, None, status, unstubbed=True)
            return status, {"Content-Type": "application/json"}, \
                json.dumps(body).encode()
        if stub.delay_ms:
            time.sleep(min(stub.delay_ms, 30_000) / 1000.0)
        if stub.fault_mode == "timeout":
            time.sleep(5)
            status, payload = 504, {"error": "mock_fault_timeout", "stub": stub.id}
            self._record(method, path, query, stub, status)
            return status, {"Content-Type": "application/json"}, \
                json.dumps(payload).encode()
        if stub.fault_mode == "error_500":
            status, payload = 500, {"error": "mock_fault_500", "stub": stub.id}
            self._record(method, path, query, stub, status)
            return status, {"Content-Type": "application/json"}, \
                json.dumps(payload).encode()
        if stub.fault_mode == "malformed":
            self._record(method, path, query, stub, stub.response_status)
            return (stub.response_status,
                    {"Content-Type": "application/json"},
                    b"{not valid json")
        body_bytes = (
            stub.response_body.encode() if isinstance(stub.response_body, str)
            else json.dumps(stub.response_body).encode()
        )
        self._record(method, path, query, stub, stub.response_status)
        return stub.response_status, dict(stub.response_headers), body_bytes

    def _record(self, method: str, path: str, query: dict,
                stub: MockStub | None, status: int,
                *, unstubbed: bool = False) -> None:
        with self._lock:
            self._seq += 1
            self.journal.append({
                "seq": self._seq,
                "service": self.service,
                "method": method.upper(),
                "path": path,
                "query": query,
                "stub_id": stub.id if stub else None,
                "stub_name": stub.name if stub else None,
                "status": status,
                "matched": stub is not None,
                "unstubbed": unstubbed,
            })


def make_http_server(stubs: list[MockStub], service: str,
                     host: str = "0.0.0.0", port: int = 8080) -> ThreadingHTTPServer:
    app = StubServer(stubs, service)

    class Handler(BaseHTTPRequestHandler):
        def _dispatch(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(min(length, 1_000_000))
            status, headers, body = app.handle(
                self.command, self.path, dict(self.headers.items()))
            self.send_response(status)
            for key, value in headers.items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        do_GET = _dispatch  # noqa: N815
        do_POST = _dispatch  # noqa: N815
        do_PUT = _dispatch  # noqa: N815
        do_PATCH = _dispatch  # noqa: N815
        do_DELETE = _dispatch  # noqa: N815
        do_HEAD = _dispatch  # noqa: N815
        do_OPTIONS = _dispatch  # noqa: N815

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer((host, port), Handler)
    server.stub_app = app  # type: ignore[attr-defined]
    return server


def load_stubs_file(path: str | Path) -> tuple[str, list[MockStub]]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, dict):
        service = str(data.get("service") or "default")
        raw = data.get("stubs") or []
    else:
        service, raw = "default", data
    return service, [MockStub.model_validate(item) for item in raw]


def main() -> None:
    stubs_file = os.environ.get("ASTA_MOCK_STUBS_FILE", "/opt/asta-mocks/stubs.json")
    port = int(os.environ.get("ASTA_MOCK_PORT", "8080"))
    service, stubs = load_stubs_file(stubs_file)
    server = make_http_server(stubs, service, port=port)
    print(f"asta http_mock service={service} stubs={len(stubs)} port={port}",
          flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
