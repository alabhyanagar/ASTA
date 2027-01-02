"""Type/level/technique selection validation + proposal (G2).

The user selects what testing to design; ASTA proposes defaults with reasons
and validates combinations deterministically. Invalid combinations are
rejected with the rule named and a valid alternative — never silently ignored.
"""

from __future__ import annotations

from asta.cases.models import CASE_LEVELS, CASE_TYPES, MANUAL_TYPES, TECHNIQUES, Selection

# Technique -> types it can design cases for.
TECHNIQUE_TYPES: dict[str, frozenset[str]] = {
    "equivalence": frozenset({"unit", "api", "system", "ui", "integration"}),
    "boundary": frozenset({"unit", "api", "system", "ui", "integration"}),
    "decision_table": frozenset({"unit", "integration", "system"}),
    "state_transition": frozenset({"ui", "system", "integration"}),
    "error_guessing": frozenset(CASE_TYPES),
    "use_case_scenario": frozenset(CASE_TYPES),
    "checklist": MANUAL_TYPES,
    # M5b: mutation measures unit/integration test strength only.
    "mutation": frozenset({"unit", "integration"}),
    # M5c: protocol checks design api/integration/system cases; async
    # outcome verification designs integration/system cases.
    "protocol": frozenset({"api", "integration", "system"}),
    "async": frozenset({"integration", "system"}),
    "db_migration": frozenset({"integration", "system"}),
    "authz": frozenset({"api", "integration", "system", "security"}),
    "load": frozenset({"integration", "system", "security"}),
    "dast": frozenset({"api", "integration", "system", "security"}),
    "iac": frozenset({"integration", "system", "security"}),
    "mobile_test": frozenset({"system", "ui", "integration"}),
}

# Type -> levels at which it can be designed.
TYPE_LEVELS: dict[str, frozenset[str]] = {
    "unit": frozenset({"unit"}),
    "integration": frozenset({"integration", "system"}),
    "api": frozenset({"integration", "system"}),
    "system": frozenset({"system"}),
    "ui": frozenset({"system", "acceptance"}),
    "accessibility": frozenset({"system", "acceptance"}),
    "security": frozenset({"unit", "integration", "system"}),
    "regression": frozenset(CASE_LEVELS),
    "exploratory": frozenset({"system", "acceptance"}),
    "usability": frozenset({"system", "acceptance"}),
    "acceptance": frozenset({"acceptance"}),
}

NATURAL_LEVEL: dict[str, str] = {
    "unit": "unit",
    "integration": "integration",
    "api": "system",
    "system": "system",
    "ui": "system",
    "accessibility": "system",
    "security": "system",
    "regression": "system",
    "exploratory": "system",
    "usability": "system",
    "acceptance": "acceptance",
}

BOX_BY_TYPE: dict[str, str] = {
    "unit": "white",
    "integration": "grey",
    "api": "grey",
    "security": "grey",
}


def box_for(case_type: str) -> str:
    return BOX_BY_TYPE.get(case_type, "black")


def level_for(case_type: str, requested: str | None) -> str:
    if requested and requested in TYPE_LEVELS.get(case_type, frozenset()):
        return requested
    return NATURAL_LEVEL.get(case_type, "system")


def parse_csv(values: list[str] | tuple[str, ...] | None) -> list[str]:
    out: list[str] = []
    for value in values or []:
        for part in str(value).split(","):
            part = part.strip().lower().replace("-", "_").replace(" ", "_")
            if part and part not in out:
                out.append(part)
    return out


