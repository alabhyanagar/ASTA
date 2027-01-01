"""WebSocket check execution (M5c step 4).

Bounded message exchange via pinned ``websockets`` in the worker image:
messages <= 20, message size <= 64 KiB, total <= 30 s (caps re-enforced
here, not just in the planner). Auth-rejection and close-code assertions
are first-class outcomes.
"""

from __future__ import annotations

import json
import time
from typing import Any

from asta.protocols.models import (
    MAX_MESSAGE_BYTES,
    MAX_MESSAGES,
    ProtocolCheckSpec,
    assertion_result,
    evaluate_value_assertions,
    finalize_check_result,
)


def ws_url(base_url: str, target: str) -> str:
    from asta.worker.protocol_worker import resolve_target_url

    url = resolve_target_url(base_url, target)
    if url.startswith("http://"):
        return "ws://" + url[len("http://"):]
    if url.startswith("https://"):
        return "wss://" + url[len("https://"):]
    return url


def _default_connect(url: str, *, headers: dict[str, str], subprotocols: list[str],
                     timeout: float) -> Any:
    try:
        from websockets.sync.client import connect
    except ImportError as exc:
        raise RuntimeError(
            "websockets client is not installed in the worker image; "
            "rebuild it: docker build -t asta-worker:1.0 -f asta/worker/Dockerfile ."
        ) from exc
    return connect(
        url,
        additional_headers=headers or None,
        subprotocols=subprotocols or None,
        open_timeout=timeout,
        close_timeout=min(timeout, 5.0),
        max_size=MAX_MESSAGE_BYTES,
    )


def _rejection_detail(exc: Exception) -> tuple[bool, str]:
    """True when a connect failure is an auth rejection (401/403/1008)."""
    status = getattr(getattr(exc, "response", None), "status_code", None)
    code = getattr(exc, "code", None)
    text = f"{type(exc).__name__}: {exc}"
    if status in {401, 403} or code in {1008, 4401, 4403}:
        return True, text
    lowered = text.lower()
    if any(tok in lowered for tok in ("401", "403", "unauthorized", "forbidden")):
        return True, text
    return False, text


def _is_transport_error(exc: Exception) -> bool:
    """True for DNS/connect/timeout failures (environment, not verdict).

    A name-resolution failure against the app sidecar must surface as
    Error with its reason, never as a failed auth-rejection assertion
    (manual M5c finding: ws-auth "failed" because "sidecar" did not
    resolve, hiding the real cause).
    """
    if isinstance(exc, (OSError, TimeoutError, ConnectionError)):
        return True
    text = f"{type(exc).__name__}: {exc}".lower()
    return any(tok in text for tok in (
        "name resolution", "name or service not known", "nodename",
        "connection refused", "connection reset", "timed out",
        "timeout", "temporary failure in name resolution",
        "network is unreachable", "no route to host",
    ))


