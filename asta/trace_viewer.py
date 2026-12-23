"""Safe, bounded, AI-free Playwright trace.zip parser (M4b, ASTA-404).

Produces a deterministic, secret-redacted ``TraceSummary`` JSON model shared by
both standalone ``report.html`` and the React/Vite Web UI.
"""

from __future__ import annotations

import io
import json
import re
import stat
import zipfile
from pathlib import PurePosixPath
from typing import Any, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import BaseModel, Field

from asta.audit import SecretRedactor

MAX_TRACE_ZIP_BYTES = 25 * 1024 * 1024
MAX_TRACE_MEMBERS = 500
MAX_TRACE_MEMBER_BYTES = 5 * 1024 * 1024
MAX_TRACE_TOTAL_UNCOMPRESSED_BYTES = 50 * 1024 * 1024
MAX_TRACE_COMPRESSION_RATIO = 50.0
MAX_TRACE_STRING_LEN = 500

_SENSITIVE_HEADERS = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "cookie",
        "set-cookie",
        "x-api-key",
        "x-auth-token",
    }
)
_SENSITIVE_QUERY_KEYS = frozenset(
    {
        "token",
        "access_token",
        "refresh_token",
        "id_token",
        "api_key",
        "apikey",
        "key",
        "secret",
        "client_secret",
        "oauth_token",
        "password",
        "passwd",
        "sig",
        "signature",
        "ticket",
        "code",
        "session",
        "session_id",
        "sessionid",
        "sid",
        "phpsessid",
        "jwt",
        "auth",
        "authorization",
        "csrf",
        "csrftoken",
        "xsrf",
        "x-amz-signature",
        "x-amz-security-token",
    }
)
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_BEARER_VALUE_RE = re.compile(r"(?i)(bearer(?:\s+|%20|\+))[A-Za-z0-9._~+/=-]+")


def _redact_all(text: str) -> str:
    # Run bearer token redaction BEFORE SecretRedactor so key=value regex
    # doesn't swallow only the literal word "Bearer" and leave the token behind.
    redacted = _BEARER_VALUE_RE.sub(r"\1[REDACTED]", text)
    redacted, _ = SecretRedactor.redact_text(redacted)
    return redacted


class TraceParseError(ValueError):
    """Raised when a Playwright trace archive is unsafe, corrupt, or exceeds bounds."""


class TraceEvent(BaseModel):
    """One sanitized action/step extracted from a Playwright ``*.trace`` NDJSON stream."""

    call_id: str
    action: str
    url: str | None = None
    selector: str | None = None
    start_time_ms: float | None = None
    end_time_ms: float | None = None
    duration_ms: float | None = None
    error: str | None = None


class TraceNetworkError(BaseModel):
    """One sanitized failed network request (status >= 400 or transport error)."""

    method: str
    url: str
    status: int | None = None
    status_text: str = ""
    duration_ms: float | None = None


class TraceSummary(BaseModel):
    """Bounded, redacted summary of a Playwright trace archive."""

    schema_version: Literal["1.0"] = "1.0"
    artifact_id: str
    event_count: int = 0
    truncated: bool = False
    total_duration_ms: float = 0.0
    events: list[TraceEvent] = Field(default_factory=list)
    console_errors: list[str] = Field(default_factory=list)
    network_errors: list[TraceNetworkError] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


def _sanitize_url(raw: Any) -> str | None:
    if not isinstance(raw, str) or not raw:
        return None
    cleaned = _CONTROL_RE.sub("", raw)
    try:
        parts = urlsplit(cleaned)
        netloc = parts.netloc
        if parts.username is not None or parts.password is not None:
            host = parts.hostname or ""
            if ":" in host and not host.startswith("["):
                host = f"[{host}]"
            port_part = f":{parts.port}" if parts.port is not None else ""
            netloc = f"[REDACTED]@{host}{port_part}"
        query = parts.query
        if query:
            redacted_pairs = [
                (k, "[REDACTED]" if k.lower() in _SENSITIVE_QUERY_KEYS else v)
                for k, v in parse_qsl(query, keep_blank_values=True)
            ]
            query = urlencode(redacted_pairs)
        cleaned = urlunsplit((parts.scheme, netloc, parts.path, query, parts.fragment))
    except ValueError:
        pass
    redacted = _redact_all(cleaned)
    return redacted[:MAX_TRACE_STRING_LEN]