def validate_selection(selection: Selection) -> Selection:
    """Raise ValueError naming every broken rule; return selection if valid."""
    errors: list[str] = []
    for t in selection.types:
        if t not in CASE_TYPES:
            errors.append(
                f"Unknown testing type '{t}'. Valid types: {', '.join(CASE_TYPES)}."
            )
    if selection.level and selection.level not in CASE_LEVELS:
        errors.append(
            f"Unknown level '{selection.level}'. Valid levels: {', '.join(CASE_LEVELS)}."
        )
    for tech in selection.techniques:
        if tech not in TECHNIQUES:
            errors.append(
                f"Unknown design technique '{tech}'. "
                f"Valid techniques: {', '.join(TECHNIQUES)}."
            )
    if errors:
        raise ValueError(" ".join(errors))

    # A selection is a set of pairings, not a cartesian product: a technique
    # must match at least one selected type; generation only pairs validly.
    for tech in selection.techniques:
        allowed = TECHNIQUE_TYPES[tech]
        if selection.types and not any(t in allowed for t in selection.types):
            errors.append(
                f"Technique '{tech}' cannot design cases for any selected type "
                f"({', '.join(selection.types)}; valid for: "
                f"{', '.join(sorted(allowed))}). "
                f"Remove '{tech}' or choose a matching type."
            )
    if selection.level:
        for t in selection.types:
            if selection.level not in TYPE_LEVELS[t]:
                errors.append(
                    f"Type '{t}' cannot be designed at level '{selection.level}' "
                    f"(valid levels: {', '.join(sorted(TYPE_LEVELS[t]))})."
                )
    if errors:
        raise ValueError(" ".join(errors))
    return selection


def propose_selection(use_cases: list, index=None) -> Selection:  # type: ignore[no-untyped-def]
    """Propose type/level/technique from approved use-case evidence, with reasons."""
    types: list[str] = []
    techniques: list[str] = []
    reasons: list[str] = []
    has_route = any(ev.route for uc in use_cases for ev in uc.evidence)
    has_url = any(ev.url for uc in use_cases for ev in uc.evidence)
    has_flows = any(uc.flows or uc.alternate_flows for uc in use_cases)
    numeric_fields: list[str] = []
    if index is not None:
        for f in index.files:
            for schema in f.schemas:
                if schema.name.endswith(("Response", "Out")):
                    continue
                for field in schema.fields:
                    if str(field.get("type", "")).lower() in {
                        "float", "int", "integer", "number", "double", "decimal",
                    }:
                        numeric_fields.append(f"{schema.name}.{field.get('name', '')}")
    if has_route:
        types += ["api"]
        reasons.append("api: use cases cite HTTP routes")
    if has_url:
        types += ["ui", "accessibility"]
        reasons.append("ui/accessibility: black-box pages observed")
    if not types:
        types += ["unit", "system"]
        reasons.append("unit/system: code-level use cases without routes/pages")
    if numeric_fields:
        techniques += ["equivalence", "boundary"]
        reasons.append(
            "equivalence/boundary: numeric inputs "
            + ", ".join(sorted(set(numeric_fields))[:4])
        )
    if index is not None:
        from asta.protocols.discovery import aggregate_signals

        groups = {sig["group"] for sig in aggregate_signals(index)}
        if groups & {"graphql", "websocket", "soap", "grpc"}:
            if "api" not in types:
                types.append("api")
            techniques.append("protocol")
            reasons.append(
                "protocol: non-REST evidence indexed ("
                + ", ".join(sorted(groups & {"graphql", "websocket", "soap", "grpc"}))
                + ")"
            )
        for group, tech, types_needed in (
            ("db", "db_migration", "integration"), ("authz", "authz", "api"),
            ("iac", "iac", "security"),
        ):
            if group in groups:
                if types_needed not in types:
                    types.append(types_needed)
                techniques.append(tech)
                reasons.append(f"{tech}: {group} evidence indexed")
        if groups & {"android", "ios", "mobile"}:
            if "system" not in types:
                types.append("system")
            techniques.append("mobile_test")
            reasons.append(
                "mobile_test: mobile evidence indexed ("
                + ", ".join(sorted(groups & {"android", "ios", "mobile"})) + ")")
        if "async" in groups:
            if "integration" not in types:
                types.append("integration")
            techniques.append("async")
            reasons.append("async: Celery/Redis/Kafka evidence indexed")
    if has_flows and any(
        t in TECHNIQUE_TYPES["state_transition"] for t in types
    ):
        techniques.append("state_transition")
        reasons.append("state_transition: use cases describe flows/alternate flows")
    if "use_case_scenario" not in techniques:
        techniques.append("use_case_scenario")
        reasons.append("use_case_scenario: main-flow coverage per use case")
    # Keep only technique/type pairs the matrix allows for at least one type.
    techniques = [
        tech for tech in techniques
        if any(t in TECHNIQUE_TYPES[tech] for t in types)
    ]
    return Selection(
        types=list(dict.fromkeys(types)),
        level=None,
        techniques=list(dict.fromkeys(techniques)),
        proposed=True,
        reasons=reasons,
    )
