"""M5c step 2: G1 discovery evidence + G2 protocol/async cases."""

from __future__ import annotations

from pathlib import Path

from asta.cases.generate import generate_cases
from asta.cases.models import Selection
from asta.cases.selection import propose_selection
from asta.protocols.discovery import aggregate_signals, propose_spec_checks, scan_text
from asta.protocols.models import AsyncCheckSpec, ProtocolCheckSpec
from asta.understand.index import build_index
from asta.understand.usecases import deterministic_candidates

APP = '''
import redis
from celery import Celery

app = Celery("tasks")

@app.websocket("/ws/echo")
async def ws_echo(ws):
    await ws.accept()

@app.post("/graphql")
async def graphql_endpoint():
    return {}

@app.task
def send_email(user_id):
    return user_id
'''


def _project(tmp_path: Path) -> Path:
    (tmp_path / "app.py").write_text(APP)
    (tmp_path / "schema.graphql").write_text(
        "type Query { hello: String }\ntype Mutation { setHello(v: String): String }\n")
    (tmp_path / "greeter.proto").write_text(
        'syntax = "proto3";\nservice Greeter {\n  rpc SayHello (Req) returns (Resp);\n}\n')
    (tmp_path / "calc.wsdl").write_text(
        '<definitions><portType><operation name="Add"/></portType></definitions>')
    return tmp_path


def test_scan_text_evidence() -> None:
    signals = scan_text("app.py", APP)
    kinds = {(s["kind"], s["name"]) for s in signals}
    assert ("websocket_route", "/ws/echo") in kinds
    assert ("graphql_route", "/graphql") in kinds
    assert ("celery_task", "send_email") in kinds
    assert any(s["kind"] == "redis_usage" for s in signals)
    assert all(s["citation"].startswith("app.py:") for s in signals)
    proto = scan_text("g.proto", "service Greeter { rpc SayHello (A) returns (B); }")
    assert {s["kind"] for s in proto} >= {"proto_file", "grpc_service", "grpc_method"}


def test_index_and_usecases_carry_evidence(tmp_path: Path) -> None:
    index = build_index(_project(tmp_path))
    signals = aggregate_signals(index)
    groups = {s["group"] for s in signals}
    assert {"graphql", "websocket", "soap", "grpc", "async"} <= groups
    assert index.stats.protocol_signals == len(signals) + sum(
        len(f.protocol_signals) for f in index.files if f.is_test)
    cases = deterministic_candidates(index)
    titles = [c.title for c in cases]
    assert any("WebSocket" in t for t in titles)
    assert any("GraphQL" in t for t in titles)
    assert any("Async task" in t for t in titles)
    ws_case = next(c for c in cases if "WebSocket" in c.title)
    assert ws_case.evidence[0].citation().startswith("app.py:")


def test_g2_protocol_async_cases_inferred(tmp_path: Path) -> None:
    index = build_index(_project(tmp_path))
    use_cases = deterministic_candidates(index)
    for uc in use_cases:
        uc.status = "approved"
    cases, _dup, _capped = generate_cases(
        use_cases,
        Selection(types=["api", "integration"], techniques=["protocol", "async"]),
        index=index,
    )
    protocol_cases = [c for c in cases if c.technique == "protocol"]
    async_cases = [c for c in cases if c.technique == "async"]
    assert protocol_cases and async_cases
    assert all(c.expected_source == "inferred" for c in protocol_cases + async_cases)
    assert all(not c.expected_confirmed for c in protocol_cases + async_cases)
    assert any("DLQ" in c.title for c in async_cases)
    assert any(c.evidence for c in protocol_cases)


def test_propose_selection_and_scaffold(tmp_path: Path) -> None:
    index = build_index(_project(tmp_path))
    use_cases = deterministic_candidates(index)
    selection = propose_selection(use_cases, index=index)
    assert "protocol" in selection.techniques
    assert "async" in selection.techniques
    scaffold = propose_spec_checks(aggregate_signals(index))
    assert scaffold["protocol_checks"] and scaffold["async_checks"]
    for check in scaffold["protocol_checks"]:
        parsed = ProtocolCheckSpec.model_validate(check)
        assert parsed.expected_source == "inferred"
        assert not parsed.oracle_authoritative
    for check in scaffold["async_checks"]:
        parsed = AsyncCheckSpec.model_validate(check)
        assert not parsed.oracle_authoritative
