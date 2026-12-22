#!/usr/bin/env python3
"""
ASTA M1 Scope Normalization Module

Normalizes scope input from three channels (CLI flags, TOML config, natural language)
into canonical CheckIDs with alias resolution and unrecognized handling.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

# Import from taxonomy
from asta.taxonomy import TAXONOMY_REGISTRY, CanonicalCheckID
from asta.taxonomy import normalize_scope as taxonomy_normalize_scope

# ==============================================================================
# Scope Normalization Functions (re-export from taxonomy)
# ==============================================================================

normalize_scope = taxonomy_normalize_scope


def normalize_scope_types(raw_types: list[str]) -> list[str]:
    """Normalize scope aliases to canonical test-level values.

    Accept repeated values and comma-separated values. Project scope stores
    canonical test-level strings because the planner filters by those values.
    """
    aliases = [
        part.strip()
        for value in (raw_types or [])
        for part in str(value).split(",")
        if part.strip()
    ]
    if not aliases:
        raise ValueError("Select at least one test type, for example unit,integration.")

    canonical, info = taxonomy_normalize_scope(cli_types=aliases)
    unrecognized = info.get("unrecognized", [])
    if unrecognized:
        raise ValueError(
            "Unrecognized test type(s): "
            + ", ".join(unrecognized)
            + ". Choose recognized taxonomy types such as unit, integration, api, regression, or system."
        )

    selected = []
    for check in canonical:
        level = check.test_level.value
        if level not in selected:
            selected.append(level)
    if not selected:
        raise ValueError("No test types were resolved from the supplied scope.")
    return selected


def format_scope_for_display(canonical_checks: list[CanonicalCheckID], info: dict) -> str:
    lines = []

    if canonical_checks:
        lines.append("--- Included Checks ---")
        for check in canonical_checks:
            check_str = str(check)
            lines.append(f"  [INCLUDED] {check_str}")

    if info.get("unrecognized"):
        lines.append("")
        lines.append("--- Unrecognized Types ---")
        for u in info["unrecognized"]:
            lines.append(f"  [UNRECOGNIZED] {u}: unrecognized")

    lines.append("")
    lines.append("--- Scope Summary ---")
    lines.append(f"  {len(canonical_checks)} check(s) included")
    lines.append(f"  Sources: {', '.join(info.get('sources', {}).keys())}")
    lines.append(f"  Taxonomy version: {info.get('taxonomy_version', 'unknown')}")

    return "\n".join(lines)


# ==============================================================================
# CLI Integration Functions
# ==============================================================================


def normalize_scope_input(
    cli_types: list[str] | None = None,
    toml_types: list[str] | None = None,
    nl_request: str | None = None,
) -> tuple[list[CanonicalCheckID], dict]:
    """Main entry point for scope normalization from three channels."""
    from asta.taxonomy import TAXONOMY_REGISTRY

    return TAXONOMY_REGISTRY.parse_scope_input(cli_types, toml_types, nl_request)


def propose_scope_from_nl(
    nl_request: str,
    *,
    llm_client: Any = None,
    confirm_remote_cb: Callable[[Any], bool] | None = None,
) -> dict[str, Any]:
    """Map natural-language scope request into proposed canonical types and checks (ASTA-222).

    Always runs deterministic taxonomy keyword matching first. Only consults LLMClient
    when deterministic matching yields nothing or fails to resolve terms, and always
    marks the resulting proposal ``requires_confirmation=True`` so nothing executes
    without explicit human approval.
    """
    raw = str(nl_request or "").strip()
    if not raw:
        return {
            "nl_request": raw,
            "proposed_types": [],
            "canonical_checks": [],
            "matched_phrases": [],
            "unrecognized": [],
            "resolution_mode": "deterministic",
            "clarification_questions": [
                "Specify what to test, e.g. 'unit tests', 'api contract checks', 'login browser e2e', or 'security scan'."
            ],
            "requires_confirmation": True,
        }

    canonical, info = TAXONOMY_REGISTRY.parse_scope_input(nl_request=raw)
    nl_source = info.get("sources", {}).get("nl")
    matched_phrases = (
        list(nl_source.get("matched_phrases") or [])
        if isinstance(nl_source, dict)
        else []
    )
    proposed_types: list[str] = []
    for check in canonical:
        lvl = check.test_level.value
        if lvl not in proposed_types:
            proposed_types.append(lvl)

    resolution_mode = "deterministic"
    if not proposed_types and llm_client is not None and getattr(llm_client.config, "enabled", False):
        from pydantic import BaseModel, ConfigDict, Field

        from asta.ai.provider import AITask

        class _AIScopePayload(BaseModel):
            model_config = ConfigDict(extra="forbid")

            test_types: list[str] = Field(default_factory=list)
            clarification_question: str | None = None

        try:
            ai_res = llm_client.generate_structured(
                task=AITask.SCOPE_PARSE,
                system_prompt="Map user testing requests strictly to canonical ASTA test types (unit, integration, api, system, security, regression, smoke, acceptance).",
                user_prompt="Map this test request into valid test_types.",
                response_model=_AIScopePayload,
                untrusted_context=raw,
                confirm_remote_cb=confirm_remote_cb,
            )
            ai_payload = ai_res.parsed
            assert isinstance(ai_payload, _AIScopePayload)
            if ai_payload.test_types:
                ai_canonical, ai_info = TAXONOMY_REGISTRY.parse_scope_input(
                    cli_types=ai_payload.test_types
                )
                canonical = ai_canonical
                info = ai_info
                for check in canonical:
                    lvl = check.test_level.value
                    if lvl not in proposed_types:
                        proposed_types.append(lvl)
                resolution_mode = "ai_assisted"
        except Exception:
            pass

    clarifications: list[str] = []
    if not proposed_types:
        clarifications.append(
            f"Could not map '{raw}' to known ASTA test types. Choose from unit, integration, api, system, security, regression, smoke, or acceptance."
        )
    elif len(raw.split()) >= 8 and not any(tok in raw.lower() for tok in ("only", "just")):
        clarifications.append(
            f"Confirm proposed test scope ({', '.join(proposed_types)}) derived from your request before persisting."
        )

    return {
        "nl_request": raw,
        "proposed_types": proposed_types,
        "canonical_checks": [str(c) for c in canonical],
        "matched_phrases": matched_phrases,
        "unrecognized": list(info.get("unrecognized") or []),
        "resolution_mode": resolution_mode,
        "clarification_questions": clarifications,
        "requires_confirmation": True,
    }


# ==============================================================================
# CLI Integration
# ==============================================================================

if __name__ == "__main__":
    import sys

    from asta.taxonomy import CanonicalCheckID

    if len(sys.argv) > 1:
        if sys.argv[1] == "normalize":
            # Parse scope from args
            cli_types = sys.argv[2:] if len(sys.argv) > 2 else []
            canonical, info = normalize_scope_input(cli_types=cli_types)
            print("Resolved canonical IDs:")
            for c in canonical:
                print(f"  {c}")
            print(f"\nInfo: {json.dumps(info, indent=2)}")
        else:
            print("Usage: python -m asta.scope [normalize] [types...]")
    else:
        from asta.taxonomy import TAXONOMY_REGISTRY

        info = TAXONOMY_REGISTRY.get_taxonomy_info()
        print(json.dumps(info, indent=2))
