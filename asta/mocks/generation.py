"""Deterministic stub generation from G1 routes / OpenAPI (M5b step 5).

No AI, no network, no recording of real traffic.  Response bodies are
schema-shaped examples flagged ``inferred`` unless the OpenAPI document
itself carries an example.  Regeneration preserves user decisions
(approved / rejected / edited stubs are never overwritten).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from asta.mocks.models import MockBundle, MockStub, validate_service_name
from asta.understand.models import CodeIndex

MAX_OPENAPI_BYTES = 2 * 1024 * 1024
_OPENAPI_NAMES = ("openapi.json", "openapi.yaml", "openapi.yml",
                  "swagger.json", "swagger.yaml", "swagger.yml")


def _slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")
    return slug[:80] or "stub"


def _stub_name(method: str, path: str) -> str:
    parts = [p.strip("{}*") for p in path.split("/") if p.strip("{}*")]
    return _slug(f"{method} {' '.join(parts) or 'root'}")


def schema_example(schema: Any, root: dict, *, depth: int = 0) -> Any:
    """Deterministic example value for a JSON-Schema fragment."""
    if depth > 6 or not isinstance(schema, dict):
        return None
    if "example" in schema:
        return schema["example"]
    if isinstance(schema.get("examples"), list) and schema["examples"]:
        return schema["examples"][0]
    if isinstance(schema.get("enum"), list) and schema["enum"]:
        return schema["enum"][0]
    if "default" in schema:
        return schema["default"]
    ref = schema.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/"):
        node: Any = root
        for part in ref[2:].split("/"):
            node = node.get(part.replace("~1", "/").replace("~0", "~"), {}) \
                if isinstance(node, dict) else {}
        return schema_example(node, root, depth=depth + 1)
    for combiner in ("allOf", "oneOf", "anyOf"):
        options = schema.get(combiner)
        if isinstance(options, list) and options:
            if combiner == "allOf":
                merged: dict[str, Any] = {}
                for option in options:
                    value = schema_example(option, root, depth=depth + 1)
                    if isinstance(value, dict):
                        merged.update(value)
                return merged
            return schema_example(options[0], root, depth=depth + 1)
    kind = schema.get("type")
    if kind == "object" or "properties" in schema:
        props = schema.get("properties") or {}
        return {
            str(name): schema_example(prop, root, depth=depth + 1)
            for name, prop in sorted(props.items())
        }
    if kind == "array":
        return [schema_example(schema.get("items") or {}, root, depth=depth + 1)]
    if kind == "integer":
        return 1
    if kind == "number":
        return 1.0
    if kind == "boolean":
        return True
    if kind == "null":
        return None
    fmt = str(schema.get("format") or "")
    return {
        "date-time": "2026-01-01T00:00:00Z",
        "date": "2026-01-01",
        "email": "user@example.invalid",
        "uuid": "00000000-0000-4000-8000-000000000000",
        "uri": "https://example.invalid/",
    }.get(fmt, "string")


def _schema_fields_body(index: CodeIndex, schema_name: str | None) -> Any:
    if schema_name:
        for indexed in index.files:
            for schema in indexed.schemas:
                if schema.name == schema_name:
                    body: dict[str, Any] = {}
                    for field in schema.fields:
                        fname = str(field.get("name") or "")
                        ftype = str(field.get("type") or "str").lower()
                        if not fname:
                            continue
                        body[fname] = (
                            1 if "int" in ftype else
                            1.0 if "float" in ftype or "decimal" in ftype else
                            True if "bool" in ftype else
                            [] if "list" in ftype else
                            {} if "dict" in ftype else "string"
                        )
                    return body
    return {"ok": True}


def stubs_from_index(index: CodeIndex, *, service: str) -> list[dict]:
    """Proposed-stub payloads from G1 routes, deterministically ordered."""
    seen: set[tuple[str, str]] = set()
    payloads: list[dict] = []
    routes = []
    for indexed in index.files:
        for route in indexed.routes:
            routes.append((route, indexed.path))
    for route, _path in sorted(
        routes, key=lambda item: (item[0].method.upper(), item[0].path, item[0].handler)
    ):
        method = route.method.upper()
        if method not in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}:
            continue
        # Normalise framework path params (<id>, :id) to {id}.
        path = re.sub(r"<(?:[^:>]+:)?([^>]+)>", r"{\1}", route.path)
        path = re.sub(r"/:([A-Za-z_][A-Za-z0-9_]*)", r"/{\1}", path)
        if not path.startswith("/"):
            path = "/" + path
        if (method, path) in seen:
            continue
        seen.add((method, path))
        payloads.append({
            "name": _stub_name(method, path),
            "service": service,
            "method": method,
            "path_pattern": path,
            "response_status": 201 if method == "POST" else 200,
            "response_body": _schema_fields_body(index, route.response_schema),
            "inferred": True,
            "source": "g1_route",
            "evidence": (
                f"{route.source_file} {route.framework} handler {route.handler}"
                + (f" response_schema={route.response_schema}"
                   if route.response_schema else "")
            ),
        })
    return payloads


def _reject_remote_refs(value: Any) -> None:
    if isinstance(value, dict):
        ref = value.get("$ref")
        if isinstance(ref, str) and not ref.startswith("#/"):
            raise ValueError(
                "Remote/external OpenAPI $ref references are not allowed."
            )
        for child in value.values():
            _reject_remote_refs(child)
    elif isinstance(value, list):
        for child in value:
            _reject_remote_refs(child)


def load_openapi(source_root: Path, spec_path: str | Path) -> dict:
    """Load an OpenAPI JSON/YAML file from inside the project tree only."""
    root = Path(source_root).resolve()
    candidate = Path(spec_path)
    if not candidate.is_absolute():
        candidate = root / candidate
    candidate = candidate.resolve()
    if root not in candidate.parents and candidate != root:
        raise ValueError("OpenAPI spec must be inside the project source tree.")
    if not candidate.is_file():
        raise ValueError(f"OpenAPI spec not found: {spec_path}")
    if candidate.stat().st_size > MAX_OPENAPI_BYTES:
        raise ValueError("OpenAPI spec exceeds the 2 MiB limit.")
    text = candidate.read_text(encoding="utf-8-sig")
    if candidate.suffix.lower() == ".json":
        import json

        data = json.loads(text)
    else:
        import yaml

        data = yaml.safe_load(text)
    if not isinstance(data, dict) or not isinstance(data.get("paths"), dict):
        raise ValueError("OpenAPI spec has no 'paths' object.")
    _reject_remote_refs(data)
    return data


def discover_openapi(source_root: Path) -> Path | None:
    root = Path(source_root)
    for name in _OPENAPI_NAMES:
        if (root / name).is_file():
            return root / name
    return None


def stubs_from_openapi(spec: dict, *, service: str) -> list[dict]:
    payloads: list[dict] = []
    for path in sorted(spec.get("paths") or {}):
        operations = spec["paths"][path]
        if not isinstance(operations, dict):
            continue
        for method in sorted(operations):
            if method.upper() not in {"GET", "POST", "PUT", "PATCH",
                                      "DELETE", "HEAD", "OPTIONS"}:
                continue
            operation = operations[method] or {}
            responses = operation.get("responses") or {}
            chosen_status, chosen = None, {}
            for code in sorted(responses, key=lambda c: (str(c) == "default", str(c))):
                if str(code).startswith("2") or str(code) == "default":
                    chosen_status = 200 if str(code) == "default" else int(code)
                    chosen = responses[code] or {}
                    break
            if chosen_status is None:
                chosen_status, chosen = 200, {}
            body: Any = {"ok": True}
            inferred = True
            content = (chosen.get("content") or {}).get("application/json") or {}
            if "example" in content:
                body, inferred = content["example"], False
            elif isinstance(content.get("examples"), dict) and content["examples"]:
                first = sorted(content["examples"])[0]
                body = (content["examples"][first] or {}).get("value", body)
                inferred = False
            elif isinstance(content.get("schema"), dict):
                body = schema_example(content["schema"], spec)
                inferred = "example" not in content["schema"]
            payloads.append({
                "name": _slug(operation.get("operationId") or
                              _stub_name(method, str(path))),
                "service": service,
                "method": method.upper(),
                "path_pattern": str(path),
                "response_status": chosen_status,
                "response_body": body,
                "inferred": inferred,
                "source": "openapi",
                "evidence": f"OpenAPI {method.upper()} {path}"
                            + (f" operationId={operation['operationId']}"
                               if operation.get("operationId") else ""),
            })
    return payloads


def merge_generated(
    existing: MockBundle | None,
    payloads: list[dict],
    *,
    project_id: str | None,
) -> MockBundle:
    """Merge proposals into the bundle, preserving user decisions."""
    bundle = existing or MockBundle(project_id=project_id)
    bundle.project_id = project_id
    by_identity = {stub.identity: stub for stub in bundle.stubs}
    used_names = {stub.name for stub in bundle.stubs}
    added = 0
    for payload in payloads:
        service = validate_service_name(payload.get("service") or "default")
        identity = (service, str(payload["method"]).upper(),
                    str(payload["path_pattern"]).rstrip("/") or "/")
        if identity in by_identity:
            continue  # never overwrite approved/rejected/edited/proposed
        name = str(payload["name"])
        base, suffix = name, 2
        while name in used_names:
            name = f"{base}-{suffix}"
            suffix += 1
        used_names.add(name)
        stub = MockStub(id=bundle.next_id(), **{**payload, "name": name,
                                                "service": service})
        bundle.stubs.append(stub)
        by_identity[identity] = stub
        added += 1
    bundle.stubs.sort(key=lambda s: (s.service, s.method, s.path_pattern, s.id))
    bundle.notice = (
        f"{added} new proposed stub(s); existing user decisions preserved. "
        "Bodies flagged inferred are schema-shaped guesses — review/edit "
        "before approving. Stubs run only inside the sandbox network."
    )
    from asta.understand.models import utc_now_iso

    bundle.generated_at = utc_now_iso()
    return bundle
