"""Synthetic data factory for deterministic test matrix generation (ASTA-233).

Generates deterministic synthetic test data covering all 6 required categories
(happy_path, boundary, empty_null, unicode, invalid_auth, malformed)
from context schemas, OpenAPI specs, and optional AI enrichment.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from asta.audit import SecretRedactor

logger = logging.getLogger(__name__)

SYNTHETIC_CATEGORIES: tuple[SyntheticCategory, ...] = (
    "happy_path",
    "boundary",
    "empty_null",
    "unicode",
    "invalid_auth",
    "malformed",
)

SyntheticCategory = Literal[
    "happy_path",
    "boundary",
    "empty_null",
    "unicode",
    "invalid_auth",
    "malformed",
]


class SyntheticFieldSpec(BaseModel):
    """Field specification for synthetic data generation."""

    model_config = ConfigDict(extra="forbid")

    name: str
    field_type: str = "string"
    format: str | None = None
    required: bool = True
    description: str = ""
    enum_values: list[Any] = Field(default_factory=list)
    min_length: int | None = None
    max_length: int | None = None
    minimum: int | float | None = None
    maximum: int | float | None = None
    pattern: str | None = None


class SyntheticDataRow(BaseModel):
    """Single synthetic data row for a test case."""

    model_config = ConfigDict(extra="forbid")

    label: str
    category: SyntheticCategory
    synthetic: Literal[True] = True
    payload: dict[str, Any] = Field(default_factory=dict)
    expected_valid: bool


class SyntheticDataset(BaseModel):
    """Deterministic synthetic test dataset."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = "1.0"
    target_name: str
    focus: str | None = None
    synthetic: Literal[True] = True
    schema_source: str = ""
    rows: list[SyntheticDataRow] = Field(default_factory=list)


class _AIEnrichedRowsPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rows: list[SyntheticDataRow] = Field(default_factory=list)


def _map_type(raw_type: str | None) -> str:
    lowered = (raw_type or "string").strip().lower()
    mapping = {
        "str": "string",
        "string": "string",
        "int": "integer",
        "integer": "integer",
        "float": "number",
        "number": "number",
        "decimal": "number",
        "bool": "boolean",
        "boolean": "boolean",
        "list": "array",
        "array": "array",
        "dict": "object",
        "object": "object",
    }
    return mapping.get(lowered, "string")


def _dedupe_fields(fields: list[SyntheticFieldSpec]) -> list[SyntheticFieldSpec]:
    seen: set[str] = set()
    unique: list[SyntheticFieldSpec] = []
    for item in fields:
        if item.name and item.name not in seen:
            seen.add(item.name)
            unique.append(item)
    return unique


def fields_from_context_schema(schema: BaseModel | dict[str, Any]) -> list[SyntheticFieldSpec]:
    """Extract field specifications from a SchemaContract or ContextBundle."""
    data = schema.model_dump() if isinstance(schema, BaseModel) else dict(schema)
    fields: list[SyntheticFieldSpec] = []

    if "fields" in data and isinstance(data["fields"], list):
        for field_item in data["fields"]:
            if isinstance(field_item, dict) and field_item.get("name"):
                fields.append(
                    SyntheticFieldSpec(
                        name=str(field_item["name"]),
                        field_type=_map_type(field_item.get("type")),
                        required=True,
                        description=f"From schema {data.get('name', '')}".strip(),
                    )
                )

    for module in data.get("modules", []) or []:
        if not isinstance(module, dict):
            continue
        for route in module.get("routes", []) or []:
            path = str(route.get("path", ""))
            for param in re.findall(r"\{([^}]+)\}", path):
                fields.append(
                    SyntheticFieldSpec(
                        name=param,
                        field_type="string",
                        format="path-param",
                        required=True,
                        description=f"Path parameter from {path}",
                    )
                )
        for schema_contract in module.get("schemas", []) or []:
            for field_item in schema_contract.get("fields", []) or []:
                if isinstance(field_item, dict) and field_item.get("name"):
                    fields.append(
                        SyntheticFieldSpec(
                            name=str(field_item["name"]),
                            field_type=_map_type(field_item.get("type")),
                            required=True,
                            description=f"From schema {schema_contract.get('name', '')}".strip(),
                        )
                    )

    return _dedupe_fields(fields)


