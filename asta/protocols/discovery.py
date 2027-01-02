"""Deterministic protocol/async discovery from source evidence (M5c step 2).

Static text scanning only — target code is never imported or executed.
Every signal carries file:line evidence; proposals built from signals are
inferred until the user confirms expected values.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

MAX_SIGNALS_PER_FILE = 50

_PATTERNS: list[tuple[str, str, re.Pattern[str]]] = [
    # kind, protocol/group, pattern with optional named group "name"
    ("websocket_route", "websocket",
     re.compile(r"@\w+(?:\.\w+)*\.websocket\(\s*[\"'](?P<name>[^\"']*)[\"']")),
    ("websocket_route", "websocket",
     re.compile(r"\bwebsocket_route\(\s*[\"'](?P<name>[^\"']*)[\"']")),
    ("websocket_consumer", "websocket",
     re.compile(r"class\s+(?P<name>\w+Consumer)\b.*\b(?:AsyncWebsocketConsumer|WebsocketConsumer|JsonWebsocketConsumer)\b")),
    ("graphql_route", "graphql",
     re.compile(r"[\"'](?P<name>/graphql[^\"']*)[\"']")),
    ("graphql_schema_def", "graphql",
     re.compile(r"\b(?:strawberry\.type|GraphQLObjectType|build_schema|make_executable_schema|type\s+Query\s*\{)")),
    ("celery_task", "async",
     re.compile(r"@(?:\w+\.)?(?:task|shared_task)\b(?:\([^)]*\))?\s*$")),
    ("celery_task", "async",
     re.compile(r"@app\.task\b")),
    ("redis_usage", "async",
     re.compile(r"^\s*(?:import\s+redis\b|from\s+redis\b|import\s+aioredis\b|from\s+aioredis\b)")),
    ("kafka_usage", "async",
     re.compile(r"^\s*(?:import\s+kafka\b|from\s+kafka\b|from\s+confluent_kafka\b|import\s+aiokafka\b|from\s+aiokafka\b)")),
    ("grpc_service_def", "grpc",
     re.compile(r"\badd_(?P<name>\w+Servicer)_to_server\b")),
    ("soap_service_def", "soap",
     re.compile(r"\b(?:spyne|zeep|soaplib)\b.*\b(?:ServiceBase|Application|Client)\b")),
]

_FILE_KINDS = {
    ".graphql": ("graphql_schema_file", "graphql"),
    ".graphqls": ("graphql_schema_file", "graphql"),
    ".proto": ("proto_file", "grpc"),
    ".wsdl": ("wsdl_file", "soap"),
}

_PROTO_SERVICE_RE = re.compile(r"\bservice\s+(\w+)\s*\{")
_PROTO_RPC_RE = re.compile(r"\brpc\s+(\w+)\s*\(")
_GRAPHQL_TYPE_RE = re.compile(r"^\s*type\s+(Query|Mutation|Subscription)\b", re.MULTILINE)
_WSDL_OP_RE = re.compile(r"<(?:\w+:)?operation\s+name=\"([^\"]+)\"")
_DEF_RE = re.compile(r"^\s*(?:async\s+)?def\s+(\w+)\s*\(")


def scan_text(rel_path: str, source: str) -> list[dict[str, Any]]:
    """Protocol/async signals in one file's text, with line evidence."""
    signals: list[dict[str, Any]] = []
    suffix = Path(rel_path).suffix.lower()
    lines = source.splitlines()

    def add(kind: str, group: str, line_no: int, name: str = "", detail: str = "") -> None:
        if len(signals) >= MAX_SIGNALS_PER_FILE:
            return
        signal = {
            "kind": kind,
            "group": group,
            "file": rel_path,
            "line": line_no,
            "name": name,
            "detail": detail[:200],
            "citation": f"{rel_path}:{line_no}",
        }
        if signal not in signals:
            signals.append(signal)

    if suffix in _FILE_KINDS:
        kind, group = _FILE_KINDS[suffix]
        add(kind, group, 1, name=Path(rel_path).name)
        if suffix == ".proto":
            for match in _PROTO_SERVICE_RE.finditer(source):
                add("grpc_service", "grpc",
                    source[: match.start()].count("\n") + 1, name=match.group(1))
            for match in _PROTO_RPC_RE.finditer(source):
                add("grpc_method", "grpc",
                    source[: match.start()].count("\n") + 1, name=match.group(1))
        if suffix in {".graphql", ".graphqls"}:
            for match in _GRAPHQL_TYPE_RE.finditer(source):
                add("graphql_root_type", "graphql",
                    source[: match.start()].count("\n") + 1, name=match.group(1))
        if suffix == ".wsdl":
            for match in _WSDL_OP_RE.finditer(source):
                add("soap_operation", "soap",
                    source[: match.start()].count("\n") + 1, name=match.group(1))
        return signals

    for idx, line in enumerate(lines, start=1):
        for kind, group, pattern in _PATTERNS:
            match = pattern.search(line)
            if not match:
                continue
            name = ""
            if "name" in pattern.groupindex:
                name = match.group("name") or ""
            if kind == "celery_task" and not name:
                # Task name is the following def.
                for nxt in lines[idx: idx + 4]:
                    def_match = _DEF_RE.match(nxt)
                    if def_match:
                        name = def_match.group(1)
                        break
            add(kind, group, idx, name=name, detail=line.strip())
    from asta.m5d.discovery import scan_m5d_text
    for sig in scan_m5d_text(rel_path, source):
        if sig not in signals:
            signals.append(sig)
    from asta.mobile.discovery import scan_mobile_text
    for sig in scan_mobile_text(rel_path, source):
        if sig not in signals and len(signals) < MAX_SIGNALS_PER_FILE:
            signals.append(sig)
    return signals


