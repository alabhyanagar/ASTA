"""Protocol check execution: GraphQL + SOAP (step 3), WS/gRPC later steps.

Fixed worker code only; transport is the egress-checked request function
from WorkerContext. Verdicts derive from responses/assertions only.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import xml.etree.ElementTree as ET
from typing import Any

from asta.protocols.models import (
    ProtocolCheckSpec,
    assertion_result,
    evaluate_value_assertions,
    finalize_check_result,
)

INTROSPECTION_QUERY = """
query AstaIntrospection {
  __schema {
    queryType { name }
    mutationType { name }
    types {
      kind name
      fields(includeDeprecated: true) {
        name
        type { kind name ofType { kind name ofType { kind name ofType { kind name } } } }
      }
    }
  }
}
""".strip()


def _excerpt(text: str, limit: int = 2048) -> str:
    return text[:limit]


def _type_name(type_ref: Any) -> str:
    if not isinstance(type_ref, dict):
        return str(type_ref or "")
    kind = type_ref.get("kind") or ""
    name = type_ref.get("name")
    inner = _type_name(type_ref.get("ofType")) if type_ref.get("ofType") else ""
    if kind == "NON_NULL":
        return f"{inner}!"
    if kind == "LIST":
        return f"[{inner}]"
    return name or inner or kind


def normalize_graphql_schema(raw: Any) -> dict[str, Any]:
    """Normalize introspection JSON / snapshot / SDL-ish dict to type map."""
    if isinstance(raw, dict) and "types" in raw and isinstance(raw["types"], dict):
        return {"types": raw["types"]}
    schema = None
    if isinstance(raw, dict):
        if isinstance(raw.get("__schema"), dict):
            schema = raw["__schema"]
        elif isinstance((raw.get("data") or {}).get("__schema"), dict):
            schema = raw["data"]["__schema"]
    types: dict[str, Any] = {}
    if schema:
        for entry in schema.get("types") or []:
            name = entry.get("name") or ""
            if not name or name.startswith("__"):
                continue
            fields = {
                f.get("name"): _type_name(f.get("type"))
                for f in entry.get("fields") or []
                if f.get("name")
            }
            types[name] = {"kind": entry.get("kind") or "", "fields": fields}
    return {"types": types}


def parse_graphql_sdl(text: str) -> dict[str, Any]:
    types: dict[str, Any] = {}
    for match in re.finditer(
        r"\b(type|input|interface)\s+(\w+)[^{]*\{([^}]*)\}", text, re.DOTALL
    ):
        kind, name, body = match.group(1), match.group(2), match.group(3)
        fields: dict[str, str] = {}
        for line in body.splitlines():
            field = re.match(r"\s*(\w+)\s*(?:\([^)]*\))?\s*:\s*([\[\]\w!]+)", line)
            if field:
                fields[field.group(1)] = field.group(2)
        types[name] = {"kind": kind.upper(), "fields": fields}
    return {"types": types}


def diff_graphql_schemas(
    approved: dict[str, Any], current: dict[str, Any]
) -> list[str]:
    """Breaking changes: removed type/field, changed field type."""
    breaking: list[str] = []
    approved_types = approved.get("types") or {}
    current_types = current.get("types") or {}
    for name in sorted(approved_types):
        if name not in current_types:
            breaking.append(f"removed type {name}")
            continue
        approved_fields = (approved_types[name] or {}).get("fields") or {}
        current_fields = (current_types[name] or {}).get("fields") or {}
        for field in sorted(approved_fields):
            if field not in current_fields:
                breaking.append(f"removed field {name}.{field}")
            elif str(approved_fields[field]) != str(current_fields[field]):
                breaking.append(
                    f"changed field type {name}.{field}: "
                    f"{approved_fields[field]} -> {current_fields[field]}"
                )
    return breaking


def _graphql_post(ctx: Any, check: ProtocolCheckSpec, query: str,
                  variables: dict[str, Any]) -> tuple[Any, dict[str, Any]]:
    from asta.worker.protocol_worker import resolve_target_url

    url = resolve_target_url(ctx.base_url, check.target)
    ctx.check_target_allowed(url)
    body: dict[str, Any] = {"query": query, "variables": variables}
    if check.operation_name:
        body["operationName"] = check.operation_name
    headers = {"Content-Type": "application/json", **ctx.auth_headers()}
    response = ctx.request(
        url, "POST", headers, json.dumps(body).encode(),
        timeout=min(check.timeout_seconds, 30.0),
    )
    try:
        data = json.loads(response.content.decode("utf-8"))
        if not isinstance(data, dict):
            data = {"data": data}
    except (ValueError, UnicodeDecodeError):
        data = {}
    return response, data


def run_graphql_check(ctx: Any, check: ProtocolCheckSpec) -> dict[str, Any]:
    started = time.monotonic()
    assertions: list[dict[str, Any]] = []
    evidence: dict[str, Any] = {"target": check.target}
    extra: dict[str, Any] = {}
    introspection_unsupported: str | None = None
    try:
        if check.introspection:
            response, data = _graphql_post(ctx, check, INTROSPECTION_QUERY, {})
            schema_data = (data.get("data") or {}).get("__schema")
            if response.status_code != 200 or not schema_data:
                errors = data.get("errors") or []
                message = (
                    errors[0].get("message") if errors and isinstance(errors[0], dict)
                    else f"HTTP {response.status_code}"
                )
                introspection_unsupported = (
                    f"unsupported: GraphQL introspection unavailable ({message})"
                )
                extra["introspection_status"] = "unsupported"
            else:
                current = normalize_graphql_schema(data)
                snapshot_hash = hashlib.sha256(
                    json.dumps(current, sort_keys=True).encode()
                ).hexdigest()
                extra["schema_snapshot"] = current
                extra["schema_hash"] = snapshot_hash
                extra["introspection_status"] = "ok"
                evidence["schema_types"] = sorted(current["types"])[:100]
                approved = None
                if check.schema_snapshot is not None:
                    approved = normalize_graphql_schema(check.schema_snapshot)
                elif check.schema_file:
                    from asta.worker.protocol_worker import load_bound_source_file

                    raw = load_bound_source_file(
                        check.schema_file,
                        ctx.spec.get("bound_files") or {},
                        source_root=ctx.source_root,
                    )
                    approved = parse_graphql_sdl(raw.decode("utf-8", errors="replace"))
                if approved is not None:
                    breaking = diff_graphql_schemas(approved, current)
                    extra["schema_diff"] = breaking
                    assertions.append(assertion_result(
                        "schema_no_breaking_changes", not breaking,
                        expected="no removed/changed types or fields",
                        actual=breaking or "no breaking changes",
                        message="; ".join(breaking),
                    ))
                else:
                    assertions.append(assertion_result(
                        "introspection_snapshot", bool(current["types"]),
                        expected="schema with types",
                        actual=f"{len(current['types'])} types, sha256 {snapshot_hash[:12]}",
                    ))
        if check.query:
            response, data = _graphql_post(ctx, check, check.query, check.variables)
            evidence["status_code"] = response.status_code
            evidence["response_excerpt"] = _excerpt(
                response.content.decode("utf-8", errors="replace"))
            expected_status = check.expect_status or 200
            assertions.append(assertion_result(
                "http_status", response.status_code == expected_status,
                expected=expected_status, actual=response.status_code,
            ))
            errors = data.get("errors") or []
            expect_errors = bool(check.expect_errors)
            assertions.append(assertion_result(
                "graphql_errors", bool(errors) == expect_errors,
                expected="errors present" if expect_errors else "no errors",
                actual=[e.get("message") for e in errors if isinstance(e, dict)] or "no errors",
                message="" if bool(errors) == expect_errors else (
                    "GraphQL errors mismatch: "
                    + "; ".join(str(e.get("message")) for e in errors if isinstance(e, dict))
                ),
            ))
            if check.error_contains:
                joined = "; ".join(
                    str(e.get("message")) for e in errors if isinstance(e, dict))
                assertions.append(assertion_result(
                    "graphql_error_contains", check.error_contains in joined,
                    expected=check.error_contains, actual=joined,
                ))
            assertions.extend(evaluate_value_assertions(data, check.assertions))
    except Exception as exc:  # diagnosable first error, never a silent pass
        return finalize_check_result(
            check, kind="graphql", assertions=assertions,
            duration_seconds=time.monotonic() - started, evidence=evidence,
            first_error=f"{type(exc).__name__}: {exc}", extra=extra,
        )
    if introspection_unsupported and not check.query:
        return finalize_check_result(
            check, kind="graphql", assertions=[], evidence=evidence,
            duration_seconds=time.monotonic() - started,
            unsupported_reason=introspection_unsupported, extra=extra,
        )
    result = finalize_check_result(
        check, kind="graphql", assertions=assertions, evidence=evidence,
        duration_seconds=time.monotonic() - started, extra=extra,
    )
    if introspection_unsupported and result["status"] == "passed":
        result["status"] = "inconclusive"
        result["first_error"] = introspection_unsupported
    return result


# --- SOAP -------------------------------------------------------------------

def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag.rsplit(":", 1)[-1]


def parse_xml_safe(raw: bytes) -> ET.Element:
    text = raw.decode("utf-8", errors="replace")
    if re.search(r"<!\s*(DOCTYPE|ENTITY)\b", text, re.IGNORECASE):
        raise ValueError("XML with DOCTYPE/ENTITY declarations is rejected (XXE-safe)")
    return ET.fromstring(raw)


def parse_wsdl(raw: bytes) -> dict[str, Any]:
    root = parse_xml_safe(raw)
    operations: list[str] = []
    imports: list[str] = []
    for elem in root.iter():
        if _local(elem.tag) == "operation" and elem.get("name"):
            if elem.get("name") not in operations:
                operations.append(str(elem.get("name")))
        if _local(elem.tag) in {"import", "include"}:
            location = elem.get("location") or elem.get("schemaLocation") or ""
            if location.startswith(("http://", "https://")):
                imports.append(location)
    return {"operations": operations, "remote_imports": imports}


def xml_to_dict(elem: ET.Element) -> Any:
    children = list(elem)
    text = (elem.text or "").strip()
    if not children:
        return text
    out: dict[str, Any] = {}
    for child in children:
        key = _local(child.tag)
        value = xml_to_dict(child)
        if key in out:
            existing = out[key]
            out[key] = [*existing, value] if isinstance(existing, list) else [existing, value]
        else:
            out[key] = value
    if text:
        out["_text"] = text
    return out


def find_soap_fault(root: ET.Element) -> str | None:
    for elem in root.iter():
        if _local(elem.tag) == "Fault":
            parts = [
                (child.text or "").strip()
                for child in elem.iter()
                if _local(child.tag) in {"faultstring", "faultcode", "Text", "Value"}
                and (child.text or "").strip()
            ]
            return "; ".join(parts) or "SOAP Fault"
    return None


def run_soap_check(ctx: Any, check: ProtocolCheckSpec) -> dict[str, Any]:
    from asta.worker.protocol_worker import load_bound_source_file, resolve_target_url

    started = time.monotonic()
    assertions: list[dict[str, Any]] = []
    evidence: dict[str, Any] = {"target": check.target}
    extra: dict[str, Any] = {}
    try:
        wsdl_raw: bytes | None = None
        if check.wsdl_file:
            wsdl_raw = load_bound_source_file(
                check.wsdl_file, ctx.spec.get("bound_files") or {},
                source_root=ctx.source_root,
            )
        elif check.wsdl_target:
            url = resolve_target_url(ctx.base_url, check.wsdl_target)
            ctx.check_target_allowed(url)
            response = ctx.request(
                url, "GET", ctx.auth_headers(), None,
                timeout=min(check.timeout_seconds, 30.0),
            )
            if response.status_code != 200:
                raise ValueError(f"WSDL fetch failed with HTTP {response.status_code}")
            wsdl_raw = response.content
        if wsdl_raw is not None:
            parsed = parse_wsdl(wsdl_raw)
            extra["wsdl_operations"] = parsed["operations"]
            evidence["wsdl_operations"] = parsed["operations"]
            if parsed["remote_imports"]:
                return finalize_check_result(
                    check, kind="soap", assertions=assertions, evidence=evidence,
                    duration_seconds=time.monotonic() - started,
                    unsupported_reason=(
                        "unsupported: WSDL remote imports are not fetched: "
                        + ", ".join(parsed["remote_imports"][:3])
                    ),
                    extra=extra,
                )
            assertions.append(assertion_result(
                "wsdl_operations_present", bool(parsed["operations"]),
                expected="at least one operation", actual=parsed["operations"],
            ))
            for operation in check.expect_operations:
                assertions.append(assertion_result(
                    f"wsdl_operation:{operation}",
                    operation in parsed["operations"],
                    expected=operation, actual=parsed["operations"],
                ))
        if check.envelope:
            url = resolve_target_url(ctx.base_url, check.target)
            ctx.check_target_allowed(url)
            headers = {
                "Content-Type": "text/xml; charset=utf-8",
                **ctx.auth_headers(),
            }
            if check.soap_action:
                headers["SOAPAction"] = f'"{check.soap_action}"'
            response = ctx.request(
                url, "POST", headers, check.envelope.encode(),
                timeout=min(check.timeout_seconds, 30.0),
            )
            evidence["status_code"] = response.status_code
            evidence["response_excerpt"] = _excerpt(
                response.content.decode("utf-8", errors="replace"))
            if check.expect_status is not None:
                assertions.append(assertion_result(
                    "http_status", response.status_code == check.expect_status,
                    expected=check.expect_status, actual=response.status_code,
                ))
            root = parse_xml_safe(response.content)
            fault = find_soap_fault(root)
            extra["soap_fault"] = fault
            expect_fault = bool(check.expect_fault)
            assertions.append(assertion_result(
                "soap_fault", (fault is not None) == expect_fault,
                expected="SOAP Fault" if expect_fault else "no SOAP Fault",
                actual=fault or "no fault",
                message="" if (fault is not None) == expect_fault else (
                    f"SOAP Fault mismatch: {fault or 'no fault'}"
                ),
            ))
            if check.fault_contains:
                assertions.append(assertion_result(
                    "soap_fault_contains",
                    bool(fault) and check.fault_contains in fault,
                    expected=check.fault_contains, actual=fault,
                ))
            data = {_local(root.tag): xml_to_dict(root)}
            assertions.extend(evaluate_value_assertions(data, check.xml_assertions))
    except Exception as exc:
        return finalize_check_result(
            check, kind="soap", assertions=assertions, evidence=evidence,
            duration_seconds=time.monotonic() - started,
            first_error=f"{type(exc).__name__}: {exc}", extra=extra,
        )
    return finalize_check_result(
        check, kind="soap", assertions=assertions, evidence=evidence,
        duration_seconds=time.monotonic() - started, extra=extra,
    )


def run_protocol_check(ctx: Any, check: ProtocolCheckSpec, *, clients: Any = None) -> dict:
    if check.protocol == "graphql":
        return run_graphql_check(ctx, check)
    if check.protocol == "soap":
        return run_soap_check(ctx, check)
    if check.protocol == "websocket":
        from asta.protocols.websocket_execution import run_websocket_check

        return run_websocket_check(ctx, check, clients=clients)
    if check.protocol == "grpc":
        from asta.protocols.grpc_execution import run_grpc_check

        return run_grpc_check(ctx, check, clients=clients)
    return finalize_check_result(
        check, kind=check.protocol, assertions=[], duration_seconds=0.0,
        unsupported_reason=f"unsupported protocol: {check.protocol}",
    )