def fields_from_openapi_schema(schema_obj: dict[str, Any]) -> list[SyntheticFieldSpec]:
    """Extract field specifications from an OpenAPI schema or JSON Schema object."""
    fields: list[SyntheticFieldSpec] = []

    def _collect_object(obj: dict[str, Any]) -> None:
        properties = obj.get("properties")
        if not isinstance(properties, dict):
            return
        required = set(obj.get("required") or [])
        for prop_name, prop_schema in properties.items():
            if not isinstance(prop_schema, dict):
                continue
            fields.append(
                SyntheticFieldSpec(
                    name=str(prop_name),
                    field_type=_map_type(prop_schema.get("type")),
                    format=prop_schema.get("format"),
                    required=prop_name in required,
                    description=str(prop_schema.get("description") or ""),
                    enum_values=list(prop_schema.get("enum") or []),
                    min_length=prop_schema.get("minLength"),
                    max_length=prop_schema.get("maxLength"),
                    minimum=prop_schema.get("minimum"),
                    maximum=prop_schema.get("maximum"),
                    pattern=prop_schema.get("pattern"),
                )
            )

    _collect_object(schema_obj)

    for schema in ((schema_obj.get("components") or {}).get("schemas") or {}).values():
        if isinstance(schema, dict):
            _collect_object(schema)

    for path_item in (schema_obj.get("paths") or {}).values():
        if not isinstance(path_item, dict):
            continue
        for method in ("get", "post", "put", "patch", "delete"):
            op = path_item.get(method)
            if not isinstance(op, dict):
                continue
            content = (op.get("requestBody") or {}).get("content") or {}
            for media in content.values():
                if isinstance(media, dict) and isinstance(media.get("schema"), dict):
                    _collect_object(media["schema"])

    return _dedupe_fields(fields)


type _GenFunc = Callable[[SyntheticFieldSpec], Any]


def _gen_happy_string(spec: SyntheticFieldSpec) -> str:
    if spec.enum_values:
        return str(spec.enum_values[0])
    if spec.format == "email":
        return "user@example.com"
    if spec.format == "uuid":
        return "550e8400-e29b-41d4-a716-446655440000"
    if spec.format == "date-time":
        return "2024-01-15T10:30:00Z"
    if spec.format == "date":
        return "2024-01-15"
    if spec.format == "uri":
        return "https://example.com/api/resource"
    base = "valid_value" if spec.pattern else "valid_string"
    if spec.min_length is not None and len(base) < spec.min_length:
        base = "a" * spec.min_length
    if spec.max_length is not None and len(base) > spec.max_length:
        base = base[: max(1, spec.max_length)]
    return base


def _gen_boundary_string(spec: SyntheticFieldSpec) -> str:
    if spec.enum_values:
        return str(spec.enum_values[-1])
    if spec.min_length is not None:
        return "a" * spec.min_length
    if spec.max_length is not None:
        return "a" * spec.max_length
    return "x"


