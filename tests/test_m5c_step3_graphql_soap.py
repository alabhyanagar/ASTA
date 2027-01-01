"""M5c step 3: GraphQL + SOAP workers (fake transport + real local fixture)."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from asta.adapters.httpx_adapter import CheckedResponse
from asta.protocols.execution import (
    diff_graphql_schemas,
    normalize_graphql_schema,
    parse_wsdl,
    run_graphql_check,
    run_soap_check,
)
from asta.protocols.models import ProtocolCheckSpec
from asta.worker.protocol_worker import WorkerContext, run_payload

SCHEMA = {
    "data": {"__schema": {"types": [
        {"kind": "OBJECT", "name": "Query", "fields": [
            {"name": "hello", "type": {"kind": "SCALAR", "name": "String"}},
            {"name": "add", "type": {"kind": "SCALAR", "name": "Int"}},
        ]},
        {"kind": "SCALAR", "name": "String", "fields": None},
    ]}}
}

WSDL = b"""<?xml version="1.0"?>
<definitions xmlns="http://schemas.xmlsoap.org/wsdl/">
  <portType name="Calc"><operation name="Add"/><operation name="Subtract"/></portType>
</definitions>"""

SOAP_OK = b"""<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">
<soap:Body><AddResponse><result>5</result></AddResponse></soap:Body></soap:Envelope>"""

SOAP_FAULT = b"""<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">
<soap:Body><soap:Fault><faultcode>soap:Client</faultcode>
<faultstring>bad input</faultstring></soap:Fault></soap:Body></soap:Envelope>"""


def _ctx(request_fn, credential=None):
    spec = {
        "adapter_id": "protocol_adapter",
        "target_url": "http://sidecar:8000/",
        "network_policy": {"enabled": True,
                           "allowed_targets": ["http://sidecar:8000"],
                           "allow_private_targets": True},
        "credential_settings": {"header": "Authorization", "prefix": "Bearer "},
    }
    return WorkerContext(spec, credential, request_fn=request_fn, env={})


def _gql(**kw):
    base = {"id": "g1", "name": "gql", "protocol": "graphql", "target": "/graphql",
            "query": "{ hello }",
            "assertions": [{"path": "data.hello", "equals": "world"}]}
    return ProtocolCheckSpec.model_validate({**base, **kw})


def test_graphql_query_assertions_and_errors() -> None:
    def ok(url, method, headers, body, timeout):
        assert headers["Authorization"] == "Bearer secret-token"
        return CheckedResponse(200, {}, json.dumps({"data": {"hello": "world"}}).encode(), 0.01)

    result = run_graphql_check(_ctx(ok, credential="secret-token"), _gql())
    assert result["status"] == "passed"

    def err(url, method, headers, body, timeout):
        return CheckedResponse(200, {}, json.dumps(
            {"data": None, "errors": [{"message": "field missing"}]}).encode(), 0.01)

    result = run_graphql_check(_ctx(err), _gql())
    assert result["status"] == "failed"
    assert any("field missing" in a["message"] for a in result["assertions"])
    # Expecting the error makes the same response pass the error assertion.
    result = run_graphql_check(_ctx(err), _gql(
        assertions=[], expect_errors=True, error_contains="field missing"))
    assert result["status"] == "passed"


def test_graphql_introspection_diff_and_disabled() -> None:
    def introspect(url, method, headers, body, timeout):
        payload = json.loads(body)
        if "__schema" in payload["query"]:
            return CheckedResponse(200, {}, json.dumps(SCHEMA).encode(), 0.01)
        return CheckedResponse(200, {}, json.dumps({"data": {"hello": "world"}}).encode(), 0.01)

    approved = normalize_graphql_schema(SCHEMA)
    result = run_graphql_check(_ctx(introspect), _gql(
        query=None, assertions=[], introspection=True, schema_snapshot=approved))
    assert result["status"] == "passed"
    assert result["schema_diff"] == []

    broken = json.loads(json.dumps(approved))
    del broken["types"]["Query"]["fields"]["add"]
    broken["types"]["Query"]["fields"]["hello"] = "Int"
    assert diff_graphql_schemas(broken, approved) == [
        "changed field type Query.hello: Int -> String"]
    result = run_graphql_check(_ctx(introspect), _gql(
        query=None, assertions=[], introspection=True,
        schema_snapshot={"types": {"Query": {"kind": "OBJECT", "fields": {
            "hello": "String", "removed_field": "String"}}}}))
    assert result["status"] == "failed"
    assert result["schema_diff"] == ["removed field Query.removed_field"]

    def disabled(url, method, headers, body, timeout):
        return CheckedResponse(400, {}, json.dumps(
            {"errors": [{"message": "introspection disabled"}]}).encode(), 0.01)

    result = run_graphql_check(_ctx(disabled), _gql(
        query=None, assertions=[], introspection=True))
    assert result["status"] == "unsupported"
    assert "introspection" in result["unsupported_reason"]


def _soap(**kw):
    base = {"id": "s1", "name": "soap", "protocol": "soap", "target": "/soap",
            "envelope": "<Envelope><Body><Add/></Body></Envelope>",
            "xml_assertions": [
                {"path": "Envelope.Body.AddResponse.result", "equals": "5"}]}
    return ProtocolCheckSpec.model_validate({**base, **kw})


def test_soap_wsdl_envelope_and_fault() -> None:
    def transport(url, method, headers, body, timeout):
        if url.endswith("?wsdl"):
            return CheckedResponse(200, {}, WSDL, 0.01)
        return CheckedResponse(200, {}, SOAP_OK, 0.01)

    result = run_soap_check(_ctx(transport), _soap(
        wsdl_target="/soap?wsdl", expect_operations=["Add"]))
    assert result["status"] == "passed", result
    assert result["wsdl_operations"] == ["Add", "Subtract"]

    def fault(url, method, headers, body, timeout):
        return CheckedResponse(500, {}, SOAP_FAULT, 0.01)

    result = run_soap_check(_ctx(fault), _soap(xml_assertions=[]))
    assert result["status"] == "failed"
    assert "bad input" in result["soap_fault"]
    result = run_soap_check(_ctx(fault), _soap(
        xml_assertions=[], expect_fault=True, fault_contains="bad input"))
    assert result["status"] == "passed"


def test_soap_xxe_and_remote_import_rejected() -> None:
    with pytest.raises(ValueError, match="XXE"):
        parse_wsdl(b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e "boom">]><definitions/>')

    def transport(url, method, headers, body, timeout):
        return CheckedResponse(200, {}, b"""<definitions
            xmlns="http://schemas.xmlsoap.org/wsdl/">
            <import location="https://evil.example.com/x.wsdl"/>
            <portType><operation name="Add"/></portType></definitions>""", 0.01)

    result = run_soap_check(_ctx(transport), _soap(
        envelope=None, xml_assertions=[], wsdl_target="/soap?wsdl"))
    assert result["status"] == "unsupported"
    assert "remote imports" in result["unsupported_reason"]


def test_real_local_fixture_via_run_payload() -> None:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # noqa: ANN002
            pass

        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length)
            if self.path == "/graphql":
                payload = json.loads(body or b"{}")
                if "__schema" in payload.get("query", ""):
                    data = SCHEMA
                else:
                    data = {"data": {"hello": "world"}}
                raw = json.dumps(data).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
            else:
                raw = SOAP_OK
                self.send_response(200)
                self.send_header("Content-Type", "text/xml")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        spec = {
            "adapter_id": "protocol_adapter",
            "tool_name": "asta-protocol-worker",
            "target_url": f"http://127.0.0.1:{port}/",
            "network_policy": {
                "enabled": True,
                "allowed_targets": [f"http://127.0.0.1:{port}"],
                "allow_private_targets": True,
                "allow_loopback_targets": True,
            },
            "protocol_checks": [
                _gql(introspection=True).model_dump(),
                _soap().model_dump(),
            ],
            "spec_files": [],
        }
        # GraphQL and SOAP run in separate capability groups in a plan;
        # here both execute through the same fixed worker payload.
        output = run_payload({"spec": spec}, env={})
        assert output["raw_outcome"] == "passed", output
        assert output["passed_count"] == 2
    finally:
        server.shutdown()