def _sanitize_text(raw: Any) -> str:
    if raw is None:
        return ""
    text = _CONTROL_RE.sub("", str(raw))
    redacted = _redact_all(text)
    return redacted[:MAX_TRACE_STRING_LEN]


def _validate_member_safety(info: zipfile.ZipInfo) -> None:
    raw_name = info.filename.replace("\\", "/")
    if raw_name.startswith("/") or raw_name.startswith("\\"):
        raise TraceParseError(f"Unsafe trace archive member path: {info.filename}")
    if ":" in raw_name.split("/")[0]:
        raise TraceParseError(f"Unsafe trace archive member path: {info.filename}")
    parsed = PurePosixPath(raw_name)
    if ".." in parsed.parts:
        raise TraceParseError(f"Unsafe trace archive member path: {info.filename}")
    mode = (info.external_attr >> 16) & 0o170000
    if mode == stat.S_IFLNK:
        raise TraceParseError(f"Unsafe trace archive symlink member: {info.filename}")


def _read_member_bounded(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    *,
    archive_size: int,
    cumulative_bytes: int,
) -> tuple[bytes, int]:
    data = bytearray()
    with zf.open(info, "r") as handle:
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            data.extend(chunk)
            if len(data) > MAX_TRACE_MEMBER_BYTES:
                raise TraceParseError(
                    f"Trace member '{_sanitize_text(info.filename)}' exceeds {MAX_TRACE_MEMBER_BYTES} byte limit."
                )
            total_now = cumulative_bytes + len(data)
            if total_now > MAX_TRACE_TOTAL_UNCOMPRESSED_BYTES:
                raise TraceParseError(
                    f"Trace archive uncompressed size exceeds {MAX_TRACE_TOTAL_UNCOMPRESSED_BYTES} bytes."
                )
            if archive_size > 0 and (total_now / archive_size) > MAX_TRACE_COMPRESSION_RATIO:
                raise TraceParseError(
                    "Trace archive exceeds safe compression ratio limit."
                )
    return bytes(data), cumulative_bytes + len(data)


def _strip_headers(headers: Any) -> list[dict[str, str]]:
    if not isinstance(headers, list):
        return []
    safe: list[dict[str, str]] = []
    for entry in headers:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or "")
        if name.lower() in _SENSITIVE_HEADERS:
            continue
        safe.append({"name": _sanitize_text(name), "value": _sanitize_text(entry.get("value"))})
    return safe