def aggregate_signals(index: Any) -> list[dict[str, Any]]:
    """All protocol/async signals from a CodeIndex, deterministic order."""
    out: list[dict[str, Any]] = []
    for f in getattr(index, "files", []) or []:
        if getattr(f, "is_test", False):
            continue
        out.extend(getattr(f, "protocol_signals", []) or [])
    return sorted(out, key=lambda s: (s["group"], s["kind"], s["file"], s["line"]))


def signal_summary(signals: list[dict[str, Any]]) -> dict[str, Any]:
    by_group: dict[str, int] = {}
    for signal in signals:
        by_group[signal["group"]] = by_group.get(signal["group"], 0) + 1
    return {"total": len(signals), "by_group": by_group, "signals": signals}


def propose_spec_checks(signals: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Scaffold inferred spec checks from discovery evidence.

    These are proposals for the user to edit/confirm in a spec file —
    expected values are placeholders flagged inferred, never verdicts.
    """
    protocol_checks: list[dict[str, Any]] = []
    async_checks: list[dict[str, Any]] = []
    seen: set[str] = set()
    for signal in signals:
        kind, group, name = signal["kind"], signal["group"], signal.get("name") or ""
        key = f"{kind}:{signal['file']}:{name}"
        if key in seen:
            continue
        seen.add(key)
        slug = re.sub(r"[^A-Za-z0-9]+", "-", f"{group}-{name or kind}").strip("-").lower()
        if group == "graphql" and kind in {"graphql_route", "graphql_schema_file",
                                           "graphql_schema_def"}:
            protocol_checks.append({
                "id": f"graphql-{slug}"[:64], "name": f"GraphQL check ({signal['citation']})",
                "protocol": "graphql", "target": name if name.startswith("/") else "/graphql",
                "query": "{ __typename }", "introspection": True,
                "assertions": [{"path": "data.__typename", "exists": True}],
                "expected_source": "inferred", "expected_confirmed": False,
            })
        elif group == "websocket" and kind.startswith("websocket"):
            protocol_checks.append({
                "id": f"ws-{slug}"[:64], "name": f"WebSocket check ({signal['citation']})",
                "protocol": "websocket",
                "target": name if name.startswith("/") else "/ws",
                "messages": [{"type": "ping"}],
                "expect_message_contains": ["pong"],
                "expected_source": "inferred", "expected_confirmed": False,
            })
        elif group == "soap" and kind in {"wsdl_file", "soap_operation"}:
            protocol_checks.append({
                "id": f"soap-{slug}"[:64], "name": f"SOAP check ({signal['citation']})",
                "protocol": "soap", "target": "/soap",
                "wsdl_file": signal["file"] if kind == "wsdl_file" else None,
                "expect_operations": [name] if kind == "soap_operation" and name else [],
                "expected_source": "inferred", "expected_confirmed": False,
            })
        elif group == "grpc" and kind in {"proto_file", "grpc_service"}:
            protocol_checks.append({
                "id": f"grpc-{slug}"[:64], "name": f"gRPC listing ({signal['citation']})",
                "protocol": "grpc", "target": "/",
                "proto_file": signal["file"] if kind == "proto_file" else None,
                "expect_services": [name] if kind == "grpc_service" and name else [],
                "expected_source": "inferred", "expected_confirmed": False,
            })
        elif group == "async" and kind in {"celery_task", "redis_usage", "kafka_usage"}:
            broker = "kafka" if kind == "kafka_usage" else "redis"
            outcome = (
                {"kind": "kafka_topic", "topic": "TODO-outcome-topic",
                 "contains": "TODO"}
                if broker == "kafka"
                else {"kind": "redis_key", "key": "TODO:outcome:key",
                      "contains": "TODO"}
            )
            async_checks.append({
                "id": f"async-{slug}"[:64],
                "name": f"Async outcome ({signal['citation']})",
                "trigger": {"kind": "none"},
                "outcome": outcome,
                "expected_source": "inferred", "expected_confirmed": False,
            })
    # Drop None optional fields so scaffolds validate as spec files.
    for check in protocol_checks:
        for field_name in list(check):
            if check[field_name] is None:
                del check[field_name]
    return {"protocol_checks": protocol_checks, "async_checks": async_checks}