def _gen_happy_int(spec: SyntheticFieldSpec) -> int:
    if spec.minimum is not None and spec.maximum is not None:
        return int((spec.minimum + spec.maximum) // 2)
    if spec.minimum is not None:
        return int(spec.minimum)
    if spec.maximum is not None:
        return int(spec.maximum)
    return 42


def _gen_boundary_int(spec: SyntheticFieldSpec) -> int:
    if spec.minimum is not None:
        return int(spec.minimum)
    if spec.maximum is not None:
        return int(spec.maximum)
    return 0


def _gen_happy_float(spec: SyntheticFieldSpec) -> float:
    if spec.minimum is not None and spec.maximum is not None:
        return float((spec.minimum + spec.maximum) / 2)
    if spec.minimum is not None:
        return float(spec.minimum)
    if spec.maximum is not None:
        return float(spec.maximum)
    return 3.14


def _gen_boundary_float(spec: SyntheticFieldSpec) -> float:
    if spec.minimum is not None:
        return float(spec.minimum)
    if spec.maximum is not None:
        return float(spec.maximum)
    return 0.0


_CATEGORY_GENERATORS: dict[str, dict[str, _GenFunc]] = {
    "happy_path": {
        "string": _gen_happy_string,
        "integer": _gen_happy_int,
        "number": _gen_happy_float,
        "boolean": lambda _s: True,
        "array": lambda _s: ["item1", "item2"],
        "object": lambda _s: {"key": "value"},
    },
    "boundary": {
        "string": _gen_boundary_string,
        "integer": _gen_boundary_int,
        "number": _gen_boundary_float,
        "boolean": lambda _s: False,
        "array": lambda _s: [],
        "object": lambda _s: {},
    },
    "empty_null": {
        "string": lambda _s: "",
        "integer": lambda _s: None,
        "number": lambda _s: None,
        "boolean": lambda _s: None,
        "array": lambda _s: [],
        "object": lambda _s: {},
    },
    "unicode": {
        "string": lambda _s: "café-🚀-тест",
        "integer": lambda _s: 42,
        "number": lambda _s: 3.14,
        "boolean": lambda _s: True,
        "array": lambda _s: ["café", "🚀", "тест"],
        "object": lambda _s: {"unicode": "café-🚀-тест"},
    },
    "invalid_auth": {
        "string": lambda _s: "SYNTHETIC_INVALID_BEARER_TOKEN",
        "integer": lambda _s: -1,
        "number": lambda _s: -1.0,
        "boolean": lambda _s: False,
        "array": lambda _s: ["invalid"],
        "object": lambda _s: {"auth": "SYNTHETIC_INVALID_BEARER_TOKEN"},
    },
    "malformed": {
        "string": lambda _s: "{malformed",
        "integer": lambda _s: "not_a_number",
        "number": lambda _s: "NaN",
        "boolean": lambda _s: "not_boolean",
        "array": lambda _s: "not_an_array",
        "object": lambda _s: "{malformed",
    },
}


def validate_row_against_fields(row: SyntheticDataRow, fields: list[SyntheticFieldSpec]) -> bool:
    """Validate whether a synthetic row's payload satisfies all field constraints."""
    for field_item in fields:
        value = row.payload.get(field_item.name)
        if value is None:
            if field_item.required:
                return False
            continue

        if field_item.field_type == "string" and not isinstance(value, str):
            return False
        if field_item.field_type == "integer" and (isinstance(value, bool) or not isinstance(value, int)):
            return False
        if field_item.field_type == "number" and (
            isinstance(value, bool) or not isinstance(value, (int, float))
        ):
            return False
        if field_item.field_type == "boolean" and not isinstance(value, bool):
            return False
        if field_item.field_type == "array" and not isinstance(value, list):
            return False
        if field_item.field_type == "object" and not isinstance(value, dict):
            return False

        if field_item.enum_values and value not in field_item.enum_values:
            return False

        if field_item.field_type in ("integer", "number") and isinstance(value, (int, float)):
            if field_item.minimum is not None and value < field_item.minimum:
                return False
            if field_item.maximum is not None and value > field_item.maximum:
                return False

        if field_item.field_type == "string" and isinstance(value, str):
            if field_item.min_length is not None and len(value) < field_item.min_length:
                return False
            if field_item.max_length is not None and len(value) > field_item.max_length:
                return False

        if field_item.pattern and isinstance(value, str):
            try:
                if not re.match(field_item.pattern, value):
                    return False
            except re.error:
                return False

    return True


def _redact_rows(rows: list[SyntheticDataRow]) -> list[SyntheticDataRow]:
    if not rows:
        return []
    raw_json = json.dumps([r.model_dump() for r in rows])
    redacted_json, _ = SecretRedactor.redact_json_text(raw_json)
    parsed = json.loads(redacted_json)
    return [SyntheticDataRow.model_validate({**item, "synthetic": True}) for item in parsed]


def _ai_enrich_rows(
    rows: list[SyntheticDataRow],
    fields: list[SyntheticFieldSpec],
    llm_client: Any,
    untrusted_context: str | None,
    confirm_remote_cb: Callable[[Any], bool] | None = None,
) -> list[SyntheticDataRow]:
    """Optionally enrich deterministic rows via AITask.DRAFT_SCENARIOS, falling back on error."""
    from asta.ai.provider import AITask

    try:
        field_summary = json.dumps([f.model_dump() for f in fields[:12]], indent=2)
        user_prompt = (
            "Generate up to 2 additional synthetic edge-case rows for the fields provided in untrusted context.\n"
            "Every row MUST set synthetic=true and use placeholder values only."
        )
        combined_untrusted = f"Fields:\n{field_summary}"
        if untrusted_context:
            combined_untrusted += f"\n\n{untrusted_context}"
        result = llm_client.generate_structured(
            task=AITask.DRAFT_SCENARIOS,
            system_prompt="You synthesize safe, strictly synthetic boundary test data.",
            user_prompt=user_prompt,
            response_model=_AIEnrichedRowsPayload,
            untrusted_context=combined_untrusted,
            confirm_remote_cb=confirm_remote_cb,
        )
        extra_rows = getattr(result.parsed, "rows", []) or []
        combined = list(rows) + list(extra_rows[:4])
        return _redact_rows(combined)
    except Exception as exc:
        logger.warning("AI synthetic row enrichment skipped (%s); keeping deterministic rows.", exc)
        return rows


def generate_synthetic_matrix(
    *,
    fields: list[SyntheticFieldSpec],
    categories: list[SyntheticCategory] | None = None,
    rows_per_category: int = 1,
    target_name: str,
    focus: str | None = None,
    schema_source: str = "",
    ai_enrich: bool = False,
    llm_client: Any = None,
    untrusted_context: str | None = None,
    confirm_remote_cb: Callable[[Any], bool] | None = None,
) -> SyntheticDataset:
    """Generate a deterministic synthetic dataset covering all 6 categories."""
    effective_fields = fields or [
        SyntheticFieldSpec(name="input", field_type="string", required=True)
    ]
    selected_categories: tuple[SyntheticCategory, ...] | list[SyntheticCategory] = (
        categories or list(SYNTHETIC_CATEGORIES)
    )

    rows: list[SyntheticDataRow] = []
    for category in selected_categories:
        generator_map = _CATEGORY_GENERATORS.get(category, _CATEGORY_GENERATORS["happy_path"])
        for idx in range(max(1, rows_per_category)):
            payload: dict[str, Any] = {}
            for field_spec in effective_fields:
                generator = generator_map.get(field_spec.field_type, lambda _s: "default")
                payload[field_spec.name] = generator(field_spec)
            candidate = SyntheticDataRow(
                label=f"{category}_{idx + 1}",
                category=category,
                synthetic=True,
                payload=payload,
                expected_valid=category in ("happy_path", "boundary", "unicode"),
            )
            if category in ("happy_path", "boundary") and effective_fields:
                # Recompute expected_valid strictly from field constraints for positive rows
                candidate = candidate.model_copy(
                    update={"expected_valid": validate_row_against_fields(candidate, effective_fields)}
                )
            rows.append(candidate)

    rows = _redact_rows(rows)

    if ai_enrich and llm_client is not None:
        rows = _ai_enrich_rows(
            rows,
            effective_fields,
            llm_client,
            untrusted_context,
            confirm_remote_cb=confirm_remote_cb,
        )

    return SyntheticDataset(
        target_name=target_name,
        focus=focus,
        synthetic=True,
        schema_source=schema_source,
        rows=rows,
    )


def render_pytest_parametrize_block(dataset: SyntheticDataset) -> str:
    """Generate a syntactically valid @pytest.mark.parametrize block from a dataset."""
    if not dataset.rows:
        return ""

    all_fields: set[str] = set()
    for row in dataset.rows:
        all_fields.update(row.payload.keys())
    field_names = sorted(all_fields)
    if not field_names:
        return ""

    arg_names = ", ".join(field_names)
    test_cases: list[str] = []
    for row in dataset.rows:
        values = [repr(row.payload.get(field_name)) for field_name in field_names]
        if len(values) == 1:
            test_cases.append(f"    {values[0]}")
        else:
            test_cases.append(f"    ({', '.join(values)})")

    joined = ",\n".join(test_cases)
    return f'@pytest.mark.parametrize(\n    "{arg_names}",\n    [\n{joined}\n    ],\n)'


def render_playwright_data_rows(dataset: SyntheticDataset) -> str:
    """Generate Playwright test data rows as a TypeScript array literal."""
    if not dataset.rows:
        return "const testData = [];"
    serialized = json.dumps([row.model_dump() for row in dataset.rows], indent=2)
    return f"const testData = {serialized};"


__all__ = [
    "SYNTHETIC_CATEGORIES",
    "SyntheticCategory",
    "SyntheticFieldSpec",
    "SyntheticDataRow",
    "SyntheticDataset",
    "fields_from_context_schema",
    "fields_from_openapi_schema",
    "generate_synthetic_matrix",
    "validate_row_against_fields",
    "render_pytest_parametrize_block",
    "render_playwright_data_rows",
]