def run_websocket_check(ctx: Any, check: ProtocolCheckSpec, *, clients: Any = None) -> dict:
    started = time.monotonic()
    deadline = started + min(check.timeout_seconds, 30.0)
    assertions: list[dict[str, Any]] = []
    evidence: dict[str, Any] = {"target": check.target}
    connect_fn = (clients or {}).get("websocket_connect") or _default_connect

    def remaining() -> float:
        return max(0.1, deadline - time.monotonic())

    try:
        if len(check.messages) > MAX_MESSAGES:
            raise ValueError(f"websocket messages exceed cap {MAX_MESSAGES}")
        for message in check.messages:
            raw = message if isinstance(message, str) else json.dumps(message)
            if len(raw.encode()) > MAX_MESSAGE_BYTES:
                raise ValueError("websocket message exceeds 64 KiB cap")
        url = ws_url(ctx.base_url, check.target)
        ctx.check_target_allowed(url)

        if check.expect_auth_rejection:
            try:
                conn = connect_fn(
                    url, headers={}, subprotocols=list(check.subprotocols),
                    timeout=remaining(),
                )
            except Exception as exc:
                rejected, detail = _rejection_detail(exc)
                if not rejected and _is_transport_error(exc):
                    evidence["auth_rejection"] = detail[:512]
                    return finalize_check_result(
                        check, kind="websocket", assertions=assertions,
                        evidence=evidence,
                        duration_seconds=time.monotonic() - started,
                        first_error=(
                            "websocket connect failed (transport, not an "
                            f"auth verdict): {detail}"
                        ),
                    )
                assertions.append(assertion_result(
                    "auth_rejection", rejected,
                    expected="unauthenticated connect rejected (401/403/1008)",
                    actual=detail,
                    message="" if rejected else
                    f"connect failed but not as auth rejection: {detail}",
                ))
                evidence["auth_rejection"] = detail[:512]
                return finalize_check_result(
                    check, kind="websocket", assertions=assertions,
                    evidence=evidence,
                    duration_seconds=time.monotonic() - started,
                )
            try:
                conn.close()
            except Exception:
                pass
            assertions.append(assertion_result(
                "auth_rejection", False,
                expected="unauthenticated connect rejected",
                actual="connect succeeded without credentials",
                message="unauthenticated WebSocket connect was accepted",
            ))
            return finalize_check_result(
                check, kind="websocket", assertions=assertions, evidence=evidence,
                duration_seconds=time.monotonic() - started,
            )

        conn = connect_fn(
            url, headers=ctx.auth_headers(),
            subprotocols=list(check.subprotocols), timeout=remaining(),
        )
        replies: list[str] = []
        close_code: int | None = None
        try:
            for message in check.messages:
                raw = message if isinstance(message, str) else json.dumps(message)
                conn.send(raw)
            wanted = max(
                len(check.expect_message_contains),
                len(check.expect_messages),
                len(check.messages) if (
                    check.expect_message_contains or check.expect_messages
                ) else 0,
            )
            def recv_one() -> bool:
                """Receive one reply; False when closed/timed out."""
                nonlocal close_code
                try:
                    reply = conn.recv(timeout=remaining())
                except TimeoutError:
                    return False
                except Exception as exc:
                    code = getattr(exc, "code", None)
                    if code is None:
                        raise
                    close_code = code
                    return False
                replies.append(
                    reply if isinstance(reply, str)
                    else bytes(reply).decode("utf-8", errors="replace")
                )
                if len(replies[-1].encode()) > MAX_MESSAGE_BYTES:
                    raise ValueError("websocket reply exceeds 64 KiB cap")
                return True

            for _ in range(min(wanted, MAX_MESSAGES)):
                if not recv_one():
                    break
            # The pinned websockets sync client has no ``close_code``
            # attribute: the server's close code is only observable from
            # the ConnectionClosed raised by a recv() that reads the
            # close frame.  When a close code is asserted, drain until
            # that frame (or the deadline) instead of closing first and
            # reading a non-existent attribute (manual M5c: ws-echo
            # reply received, close_code always None, check failed).
            if check.expect_close_code is not None and close_code is None:
                while len(replies) < MAX_MESSAGES and recv_one():
                    pass
        finally:
            try:
                conn.close()
            except Exception:
                pass
            if close_code is None:
                close_code = getattr(conn, "close_code", None)
        evidence["replies"] = [r[:512] for r in replies]
        evidence["close_code"] = close_code
        assertions.append(assertion_result(
            "connect", True, expected="connected", actual="connected"))
        for needle in check.expect_message_contains:
            found = any(needle in reply for reply in replies)
            assertions.append(assertion_result(
                f"reply_contains:{needle[:64]}", found,
                expected=f"reply containing {needle!r}",
                actual=replies or "(no replies before timeout)",
                message="" if found else
                f"no reply contained {needle!r} within {check.timeout_seconds}s",
            ))
        if check.expect_messages:
            parsed: list[Any] = []
            for reply in replies:
                try:
                    parsed.append(json.loads(reply))
                except ValueError:
                    parsed.append(reply)
            assertions.extend(
                evaluate_value_assertions(parsed, check.expect_messages,
                                          prefix="reply."))
        if check.expect_close_code is not None:
            matched = close_code == check.expect_close_code
            assertions.append(assertion_result(
                "close_code", matched,
                expected=check.expect_close_code, actual=close_code,
                message="" if matched else (
                    f"expected close code {check.expect_close_code}, "
                    + ("no close frame received before timeout"
                       if close_code is None
                       else f"server closed with {close_code}")
                ),
            ))
    except Exception as exc:
        return finalize_check_result(
            check, kind="websocket", assertions=assertions, evidence=evidence,
            duration_seconds=time.monotonic() - started,
            first_error=f"{type(exc).__name__}: {exc}",
        )
    return finalize_check_result(
        check, kind="websocket", assertions=assertions, evidence=evidence,
        duration_seconds=time.monotonic() - started,
    )