def _as_float(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return None


def parse_trace_zip_bytes(
    data: bytes,
    *,
    artifact_id: str,
    max_events: int = 300,
    max_console_errors: int = 100,
    max_network_errors: int = 100,
) -> TraceSummary:
    """Safely parse a Playwright trace.zip archive into a deterministic TraceSummary."""
    if len(data) > MAX_TRACE_ZIP_BYTES:
        raise TraceParseError(
            f"Trace archive size ({len(data)} bytes) exceeds maximum {MAX_TRACE_ZIP_BYTES} bytes."
        )
    if max_events < 1:
        raise TraceParseError("max_events must be >= 1.")

    try:
        zf = zipfile.ZipFile(io.BytesIO(data), "r")
    except (zipfile.BadZipFile, OSError) as exc:
        raise TraceParseError(f"Invalid Playwright trace archive: {exc}") from exc

    events_by_call: dict[str, dict[str, Any]] = {}
    console_errors: list[str] = []
    network_errors: list[TraceNetworkError] = []
    warnings: list[str] = []

    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_TRACE_MEMBERS:
            raise TraceParseError(
                f"Trace archive member count ({len(infos)}) exceeds member limit {MAX_TRACE_MEMBERS}."
            )

        for info in infos:
            _validate_member_safety(info)

        # Deterministic member traversal order; enforce real decompressed byte caps (never trust zip headers).
        sorted_infos = sorted(infos, key=lambda item: item.filename.replace("\\", "/"))
        cumulative_bytes = 0
        for info in sorted_infos:
            if info.is_dir():
                continue
            name_lower = info.filename.replace("\\", "/").lower()
            if not (name_lower.endswith(".trace") or name_lower.endswith(".network")):
                continue
            raw_bytes, cumulative_bytes = _read_member_bounded(
                zf,
                info,
                archive_size=max(len(data), 1),
                cumulative_bytes=cumulative_bytes,
            )
            text = raw_bytes.decode("utf-8", errors="replace")
            for line in text.splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    if len(warnings) < 20:
                        warnings.append(
                            f"Skipped malformed NDJSON line in {_sanitize_text(info.filename)}."
                        )
                    continue
                if not isinstance(record, dict):
                    continue

                rec_type = record.get("type")
                if rec_type == "before":
                    call_id = str(record.get("callId") or "")
                    if not call_id:
                        continue
                    params = record.get("params") if isinstance(record.get("params"), dict) else {}
                    api_name = record.get("apiName") or record.get("title") or record.get("method")
                    action_name = _sanitize_text(api_name or "action")
                    events_by_call[call_id] = {
                        "call_id": _sanitize_text(call_id),
                        "action": action_name,
                        "url": _sanitize_url(params.get("url")),
                        "selector": _sanitize_text(params.get("selector")) if params.get("selector") else None,
                        "start_time_ms": _as_float(record.get("startTime") or record.get("wallTime")),
                        "end_time_ms": None,
                        "duration_ms": None,
                        "error": None,
                    }
                elif rec_type == "after":
                    call_id = str(record.get("callId") or "")
                    entry = events_by_call.get(call_id)
                    if entry is None:
                        continue
                    end_time = _as_float(record.get("endTime") or record.get("wallTime"))
                    entry["end_time_ms"] = end_time
                    start_time = entry.get("start_time_ms")
                    if start_time is not None and end_time is not None and end_time >= start_time:
                        entry["duration_ms"] = round(end_time - start_time, 3)
                    err = record.get("error")
                    if isinstance(err, dict):
                        entry["error"] = _sanitize_text(err.get("message") or err.get("name") or err)
                    elif err:
                        entry["error"] = _sanitize_text(err)
                elif rec_type == "console":
                    msg_type = str(record.get("messageType") or "").lower()
                    if msg_type in {"error", "warning"} and len(console_errors) < max_console_errors:
                        msg_text = _sanitize_text(record.get("text") or "")
                        if msg_text:
                            prefix = f"[{msg_type}] " if msg_type == "warning" else ""
                            console_errors.append(f"{prefix}{msg_text}")
                elif rec_type == "resource-snapshot":
                    snap = record.get("snapshot")
                    if not isinstance(snap, dict):
                        continue
                    req = snap.get("request") if isinstance(snap.get("request"), dict) else {}
                    resp = snap.get("response") if isinstance(snap.get("response"), dict) else {}
                    # Strip sensitive headers before reading anything else.
                    _ = _strip_headers(req.get("headers"))
                    _ = _strip_headers(resp.get("headers"))
                    status_raw = resp.get("status")
                    status = int(status_raw) if isinstance(status_raw, int) and not isinstance(status_raw, bool) else None
                    if status is not None and (status >= 400 or status <= 0):
                        if len(network_errors) < max_network_errors:
                            network_errors.append(
                                TraceNetworkError(
                                    method=_sanitize_text(req.get("method") or "GET"),
                                    url=_sanitize_url(req.get("url")) or "",
                                    status=status,
                                    status_text=_sanitize_text(resp.get("statusText") or ""),
                                    duration_ms=_as_float(snap.get("time")),
                                )
                            )

    all_events = [
        TraceEvent(**item)
        for item in sorted(
            events_by_call.values(),
            key=lambda e: (
                e["start_time_ms"] if e["start_time_ms"] is not None else float("inf"),
                e["call_id"],
            ),
        )
    ]
    starts = [e.start_time_ms for e in all_events if e.start_time_ms is not None]
    ends = [e.end_time_ms for e in all_events if e.end_time_ms is not None]
    total_duration_ms = 0.0
    if starts and ends:
        span = max(ends) - min(starts)
        total_duration_ms = round(max(span, 0.0), 3)

    truncated = len(all_events) > max_events
    return TraceSummary(
        artifact_id=artifact_id,
        event_count=len(all_events),
        truncated=truncated,
        total_duration_ms=total_duration_ms,
        events=all_events[:max_events],
        console_errors=console_errors,
        network_errors=network_errors,
        warnings=warnings[:20],
    )
